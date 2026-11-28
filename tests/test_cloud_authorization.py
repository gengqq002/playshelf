import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest

from cloud_authorization import (AuthorizationResult, AuthorizationRunner, CloudAuthorization,
                                 CloudAuthorizationError, _Cancelled, _valid_url, _secure_directory)
from fnos_download import FnosConfig


def result(payload, returncode=0, **kwargs):
    return AuthorizationResult(returncode, payload, **kwargs)


def whoami(valid):
    return result({"authenticated": valid, "has_valid_token": valid})


def baidu_pending(url="https://pan.baidu.com/oauth?response_type=cli&key=PRIVATE"):
    # Actual bundled bdpan 3.9.0 contract: exit 1, JSON code 2, string prompt
    # in error. Values below are synthetic; never retain a live auth URL.
    return result({"code": 2, "error": "请在官方网页完成授权", "data": {
        "status": "authorization_required", "auth_url": url,
        "access_token": "SECRET", "message": "SECRET"}}, 1)


class FakeRunner:
    def __init__(self, outputs):
        self.outputs = list(outputs)
        self.calls = []
        self.lock = threading.Lock()

    def run(self, argv, **kwargs):
        with self.lock:
            self.calls.append((argv, kwargs))
            if not self.outputs:
                raise AssertionError("unexpected CLI call")
            output = self.outputs.pop(0)
        return output(argv, **kwargs) if callable(output) else output


class AuthorizationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.clock = 100
        self.managers = []

    def tearDown(self):
        for manager in self.managers:
            manager.close()
        self.tmp.cleanup()

    def manager(self, outputs, **kwargs):
        runner = FakeRunner(outputs)
        # Config is deployed on Linux; use an immutable stub directory value
        # for Windows tests while leaving all other validated config intact.
        config = FnosConfig(host="nas.example", port=5666, scheme="http", allow_insecure_http=True)
        object.__setattr__(config, "auth_dir", str(self.root / "fnos"))
        manager = CloudAuthorization(runner=runner, bdpan_auth_dir=str(self.root / "baidu"),
                                     fnos_config=config, monotonic=lambda: self.clock,
                                     wall_time=lambda: 1700000000, **kwargs)
        self.managers.append(manager)
        return manager, runner

    def settled(self, manager, identifier, *, expected=None):
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            with manager._lock:
                session = manager._sessions[identifier]
                if not session.inflight:
                    public = manager._public(session)
                    if expected is not None:
                        self.assertEqual(public["state"], expected, public)
                    return public
            time.sleep(.005)
        self.fail("authorization worker did not settle")

    def test_explicit_consent_and_channel_validation_before_any_cli(self):
        manager, runner = self.manager([])
        for channel, accepted in [("bdpan", False), ("bdpan", "true"), ("other", True)]:
            with self.assertRaises(CloudAuthorizationError):
                manager.start(channel, accepted)
        self.assertFalse(runner.calls)

    def test_existing_baidu_does_not_login_or_leak_identity_and_notifies_once(self):
        notified = []
        manager, runner = self.manager([whoami(True)], on_success=notified.append)
        session = manager.start("bdpan", True)
        done = self.settled(manager, session["id"], expected="succeeded")
        self.assertEqual(set(done), {"id", "channel", "state", "url", "message", "expires_at"})
        self.assertEqual(notified, ["bdpan"])
        self.assertEqual(runner.calls[0][0][1], "whoami")
        self.assertEqual(len(runner.calls), 1)
        manager.status(session["id"])
        manager.cancel(session["id"])
        self.assertEqual(notified, ["bdpan"])
        self.assertFalse(manager.busy())

    def test_unknown_baidu_status_cannot_start_login(self):
        for response in [result(None, 1), result({}), result({"authenticated": False, "has_valid_token": True}),
                         result({"authenticated": True, "has_valid_token": True, "code": 401})]:
            with self.subTest(response=response):
                manager, runner = self.manager([response])
                session = manager.start("bdpan", True)
                self.settled(manager, session["id"], expected="failed")
                self.assertEqual(len(runner.calls), 1)

    def test_baidu_pending_reused_then_claimed_without_new_consent(self):
        manager, runner = self.manager([whoami(False), baidu_pending(), whoami(False),
                                       result({"code": 0, "data": {"status": "authenticated"}}), whoami(True)])
        session = manager.start("bdpan", True)
        waiting = self.settled(manager, session["id"], expected="awaiting_browser")
        self.assertIn("PRIVATE", waiting["url"])
        self.assertNotIn("SECRET", json.dumps(waiting))
        again = manager.start("bdpan", True)
        self.assertEqual(again["id"], session["id"])
        for _ in range(10):
            self.clock += 4
            manager.status(session["id"])
        self.assertEqual(len(runner.calls), 2)
        self.assertIn("--auth-confirmed", runner.calls[1][0])
        self.clock += 4
        manager.check(session["id"])
        done = self.settled(manager, session["id"], expected="succeeded")
        self.assertIsNone(done["url"])
        self.assertNotIn("--auth-confirmed", runner.calls[3][0])

    def test_baidu_check_does_not_autoaccept_new_agreement_or_new_url(self):
        responses = [result({"code": 2, "error": "请确认", "data": {"status": "confirmation_required"}}, 1),
                     baidu_pending("https://pan.baidu.com/oauth?key=DIFFERENT")]
        for response in responses:
            manager, runner = self.manager([whoami(False), baidu_pending(), whoami(False), response])
            session = manager.start("bdpan", True)
            self.settled(manager, session["id"], expected="awaiting_browser")
            self.clock += 4
            manager.check(session["id"])
            self.settled(manager, session["id"], expected="failed")
            self.assertEqual(len(runner.calls), 4)

    def test_baidu_check_can_remain_pending_without_issuing_new_consent(self):
        manager, runner = self.manager([whoami(False), baidu_pending(), whoami(False), baidu_pending()])
        session = manager.start("bdpan", True)
        waiting = self.settled(manager, session["id"], expected="awaiting_browser")
        manager.check(session["id"])
        checked = self.settled(manager, session["id"], expected="awaiting_browser")
        self.assertEqual(checked["url"], waiting["url"])
        self.assertNotIn("--auth-confirmed", runner.calls[3][0])
        self.clock += 60
        manager.status(session["id"])
        self.assertEqual(len(runner.calls), 4)

    def test_baidu_control_states_have_specific_messages(self):
        for state, message in [("confirmation_required", "重新确认"), ("upgrade_required", "升级")]:
            with self.subTest(state=state):
                manager, runner = self.manager([whoami(False), result({"code": 2,
                    "error": "SECRET", "data": {"status": state}}, 1)])
                session = manager.start("bdpan", True)
                failed = self.settled(manager, session["id"], expected="failed")
                self.assertIn(message, failed["message"])
                self.assertNotIn("SECRET", json.dumps(failed))
                self.assertEqual(len(runner.calls), 2)

    def test_baidu_pending_cannot_hide_command_errors_or_unsafe_urls(self):
        responses = []
        for code, exit_code in [(2, 2), (2, 0), (0, 1), (3, 1), ("2", 1), (True, 1)]:
            response = baidu_pending()
            response.payload["code"], response.returncode = code, exit_code
            responses.append(response)
        for field, value in [("errno", 403), ("success", False), ("ok", False),
                             ("result", "fail"), ("error", {"message": "failure"})]:
            response = baidu_pending()
            response.payload[field] = value
            responses.append(response)
        for field, value in [("errno", 403), ("code", 2), ("error", "network failure"),
                             ("success", False), ("status", "authenticated")]:
            response = baidu_pending()
            response.payload["data"][field] = value
            responses.append(response)
        responses.extend([baidu_pending("https://pan.baidu.com.evil.invalid/"),
                          result({"code": 2, "data": None}, 1), result(None, 1)])
        for response in responses:
            with self.subTest(response=response.payload):
                notified = []
                manager, runner = self.manager([whoami(False), response], on_success=notified.append)
                session = manager.start("bdpan", True)
                failed = self.settled(manager, session["id"], expected="failed")
                self.assertIsNone(failed["url"])
                self.assertFalse(notified)
                self.assertEqual(len(runner.calls), 2)

    def test_check_is_single_flight_and_cancelled_result_cannot_succeed(self):
        entered, release = threading.Event(), threading.Event()
        def blocked(argv, **kwargs):
            entered.set()
            release.wait(3)
            return whoami(True)
        notified = []
        manager, runner = self.manager([whoami(False), baidu_pending(), blocked], on_success=notified.append)
        session = manager.start("bdpan", True)
        self.settled(manager, session["id"], expected="awaiting_browser")
        manager.check(session["id"])
        self.assertTrue(entered.wait(2))
        try:
            with self.assertRaises(CloudAuthorizationError):
                manager.check(session["id"])
            self.assertEqual(manager.status(session["id"])["state"], "checking")
            manager.cancel(session["id"])
        finally:
            release.set()
        self.settled(manager, session["id"], expected="cancelled")
        self.assertFalse(notified)
        self.assertEqual(len(runner.calls), 3)

    def test_cross_channel_authorization_is_serialized(self):
        manager, _ = self.manager([whoami(False), baidu_pending()])
        session = manager.start("bdpan", True)
        self.settled(manager, session["id"], expected="awaiting_browser")
        self.assertTrue(manager.busy("bdpan"))
        with self.assertRaises(CloudAuthorizationError) as error:
            manager.start("fnos", True)
        self.assertEqual(error.exception.code, "authorization_busy")

    def test_fnos_existing_session_only_performs_read_only_system_info(self):
        manager, runner = self.manager([result({"model": [1], "type": "fnos"})])
        session = manager.start("fnos", True)
        self.settled(manager, session["id"], expected="succeeded")
        self.assertEqual(runner.calls[0][0][-2:], ["system", "info"])

    def fnos_pending(self):
        return [result(None, 1, missing_session=True), result({"authorization_pending": True,
                "authorization_url": "http://nas.example:5666/#/oauth?challenge=PRIVATE", "access_token": "SECRET"})]

    def test_fnos_code_exchange_same_config_and_no_scope_expansion(self):
        manager, runner = self.manager(self.fnos_pending() + [result({"token_persisted": True,
                "refresh_token_persisted": True, "access_token": "SECRET"}), result({"model": [1], "type": "fnos"})])
        session = manager.start("fnos", True)
        waiting = self.settled(manager, session["id"], expected="awaiting_code")
        self.assertNotIn("SECRET", json.dumps(waiting))
        manager.submit(session["id"], "OneTime-123")
        self.settled(manager, session["id"], expected="succeeded")
        authcall, exchangecall = runner.calls[1], runner.calls[2]
        self.assertEqual(authcall[1]["environment"], exchangecall[1]["environment"])
        self.assertEqual(exchangecall[0][-3:], ["login", "--code", "OneTime-123"])
        self.assertNotIn("--agent-name", exchangecall[0])
        self.assertNotIn("--scope", authcall[0])
        self.assertEqual(authcall[1]["environment"]["FNOS_CLI_SESSION_STORAGE"], "ask-file")
        self.assertNotIn("OneTime-123", repr(manager._sessions))
        with self.assertRaises(CloudAuthorizationError):
            manager.submit(session["id"], "OneTime-123")

    def test_fnos_exchange_unknown_result_never_replays_code(self):
        manager, runner = self.manager(self.fnos_pending() + [result(None, 1)])
        session = manager.start("fnos", True)
        self.settled(manager, session["id"], expected="awaiting_code")
        manager.submit(session["id"], "OneTime")
        self.settled(manager, session["id"], expected="failed")
        manager.status(session["id"])
        with self.assertRaises(CloudAuthorizationError):
            manager.submit(session["id"], "OneTime")
        self.assertEqual(len(runner.calls), 3)

    def test_fnos_requires_both_tokens_persisted_and_read_only_probe(self):
        for exchange in [result({"token_persisted": True}),
                         result({"token_persisted": True, "refresh_token_persisted": "true"}),
                         result({"token_persisted": True, "refresh_token_persisted": True}, 1)]:
            manager, runner = self.manager(self.fnos_pending() + [exchange])
            session = manager.start("fnos", True)
            self.settled(manager, session["id"], expected="awaiting_code")
            manager.submit(session["id"], "OneTime")
            self.settled(manager, session["id"], expected="failed")
            self.assertEqual(len(runner.calls), 3)

    def test_fnos_unknown_network_or_invalid_status_never_reauthorizes(self):
        for response in [result(None, 1), result({}), result({"result": "fail"}), result({"errno": True}),
                         result({"foo": "bar"}), result({"model": [True], "type": "fnos"}),
                         result({"model": [], "type": "fnos"}), result({"model": [1], "type": ""})]:
            manager, runner = self.manager([response])
            session = manager.start("fnos", True)
            self.settled(manager, session["id"], expected="failed")
            self.assertEqual(len(runner.calls), 1)

    def test_fnos_pending_marker_is_not_authorized(self):
        manager, runner = self.manager(self.fnos_pending())
        session = manager.start("fnos", True)
        self.settled(manager, session["id"], expected="awaiting_code")
        manager.status(session["id"])
        self.assertEqual(len(runner.calls), 2)
        self.assertTrue(manager.busy())

    def test_storage_prompt_requires_explicit_manual_setup(self):
        manager, _ = self.manager([result(None, 1, storage_confirmation=True)])
        session = manager.start("fnos", True)
        done = self.settled(manager, session["id"], expected="failed")
        self.assertIn("存储方式", done["message"])

    def test_expiry_clears_url_and_does_not_log_out(self):
        manager, runner = self.manager([whoami(False), baidu_pending()])
        session = manager.start("bdpan", True)
        self.settled(manager, session["id"], expected="awaiting_browser")
        self.clock += 301
        expired = manager.status(session["id"])
        self.assertEqual(expired["state"], "expired")
        self.assertIsNone(expired["url"])
        self.assertFalse(manager.busy())
        self.assertEqual(len(runner.calls), 2)

    def test_cancel_keeps_guard_until_inflight_process_has_stopped(self):
        entered, release = threading.Event(), threading.Event()
        def blocked(argv, **kwargs):
            entered.set()
            release.wait(3)
            return whoami(True)
        notified = []
        manager, runner = self.manager([blocked], on_success=notified.append)
        session = manager.start("bdpan", True)
        self.assertTrue(entered.wait(2))
        cancelled = manager.cancel(session["id"])
        self.assertEqual(cancelled["state"], "cancelled")
        self.assertTrue(manager.busy())
        with self.assertRaises(CloudAuthorizationError):
            manager.start("bdpan", True)
        release.set()
        self.settled(manager, session["id"], expected="cancelled")
        self.assertFalse(manager.busy())
        self.assertFalse(notified)
        self.assertEqual(len(runner.calls), 1)

    def test_arbitrary_runner_error_never_exposes_code_or_credentials(self):
        def fail(argv, **kwargs):
            raise RuntimeError("SECRET access_token code " + str(argv))
        manager, _ = self.manager([fail])
        session = manager.start("bdpan", True)
        failed = self.settled(manager, session["id"], expected="failed")
        self.assertNotIn("SECRET", json.dumps(failed))

    def test_close_cancels_and_rejects_new_sessions(self):
        manager, runner = self.manager([whoami(False), baidu_pending()])
        session = manager.start("bdpan", True)
        self.settled(manager, session["id"], expected="awaiting_browser")
        manager.close()
        self.assertEqual(manager.status(session["id"])["state"], "cancelled")
        with self.assertRaises(CloudAuthorizationError):
            manager.start("bdpan", True)
        self.assertEqual(len(runner.calls), 2)


class BoundaryTests(unittest.TestCase):
    def test_auth_links_reject_lookalikes_credential_urls_and_different_targets(self):
        config = FnosConfig("nas.example", scheme="http", allow_insecure_http=True)
        for url in ["https://pan.baidu.com.attacker.invalid/a", "http://pan.baidu.com/a",
                    "https://u:p@pan.baidu.com/a", "https://pan.baidu.com:8443/a", "https://pan.baidu.com:0/a",
                    "https://pan.baidu.com\\@evil.invalid/a", "https://pan.baidu.com/a\n"]:
            with self.subTest(url=url), self.assertRaises(CloudAuthorizationError):
                _valid_url(url, "bdpan")
        for url in ["http://nas.example:80/a", "http://other.example:5666/a", "https://nas.example:5666/a",
                    "http://u@nas.example:5666/a"]:
            with self.subTest(url=url), self.assertRaises(CloudAuthorizationError):
                _valid_url(url, "fnos", config)
        valid = "http://nas.example:5666/#/oauth?code_challenge=a%2Bb"
        self.assertEqual(_valid_url(valid, "fnos", config), valid)

    @unittest.skipUnless(os.name == "posix", "POSIX private directory modes")
    def test_auth_directory_rejects_shared_modes_and_symlinks(self):
        with tempfile.TemporaryDirectory() as root:
            shared = Path(root) / "shared"
            shared.mkdir(mode=0o755)
            with self.assertRaises(CloudAuthorizationError):
                _secure_directory(shared)
            private = Path(root) / "private"
            _secure_directory(private)
            self.assertEqual(private.stat().st_mode & 0o777, 0o700)
            link = Path(root) / "link"
            link.symlink_to(private, target_is_directory=True)
            with self.assertRaises(CloudAuthorizationError):
                _secure_directory(link)


class RunnerTests(unittest.TestCase):
    def test_only_exact_storage_prompt_is_classified_from_either_output_stream(self):
        prompt = "Secure session storage failed. Store session in lower-trust session.json file instead?"
        for stream in ("stdout", "stderr"):
            code = f"import sys;print({prompt!r},file=sys.{stream});sys.exit(1)"
            value = AuthorizationRunner().run([sys.executable, "-c", code], environment={})
            self.assertTrue(value.storage_confirmation)
            self.assertFalse(value.missing_session)
        code = "import sys;print('ask-file confirm prompt UNKNOWN',file=sys.stderr);sys.exit(1)"
        value = AuthorizationRunner().run([sys.executable, "-c", code], environment={})
        self.assertFalse(value.storage_confirmation)
        self.assertFalse(value.missing_session)

    def test_raw_error_is_not_returned_and_missing_session_is_identified(self):
        code = "import sys;print('SECRET',file=sys.stderr);print('saved proxy session is required; run login first',file=sys.stderr);sys.exit(1)"
        value = AuthorizationRunner().run([sys.executable, "-c", code], environment={})
        self.assertTrue(value.missing_session)
        self.assertIsNone(value.payload)
        self.assertNotIn("SECRET", repr(value))

    def test_runner_timeout_cancellation_and_overflow(self):
        runner = AuthorizationRunner(max_output_bytes=1024)
        with self.assertRaises(CloudAuthorizationError) as error:
            runner.run([sys.executable, "-c", "import time;time.sleep(3)"], environment={}, timeout=.1)
        self.assertEqual(error.exception.code, "timeout")
        with self.assertRaises(CloudAuthorizationError):
            runner.run([sys.executable, "-c", "print('x'*5000)"], environment={})
        cancelled = threading.Event()
        cancelled.set()
        with self.assertRaises(_Cancelled):
            runner.run([sys.executable, "-c", "print('{}')"], environment={}, cancel=cancelled)

    @unittest.skipUnless(os.name == "posix", "POSIX descendant process groups")
    def test_timeout_covers_inherited_pipes_after_parent_exits(self):
        code = "import subprocess,sys;subprocess.Popen([sys.executable,'-c','import time;time.sleep(20)']);print('{}')"
        started = time.monotonic()
        with self.assertRaises(CloudAuthorizationError):
            AuthorizationRunner().run([sys.executable, "-c", code], environment={}, timeout=.15)
        self.assertLess(time.monotonic() - started, 2)


if __name__ == "__main__":
    unittest.main()
