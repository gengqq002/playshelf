"""Owner-account mutation guards; synthetic clients and loopback HTTP only."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
import threading
import time
import unittest
from unittest.mock import Mock, patch

import cloud_control
from cloud_settings import CloudSettings, CloudSettingsError
from cloud_authorization import AuthorizationResult, CloudAuthorization, CloudAuthorizationError
from fnos_download import FnosError
from fnos_store import FnosStore
import server
import test_server as fixtures


class FakeAuth:
    def __init__(self):
        self.pending = False
        self.starts = []
        self.closed = False

    def busy(self, channel=None):
        return self.pending and (channel is None or not self.starts or self.starts[-1][0] == channel)

    def start(self, channel, **kwargs):
        self.starts.append((channel, kwargs))
        self.pending = True
        return {"id": "a" * 32, "channel": channel, "state": "awaiting_code"}

    def close(self):
        self.closed = True


class FakeFnos:
    def __init__(self):
        self.account = {"authorized": True, "appUser": {"uk": 123},
                        "baiduUser": {"uk": 123, "errno": 0, "netdisk_name": "synthetic"}}
        self.calls = []
        self.entries = []
        self.config = object()

    def status(self, **kwargs):
        self.calls.append("status")
        return deepcopy(self.account)

    def file_ls(self, path):
        self.calls.append(("file_ls", path))
        return deepcopy(self.entries)


class CloudControlTests(unittest.TestCase):
    setUp = fixtures.StoreCase.setUp
    tearDown = fixtures.StoreCase.tearDown
    new_job = fixtures.StoreCase.new_job

    def fnos(self, marker="", uk=""):
        env = {"FNOS_HOST": "fnos.invalid", "FNOS_PORT": "5666", "FNOS_ALLOW_HTTP": "1",
               "FNOS_REMOTE_ROOT": "/vol1/1000/Shared", "FNOS_MAPPING_ID": marker,
               "FNOS_BAIDU_UK": uk, "FNOS_CONFIG_DIR": "/test/fnos-auth"}
        self.app.cloud.settings = CloudSettings(self.app.db, self.app.root, self.config.data_dir, env=env)
        self.fnos_client = FakeFnos()
        self.app.fnos = FnosStore(self.app.root, self.config.data_dir, env=env, client=self.fnos_client)
        def rebuild():
            self.app.fnos = FnosStore(self.app.root, self.config.data_dir,
                env=self.app.cloud.settings.fnos_env(), client=self.fnos_client)
        self.addCleanup(patch.stopall)
        patch.object(self.app.cloud, "rebuild_fnos", side_effect=rebuild).start()

    def test_new_jobs_pin_backend_and_revision_while_default_changes_do_not_rewrite_them(self):
        first = self.new_job()
        before = self.app.db.get_job(first)
        self.assertEqual(before["download_backend"], "bdpan")
        self.assertEqual(before["cloud_revisions"], {"bdpan": 0, "fnos": 0})
        with patch.object(self.app.fnos, "require_available"):
            self.app.cloud.update({"provider": "baidu", "default_channel": "fnos"})
        self.assertEqual(self.app.db.get_job(first), before)
        self.assertEqual(self.app.cloud.revisions(), before["cloud_revisions"])
        self.app.db.update(first, phase="cancelled")
        second = self.new_job()
        self.assertEqual(self.app.db.get_job(second)["download_backend"], "fnos")

    def test_queued_fnos_download_locks_only_its_own_account_and_connection(self):
        identity = self.new_job()
        self.app.db.update(identity, download_backend="fnos")
        self.app.cloud.auth = FakeAuth()
        with self.assertRaises(CloudSettingsError) as error:
            self.app.cloud.start_auth({"channel": "fnos", "accepted": True})
        self.assertEqual(error.exception.status, 409)
        self.assertEqual(self.app.cloud.auth.starts, [])
        with self.assertRaises(CloudSettingsError):
            self.app.cloud.update({"fnos": {"address": "http://another.invalid:5666"}})
        self.assertEqual(self.app.cloud.config()["locked_channels"], ["fnos"])
        self.app.cloud.start_auth({"channel": "bdpan", "accepted": True})
        self.assertEqual(self.app.cloud.revisions(), {"bdpan": 1, "fnos": 0})
        self.app.cloud.job_guard(self.app.db.get_job(identity))
        self.app.db.update(identity, phase="failed")
        self.app.action(identity, "retry")
        self.assertEqual(self.app.db.get_job(identity)["phase"], "queued")
        with self.assertRaises(CloudSettingsError):
            self.new_job()

    def test_cli_job_does_not_lock_an_unused_fnos_connection(self):
        self.new_job()
        before = self.app.cloud.revisions()
        self.app.cloud.update({"fnos": {"address": "http://fnos.invalid:5666"}})
        self.assertEqual(self.app.cloud.revisions(), {"bdpan": before["bdpan"], "fnos": before["fnos"] + 1})

    def test_authorization_pending_blocks_new_jobs_resume_and_configuration(self):
        identity = self.new_job()
        self.app.db.update(identity, phase="failed")
        auth = FakeAuth()
        auth.pending = True
        self.app.cloud.auth = auth
        for operation in (lambda: self.new_job(), lambda: self.app.action(identity, "retry"),
                          lambda: self.app.cloud.update({"provider": "baidu", "default_channel": "bdpan"}),
                          lambda: self.app.cloud.update({"fnos": {"address": "http://fnos.invalid:5666"}})):
            with self.assertRaises(CloudSettingsError) as error:
                operation()
            self.assertEqual(error.exception.status, 409)
        self.assertEqual(self.app.db.get_job(identity)["phase"], "failed")

    def test_pending_authorization_does_not_block_previously_downloaded_local_install_or_host_recheck(self):
        identity = self.new_job()
        auth = FakeAuth()
        auth.pending = True
        self.app.cloud.auth = auth
        self.app.db.update(identity, phase="ready_to_install", download_verified=True)
        self.app.action(identity, "install")
        self.assertEqual(self.app.db.get_job(identity)["phase"], "queued")
        self.app.db.update(identity, phase="failed", download_verified=False,
                           engine_job="existing-host-job", install_attempted=True)
        self.app.action(identity, "recheck")
        self.assertEqual(self.app.db.get_job(identity)["phase"], "queued")

    def test_failed_task_cannot_retry_with_replaced_credentials_but_local_install_can_continue(self):
        identity = self.new_job()
        self.app.db.update(identity, phase="failed")
        self.app.cloud._bump("bdpan")
        with self.assertRaises(CloudSettingsError):
            self.app.action(identity, "retry")
        self.app.run_job(identity)
        self.assertEqual(self.baidu.transfer_calls, [])
        self.assertEqual(self.baidu.download_calls, [])
        self.assertIn("账号或连接已修改", self.app.db.get_job(identity)["error"])
        self.app.db.update(identity, phase="ready_to_install", download_verified=True)
        self.app.action(identity, "install")
        self.assertEqual(self.app.db.get_job(identity)["phase"], "queued")

    def test_legacy_jobs_are_unchanged_on_startup_but_cannot_reuse_changed_account(self):
        identity = self.new_job()
        job = self.app.db.get_job(identity)
        job.pop("cloud_revisions")
        job["phase"] = "failed"
        job["updated_at"] = "2026-11-26T01:02:03+00:00"
        self.app.db.save_job(job)
        self.app.close()
        self.app.db.conn.close()
        self.app = server.create_app(self.config, self.baidu, self.engine)
        self.assertEqual(self.app.db.get_job(identity), job)
        self.assertNotIn("cloud_revisions", self.app.db.get_job(identity))
        self.app.cloud.job_guard(self.app.db.get_job(identity))
        self.app.cloud._bump("bdpan")
        with self.assertRaises(CloudSettingsError):
            self.app.action(identity, "retry")
        self.assertEqual(self.app.db.get_job(identity), job)

    def test_legacy_missing_revision_uses_original_account_after_authorization(self):
        identity = self.new_job()
        job = self.app.db.get_job(identity)
        job.pop("cloud_revisions")
        job["phase"] = "failed"
        self.app.db.save_job(job)
        auth = FakeAuth()
        self.app.cloud.auth = auth
        self.app.cloud.start_auth({"channel": "bdpan", "accepted": True})
        auth.pending = False  # Authorization has ended; revision is the barrier.
        self.assertEqual(self.app.cloud.revisions()["bdpan"], 1)
        with self.assertRaises(CloudSettingsError) as error:
            self.app.cloud.job_guard(self.app.db.get_job(identity))
        self.assertIn("账号或连接已修改", str(error.exception))
        self.assertEqual(self.app.db.get_job(identity), job)

    def test_failed_fnos_task_with_unconfirmed_remote_stop_still_locks_configuration(self):
        identity = self.new_job()
        self.app.db.update(identity, phase="failed", download_backend="fnos", fnos_downloads={
            "single": {"submit_attempted": True, "phase": "pause_unknown", "pause_confirmed": False}})
        with self.assertRaises(CloudSettingsError):
            self.app.cloud.update({"fnos": {"address": "http://another.invalid:5666"}})
        self.app.db.update(identity, fnos_downloads={
            "single": {"submit_attempted": True, "phase": "paused", "pause_confirmed": True}})
        self.app.cloud.update({"fnos": {"address": "http://another.invalid:5666"}})
        with self.assertRaises(CloudSettingsError):
            self.app.action(identity, "retry")

    def test_skipped_base_does_not_permanently_lock_cli_account_or_claim_download(self):
        identity = self.new_job()
        self.app.db.update(identity, phase="skipped", component_role="base", download_skipped=True,
                           installation_verified=True, download_verified=False)
        before = self.app.db.get_job(identity)
        self.app.cloud.auth = FakeAuth()
        self.assertEqual(self.app.cloud.config()["locked_channels"], [])
        self.app.cloud.start_auth({"channel": "bdpan", "accepted": True})
        self.assertEqual(len(self.app.cloud.auth.starts), 1)
        self.assertEqual(self.app.db.get_job(identity), before)
        self.assertFalse(self.app.db.get_job(identity)["download_verified"])

    def test_skipped_fnos_base_with_confirmed_stop_allows_authorization(self):
        self.fnos()
        identity = self.new_job()
        self.app.db.update(identity, phase="skipped", download_backend="fnos", download_verified=False,
                           fnos_downloads={
                               "first": {"submit_attempted": True, "phase": "handed_off"},
                               "second": {"submit_attempted": True, "phase": "paused", "pause_confirmed": True}})
        self.app.cloud.auth = FakeAuth()
        self.assertFalse(self.app.cloud._busy_jobs("fnos"))
        self.app.cloud.start_auth({"channel": "fnos", "accepted": True})
        self.assertEqual(len(self.app.cloud.auth.starts), 1)

    def test_skipped_base_with_uncertain_remote_write_still_locks_configuration(self):
        identity = self.new_job()
        self.app.db.update(identity, phase="skipped", download_backend="fnos", download_verified=False)
        self.app.cloud.auth = FakeAuth()
        for phase in ("submitted", "downloading", "pause_unknown", "paused", "stopped", "failed"):
            self.app.db.update(identity, fnos_downloads={
                "single": {"submit_attempted": True, "phase": phase, "pause_confirmed": False}})
            with self.subTest(remote_phase=phase):
                self.assertEqual(self.app.cloud.config()["locked_channels"], ["fnos"])
                with self.assertRaises(CloudSettingsError):
                    self.app.cloud.start_auth({"channel": "fnos", "accepted": True})
                with self.assertRaises(CloudSettingsError):
                    self.app.cloud.update({"fnos": {"address": "http://another.invalid:5666"}})
                self.assertFalse(self.app.cloud._busy_jobs("bdpan"))
        self.assertEqual(self.app.cloud.auth.starts, [])
        self.assertEqual(self.app.cloud.revisions(), {"bdpan": 0, "fnos": 0})

    def test_skipped_base_never_unlocks_another_queued_component_using_same_account(self):
        first = self.new_job()
        self.app.db.update(first, phase="skipped", download_verified=False)
        second = self.new_job()
        self.app.cloud.auth = FakeAuth()
        with self.assertRaises(CloudSettingsError):
            self.app.cloud.start_auth({"channel": "bdpan", "accepted": True})
        self.assertEqual(self.app.cloud.config()["locked_channels"], ["bdpan"])
        self.assertEqual(self.app.db.get_job(second)["phase"], "queued")
        self.assertEqual(self.app.cloud.auth.starts, [])

    def test_auth_waits_for_job_creation_then_refuses_to_overwrite_that_jobs_account(self):
        entered, release = threading.Event(), threading.Event()
        original = self.baidu.browse
        def delayed(*args, **kwargs):
            entered.set()
            if not release.wait(3):
                raise AssertionError("synthetic creation did not release")
            return original(*args, **kwargs)
        auth = FakeAuth()
        self.app.cloud.auth = auth
        with ThreadPoolExecutor(max_workers=2) as pool, patch.object(self.baidu, "browse", side_effect=delayed):
            creation = pool.submit(self.new_job)
            self.assertTrue(entered.wait(2))
            authorization = pool.submit(self.app.cloud.start_auth, {"channel": "bdpan", "accepted": True})
            try:
                self.assertFalse(authorization.done())
            finally:
                release.set()
            self.assertEqual(self.app.db.get_job(creation.result(3))["phase"], "queued")
            with self.assertRaises(CloudSettingsError):
                authorization.result(3)
        self.assertEqual(auth.starts, [])

    def test_authorization_needs_explicit_consent_before_instantiating_client(self):
        with patch("cloud_authorization.CloudAuthorization") as authorize:
            for accepted in (False, None, 1, "true"):
                with self.subTest(accepted=accepted), self.assertRaises(CloudSettingsError):
                    self.app.cloud.start_auth({"channel": "bdpan", "accepted": accepted})
            authorize.assert_not_called()

    def test_revision_is_persisted_before_authorization_can_touch_credentials(self):
        auth = FakeAuth()
        def interrupted_start(*args, **kwargs):
            self.assertEqual(self.app.cloud.revisions()["bdpan"], 1)
            raise CloudSettingsError("synthetic CLI setup interrupted", 503)
        auth.start = interrupted_start
        self.app.cloud.auth = auth
        with self.assertRaises(CloudSettingsError):
            self.app.cloud.start_auth({"channel": "bdpan", "accepted": True})

    def test_revision_is_persisted_before_connection_or_account_binding_changes(self):
        self.fnos()
        original = self.app.db.set_setting
        def checked_write(key, value):
            if key == "cloud_fnos":
                self.assertGreater(self.app.cloud.revisions()["fnos"], 0)
            return original(key, value)
        with patch.object(self.app.db, "set_setting", side_effect=checked_write):
            self.app.cloud.update({"fnos": {"remote_root": "/vol1/1000/AnotherShared"}})
        before = self.app.cloud.revisions()["fnos"]
        def checked_bind(key, value):
            if key == "cloud_fnos":
                self.assertGreater(self.app.cloud.revisions()["fnos"], before)
            return original(key, value)
        with patch.object(self.app.db, "set_setting", side_effect=checked_bind):
            self.app.cloud.bind()

    def test_binding_uses_two_successful_live_account_identifiers(self):
        self.fnos()
        result = self.app.cloud.bind()
        self.assertEqual(result["fnos"]["expected_uk"], "123")
        self.assertEqual(self.fnos_client.calls, ["status"])
        self.assertEqual(self.app.cloud.revisions()["fnos"], 1)
        self.assertFalse((self.app.root / ".fnos-staging").exists())
        self.app.cloud.bind()
        self.assertEqual(self.app.cloud.revisions()["fnos"], 1)

    def test_binding_rejects_cached_or_mismatched_or_unsuccessful_account_without_saving(self):
        self.fnos()
        initial = deepcopy(self.fnos_client.account)
        for section, key, value in ((None, "authorized", False), ("baiduUser", "uk", 999),
                                    ("appUser", "errno", -6), ("baiduUser", "code", True)):
            self.fnos_client.account = deepcopy(initial)
            target = self.fnos_client.account[section] if section else self.fnos_client.account
            target[key] = value
            with self.subTest(section=section, key=key), self.assertRaises(FnosError):
                self.app.cloud.bind()
        self.assertEqual(self.app.cloud.config()["fnos"]["expected_uk"], "")
        self.assertEqual(self.app.cloud.revisions()["fnos"], 0)

    def test_mapping_requires_existing_local_staging_and_never_creates_fallback(self):
        self.fnos()
        staging = self.app.root / ".fnos-staging"
        with self.assertRaises(CloudSettingsError):
            self.app.cloud.verify_mapping()
        self.assertFalse(staging.exists())
        self.assertEqual(self.fnos_client.calls, [])

    def test_mapping_requires_remote_marker_and_failed_attempt_removes_only_created_marker(self):
        self.fnos()
        staging = self.app.root / ".fnos-staging"
        staging.mkdir()
        sentinel = staging / "keep-me"
        sentinel.write_bytes(b"existing user data")
        with self.assertRaises(FnosError):
            self.app.cloud.verify_mapping()
        self.assertEqual([p.name for p in staging.iterdir()], ["keep-me"])
        self.assertEqual(sentinel.read_bytes(), b"existing user data")
        self.assertEqual(self.app.cloud.config()["fnos"]["mapping_id"], "")

    def test_verified_mapping_persists_marker_and_bumps_revision_only_for_new_identity(self):
        self.fnos()
        staging = self.app.root / ".fnos-staging"
        staging.mkdir()
        def reflected(path):
            return [{"name": p.name, "size": p.stat().st_size} for p in staging.iterdir() if p.is_file()]
        self.fnos_client.file_ls = reflected
        result = self.app.cloud.verify_mapping()
        marker = result["fnos"]["mapping_id"]
        self.assertRegex(marker, r"^[0-9a-f]{32}$")
        self.assertEqual((staging / (".playshelf-map-" + marker)).read_text(), marker)
        self.assertEqual(self.app.cloud.revisions()["fnos"], 1)
        self.app.cloud.verify_mapping()
        self.assertEqual(self.app.cloud.revisions()["fnos"], 1)

    def test_unavailable_fnos_cannot_be_selected_and_does_not_change_default(self):
        with patch.object(self.app.fnos, "require_available", side_effect=FnosError("not ready", 409)):
            with self.assertRaises(FnosError):
                self.app.cloud.update({"provider": "baidu", "default_channel": "fnos"})
        self.assertEqual(self.app.db.setting("download_backend", "bdpan"), "bdpan")


class CloudControlHttpTests(unittest.TestCase):
    setUp = fixtures.HttpCase.setUp
    tearDown = fixtures.HttpCase.tearDown
    request = fixtures.HttpCase.request

    def test_all_management_and_authorization_routes_require_admin_token(self):
        routes = (("GET", "/api/cloud/config", None), ("POST", "/api/cloud/config", {"fnos": {}}),
                  ("POST", "/api/cloud/fnos/bind", {}), ("POST", "/api/cloud/fnos/mapping", {}),
                  ("POST", "/api/cloud/auth/start", {"channel": "bdpan", "accepted": True}),
                  ("GET", "/api/cloud/auth/" + "a" * 32, None),
                  ("POST", "/api/cloud/auth/" + "a" * 32 + "/check", {}),
                  ("POST", "/api/cloud/auth/" + "a" * 32 + "/code", {"code": "synthetic"}),
                  ("POST", "/api/cloud/auth/" + "a" * 32 + "/cancel", {}))
        with patch.object(self.app.cloud, "start_auth") as authorize:
            for method, path, body in routes:
                with self.subTest(path=path):
                    self.assertEqual(self.request(method, path, body)[0], 401)
            authorize.assert_not_called()

    def test_authorized_config_response_is_private_and_rejects_unknown_secret_fields(self):
        status, headers, body = self.request("GET", "/api/cloud/config", token=self.app.token)
        self.assertEqual(status, 200)
        self.assertIn("no-store", headers["Cache-Control"])
        self.assertEqual([p["id"] for p in json.loads(body)["providers"]], ["baidu", "quark", "115"])
        self.assertNotIn(self.app.token, body.decode())
        status, _, _ = self.request("POST", "/api/cloud/config", {"fnos": {"access_token": "secret"}}, self.app.token)
        self.assertEqual(status, 400)

    def test_malformed_auth_channel_returns_client_error_not_internal_failure(self):
        for channel in ([], {}, None, "unknown"):
            status, _, _ = self.request("POST", "/api/cloud/auth/start", {"channel": channel, "accepted": True}, self.app.token)
            self.assertIn(status, (400, 409))

    def test_authorization_check_is_post_only_and_requires_empty_body(self):
        identity = "a" * 32
        auth = Mock()
        auth.status.return_value = {"id": identity, "channel": "bdpan", "state": "awaiting_browser"}
        auth.check.return_value = {"id": identity, "channel": "bdpan", "state": "checking"}
        self.app.cloud.auth = auth
        for _ in range(3):
            status, _, _ = self.request("GET", "/api/cloud/auth/" + identity, token=self.app.token)
            self.assertEqual(status, 200)
        self.assertEqual(auth.status.call_count, 3)
        auth.check.assert_not_called()
        status, _, _ = self.request("GET", "/api/cloud/auth/" + identity + "/check", token=self.app.token)
        self.assertEqual(status, 404)
        for body in ({"accepted": True}, {"code": "synthetic"}, {"channel": "fnos"}, []):
            with self.subTest(body=body):
                status, _, _ = self.request("POST", "/api/cloud/auth/" + identity + "/check", body, self.app.token)
                self.assertEqual(status, 400)
        auth.check.assert_not_called()
        status, headers, body = self.request("POST", "/api/cloud/auth/" + identity + "/check", {}, self.app.token)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["state"], "checking")
        self.assertIn("no-store", headers["Cache-Control"])
        auth.check.assert_called_once_with(identity)

    def test_authorization_check_errors_are_not_reported_as_success(self):
        identity = "b" * 32
        auth = Mock()
        self.app.cloud.auth = auth
        for status, code in ((404, "session_not_found"), (409, "authorization_busy"), (409, "invalid_state")):
            with self.subTest(code=code):
                auth.check.side_effect = CloudAuthorizationError("本次授权暂不能检查", status, code)
                response, _, body = self.request("POST", "/api/cloud/auth/" + identity + "/check", {}, self.app.token)
                self.assertEqual(response, status)
                self.assertNotEqual(json.loads(body).get("state"), "succeeded")

    def test_status_reads_never_claim_and_concurrent_manual_checks_claim_only_once(self):
        # Real state machine with a strictly synthetic runner: no subprocess,
        # network, real authorization, or existing account directory is used.
        calls, calls_lock = [], threading.Lock()
        claim_started, release_claim = threading.Event(), threading.Event()
        claimed = threading.Event()
        def run(argv, **kwargs):
            with calls_lock:
                calls.append(list(argv))
            if argv[1] == "whoami":
                return AuthorizationResult(0, {"authenticated": claimed.is_set(), "has_valid_token": claimed.is_set()})
            self.assertEqual(argv[1], "login")
            if "--auth-confirmed" in argv:
                return AuthorizationResult(1, {"code": 2, "error": "等待用户授权", "data": {
                    "status": "authorization_required", "auth_url": "https://pan.baidu.com/oauth?key=SYNTHETIC"}})
            claim_started.set()
            if not release_claim.wait(3):
                raise AssertionError("test did not release synthetic claim")
            claimed.set()
            return AuthorizationResult(0, {"code": 0, "data": {"status": "authenticated"}})
        auth = CloudAuthorization(runner=Mock(run=run), bdpan_auth_dir=str(self.config.data_dir / "synthetic-auth"))
        self.app.cloud.auth = auth
        session = auth.start("bdpan", accepted=True)
        path = "/api/cloud/auth/" + session["id"]
        def settled(expected):
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                with auth._lock:
                    current = auth._sessions[session["id"]]
                    if not current.inflight:
                        self.assertEqual(current.state, expected)
                        return
                time.sleep(.005)
            self.fail("synthetic authorization did not settle")
        try:
            settled("awaiting_browser")
            with calls_lock:
                before = len(calls)
            for _ in range(4):
                self.assertEqual(self.request("GET", path, token=self.app.token)[0], 200)
            with calls_lock:
                self.assertEqual(len(calls), before)
            status, _, body = self.request("POST", path + "/check", {}, self.app.token)
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body)["state"], "checking")
            self.assertTrue(claim_started.wait(2))
            with ThreadPoolExecutor(max_workers=2) as pool:
                requests = [pool.submit(self.request, "POST", path + "/check", {}, self.app.token) for _ in range(2)]
                self.assertEqual([future.result(2)[0] for future in requests], [409, 409])
            for _ in range(3):
                self.assertEqual(self.request("GET", path, token=self.app.token)[0], 200)
            with calls_lock:
                self.assertEqual(len([argv for argv in calls if argv[1] == "login" and "--auth-confirmed" not in argv]), 1)
            release_claim.set()
            settled("succeeded")
            self.assertEqual(self.request("POST", path + "/check", {}, self.app.token)[0], 409)
        finally:
            release_claim.set()
            auth.close()


if __name__ == "__main__":
    unittest.main()
