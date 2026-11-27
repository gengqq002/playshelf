"""Account checks use synthetic identities and never read credential files."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime, timezone
import json
import threading
import time
import unittest

import server
from cloud_accounts import CloudAccounts, inspect_quota, inspect_whoami
import test_server as fixtures


NOW = datetime(2026, 11, 27, 4, tzinfo=timezone.utc)
IDENTITY = {"authenticated": True, "username": "测试账号", "has_valid_token": True,
            "expires_at": "2026-12-26T14:25:46.954301569+08:00", "token_expires_in": "29 天",
            "vip_type": 2, "is_svip": True, "entitlement_status": "known"}
QUOTA = {"code": 0, "data": {"total_bytes": 1000, "used_bytes": 350, "free_bytes": 650,
                               "expire": True, "message": "private quota text"}, "error": ""}


class Client:
    def __init__(self, whoami=None, quota=None):
        self.identity = deepcopy(IDENTITY if whoami is None else whoami)
        self.quota = deepcopy(QUOTA if quota is None else quota)
        self.calls = []
        self.error = None
        self.quota_error = None
        self.entered = None
        self.release = None

    def call(self, args, **kwargs):
        self.calls.append((args, kwargs))
        if args == ["whoami"]:
            if self.entered:
                self.entered.set()
                if not self.release.wait(3):
                    raise TimeoutError("synthetic blocked query")
            if self.error:
                raise self.error
            return deepcopy(self.identity)
        if args == ["quota"]:
            if self.quota_error:
                raise self.quota_error
            return deepcopy(self.quota)
        raise AssertionError("Unexpected command")


class AccountChecks(unittest.TestCase):
    def setUp(self):
        self.clock = 100.0
        self.client = Client()
        self.manager = CloudAccounts(self.client, now=lambda: NOW, monotonic=lambda: self.clock)

    def test_actual_cli_shape_and_account_projection(self):
        report = self.manager.check()
        self.assertEqual(report["auth_state"], "valid")
        self.assertEqual(report["username"], "测试账号")
        self.assertEqual(report["remote_state"], "ok")
        self.assertEqual(report["expires_at"], "2026-12-26T14:25:46+08:00")
        self.assertEqual(report["membership"]["label"], "超级会员（SVIP）")
        self.assertIsNone(report["membership"]["nas_supported"])
        self.assertEqual(report["quota"], {"total_bytes": 1000, "used_bytes": 350, "free_bytes": 650})
        self.assertEqual([args for args, _ in self.client.calls], [["whoami"], ["quota"]])
        self.assertTrue(all(kwargs == {"timeout": 12} for _, kwargs in self.client.calls))

    def test_unknown_vip_version_is_not_inferred_from_vip_type(self):
        self.client.identity.update(is_svip=False, vip_type=1)
        report = self.manager.check()
        self.assertEqual(report["membership"]["label"], "会员类型未知")
        self.assertIs(report["membership"]["is_svip"], False)

    def test_known_versioned_membership_and_unknown_entitlement(self):
        for vip, label in ((0, "普通用户"), (1, "会员（VIP）"), (2, "超级会员（SVIP）")):
            identity = {**IDENTITY, "vip_version": "v2", "vip_type": vip, "is_svip": None}
            self.assertEqual(inspect_whoami(identity, NOW)["membership"]["label"], label)
        unknown = inspect_whoami({**IDENTITY, "entitlement_status": "unknown"}, NOW)
        self.assertEqual(unknown["membership"]["label"], "会员类型未知")
        self.assertIsNone(unknown["membership"]["is_svip"])

    def test_token_expired_requires_explicit_past_expiry_and_invalid_token(self):
        self.client.identity.update(has_valid_token=False, expires_at="2026-11-26T00:00:00Z")
        report = self.manager.check()
        self.assertEqual(report["auth_state"], "expired")
        self.assertIs(report["authenticated"], False)
        self.assertEqual(report["remote_state"], "not_checked")
        self.assertEqual(len(self.client.calls), 1)

    def test_contradictory_versioned_membership_is_unknown(self):
        for vip, svip in ((0, True), (1, True), (2, False)):
            report = inspect_whoami({**IDENTITY, "vip_version": "v2", "vip_type": vip, "is_svip": svip}, NOW)
            self.assertEqual(report["membership"]["label"], "会员类型未知")
            self.assertIsNone(report["membership"]["is_svip"])
            self.assertEqual(report["membership"]["entitlement_status"], "unknown")
            self.assertEqual(report["auth_state"], "valid")

    def test_no_authorization_is_not_automatically_expired(self):
        self.client.identity = {"authenticated": False, "has_valid_token": False}
        report = self.manager.check()
        self.assertEqual(report["auth_state"], "not_authorized")
        self.assertIsNone(report["expires_at"])
        self.assertIsNone(report["username"])

    def test_contradictory_validity_is_unknown(self):
        for changes in ({"authenticated": False}, {"expires_at": "2026-11-26T00:00:00Z"}):
            identity = {**IDENTITY, **changes}
            report = CloudAccounts(Client(identity), now=lambda: NOW).check()
            self.assertEqual(report["auth_state"], "unknown")
            self.assertIsNone(report["authenticated"])
            self.assertEqual(report["remote_state"], "not_checked")

    def test_malformed_fields_are_unknown_without_raw_values(self):
        bad_values = ({"authenticated": "true"}, {"has_valid_token": 1},
                      {"expires_at": "TOKEN_SECRET"}, {"expires_at": "2026-12-26T12:00:00"},
                      {"expires_at": ["TOKEN_SECRET"]})
        for changes in bad_values:
            report = CloudAccounts(Client({**IDENTITY, **changes}), now=lambda: NOW).check()
            self.assertEqual(report["auth_state"], "unknown")
            self.assertNotIn("TOKEN_SECRET", json.dumps(report))

    def test_unknown_fields_and_quota_expire_never_escape(self):
        self.client.identity.update(access_token="SECRET_ACCESS", refresh_token="SECRET_REFRESH",
                                    auth_url="https://private.invalid/SECRET_URL",
                                    token_expires_in="SECRET_DURATION", member_expires_at="SECRET_MEMBER")
        self.client.quota["data"].update(cookie="SECRET_COOKIE", auth_token="SECRET_TOKEN")
        report = self.manager.check()
        serialized = json.dumps(report)
        self.assertNotIn("SECRET", serialized)
        self.assertNotIn("private quota text", serialized)
        self.assertNotIn("expire", report["quota"])
        self.assertEqual(report["auth_state"], "valid")

    def test_raw_cli_error_never_exposes_credentials_or_claims_expiry(self):
        self.client.error = server.StoreError("failed credential=VERY_PRIVATE_BEARER", 504)
        report = self.manager.check()
        self.assertEqual(report["auth_state"], "unknown")
        self.assertIsNone(report["authenticated"])
        self.assertNotIn("VERY_PRIVATE", json.dumps(report))
        self.assertIn("不能判断", report["error"])

    def test_quota_failure_is_distinct_from_local_credential_expiry(self):
        self.client.quota_error = server.StoreError("failed secret=VERY_PRIVATE_BEARER", 502)
        report = self.manager.check()
        self.assertEqual(report["auth_state"], "valid")
        self.assertEqual(report["remote_state"], "failed")
        self.assertIsNone(report["quota"])
        self.assertNotIn("VERY_PRIVATE", json.dumps(report))

    def test_failed_refresh_clears_previous_identity_and_quota(self):
        self.assertEqual(self.manager.check()["username"], "测试账号")
        self.clock += 61
        self.client.error = TimeoutError("SECRET")
        report = self.manager.check()
        self.assertIsNone(report["username"])
        self.assertIsNone(report["quota"])
        self.assertEqual(report["auth_state"], "unknown")

    def test_quota_requires_successful_code_and_real_nonnegative_integers(self):
        invalid = [{"data": QUOTA["data"]}, {**QUOTA, "code": 1}, {**QUOTA, "code": False},
                   {**QUOTA, "data": {**QUOTA["data"], "used_bytes": True}},
                   {**QUOTA, "data": {**QUOTA["data"], "free_bytes": 1001}},
                   {**QUOTA, "data": {**QUOTA["data"], "free_bytes": -1}},
                   {**QUOTA, "data": {**QUOTA["data"], "total_bytes": "1000"}}]
        for value in invalid:
            with self.subTest(value=value), self.assertRaises(ValueError):
                inspect_quota(value)

    def test_capacity_expired_or_over_quota_does_not_mean_auth_expired(self):
        self.client.quota["data"].update(total_bytes=1000, used_bytes=1200, free_bytes=0, expire=True)
        report = self.manager.check()
        self.assertEqual(report["auth_state"], "valid")
        self.assertEqual(report["remote_state"], "ok")
        self.assertEqual(report["quota"]["used_bytes"], 1200)

    def test_cache_and_manual_check_minimum_interval(self):
        first = self.manager.list_accounts()["items"][0]
        self.assertFalse(first["cached"])
        first["membership"]["label"] = "tampered"
        self.clock += 1
        second = self.manager.check(force=True)
        self.assertTrue(second["cached"])
        self.assertNotEqual(second["membership"]["label"], "tampered")
        self.assertEqual(len(self.client.calls), 2)
        self.clock += 5
        self.assertFalse(self.manager.check(force=True)["cached"])
        self.clock += 59
        self.assertTrue(self.manager.check()["cached"])
        self.clock += 2
        self.assertFalse(self.manager.check()["cached"])
        self.assertEqual(len(self.client.calls), 6)

    def test_concurrent_manual_checks_share_one_cli_check(self):
        self.client.entered, self.client.release = threading.Event(), threading.Event()
        with ThreadPoolExecutor(max_workers=3) as pool:
            first = pool.submit(self.manager.check, force=True)
            self.assertTrue(self.client.entered.wait(1))
            rest = [pool.submit(self.manager.check, force=True) for _ in range(2)]
            self.client.release.set()
            reports = [future.result(2) for future in [first, *rest]]
        self.assertEqual(len(self.client.calls), 2)
        self.assertEqual(sum(report["cached"] is False for report in reports), 1)

    def test_baidu_client_whoami_does_not_cache_successful_process_as_authorized(self):
        class Runner:
            def run(self, *args, **kwargs):
                return {"authenticated": False, "has_valid_token": False}
        client = server.BaiduClient(runner=Runner())
        client.authenticated = True
        client.call(["whoami"])
        self.assertIs(client.auth_status(), False)

    def test_baidu_client_malformed_whoami_is_unknown(self):
        class Runner:
            def run(self, *args, **kwargs):
                return {"authenticated": "false", "has_valid_token": "false"}
        client = server.BaiduClient(runner=Runner())
        self.assertIsNone(client.auth_status())


class AccountHttpTests(unittest.TestCase):
    setUp = fixtures.HttpCase.setUp
    tearDown = fixtures.HttpCase.tearDown
    request = fixtures.HttpCase.request

    def test_account_endpoints_require_admin_token_and_keep_no_store(self):
        client = Client()
        self.app.cloud_accounts = CloudAccounts(client, now=lambda: NOW)
        self.assertEqual(self.request("GET", "/api/cloud/accounts")[0], 401)
        self.assertEqual(self.request("POST", "/api/cloud/baidu/check", {})[0], 401)
        self.assertEqual(client.calls, [])
        status, headers, raw = self.request("GET", "/api/cloud/accounts", token=self.app.token)
        self.assertEqual(status, 200)
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(json.loads(raw)["items"][0]["username"], "测试账号")
        status, _, raw = self.request("POST", "/api/cloud/baidu/check", {}, self.app.token)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)["id"], "baidu")
        self.assertEqual(self.request("POST", "/api/cloud/quark/check", {}, self.app.token)[0], 404)

    def test_slow_account_check_does_not_block_download_progress_or_health(self):
        client = Client()
        client.entered, client.release = threading.Event(), threading.Event()
        self.app.cloud_accounts = CloudAccounts(client, now=lambda: NOW)
        with ThreadPoolExecutor(max_workers=1) as pool:
            checking = pool.submit(self.request, "POST", "/api/cloud/baidu/check", {}, self.app.token)
            try:
                self.assertTrue(client.entered.wait(1))
                started = time.monotonic()
                self.assertEqual(self.request("GET", "/api/jobs", token=self.app.token)[0], 200)
                self.assertEqual(self.request("GET", "/api/health")[0], 200)
                self.assertLess(time.monotonic() - started, 1)
            finally:
                client.release.set()
            self.assertEqual(checking.result(3)[0], 200)


if __name__ == "__main__":
    unittest.main()
