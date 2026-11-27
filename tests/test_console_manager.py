"""Read and destructive-operation boundary tests; no real console is contacted."""
import base64
import copy
import json
import unittest
from urllib.parse import parse_qs, urlsplit

from console_manager import ConsoleError, ConsoleManager


TITLE = "SKID02048"
FILE = "/data/ps5-store/test.pkg"


def entry(name, kind="file", size=100, mtime=10):
    return {"name": name, "kind": kind, "size": size if kind == "file" else 0, "mtime": mtime}


class FakeEngine:
    def __init__(self):
        self.calls = []
        self.titles = [{"title_id": TITLE, "title_name": "2048 Game", "origin": "pkg",
                        "source": "", "system": False, "image_backed": False}]
        self.artifacts = [{"kind": "base", "path": f"/mnt/ext1/user/app/{TITLE}/app.pkg",
                           "size": 35454976, "fingerprint": "a" * 64,
                           "content_id": "IV0000-SKID02048_00-GAME204800000000"}]
        self.incomplete = False
        self.registered_unavailable = False
        self.db_rows = [{"title_id": TITLE, "app_id": 0, "name": "2048 Game"}]
        self.db_pages = None
        self.db_error = False
        self.hidden = []
        self.dirs = {
            "/": [entry("data", "dir"), entry("mnt", "dir"), entry("user", "dir")],
            "/data": [entry("ps5-store", "dir"), entry("ps5upload", "dir")],
            "/data/ps5-store": [entry("test.pkg"), entry("empty", "dir"), entry("full", "dir")],
            "/data/ps5-store/empty": [],
            "/data/ps5-store/full": [entry("valuable.txt")],
            "/mnt": [entry("ext1", "dir")],
            "/mnt/ext1": [entry("user", "dir")],
            "/mnt/ext1/user": [entry("app", "dir")],
            "/mnt/ext1/user/app": [entry(TITLE, "dir")],
            "/user": [entry("app", "dir")],
            "/user/app": [],
        }
        self.unregister_reply = {"ok": True, "sony_uninstall_refused": False,
                                 "sony_uninstall_rc": "0x00000000", "still_present": False,
                                 "unverified": False, "managed_by": None, "image": None}
        self.remove_on_uninstall = True
        self.remove_on_delete = True
        self.fail_mutation = False
        self.bad_stat = False
        self.forced_listing = None

    def request(self, path, data=None, timeout=15):
        self.calls.append((path, copy.deepcopy(data), timeout))
        url = urlsplit(path)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        route = url.path
        if route == "/api/ps5/status":
            raise AssertionError("side-effect status endpoint must not be called")
        if route == "/api/ps5/readiness":
            return {"ready": True, "detail": "ready"}
        if route == "/api/ps5/volumes":
            return {"volumes": [{"path": "/mnt/ext1", "free_bytes": 1024, "total_bytes": 4096}]}
        if route == "/api/ps5/apps/installed":
            return {"titles": copy.deepcopy(self.titles), "incomplete": self.incomplete,
                    "registered_unavailable": self.registered_unavailable}
        if route == "/api/pkg/installed":
            return {"title_id": query["title_id"], "artifacts": copy.deepcopy(self.artifacts)}
        if route == "/api/mgmt/call":
            assert data["method"] == 56 and data["op"] == "call"
            if self.db_error:
                raise RuntimeError("database unavailable")
            offset = json.loads(base64.b64decode(data["body_b64"]))["offset"]
            page = self.db_pages[offset] if self.db_pages is not None else {
                "apps": self.db_rows, "source": "sqlite", "truncated": False,
                "offset": offset, "more": False, "total": len(self.db_rows)}
            return {"ok": True, "result": {"kind": "bytes", "body_b64":
                    base64.b64encode(json.dumps(page).encode()).decode()}}
        if route == "/api/ps5/list-dir":
            folder = query["path"]
            if self.forced_listing is not None:
                return self.forced_listing
            if folder not in self.dirs:
                raise ConsoleError("not found", 404)
            offset, limit = int(query.get("offset", 0)), int(query.get("limit", 256))
            batch = copy.deepcopy(self.dirs[folder][offset:offset + limit])
            return {"path": folder, "entries": batch, "total_scanned": len(self.dirs[folder]),
                    "returned": len(batch), "truncated": False}
        if route == "/api/ps5/fs/stat":
            parent, name = data["path"].rsplit("/", 1)
            item = next(e for e in self.dirs[parent or "/"] if e["name"] == name)
            return {"kind": "link" if self.bad_stat else item["kind"], "size": item["size"],
                    "mtime": item["mtime"], "mode": 33188, "dev": 9}
        if route == "/api/ps5/app/unregister":
            assert data == {"addr": "192.168.1.100", "title_id": TITLE, "registration_only": False}
            if self.fail_mutation:
                raise TimeoutError("network reply lost")
            if self.remove_on_uninstall:
                self.titles, self.artifacts, self.db_rows = [], [], []
            return dict(self.unregister_reply)
        if route == "/api/ps5/fs/delete":
            if self.fail_mutation:
                raise TimeoutError("network reply lost")
            if self.remove_on_delete:
                parent, name = data["path"].rsplit("/", 1)
                self.dirs[parent] = [e for e in self.dirs[parent] if e["name"] != name]
            return {"ok": True}
        raise AssertionError(f"Unexpected route {path}")

    def mutations(self):
        return [c for c in self.calls if urlsplit(c[0]).path in
                {"/api/ps5/app/unregister", "/api/ps5/fs/delete"}]


class ConsoleManagerTests(unittest.TestCase):
    def setUp(self):
        self.engine = FakeEngine()
        self.now = 100.0
        self.address = "192.168.1.100"
        self.manager = ConsoleManager(self.engine, lambda: self.address, clock=lambda: self.now)

    def preview_delete(self, path=FILE):
        return self.manager.preview({"action": "delete", "path": path})["confirmation_token"]

    def preview_uninstall(self):
        return self.manager.preview({"action": "uninstall", "title_id": TITLE})["confirmation_token"]

    def assert_error(self, code, callback):
        with self.assertRaises(ConsoleError) as ctx:
            callback()
        self.assertEqual(ctx.exception.status, code)

    def test_status_uses_only_safe_routes(self):
        result = self.manager.status()
        self.assertTrue(result["ready"])
        self.assertEqual(result["volumes"][0]["storage"], "m2")
        self.assertEqual(len(self.engine.calls), 2)
        self.assertFalse(self.engine.mutations())

    def test_appdb_confirms_registration_and_zero_app_id_is_valid(self):
        app = self.manager.app(TITLE)
        self.assertTrue(app["registration_verified"])
        self.assertEqual(app["app_id"], 0)
        self.assertEqual(app["storage"], "m2")
        self.assertEqual(app["package_bytes"], 35454976)
        self.assertTrue(app["can_uninstall"])

    def test_pkg_artifact_alone_does_not_confirm_registration(self):
        self.engine.db_rows = []
        app = self.manager.app(TITLE)
        self.assertFalse(app["registration_verified"])
        self.assertFalse(app["can_uninstall"])
        self.assertTrue(app["artifacts"])

    def test_registration_error_is_unknown_not_false(self):
        self.engine.db_error = True
        app = self.manager.apps()["titles"][0]
        self.assertIsNone(app["registration_verified"])
        self.assertFalse(app["can_uninstall"])

    def test_appdb_pagination_joins_and_checks_total(self):
        self.engine.db_pages = {
            0: {"apps": [], "source": "sqlite", "more": True, "next": 2, "total": 3},
            2: {"apps": self.engine.db_rows, "source": "sqlite", "more": False, "total": 3}}
        result = self.manager.apps()
        self.assertTrue(result["titles"][0]["registration_verified"])
        self.assertTrue(result["registration_complete"])
        self.engine.db_pages[2]["total"] = 4
        self.assertFalse(self.manager.apps()["registration_complete"])

    def test_appdb_truncated_absence_and_stalled_pages_are_unknown(self):
        for page in ({"apps": [], "truncated": True},
                     {"apps": [], "more": True, "next": 0}):
            self.engine.db_pages = {0: page}
            self.assertIsNone(self.manager.apps()["titles"][0]["registration_verified"])

    def test_protected_or_incomplete_titles_cannot_be_uninstalled(self):
        for field, value in (("system", True), ("system", None),
                             ("origin", "registered"), ("image_backed", True)):
            original = self.engine.titles[0].copy()
            self.engine.titles[0][field] = value
            self.assert_error(403, self.preview_uninstall)
            self.engine.titles[0] = original
        self.engine.incomplete = True
        self.assert_error(403, self.preview_uninstall)
        self.assertFalse(self.engine.mutations())

    def test_npxs_is_protected_even_if_engine_flag_false(self):
        self.engine.titles[0]["title_id"] = "NPXS40000"
        self.engine.db_rows[0]["title_id"] = "NPXS40000"
        self.assertFalse(self.manager.apps()["titles"][0]["can_uninstall"])

    def test_preview_does_not_mutate(self):
        self.preview_uninstall()
        self.preview_delete()
        self.assertEqual(self.engine.mutations(), [])

    def test_uninstall_requires_explicit_target_and_checks_disappearance(self):
        result = self.manager.execute(self.preview_uninstall())
        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], "uninstalled")
        self.assertEqual(len(self.engine.mutations()), 1)

    def test_sony_refusal_inside_ok_is_not_success(self):
        self.engine.unregister_reply["sony_uninstall_refused"] = True
        result = self.manager.execute(self.preview_uninstall())
        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], "refused")

    def test_old_helper_and_unverified_or_managed_result_not_success(self):
        for change in ({"still_present": None}, {"unverified": True}, {"managed_by": "shadowmount"}):
            self.setUp()
            self.engine.unregister_reply.update(change)
            self.assertEqual(self.manager.execute(self.preview_uninstall())["status"], "unverified")

    def test_still_present_is_not_success_despite_ok(self):
        self.engine.remove_on_uninstall = False
        result = self.manager.execute(self.preview_uninstall())
        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], "still_present")

    def test_target_change_after_preview_prevents_mutation(self):
        token = self.preview_uninstall()
        self.engine.artifacts[0]["fingerprint"] = "b" * 64
        self.assert_error(409, lambda: self.manager.execute(token))
        self.assert_error(410, lambda: self.manager.execute(token))
        self.assertFalse(self.engine.mutations())

    def test_token_is_one_use_even_after_network_timeout(self):
        token = self.preview_uninstall()
        self.engine.fail_mutation = True
        self.assertEqual(self.manager.execute(token)["status"], "unverified")
        self.assert_error(410, lambda: self.manager.execute(token))
        self.assertEqual(len(self.engine.mutations()), 1)

    def test_expired_or_unknown_token_cannot_mutate(self):
        token = self.preview_delete()
        self.now += 120
        self.assert_error(410, lambda: self.manager.execute(token))
        self.assert_error(410, lambda: self.manager.execute("guessed-token"))
        self.assertFalse(self.engine.mutations())

    def test_changed_console_consumes_token_and_refuses(self):
        token = self.preview_delete()
        self.address = "192.168.1.101"
        self.assert_error(409, lambda: self.manager.execute(token))
        self.assertFalse(self.engine.mutations())

    def test_restart_does_not_replay_pending_confirmation(self):
        token = self.preview_delete()
        replacement = ConsoleManager(self.engine, self.address)
        self.assert_error(410, lambda: replacement.execute(token))

    def test_file_delete_rechecks_and_verifies(self):
        result = self.manager.execute(self.preview_delete())
        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], "deleted")
        self.assertEqual(len(self.engine.mutations()), 1)

    def test_directory_delete_only_allows_empty_directory(self):
        self.assert_error(409, lambda: self.preview_delete("/data/ps5-store/full"))
        token = self.preview_delete("/data/ps5-store/empty")
        self.engine.dirs["/data/ps5-store/empty"].append(entry("new-file"))
        self.assert_error(409, lambda: self.manager.execute(token))
        self.assertFalse(self.engine.mutations())

    def test_empty_directory_success_is_verified(self):
        result = self.manager.execute(self.preview_delete("/data/ps5-store/empty"))
        self.assertTrue(result["ok"])

    def test_file_changed_after_preview_is_not_deleted(self):
        token = self.preview_delete()
        self.engine.dirs["/data/ps5-store"][0]["mtime"] += 1
        self.assert_error(409, lambda: self.manager.execute(token))
        self.assertFalse(self.engine.mutations())

    def test_delete_ack_without_disappearance_not_success(self):
        self.engine.remove_on_delete = False
        result = self.manager.execute(self.preview_delete())
        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], "still_present")

    def test_link_and_link_ancestor_never_browsed_or_deleted(self):
        self.engine.dirs["/data/ps5-store"][0]["kind"] = "link"
        self.assert_error(403, self.preview_delete)
        self.engine.dirs["/data"][0]["kind"] = "link"
        self.assert_error(403, lambda: self.manager.files("/data/ps5-store"))
        self.assertFalse(self.engine.mutations())

    def test_kind_change_between_lstat_and_stat_is_rejected(self):
        self.engine.bad_stat = True
        self.assert_error(409, self.preview_delete)
        self.assertFalse(self.engine.mutations())

    def test_empty_page_claiming_more_entries_never_proves_empty(self):
        original = self.engine.request

        def request(path, data=None, timeout=15):
            result = original(path, data, timeout)
            if result.get("path") == "/data/ps5-store/empty":
                result["total_scanned"] = 1
            return result

        self.engine.request = request
        self.assert_error(409, lambda: self.preview_delete("/data/ps5-store/empty"))
        self.assertFalse(self.engine.mutations())

    def test_path_traversal_and_protected_write_scopes_are_rejected(self):
        paths = ("/data/ps5-store/../valuable", "/data//ps5-store/x", "/data/ps5-store/%2e%2e",
                 "/data/ps5-store\\x", "/data/ps5-store/\x00", "/data/ps5-store/./x",
                 "/data/ps5-store", "/mnt/ext1/user/app/SKID02048", "/system", "/data/ps5upload",
                 "/data/ps5-store/.secret", "/data/ps5-store/savedata/a", "/data/ps5-store2/x")
        for path in paths:
            with self.subTest(path=path), self.assertRaises(ConsoleError):
                self.preview_delete(path)
        self.assertFalse(self.engine.mutations())

    def test_cleanup_configuration_cannot_open_system_or_mount_roots(self):
        for root in ("/data", "/mnt/ext1", "/mnt/ext1/user/app", "/system/x", "/data/ps5upload/x"):
            with self.subTest(root=root), self.assertRaises(ValueError):
                ConsoleManager(self.engine, self.address, cleanup_roots=(root,))

    def test_browse_uses_pagination_and_does_not_mutate(self):
        result = self.manager.files("/data/ps5-store", limit=2)
        self.assertEqual(result["next_offset"], 2)
        self.assertEqual(result["entries"][0]["path"], FILE)
        self.assertTrue(result["entries"][0]["can_delete"])
        self.assertFalse(self.engine.mutations())

    def test_nonempty_directory_beyond_first_page_cannot_be_deleted(self):
        self.engine.dirs["/data/ps5-store"] = [entry(f"f{i}") for i in range(300)] + [entry("empty", "dir")]
        token = self.preview_delete("/data/ps5-store/empty")
        self.assertTrue(token)
        self.assertTrue(any("offset=256" in c[0] for c in self.engine.calls))

    def test_unsafe_remote_listing_rejected(self):
        self.engine.forced_listing = {"path": "/", "entries": [entry("../etc")], "truncated": False}
        self.assert_error(502, lambda: self.manager.files("/data"))

    def test_invalid_ip_or_title_never_calls_engine(self):
        for address in ("127.0.0.1", "example.com", "8.8.8.8", "192.168.1.100:9120"):
            self.address = address
            self.assert_error(400, self.manager.apps)
        self.address = "192.168.1.100"
        self.assert_error(400, lambda: self.manager.app("../../x"))
        self.assertFalse(self.engine.calls)


if __name__ == "__main__":
    unittest.main()
