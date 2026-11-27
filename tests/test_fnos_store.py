"""fnOS account/settings integration using synthetic data and loopback only."""
import copy
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import server
from fnos_download import FnosError
from fnos_store import FnosStore
import test_server as fixtures


MARKER = "a" * 32
REMOTE = "/vol02/1000-example/downloads/.fnos-staging"


class FakeFnosClient:
    def __init__(self):
        self.status_calls = 0
        self.list_calls = []
        self.status_error = None
        self.payload = {"authorized": True, "appUser": {"uk": 123456, "token": "private-app-token"},
                        "baiduUser": {"uk": 123456, "errno": 0, "netdisk_name": "测试飞牛账号", "vip_type": 2},
                        "iot": {"is_iot_svip": 1}, "access_token": "private-access-token",
                        "refresh_token": "private-refresh-token", "cookie": "private-cookie",
                        "authorizationPath": "/private-authorization-path"}
        # Observed official file-ls regular entries omit dir; directories use 1.
        self.entries = [{"name": ".playshelf-map-" + MARKER, "size": 32, "uid": 0}]

    def status(self):
        self.status_calls += 1
        if self.status_error:
            raise self.status_error
        return copy.deepcopy(self.payload)

    def file_ls(self, path):
        self.list_calls.append(path)
        return copy.deepcopy(self.entries)


def configured_store(root, state_dir):
    root = Path(root).resolve()
    staging = root / ".fnos-staging"
    staging.mkdir(exist_ok=True)
    (staging / (".playshelf-map-" + MARKER)).write_text(MARKER, encoding="ascii")
    client = FakeFnosClient()
    env = {"FNOS_HOST": "fnos.invalid", "FNOS_REMOTE_ROOT": REMOTE,
           "FNOS_MAPPING_ID": MARKER, "FNOS_BAIDU_UK": "123456"}
    return FnosStore(root, state_dir, env=env, client=client), client


class FnosStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.store, self.client = configured_store(self.root, self.root / "state")
        self.marker = self.store.root / (".playshelf-map-" + MARKER)

    def tearDown(self):
        self.temp.cleanup()

    def unavailable(self):
        status = self.store.check(force=True)
        self.assertFalse(status["verified_mapping"])
        with self.assertRaises(FnosError):
            self.store.require_available()
        return status

    def test_unconfigured_store_does_not_start_cli_and_reports_unknown_membership(self):
        with patch("fnos_store.FnosClient") as client:
            status = FnosStore(self.root, self.root / "state", env={}).check()
        client.assert_not_called()
        self.assertFalse(status["configured"])
        self.assertEqual(status["auth_state"], "not_checked")
        self.assertIsNone(status["nas_member"])
        self.assertIsNone(status["checked_at"])
        self.assertFalse(status["verified_mapping"])

    def test_valid_projection_whitelists_fields_and_checks_remote_mapping(self):
        status = self.store.check(force=True)
        self.assertEqual(status["auth_state"], "valid")
        self.assertEqual(status["username"], "测试飞牛账号")
        self.assertTrue(status["nas_member"])
        self.assertTrue(status["verified_mapping"])
        self.assertIsNotNone(status["checked_at"])
        self.assertEqual(self.client.list_calls, [REMOTE])
        self.assertEqual(set(status), {"id", "configured", "auth_state", "username", "nas_member", "membership_label",
                                      "checked_at", "error", "host", "remote_root", "verified_mapping"})
        self.assertNotIn("private-", json.dumps(status))
        self.assertNotIn("123456", json.dumps(status))

    def test_status_unknown_never_becomes_unauthorized_or_nonmember(self):
        for payload in ({}, [], None, {"authorized": 1}, {"authorized": "false"}):
            with self.subTest(payload=payload):
                self.client.payload = payload
                status = self.unavailable()
                self.assertEqual(status["auth_state"], "unknown")
                self.assertIsNone(status["nas_member"])
        self.assertEqual(self.client.list_calls, [])

    def test_membership_unknown_is_separate_from_ordinary_svip(self):
        for value in (None, True, False, "0", "1", 2, [], {}):
            with self.subTest(member=value):
                self.client.payload["iot"] = {"is_iot_svip": value}
                status = self.store.check(force=True)
                self.assertIsNone(status["nas_member"])
                self.assertNotIn("SVIP", status["membership_label"] or "")
                self.assertNotIn("未开通", status["membership_label"] or "")
        self.client.payload.pop("iot")
        self.assertIsNone(self.store.check(force=True)["nas_member"])
        for value, expected in ((0, False), (1, True)):
            self.client.payload["iot"] = {"is_iot_svip": value}
            status = self.store.check(force=True)
            self.assertIs(status["nas_member"], expected)
            self.assertNotIn("SVIP", status["membership_label"])

    def test_unauthorized_status_does_not_check_or_enable_mapping(self):
        self.client.payload = {"authorized": False}
        status = self.unavailable()
        self.assertEqual(status["auth_state"], "not_authorized")
        self.assertIsNone(status["nas_member"])
        self.assertEqual(self.client.list_calls, [])

    def test_unauthorized_cached_user_and_membership_are_not_current_evidence(self):
        self.client.payload["authorized"] = False
        for old_member in (0, 1):
            self.client.payload["iot"]["is_iot_svip"] = old_member
            status = self.unavailable()
            self.assertEqual(status["auth_state"], "not_authorized")
            self.assertIsNone(status["username"])
            self.assertIsNone(status["nas_member"])
            self.assertNotIn("已开通", status["membership_label"] or "")
            self.assertNotIn("未开通", status["membership_label"] or "")
        self.assertEqual(self.client.list_calls, [])

    def test_nested_user_error_cannot_confirm_cached_membership(self):
        original = copy.deepcopy(self.client.payload)
        for account in ("appUser", "baiduUser"):
            for key in ("errno", "code"):
                for code in (-6, 401, 2000, 1234, "0", False, None, 0.0, {}, []):
                    with self.subTest(account=account, key=key, code=code):
                        self.client.payload = copy.deepcopy(original)
                        self.client.payload[account][key] = code
                        status = self.unavailable()
                        self.assertIn(status["auth_state"], {"unknown", "not_authorized"})
                        self.assertIsNone(status["nas_member"])
                        self.assertIsNone(status["username"])
                        self.assertIsNone(status["membership_label"])
        self.assertEqual(self.client.list_calls, [])

    def test_nested_zero_error_codes_allow_verified_account(self):
        for account in ("appUser", "baiduUser"):
            self.client.payload[account].update(errno=0, code=0)
        status = self.store.check(force=True)
        self.assertEqual(status["auth_state"], "valid")
        self.assertTrue(status["verified_mapping"])
        self.assertTrue(status["nas_member"])

    def test_both_account_ids_and_user_error_must_match_the_binding(self):
        original = copy.deepcopy(self.client.payload)
        for section in ("appUser", "baiduUser"):
            for value in (None, "", 7654321):
                with self.subTest(section=section, value=value):
                    self.client.payload = copy.deepcopy(original)
                    self.client.payload[section]["uk"] = value
                    self.unavailable()
        self.client.payload = copy.deepcopy(original)
        self.client.payload["baiduUser"]["errno"] = -6
        self.unavailable()
        self.client.payload = original
        self.store.expected_uk = ""
        self.unavailable()
        self.assertEqual(self.client.list_calls, [])

    def test_local_marker_missing_wrong_or_nonregular_never_enables_download(self):
        self.marker.unlink()
        self.unavailable()
        self.marker.write_bytes(b"b" * 32)
        self.unavailable()
        self.marker.write_bytes(b"a" * 33)
        with patch.object(Path, "read_bytes", side_effect=AssertionError("wrong-size marker must not be read")):
            self.unavailable()
        self.marker.unlink()
        self.marker.mkdir()
        self.unavailable()
        self.assertEqual(self.client.list_calls, [])

    def test_remote_listing_must_include_the_expected_regular_marker(self):
        for entries in (None, {}, [], [{"name": "other", "size": 32}],
                        [{"name": self.marker.name, "size": 32, "dir": 1}],
                        [{"name": self.marker.name, "size": 32, "dir": None}],
                        [{"name": self.marker.name, "size": "32"}],
                        [{"name": self.marker.name, "size": 32.0}]):
            with self.subTest(entries=entries):
                self.client.entries = entries
                self.unavailable()

    def test_symlinked_or_hardlinked_local_marker_is_not_accepted(self):
        self.marker.unlink()
        other = self.root / "outside-marker"
        other.write_bytes(MARKER.encode())
        try:
            self.marker.symlink_to(other)
        except OSError:
            self.skipTest("Symbolic links not available")
        self.unavailable()
        self.marker.unlink()
        os.link(other, self.marker)
        self.unavailable()

    def test_cached_response_is_a_copy_but_require_available_rechecks(self):
        first = self.store.check()
        first["username"] = "tampered cache"
        self.assertEqual(self.store.check()["username"], "测试飞牛账号")
        self.assertEqual(self.client.status_calls, 1)
        self.marker.unlink()
        with self.assertRaises(FnosError):
            self.store.require_available()
        self.assertEqual(self.client.status_calls, 2)

    def test_invalid_configuration_does_not_echo_a_credential_bearing_url(self):
        with patch("fnos_store.FnosClient") as client:
            status = FnosStore(self.root, self.root / "state", env={
                "FNOS_HOST": "https://user:private-password@fnos.invalid/",
                "FNOS_ALLOW_HTTP": "1", "FNOS_CONFIG_DIR": "/state/fnos-auth"}).check()
        client.assert_not_called()
        self.assertIsNone(status["host"])
        self.assertNotIn("private-password", json.dumps(status))
        self.assertFalse(status["verified_mapping"])


class FnosServerTests(unittest.TestCase):
    new_job = fixtures.StoreCase.new_job

    def setUp(self):
        self.env_patch = patch.dict(os.environ, {"FNOS_HOST": ""})
        self.env_patch.start()
        fixtures.StoreCase.setUp(self)
        self.app.fnos, self.fnos_client = configured_store(self.app.root, self.config.data_dir)

    def tearDown(self):
        fixtures.StoreCase.tearDown(self)
        self.env_patch.stop()

    def test_settings_require_known_backend_and_do_not_partially_save_invalid_input(self):
        for value in (None, True, 1, [], {}, "", "auto", "FNOS"):
            with self.subTest(value=value), self.assertRaises(server.StoreError) as error:
                self.app.change_settings({"download_backend": value, "retain_hours": 12})
            self.assertEqual(error.exception.status, 400)
            self.assertEqual(self.app.db.setting("retain_hours"), 24)
        with self.assertRaises(server.StoreError):
            self.app.change_settings({"download_backend": "fnos", "fnos_password": "private"})

    def test_available_engine_save_preserves_existing_settings_contract(self):
        initial = self.app.settings()
        self.assertEqual(initial["download_backend"], "bdpan")
        self.assertTrue(initial["fnos_available"])
        result = self.app.change_settings({"download_backend": "fnos", "download_subdir": "games/ps5", "retain_hours": 12})
        self.assertEqual(result["download_backend"], "fnos")
        self.assertEqual(result["download_subdir"], "games/ps5")
        self.assertEqual(result["retain_hours"], 12)
        self.assertEqual(self.app.fnos_account()["download_backend"], "fnos")
        self.assertNotIn("private-", json.dumps(self.app.fnos_account()))

    def test_setting_fnos_fails_when_mapping_or_account_is_no_longer_valid(self):
        self.assertTrue(self.app.settings()["fnos_available"])
        self.fnos_client.entries = []
        with self.assertRaises(server.StoreError):
            self.app.change_settings({"download_backend": "fnos", "retain_hours": 12})
        self.assertEqual(self.app.db.setting("download_backend", "bdpan"), "bdpan")
        self.assertEqual(self.app.db.setting("retain_hours"), 24)
        self.assertFalse(self.app.settings()["fnos_available"])

    def test_new_jobs_snapshot_backend_and_idempotent_replay_preserves_it(self):
        self.app.change_settings({"download_backend": "fnos"})
        identity = self.new_job(request_id="synthetic-request-123456")
        self.app.change_settings({"download_backend": "bdpan"})
        self.assertEqual(self.app.public_job(self.app.db.get_job(identity))["download_backend"], "fnos")
        self.assertEqual(self.new_job(request_id="synthetic-request-123456"), identity)
        self.app.db.update(identity, phase="cancelled")
        second = self.new_job()
        self.assertEqual(self.app.db.get_job(second)["download_backend"], "bdpan")

    def test_legacy_jobs_default_to_cli_even_if_global_backend_changes(self):
        identity = self.new_job()
        job = self.app.db.get_job(identity)
        job.pop("download_backend")
        job["fnos_downloads"] = {"one": {"token": "private-download-token"}}
        self.app.db.save_job(job)
        self.app.db.set_setting("download_backend", "fnos")
        public = self.app.public_job(job)
        self.assertEqual(public["download_backend"], "bdpan")
        self.assertNotIn("private-download-token", json.dumps(public))
        with patch.object(self.app.fnos, "require_available", side_effect=AssertionError("Legacy job must remain on CLI")):
            self.app.run_job(identity)
        self.assertEqual(self.app.db.get_job(identity)["phase"], "completed")
        self.assertEqual(len(self.engine.install_calls), 1)

    def test_active_fnos_cancel_stays_pending_until_remote_stop_is_confirmed(self):
        self.app.change_settings({"download_backend": "fnos"})
        for remote_phase in ("submission_unknown", "pause_unknown", "tracking"):
            with self.subTest(remote_phase=remote_phase):
                identity = self.new_job()
                def uncertain(job_id, *args):
                    self.app.db.update(job_id, fnos_downloads={"single": {
                        "submit_attempted": True, "phase": remote_phase, "pause_confirmed": False}})
                    pending = self.app.action(job_id, "cancel")
                    self.assertEqual(pending["phase"], "cancelling")
                    self.assertFalse(pending["can_cancel"])
                    with self.assertRaises(server.StoreError):
                        self.app.action(job_id, "cancel")
                    raise server.StoreError("飞牛暂停尚未确认", 409)
                with patch.object(self.app, "_download_file", side_effect=uncertain):
                    self.app.run_job(identity)
                job = self.app.db.get_job(identity)
                self.assertEqual(job["phase"], "interrupted")
                self.assertIn("远端停止尚未确认", job["error"])
                self.assertEqual(self.engine.install_calls, [])

    def test_confirmed_remote_pause_can_finish_cancel_without_claiming_installation(self):
        self.app.change_settings({"download_backend": "fnos"})
        identity = self.new_job()
        def paused(job_id, *args):
            self.app.action(job_id, "cancel")
            self.app.db.update(job_id, fnos_downloads={"single": {
                "submit_attempted": True, "phase": "paused", "pause_confirmed": True}})
            raise server.Cancelled()
        with patch.object(self.app, "_download_file", side_effect=paused):
            self.app.run_job(identity)
        job = self.app.db.get_job(identity)
        self.assertEqual(job["phase"], "cancelled")
        self.assertIsNone(job["error"])
        self.assertFalse(job.get("installation_verified"))
        self.assertEqual(self.engine.install_calls, [])

    def test_shutdown_with_unconfirmed_remote_submission_remains_interrupted(self):
        self.app.change_settings({"download_backend": "fnos"})
        identity = self.new_job()
        def stopping(job_id, *args):
            self.app.db.update(job_id, fnos_downloads={"single": {
                "submit_attempted": True, "phase": "submission_unknown"}})
            self.app.stop_event.set()
            self.app.cancel_events[job_id].set()
            raise server.Cancelled()
        with patch.object(self.app, "_download_file", side_effect=stopping):
            self.app.run_job(identity)
        job = self.app.db.get_job(identity)
        self.assertEqual(job["phase"], "interrupted")
        self.assertIn("远端停止尚未确认", job["error"])
        self.assertFalse(job.get("download_verified"))
        self.assertEqual(self.engine.install_calls, [])

    def test_explicit_cancel_does_not_auto_resume_stale_retry_after_restart(self):
        self.app.change_settings({"download_backend": "fnos"})
        identity = self.new_job()
        def cancelling(job_id, *args):
            self.app.db.update(job_id,
                baidu_retry_state={"download:file": {"state": "waiting", "attempt": 1}},
                fnos_downloads={"single": {"submit_attempted": True, "phase": "pause_unknown"}})
            self.app.action(job_id, "cancel")
            raise server.Cancelled()
        with patch.object(self.app, "_download_file", side_effect=cancelling):
            self.app.run_job(identity)
        self.assertEqual(self.app.db.get_job(identity)["phase"], "interrupted")
        self.assertTrue(self.app.db.get_job(identity)["cancel_requested"])
        self.app.close()
        self.app.db.conn.close()
        self.app = server.create_app(self.config, self.baidu, self.engine)
        job = self.app.db.get_job(identity)
        self.assertEqual(job["phase"], "interrupted")
        self.assertTrue(job["cancel_requested"])
        self.assertEqual(self.app.action(identity, "retry")["phase"], "queued")
        self.assertFalse(self.app.db.get_job(identity)["cancel_requested"])

    def test_cache_listing_never_contacts_fnos_while_holding_job_control_lock(self):
        self.app.db.set_setting("download_subdir", "games")
        self.app.db.set_setting("retain_hours", 12)
        self.app.db.set_setting("auto_cleanup", False)
        with patch.object(self.app.fnos, "check", side_effect=AssertionError("Cache listing must use local settings only")):
            result = self.app.cache.list()
        self.assertEqual(result["settings"], {"download_subdir": "games", "retain_hours": 12, "auto_cleanup": False})


class FnosHttpTests(unittest.TestCase):
    request = fixtures.HttpCase.request

    def setUp(self):
        self.env_patch = patch.dict(os.environ, {"FNOS_HOST": ""})
        self.env_patch.start()
        fixtures.HttpCase.setUp(self)
        self.app.fnos, self.fnos_client = configured_store(self.app.root, self.config.data_dir)

    def tearDown(self):
        fixtures.HttpCase.tearDown(self)
        self.env_patch.stop()

    def test_fnos_routes_require_store_auth_and_project_only_public_fields(self):
        for method, path, body in (("GET", "/api/cloud/fnos", None), ("POST", "/api/cloud/fnos/check", {})):
            self.assertEqual(self.request(method, path, body)[0], 401)
        self.assertEqual(self.fnos_client.status_calls, 0)
        status, _, raw = self.request("GET", "/api/cloud/fnos", token=self.app.token)
        self.assertEqual(status, 200)
        account = json.loads(raw)
        self.assertEqual(account["download_backend"], "bdpan")
        self.assertEqual(account["id"], "fnos")
        self.assertTrue(account["verified_mapping"])
        self.assertNotIn("private-", raw.decode())
        status, _, raw = self.request("POST", "/api/cloud/fnos/check", {}, self.app.token)
        self.assertEqual(status, 200)
        self.assertEqual(self.fnos_client.status_calls, 2)
        self.assertEqual(json.loads(raw)["nas_member"], True)

    def test_http_settings_reject_bad_backend_with_400_and_mapping_failure_with_409(self):
        for value in (None, [], {}, "auto"):
            self.assertEqual(self.request("POST", "/api/settings", {"download_backend": value}, self.app.token)[0], 400)
        self.fnos_client.entries = []
        self.assertEqual(self.request("POST", "/api/settings", {"download_backend": "fnos"}, self.app.token)[0], 409)
        self.assertEqual(self.app.db.setting("download_backend", "bdpan"), "bdpan")


if __name__ == "__main__":
    unittest.main()
