"""Synthetic API fixtures; no real accounts, session tokens, or download links."""
import base64
import json
import os
from pathlib import Path
import ssl
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from site_dabings_adapter import DabingsClient, DabingsError, normalize_games, supports_source


SOURCE = {"id": "test-source", "seed_urls": ["https://dabings.cn/download/ps5"]}
GAME = {"nub": "PPSA12345", "platform": "PS5", "name": "Synthetic Game", "format": "Fpkg",
        "version": "01.000.001", "date": "2026-01-02", "cover": "/images/test.webp"}
SESSION_TOKEN = "synthetic.session.token"


class FakeTransport:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, method, url, **kwargs):
        self.calls.append({"method": method, "url": url, **kwargs})
        if not self.responses:
            raise AssertionError("Unexpected network request")
        response = self.responses.pop(0)
        if isinstance(response, tuple):
            return response
        return 200, {"Content-Type": "application/json; charset=utf-8"}, json.dumps(response).encode()


class AdapterTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.private = Path(self.directory.name) / "private"

    def client(self, *responses):
        transport = FakeTransport(responses)
        return DabingsClient(self.private, transport=transport), transport

    def login(self, client):
        return client.login("test-source", "synthetic-user", "synthetic-password", "captcha-id", "abcd")

    def login_response(self):
        return {"token": SESSION_TOKEN, "user": {"username": "synthetic-user", "nickname": "Demo", "email": "excluded@example.test"}}

    def test_only_exact_supported_https_catalog(self):
        self.assertTrue(supports_source(SOURCE))
        self.assertTrue(supports_source({"seed_urls": ["https://dabings.cn/download/ps5/"]}))
        for url in ("http://dabings.cn/download/ps5", "https://dabings.cn.attacker.test/download/ps5",
                    "https://user@dabings.cn/download/ps5", "https://dabings.cn:444/download/ps5",
                    "https://dabings.cn/download/ps5?token=secret", "https://dabings.cn/download/ns1"):
            with self.subTest(url=url):
                self.assertFalse(supports_source({"seed_urls": [url]}))

    def test_listing_never_authenticates_or_unlocks_and_whitelists_metadata(self):
        client, transport = self.client({"exp": 1234567890, "token": "test-catalog-token"},
                                       [{**GAME, "token": "never-leak-token", "password": "never-leak-password", "baidu": "never-leak-share"}], {})
        result = client.list_games(SOURCE)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["format_hint"], "fpkg")
        self.assertEqual(result[0]["title_id"], "PPSA12345")
        self.assertEqual(result[0]["cover_url"], "https://dabings.cn/images/test.webp")
        self.assertEqual(result[0]["share_url"], "")
        self.assertTrue(result[0]["source_resolve_required"])
        self.assertNotIn("never-leak", json.dumps(result))
        self.assertFalse(self.private.exists())
        self.assertEqual(len(transport.calls), 3)
        self.assertTrue(all(c["method"] == "GET" and "Authorization" not in c["headers"] for c in transport.calls))
        self.assertNotIn("unlock", " ".join(c["url"] for c in transport.calls))

    def test_variants_are_distinct_exact_duplicates_removed_and_no_format_guess(self):
        rows = normalize_games([GAME, GAME, {**GAME, "version": "02.000.001"},
                                {**GAME, "name": "FPKG name only", "format": "文件夹"},
                                {**GAME, "platform": "NS1"}, {"platform": "PS5", "nub": "../escape", "name": "bad"}])
        self.assertEqual(len(rows), 3)
        self.assertEqual(len({x["remote_id"] for x in rows}), 3)
        self.assertEqual(rows[2]["format_hint"], "unknown")

    def test_malicious_cover_is_rejected_without_fetch(self):
        self.assertEqual(normalize_games([{**GAME, "cover": "http://127.0.0.1/private"}])[0]["cover_urls"], [])

    def test_index_cover_precedes_date_and_uses_alt_nub_without_external_paths(self):
        rows = [{**GAME, "cover": ""}, {**GAME, "cover": "", "nub": "PPSA23456", "altNubs": ["PPSA34567"]}]
        covers = {"PPSA12345": "2025/10/PPSA12345.webp", "PPSA34567": "2025/11/PPSA34567.webp"}
        items = normalize_games(rows, covers)
        self.assertEqual(items[0]["cover_url"], "https://dabings.cn/images/PPSA/2025/10/PPSA12345.webp")
        self.assertEqual(items[1]["cover_url"], "https://dabings.cn/images/PPSA/2025/11/PPSA34567.webp")
        for path in ("../../private.png", "https://tracker.test/image.png", "/escape.png", "2025//picture.png"):
            with self.subTest(path=path):
                item = normalize_games(rows[:1], {"PPSA12345": path})[0]
                self.assertEqual(item["cover_url"], "https://dabings.cn/images/PPSA/2026/01/PPSA12345.webp")

    def test_cover_index_cached_and_never_receives_authorization(self):
        signature = {"exp": 1234567890, "token": "test-catalog-token"}
        client, transport = self.client(signature, [GAME], {}, signature, [GAME])
        client.list_games(SOURCE)
        client.list_games(SOURCE)
        indices = [c for c in transport.calls if urlsplit(c["url"]).path == "/images/PPSA/index.json"]
        self.assertEqual(len(indices), 1)
        self.assertNotIn("Authorization", indices[0]["headers"])

    def test_login_stores_only_private_session_and_safe_account_projection(self):
        client, transport = self.client(self.login_response())
        status = self.login(client)
        request = transport.calls[0]
        self.assertEqual(request["url"], "https://dabings.cn/api/users/login")
        self.assertEqual(json.loads(request["body"]), {"username": "synthetic-user", "password": "synthetic-password",
                                                      "captchaId": "captcha-id", "captcha": "abcd"})
        self.assertNotIn("Authorization", request["headers"])
        saved = (self.private / "test-source.json").read_text(encoding="utf-8")
        self.assertIn(SESSION_TOKEN, saved)
        for secret in ("synthetic-password", "captcha-id", "excluded@example.test"):
            self.assertNotIn(secret, saved)
        self.assertNotIn(SESSION_TOKEN, json.dumps(status))
        self.assertEqual(status["status"], "authorized")
        self.assertEqual(status["account"]["username"], "synthetic-user")
        if os.name != "nt":
            self.assertEqual(self.private.stat().st_mode & 0o777, 0o700)
            self.assertEqual((self.private / "test-source.json").stat().st_mode & 0o777, 0o600)

    def test_no_password_captcha_or_token_in_upstream_error(self):
        client, _ = self.client((400, {"content-type": "application/json"}, b'{"message":"synthetic-password secret token"}'))
        with self.assertRaises(DabingsError) as caught:
            self.login(client)
        self.assertNotIn("synthetic", str(caught.exception))
        self.assertFalse(self.private.exists())

    def test_human_captcha_returned_as_image_only_and_not_solved(self):
        client, transport = self.client({"id": "test-captcha-id", "svg": '<svg xmlns="http://www.w3.org/2000/svg" width="100" height="40"><path d="M1 2 L3 4" fill="#fff"/></svg>'})
        result = client.captcha("test-source")
        self.assertEqual(result["captcha_id"], "test-captcha-id")
        self.assertTrue(result["image_data_url"].startswith("data:image/svg+xml;base64,"))
        self.assertNotIn("answer", result)
        self.assertNotIn("svg", result)
        self.assertNotIn("Authorization", transport.calls[0]["headers"])

    def test_active_or_external_svg_is_refused(self):
        for svg in ('<svg><script>alert(1)</script></svg>', '<svg><path onload="alert(1)"/></svg>',
                    '<svg><image href="https://tracker.test/image"/></svg>', '<!DOCTYPE svg><svg/>',
                    '<svg><path fill="url(https://tracker.test/x)"/></svg>'):
            with self.subTest(svg=svg):
                client, _ = self.client({"id": "captcha-id", "svg": svg})
                with self.assertRaises(DabingsError):
                    client.captcha("test-source")

    def test_captcha_supports_observed_local_gradient_without_external_references(self):
        svg = ('<svg xmlns="http://www.w3.org/2000/svg" width="120" height="40" viewBox="0 0 120 40">'
               '<defs><linearGradient id="background" x1="0%" y1="0%" x2="100%" y2="100%">'
               '<stop offset="0%" stop-color="#eff"/><stop offset="100%" stop-color="#def"/>'
               '</linearGradient></defs><rect width="120" height="40" fill="url(#background)" rx="4"/>'
               '<path d="M1 2 L3 4" stroke="#123"/><text x="4" y="25" fill="#123">DEMO</text></svg>')
        client, _ = self.client({"id": "synthetic-captcha-id", "svg": svg})
        result = client.captcha("test-source")
        decoded = base64.b64decode(result["image_data_url"].split(",", 1)[1]).decode()
        self.assertIn("linearGradient", decoded)
        self.assertIn("url(#background)", decoded)
        for target in ("url(https://tracker.test/a#background)", "url(//tracker.test/a)",
                       "url(data:image/svg+xml,bad)", "url(#missing)", "url(#background) url(https://tracker.test/a)"):
            with self.subTest(target=target):
                client, _ = self.client({"id": "synthetic-captcha-id", "svg": svg.replace("url(#background)", target)})
                with self.assertRaises(DabingsError):
                    client.captcha("test-source")

    def test_status_check_is_read_only_and_whitelists_quota(self):
        client, transport = self.client(self.login_response(), {"username": "synthetic-user", "nickname": "Demo", "token": "hidden"},
                                       {"data": {"used": 1, "limit": 5, "remaining": 4, "dailyFreeLimit": 5, "bonus": 0,
                                                 "points": 30, "token": "hidden", "email": "private"}})
        self.login(client)
        status = client.auth_status("test-source", check=True)
        self.assertEqual(status["quota"]["remaining"], 4)
        self.assertNotIn("points", status["quota"])
        self.assertNotIn("hidden", json.dumps(status))
        self.assertEqual(len(transport.calls), 3)
        for request in transport.calls[1:]:
            self.assertEqual(request["method"], "GET")
            self.assertEqual(request["headers"]["Authorization"], "Bearer " + SESSION_TOKEN)

    def test_expired_status_and_logout(self):
        client, transport = self.client(self.login_response(), (401, {}, b""))
        self.login(client)
        self.assertEqual(client.auth_status("test-source", check=True)["status"], "expired")
        self.assertEqual(client.clear_auth("test-source")["status"], "not_authorized")
        self.assertFalse((self.private / "test-source.json").exists())
        self.assertEqual(len(transport.calls), 2)

    def test_network_denial_does_not_mark_session_expired(self):
        client, _ = self.client(self.login_response(), (403, {}, b""))
        self.login(client)
        with self.assertRaises(DabingsError):
            client.auth_status("test-source", check=True)
        self.assertEqual(client.auth_status("test-source")["status"], "authorized")

    def test_resolve_requires_login_and_explicit_action_before_any_request(self):
        client, transport = self.client(self.login_response())
        identity = normalize_games([GAME])[0]["remote_id"]
        with self.assertRaises(DabingsError) as caught:
            client.resolve("test-source", identity, allow_unlock=True)
        self.assertEqual(caught.exception.code, "authorization_required")
        self.assertEqual(transport.calls, [])
        self.login(client)
        with self.assertRaises(DabingsError) as caught:
            client.resolve("test-source", identity)
        self.assertEqual(caught.exception.code, "unlock_confirmation_required")
        self.assertEqual(len(transport.calls), 1)

    def test_successful_explicit_unlock_then_signature_then_links(self):
        client, transport = self.client(self.login_response(), {"data": {"ok": True, "reused": False}},
                                       {"exp": "1234567890", "token": "test-public-token"},
                                       {"baidu": "https://pan.baidu.com/s/1SyntheticShare", "baiduPwd": "ab12",
                                        "quark": "https://pan.quark.cn/s/SyntheticQrk", "quarkPwd": "cd34"})
        self.login(client)
        identity = normalize_games([GAME])[0]["remote_id"]
        links = client.resolve("test-source", identity, allow_unlock=True)
        self.assertEqual([x["provider"] for x in links], ["baidu", "quark"])
        unlock = transport.calls[1]
        self.assertEqual(unlock["url"], "https://dabings.cn/api/downloads/unlock")
        self.assertEqual(json.loads(unlock["body"]), {"platform": "PS5", "nub": "PPSA12345"})
        self.assertEqual(unlock["headers"]["Authorization"], "Bearer " + SESSION_TOKEN)
        self.assertTrue(all("Authorization" not in c["headers"] for c in transport.calls[2:]))
        query = parse_qs(urlsplit(transport.calls[-1]["url"]).query)
        self.assertEqual(query["format"], ["Fpkg"])
        self.assertEqual(query["version"], ["01.000.001"])
        self.assertEqual(query["date"], ["2026-01-02"])
        self.assertEqual(len(transport.calls), 4)
        self.assertNotIn("exchange", " ".join(c["url"] for c in transport.calls))

    def test_quota_exhaustion_never_fetches_links_or_purchases_quota(self):
        client, transport = self.client(self.login_response(), {"data": {"ok": False, "reason": "LIMIT"}})
        self.login(client)
        with self.assertRaises(DabingsError) as caught:
            client.resolve("test-source", normalize_games([GAME])[0]["remote_id"], allow_unlock=True)
        self.assertEqual(caught.exception.code, "quota_exhausted")
        self.assertEqual(len(transport.calls), 2)

    def test_unlock_401_marks_session_expired_and_does_not_fetch_links(self):
        client, transport = self.client(self.login_response(), (401, {}, b""))
        self.login(client)
        with self.assertRaises(DabingsError) as caught:
            client.resolve("test-source", normalize_games([GAME])[0]["remote_id"], allow_unlock=True)
        self.assertEqual(caught.exception.code, "authorization_required")
        self.assertEqual(client.auth_status("test-source")["status"], "expired")
        self.assertEqual(client.auth_status("test-source")["quota"], {})
        self.assertEqual(len(transport.calls), 2)

    def test_unlock_401_does_not_expire_concurrent_new_login(self):
        new_token = "test-new-session-token"
        client, transport = self.client(self.login_response(), (401, {}, b""))
        self.login(client)
        def racing_transport(method, url, **kwargs):
            if url.endswith("/downloads/unlock"):
                with client.lock:
                    session = client._load("test-source")
                    session.update(token=new_token, status="authorized")
                    client._save("test-source", session)
            return transport(method, url, **kwargs)
        client.transport = racing_transport
        with self.assertRaises(DabingsError):
            client.resolve("test-source", normalize_games([GAME])[0]["remote_id"], allow_unlock=True)
        self.assertEqual(client.auth_status("test-source")["status"], "authorized")
        self.assertEqual(client._load("test-source")["token"], new_token)

    def test_public_signature_401_does_not_expire_account(self):
        client, transport = self.client(self.login_response(), {"data": {"ok": True}}, (401, {}, b""))
        self.login(client)
        with self.assertRaises(DabingsError):
            client.resolve("test-source", normalize_games([GAME])[0]["remote_id"], allow_unlock=True)
        self.assertEqual(client.auth_status("test-source")["status"], "authorized")
        self.assertEqual(len(transport.calls), 3)

    def test_redirects_are_not_followed_with_or_without_bearer(self):
        client, transport = self.client(self.login_response(), (302, {"location": "https://attacker.test/token"}, b""))
        self.login(client)
        with self.assertRaises(DabingsError) as caught:
            client.auth_status("test-source", check=True)
        self.assertEqual(caught.exception.code, "redirect_refused")
        self.assertEqual(len(transport.calls), 2)
        self.assertTrue(all(urlsplit(c["url"]).hostname == "dabings.cn" for c in transport.calls))

    def test_invalid_remote_ids_and_storage_paths_never_make_requests(self):
        client, transport = self.client()
        bad_variant = {"platform": "ps5", "nub": "../users/me", "format": "", "version": "", "date": ""}
        value = base64.urlsafe_b64encode(json.dumps(bad_variant).encode()).decode().rstrip("=")
        for identity in ("garbage", value, "x" * 2000):
            with self.assertRaises(DabingsError):
                client.resolve("test-source", identity, allow_unlock=True)
        with self.assertRaises(DabingsError):
            client.auth_status("../other")
        self.assertEqual(transport.calls, [])

    def test_dns_rebinding_private_answer_never_opens_socket(self):
        client = DabingsClient(self.private, resolver=lambda host, port: ["8.8.8.8", "127.0.0.1"])
        with patch("site_dabings_adapter.socket.create_connection") as connection:
            with self.assertRaises(DabingsError) as caught:
                client.captcha("test-source")
            self.assertEqual(caught.exception.code, "dns_failed")
            connection.assert_not_called()

    def test_html_or_oversized_json_is_refused(self):
        for response in ((200, {"content-type": "text/html"}, b'<html>login</html>'),
                         (200, {"content-type": "application/json"}, b'bad-json'),
                         (200, {"content-type": "application/json"}, b' ' * (256 * 1024 + 1))):
            with self.subTest(response=response[:2]):
                client, _ = self.client(response)
                with self.assertRaises(DabingsError):
                    client.captcha("test-source")

    def test_status_check_cannot_restore_a_session_logged_out_during_request(self):
        client, transport = self.client(self.login_response(), {"username": "synthetic-user"}, {"data": {"remaining": 5}})
        self.login(client)
        def racing_transport(method, url, **kwargs):
            if url.endswith("/users/me"):
                client.clear_auth("test-source")
            return transport(method, url, **kwargs)
        client.transport = racing_transport
        status = client.auth_status("test-source", check=True)
        self.assertFalse(status["configured"])
        self.assertFalse((self.private / "test-source.json").exists())

    def test_transport_pins_public_ip_with_verified_original_tls_hostname(self):
        class Socket:
            def settimeout(self, value): pass
            def shutdown(self, value): pass
            def close(self): pass
        class Response:
            status = 200
            chunks = [b"{}", b""]
            def getheaders(self): return [("Content-Type", "application/json"), ("Content-Length", "2")]
            def read1(self, limit): return self.chunks.pop(0)
        class Connection:
            def __init__(self, host, port, **kwargs):
                self.host, self.port, self.options, self.sock = host, port, kwargs, None
                made.append(self)
            def connect(self): self.sock = self._create_connection((self.host, self.port))
            def request(self, method, path, body=None, headers=None): self.request_args = (method, path, body, headers)
            def getresponse(self): return Response()
            def close(self): pass
        made = []
        client = DabingsClient(self.private, resolver=lambda host, port: ["8.8.8.8"])
        with patch("site_dabings_adapter.http.client.HTTPSConnection", Connection), patch("site_dabings_adapter.socket.create_connection", return_value=Socket()) as connection:
            data = client._json("/api/users/me", token=SESSION_TOKEN)
        self.assertEqual(data, {})
        self.assertEqual(connection.call_args.args[0], ("8.8.8.8", 443))
        self.assertEqual(made[0].host, "dabings.cn")
        self.assertTrue(made[0].options["context"].check_hostname)
        self.assertEqual(made[0].options["context"].verify_mode, ssl.CERT_REQUIRED)

    def test_transport_never_replays_post_on_read_failure(self):
        class Connection:
            def __init__(self, *args, **kwargs):
                self.sock = None
                calls.append(self)
            def connect(self): pass
            def request(self, *args, **kwargs): pass
            def getresponse(self): raise OSError("private upstream detail")
            def close(self): pass
        calls = []
        client = DabingsClient(self.private, resolver=lambda host, port: ["8.8.8.8", "1.1.1.1"])
        with patch("site_dabings_adapter.http.client.HTTPSConnection", Connection):
            with self.assertRaises(DabingsError) as caught:
                client._json("/api/downloads/unlock", method="POST", token=SESSION_TOKEN, payload={"nub": "PPSA12345"})
        self.assertEqual(len(calls), 1)
        self.assertNotIn("private upstream", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
