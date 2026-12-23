"""Authenticated routes and stable catalog identity for dynamic site entries."""
import json
import unittest
from unittest.mock import patch

import test_server as fixtures
from catalog_view import build_catalog_view


def metadata(identity="source-" + "b" * 32, remote="variant-one"):
    return {"id": identity, "source_id": "a" * 32, "source_remote_id": remote,
            "source_kind": "dabings", "source_resolve_required": True,
            "provider": "source", "share_url": "", "share_pwd": "",
            "source_url": "https://dabings.cn/download/ps5", "title": "Demo game",
            "platform": "PS5", "variant_label": "FPKG", "cover": ""}


class CatalogTests(unittest.TestCase):
    setUp = fixtures.StoreCase.setUp
    tearDown = fixtures.StoreCase.tearDown

    def test_variants_remain_distinct_then_resolve_without_duplicate(self):
        first = metadata()
        second = metadata("source-" + "c" * 32, "variant-two")
        for item in (first, second):
            self.app.upsert_resource(item)
        projection = build_catalog_view(self.app.db.items("catalog"))
        self.assertEqual(len(projection["games"]), 1)
        self.assertEqual(projection["counts"]["variants"], 2)
        self.assertEqual(projection["games"][0]["providers"], ["source"])
        self.assertEqual(projection["games"][0]["package_formats"], ["FPKG"])
        resolved = {**first, "source_resolve_required": False, "provider": "baidu",
                    "share_url": fixtures.SHARE, "share_pwd": "abcd"}
        self.app.upsert_resource(resolved)
        self.app.upsert_resource({**first, "title": "Updated title"})
        rows = self.app.db.items("catalog")
        self.assertEqual(len(rows), 2)
        current = next(x for x in rows if x["id"] == first["id"])
        self.assertEqual(current["share_url"], fixtures.SHARE)
        self.assertFalse(current["source_resolve_required"])
        self.assertEqual(current["title"], "Updated title")

    def test_existing_link_never_unlocks_again(self):
        row = {**metadata(), "source_resolve_required": False, "provider": "baidu",
               "share_url": fixtures.SHARE}
        self.app.upsert_resource(row)
        with patch.object(self.app.sources, "resolve_source_item") as resolve:
            self.assertEqual(self.app.resolve_resource(row["id"])["items"][0]["id"], row["id"])
            resolve.assert_not_called()


class HttpTests(unittest.TestCase):
    setUp = fixtures.HttpCase.setUp
    tearDown = fixtures.HttpCase.tearDown
    request = fixtures.HttpCase.request

    def test_site_auth_routes_require_store_auth_and_correct_method(self):
        base = "/api/sources/" + "a" * 32
        for method, action, handler, data in (
            ("GET", "captcha", "source_captcha", None),
            ("GET", "auth", "source_auth_status", None),
            ("POST", "login", "login_source", {"username": "test-account", "password": "test-only"}),
            ("POST", "logout", "clear_source_auth", {}),
        ):
            with patch.object(self.app.sources, handler, return_value={"status": "ok"}) as call:
                self.assertEqual(self.request(method, base + "/" + action, data)[0], 401)
                call.assert_not_called()
                status, headers, body = self.request(method, base + "/" + action, data, self.app.token)
                self.assertEqual(status, 200)
                self.assertEqual(json.loads(body), {"status": "ok"})
                self.assertEqual(headers["Cache-Control"], "no-store")
                call.assert_called_once()
            wrong = "GET" if method == "POST" else "POST"
            self.assertEqual(self.request(wrong, base + "/" + action, {}, self.app.token)[0], 404)
        with patch.object(self.app.sources, "source_auth_status", return_value={}) as check:
            self.request("GET", base + "/auth?check=true", token=self.app.token)
            check.assert_called_once_with("a" * 32, check=True)

    def test_only_explicit_authenticated_post_resolves(self):
        row = metadata()
        self.app.upsert_resource(row)
        route = "/api/resources/" + row["id"] + "/resolve"
        with patch.object(self.app.sources, "resolve_source_item", return_value={"items": []}) as resolve:
            self.assertEqual(self.request("GET", route, token=self.app.token)[0], 404)
            self.assertEqual(self.request("POST", route, {})[0], 401)
            resolve.assert_not_called()
            self.assertEqual(self.request("POST", route, {}, self.app.token)[0], 200)
            resolve.assert_called_once_with(row["source_id"], row["source_remote_id"], allow_unlock=True)


if __name__ == "__main__":
    unittest.main()
