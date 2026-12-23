"""Public metadata sync and opt-in source resolution; no live site or accounts."""
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from resource_search import ResourceSearch
from resource_sources import ResourceError, ResourceSources
from site_dabings_adapter import DabingsError, normalize_games


URL = "https://dabings.cn/download/ps5"
SHARE = "https://pan.baidu.com/s/1SyntheticDabingsFixture"


def games(count=3):
    rows = normalize_games([{"platform": "ps5", "nub": str(40000 + index),
                             "name": "示例游戏 " + str(index), "format": "FPKG",
                             "version": "1.0", "date": "2026-01-01"} for index in range(count)])
    for row in rows:
        row.update(cover_urls=[], cover_url="")
    return rows


class MetadataClient:
    def __init__(self):
        self.rows = games()
        self.list_calls = 0
        self.resolve_calls = 0
        self.auth_calls = []

    def list_games(self, source):
        self.list_calls += 1
        return self.rows

    def resolve(self, source_id, remote_id, *, allow_unlock=False):
        if not allow_unlock:
            raise DabingsError("需要主动获取", 409, "unlock_confirmation_required")
        self.resolve_calls += 1
        return [{"provider": "baidu", "share_url": SHARE, "share_pwd": "test"},
                {"provider": "quark", "share_url": "https://pan.quark.cn/s/SyntheticFixture", "share_pwd": ""}]

    def captcha(self, source_id):
        self.auth_calls.append(("captcha", source_id))
        return {"id": "fixture", "captcha_id": "fixture", "image_data_url": "data:image/png;base64,AA=="}

    def auth_status(self, source_id, check=False):
        self.auth_calls.append(("status", source_id, check))
        return {"configured": True, "status": "authorized"}

    def login(self, source_id, username, password, captcha_id, captcha):
        self.auth_calls.append(("login", source_id))
        return {"configured": True, "status": "authorized"}

    def clear_auth(self, source_id):
        self.auth_calls.append(("clear", source_id))
        return {"configured": False, "status": "not_authorized"}


class NoHtmlFetch:
    def fetch(self, *args, **kwargs):
        raise AssertionError("API sources must not crawl SPA HTML or guess search URLs")


class DabingsSourcesTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.client = MetadataClient()
        self.catalog = {}
        self.sources = self.make_sources()
        self.source = self.sources.create_source({"name": "示例资源", "seed_urls": [URL],
                                                  "sync_mode": "full", "sync_interval_hours": 24})
        self.search = None

    def make_sources(self):
        return ResourceSources(Path(self.temp.name) / "resources", dabings_client=self.client,
                               fetcher=NoHtmlFetch(), request_delay=0,
                               catalog_upsert=lambda item: self.catalog.update({item["id"]: item}))

    def tearDown(self):
        if self.search:
            self.search.close()
        self.sources.close()
        self.temp.cleanup()

    def sync(self, mode="full"):
        return self.sources.collect_source(self.source["id"], mode=mode)

    def test_full_scan_imports_metadata_without_authorization_or_unlock(self):
        self.client.rows = games(26)
        # Upstream unrelated fields cannot get copied into catalog/run snapshots.
        self.client.rows[0].update(token="SYNTHETIC-SECRET", password="SYNTHETIC-SECRET",
                                   share_url=SHARE, user={"name": "SYNTHETIC-SECRET"})
        run = self.sync()
        self.assertEqual(run["status"], "completed")
        self.assertEqual((run["resources_total"], run["items_examined"], run["items_saved"]), (26, 26, 26))
        self.assertEqual(run["resources_pending"], 0)
        self.assertEqual(self.client.list_calls, 1)
        self.assertEqual(self.client.resolve_calls, 0)
        self.assertEqual(self.client.auth_calls, [])
        self.assertEqual(len(self.catalog), 26)
        self.assertTrue(all(item["source_resolve_required"] and item["provider"] == "source"
                            and item["share_url"] == "" for item in self.catalog.values()))
        public = json.dumps([self.sources.list_sources(), run, self.sources.cached_items(), self.catalog])
        self.assertNotIn("SYNTHETIC-SECRET", public)
        for table in ("source_runs", "source_api_queue", "source_items"):
            self.assertNotIn("SYNTHETIC-SECRET", repr(self.sources.db.execute(f"SELECT body FROM {table}").fetchall()))

    def test_incremental_saves_only_new_or_changed_metadata(self):
        self.sync()
        result = self.sync("incremental")
        self.assertEqual((result["items_saved"], result["items_unchanged"]), (0, 3))
        old_id = next(x["id"] for x in self.catalog.values() if x["title"] == "示例游戏 0")
        self.client.rows[0]["title"] = "示例游戏 0 更新"
        self.client.rows.append(games(4)[3])
        result = self.sync("incremental")
        self.assertEqual((result["items_saved"], result["items_unchanged"]), (2, 2))
        self.assertEqual(len(self.catalog), 4)
        self.assertEqual(self.catalog[old_id]["title"], "示例游戏 0 更新")
        self.assertEqual(self.client.resolve_calls, 0)
        self.assertTrue(self.sources.get_source(self.source["id"])["last_incremental_at"])

    def test_restart_resumes_metadata_queue_without_refetching_catalog(self):
        self.sources.BATCH_PAGES = 1
        source, run = self.sources._prepare(self.source["id"], mode="full")
        self.sources._collect(source, run)
        state = self.sources.get_run(run["id"])
        self.assertEqual((state["status"], state["items_saved"]), ("queued", 1))
        self.sources.close()
        self.sources = self.make_sources()
        state = self.sources._load_run(run["id"])
        self.sources._collect(self.sources.get_source(self.source["id"]), state)
        state = self.sources.get_run(run["id"])
        self.assertEqual((state["status"], state["items_saved"]), ("completed", 3))
        self.assertEqual(self.client.list_calls, 1)

    def test_opt_in_resolution_is_cached_and_survives_metadata_updates(self):
        self.sync()
        remote_id = self.client.rows[0]["remote_id"]
        with self.assertRaises(ResourceError) as raised:
            self.sources.resolve_source_item(self.source["id"], remote_id)
        self.assertEqual((raised.exception.status, raised.exception.code), (409, "unlock_confirmation_required"))
        self.assertEqual(self.client.resolve_calls, 0)
        result = self.sources.resolve_source_item(self.source["id"], remote_id, allow_unlock=True)
        self.assertEqual(len(result["items"]), 2)
        identities = [item["id"] for item in result["items"]]
        self.assertTrue(all(not item["source_resolve_required"] for item in result["items"]))
        self.assertEqual(self.client.resolve_calls, 1)
        self.sources.resolve_source_item(self.source["id"], remote_id)
        self.assertEqual(self.client.resolve_calls, 1)
        self.client.rows[0]["title"] = "示例标题更新"
        self.sync("incremental")
        self.assertEqual(len(self.catalog), 4)
        self.assertTrue(all(self.catalog[key]["title"] == "示例标题更新" and
                            not self.catalog[key]["source_resolve_required"] for key in identities))
        self.assertEqual(self.client.resolve_calls, 1)

    def test_slow_metadata_cover_does_not_overwrite_explicit_resolution(self):
        self.sync()
        metadata = {**self.client.rows[0], "cover_urls": ["https://dabings.cn/images/ps5/fixture.png"]}
        started, release, resolving = threading.Event(), threading.Event(), threading.Event()
        failures = []
        def cover(*args):
            started.set()
            release.wait(3)
            return "/covers/synthetic.png"
        def refresh():
            try:
                self.sources.import_api_result(self.source["id"], metadata)
            except Exception as exc:
                failures.append(exc)
        def resolve():
            resolving.set()
            try:
                self.sources.resolve_source_item(self.source["id"], metadata["remote_id"], True)
            except Exception as exc:
                failures.append(exc)
        with patch.object(self.sources, "cache_cover", side_effect=cover):
            refresh_thread = threading.Thread(target=refresh)
            resolve_thread = threading.Thread(target=resolve)
            refresh_thread.start()
            self.assertTrue(started.wait(2))
            resolve_thread.start()
            self.assertTrue(resolving.wait(2))
            self.assertEqual(self.client.resolve_calls, 0)
            release.set()
            refresh_thread.join(3)
            resolve_thread.join(3)
        self.assertFalse(failures)
        self.assertFalse(refresh_thread.is_alive())
        self.assertFalse(resolve_thread.is_alive())
        item = self.sources._cached_api_item(self.source["id"], metadata["remote_id"])
        self.assertFalse(item["source_resolve_required"])
        self.assertEqual(item["cover"], "/covers/synthetic.png")
        self.assertEqual(self.client.resolve_calls, 1)

    def test_unchanged_incremental_catalog_does_not_request_covers(self):
        self.client.rows[0]["cover_urls"] = ["https://dabings.cn/images/ps5/fixture.png"]
        with patch.object(self.sources, "cache_cover", return_value="/covers/synthetic.png") as cache:
            self.sync()
            self.assertEqual(cache.call_count, 1)
            self.sync("incremental")
            self.assertEqual(cache.call_count, 1)

    def test_authentication_is_not_source_configuration_and_clear_on_host_change(self):
        self.sources.source_captcha(self.source["id"])
        self.sources.login_source(self.source["id"], {"username": "synthetic-user", "password": "synthetic-password",
                                                     "captcha_id": "fixture", "captcha": "1234"})
        self.sources.source_auth_status(self.source["id"], check=True)
        value = json.dumps(self.sources.list_sources())
        self.assertNotIn("synthetic-user", value)
        self.assertNotIn("synthetic-password", value)
        with self.assertRaises(ResourceError):
            self.sources.update_source(self.source["id"], {"password": "synthetic-password"})
        self.sources.update_source(self.source["id"], {"seed_urls": ["https://example.org/ps5"]})
        self.assertIn(("clear", self.source["id"]), self.client.auth_calls)
        with self.assertRaises(ResourceError):
            self.sources.source_auth_status(self.source["id"])

    def test_delete_clears_only_site_auth_and_keeps_catalog(self):
        self.sync()
        self.sources.delete_source(self.source["id"])
        self.assertIn(("clear", self.source["id"]), self.client.auth_calls)
        self.assertEqual(len(self.catalog), 3)
        with self.assertRaises(ResourceError):
            self.sources.resolve_source_item(self.source["id"], self.client.rows[0]["remote_id"], True)

    def test_paused_scan_does_not_complete_when_worker_checkpoints(self):
        self.sources.BATCH_PAGES = 1
        source, run = self.sources._prepare(self.source["id"], mode="full")
        original = self.sources.catalog_upsert
        def pause(item):
            original(item)
            self.sources.pause_run(run["id"])
        self.sources.catalog_upsert = pause
        self.sources._collect(source, run)
        state = self.sources.get_run(run["id"])
        self.assertEqual(state["status"], "paused")
        self.assertEqual(state["items_saved"], 1)
        self.assertEqual(state["resources_pending"], 2)

    def test_search_and_import_read_public_catalog_without_unlocking(self):
        self.search = ResourceSearch(Path(self.temp.name) / "search", self.sources)
        job = self.search.enqueue({"query": "示例游戏 1"})
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            job = self.search.get(job["id"])
            if job["status"] not in {"running", "queued"}:
                break
            time.sleep(.01)
        self.assertEqual(job["status"], "completed")
        self.assertEqual(len(job["results"]), 1)
        self.assertEqual(self.catalog, {})
        self.search.import_result(job["id"], job["results"][0]["id"])
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            result = self.search.get(job["id"])["results"][0]
            if result["import_status"] not in {"queued", "importing"}:
                break
            time.sleep(.01)
        self.assertEqual(result["import_status"], "imported")
        self.assertEqual(len(self.catalog), 1)
        self.assertEqual(self.client.resolve_calls, 0)
        self.assertEqual(self.client.auth_calls, [])

    def test_unsupported_dabings_entry_is_rejected(self):
        for url in ("http://dabings.cn/download/ps5", "https://dabings.cn/download/ps4",
                    URL + "?token=synthetic"):
            with self.subTest(url=url), self.assertRaises(ResourceError):
                self.sources.create_source({"name": "bad", "seed_urls": [url]})


if __name__ == "__main__":
    unittest.main()
