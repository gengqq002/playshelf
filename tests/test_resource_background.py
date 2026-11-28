"""Durable background crawling and scheduler tests; no network or accounts."""
import json
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import resource_sources as rs


BASE = "https://www.example.org/"


class Pages:
    def __init__(self, count=4, fanout=False):
        self.count = count
        self.fanout = fanout
        self.calls = []
        self.entered = threading.Event()
        self.block = None
        self.reported_bytes = None
        self.fail = set()
        self.failure_status = 500

    def fetch(self, url, *, kind, allowed_host=None, max_bytes=None):
        rs.canonical_url(url, allowed_host)
        self.calls.append(url)
        self.entered.set()
        if self.block:
            self.block.wait(2)
        if url in self.fail:
            raise rs.ResourceError("站点返回 HTTP " + str(self.failure_status), 502, self.failure_status)
        number = int(url.rsplit("/", 1)[-1].split(".")[0])
        links = range(number + 1, self.count + 1) if self.fanout and number == 1 else ([number + 1] if number < self.count else [])
        body = "<h1>PS4 page</h1>" + "".join(f'<a href="/{i}.html">page {i}</a>' for i in links)
        return rs.FetchResult(url, body.encode(), "text/html", bytes_fetched=self.reported_bytes)


def await_status(sources, run_id, statuses, timeout=6):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        run = sources.get_run(run_id)
        if run["status"] in statuses:
            return run
        time.sleep(0.01)
    raise AssertionError(sources.get_run(run_id))


class DurableCrawlTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.pages = Pages()
        self.sources = rs.ResourceSources(self.temp.name, fetcher=self.pages, request_delay=0)

    def tearDown(self):
        if self.pages.block:
            self.pages.block.set()
        self.sources.close()
        self.temp.cleanup()

    def create(self, **options):
        return self.sources.create_source({"name": "public site", "seed_urls": [BASE + "1.html"],
                                           "sync_mode": "full", "qr_enabled": False, **options})

    def test_full_crawl_persists_more_than_100_links_and_ignores_page_depth_limits(self):
        self.pages.count = 125
        self.pages.fanout = True
        source = self.create(max_pages=1, max_depth=0)
        run = self.sources.collect_source(source["id"])
        self.assertEqual(run["status"], "completed")
        self.assertEqual(run["pages_discovered"], 125)
        self.assertEqual(run["pages_fetched"], 125)
        self.assertEqual(run["pages_pending"], 0)
        self.assertEqual(len(self.pages.calls), 125)
        self.assertFalse(run["incomplete"])

    def test_full_run_has_per_request_limits_without_32_mib_lifetime_limit(self):
        self.pages.count = 20
        self.pages.reported_bytes = 2 * 1024 * 1024
        run = self.sources.collect_source(self.create()["id"])
        self.assertEqual(run["status"], "completed")
        self.assertEqual(run["bytes_fetched"], 40 * 1024 * 1024)

    def test_restart_keeps_visited_frontier_and_resumes_only_when_service_starts(self):
        source, run = self.sources._prepare(self.create()["id"])
        self.sources.BATCH_PAGES = 1
        self.sources._collect(source, run)
        self.assertEqual(self.sources.get_run(run["id"])["pages_fetched"], 1)
        self.sources.close()
        calls_before = list(self.pages.calls)
        self.sources = rs.ResourceSources(self.temp.name, fetcher=self.pages, request_delay=0)
        self.assertEqual(self.pages.calls, calls_before)
        self.assertEqual(self.sources.get_run(run["id"])["status"], "queued")
        self.sources.start()
        result = await_status(self.sources, run["id"], {"completed"})
        self.assertEqual(result["pages_fetched"], 4)
        self.assertEqual(self.pages.calls.count(BASE + "1.html"), 1)

    def test_processing_request_becomes_pending_after_restart(self):
        _, run = self.sources._prepare(self.create()["id"])
        self.sources._write("UPDATE source_frontier SET state='processing' WHERE run_id=?", (run["id"],))
        run.update(status="running", phase="fetching")
        self.sources._save_run(run)
        self.sources.close()
        self.sources = rs.ResourceSources(self.temp.name, fetcher=self.pages, request_delay=0)
        with self.sources.lock:
            state = self.sources.db.execute("SELECT state FROM source_frontier WHERE run_id=?", (run["id"],)).fetchone()[0]
        self.assertEqual(state, "pending")
        self.assertEqual(self.sources.get_run(run["id"])["status"], "queued")

    def test_checkpoint_exception_cannot_complete_with_unfetched_processing_url(self):
        source, run = self.sources._prepare(self.create()["id"])
        original = self.sources._save_run
        injected = False
        def save(value, *args, **kwargs):
            nonlocal injected
            if value.get("current_url") and not injected:
                injected = True
                raise RuntimeError("injected checkpoint error")
            return original(value, *args, **kwargs)
        with patch.object(self.sources, "_save_run", side_effect=save):
            self.sources._collect(source, run)
        paused = self.sources.get_run(run["id"])
        self.assertEqual(paused["status"], "paused")
        self.assertEqual(paused["pages_pending"], 1)
        self.assertEqual(self.pages.calls, [])
        self.sources.resume_run(run["id"])
        complete = await_status(self.sources, run["id"], {"completed"})
        self.assertEqual(complete["pages_pending"], 0)
        self.assertEqual(complete["pages_fetched"], 4)

    def test_manual_pause_survives_restart_and_blocks_duplicate_and_scheduled_runs(self):
        source = self.create(sync_interval_hours=24)
        _, run = self.sources._prepare(source["id"])
        self.sources.pause_run(run["id"])
        with self.assertRaises(rs.ResourceError):
            self.sources.enqueue_sync(source["id"])
        source = self.sources.get_source(source["id"])
        source.pop("last_run")
        source["next_sync_at"] = "2000-01-01T00:00:00+00:00"
        self.sources._write("UPDATE sources SET body=? WHERE id=?", (json.dumps(source), source["id"]))
        self.sources.close()
        self.sources = rs.ResourceSources(self.temp.name, fetcher=self.pages, request_delay=0)
        self.sources._schedule_due()
        self.assertEqual(self.sources.get_run(run["id"])["status"], "paused")
        self.assertEqual(len(self.sources.list_runs()), 1)
        self.assertEqual(self.pages.calls, [])
        self.sources.resume_run(run["id"])
        self.assertEqual(await_status(self.sources, run["id"], {"completed"})["pages_fetched"], 4)

    def test_pause_during_fetch_is_not_overwritten_by_worker_checkpoint(self):
        self.pages.block = threading.Event()
        run = self.sources.enqueue_sync(self.create()["id"])
        self.assertTrue(self.pages.entered.wait(2))
        self.sources.pause_run(run["id"])
        self.pages.block.set()
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            with self.sources.lock:
                processing = self.sources.db.execute("SELECT COUNT(*) FROM source_frontier WHERE run_id=? AND state='processing'", (run["id"],)).fetchone()[0]
            if not processing:
                break
            time.sleep(0.01)
        result = self.sources.get_run(run["id"])
        self.assertEqual(result["status"], "paused")
        self.assertGreater(result["pages_pending"], 0)
        self.sources.resume_run(run["id"])
        self.assertEqual(await_status(self.sources, run["id"], {"completed"})["pages_fetched"], 4)

    def test_fast_resume_after_worker_absorbed_pause_wins_over_stale_snapshot(self):
        source, run = self.sources._prepare(self.create()["id"])
        real_fetch = self.pages.fetch
        real_save = self.sources._save_run
        resumed = False
        resumed_limits = []
        def fetch(*args, **kwargs):
            response = real_fetch(*args, **kwargs)
            if len(self.pages.calls) == 1:
                self.sources.pause_run(run["id"])
            return response
        def save(value, *args, **kwargs):
            nonlocal resumed
            result = real_save(value, *args, **kwargs)
            if not kwargs.get("force") and value["status"] == "paused" and not resumed:
                resumed = True
                resumed_limits.append(self.sources.resume_run(run["id"])["frontier_limit"])
            return result
        with patch.object(self.pages, "fetch", side_effect=fetch), \
             patch.object(self.sources, "_save_run", side_effect=save), \
             patch.object(self.sources, "_start_worker"):
            self.sources._collect(source, run)
        result = self.sources.get_run(run["id"])
        self.assertTrue(resumed)
        self.assertEqual(result["frontier_limit"], resumed_limits[0])
        self.assertEqual(result["status"], "completed")
        self.assertFalse(result["incomplete"])
        self.assertEqual(result["pages_pending"], 0)
        self.assertEqual(result["pages_fetched"], 4)

    def test_cancel_is_terminal_and_does_not_delete_imported_cache(self):
        _, run = self.sources._prepare(self.create()["id"])
        result = self.sources.cancel_run(run["id"])
        self.assertEqual(result["status"], "cancelled")
        with self.assertRaises(rs.ResourceError):
            self.sources.resume_run(run["id"])
        self.assertEqual(result["pages_pending"], 1)
        self.assertEqual(self.pages.calls, [])

    def test_safety_threshold_pauses_without_discarding_discovered_urls(self):
        self.pages.fanout = True
        self.pages.count = 12
        self.sources.FRONTIER_SAFETY_LIMIT = 5
        run = self.sources.collect_source(self.create()["id"])
        self.assertEqual(run["status"], "paused")
        self.assertTrue(run["incomplete"])
        self.assertEqual(run["pages_discovered"], 12)
        self.assertEqual(run["pages_pending"], 11)
        self.sources.resume_run(run["id"])
        self.assertEqual(await_status(self.sources, run["id"], {"completed"})["pages_fetched"], 12)

    def test_due_schedule_is_persistent_and_only_creates_one_active_run(self):
        source = self.create(sync_interval_hours=24)
        self.assertIsNotNone(source["next_sync_at"])
        source.pop("last_run")
        source["next_sync_at"] = "2000-01-01T00:00:00+00:00"
        self.sources._write("UPDATE sources SET body=? WHERE id=?", (json.dumps(source), source["id"]))
        self.sources._schedule_due()
        self.sources._schedule_due()
        runs = self.sources.list_runs()
        self.assertEqual(len(runs), 1)
        self.assertEqual((runs[0]["trigger"], runs[0]["mode"]), ("initial", "full"))
        self.assertEqual(runs[0]["status"], "queued")
        self.assertGreater(self.sources.get_source(source["id"])["next_sync_at"], rs.now())
        self.assertEqual(self.pages.calls, [])

    def test_config_migration_defaults_and_schedule_validation(self):
        source = self.create()
        source.pop("last_run")
        source.pop("sync_mode")
        source.pop("sync_interval_hours")
        self.sources._write("UPDATE sources SET body=? WHERE id=?", (json.dumps(source), source["id"]))
        loaded = self.sources.get_source(source["id"])
        self.assertEqual(loaded["sync_mode"], "limited")
        self.assertEqual(loaded["sync_interval_hours"], 0)
        for interval in (True, 1.0, 1, 6, 12, 2, -1, "6", None):
            with self.subTest(interval=interval), self.assertRaises(rs.ResourceError):
                self.sources.update_source(source["id"], {"sync_interval_hours": interval})

    def test_schedule_priorities_and_reenable_after_deferred_initial(self):
        site = self.create(enabled=False, full_interval_days=7)
        self.sources._schedule_due()
        self.assertEqual(self.sources.list_runs(), [])
        self.sources.update_source(site["id"], {"enabled": True})
        self.sources._schedule_due()
        first = self.sources.list_runs()[0]
        def finish(run):
            self.sources._collect(self.sources.get_source(site["id"]), run)
            self.assertEqual(self.sources.get_run(run["id"])["status"], "completed")
        def due(*clocks):
            source = self.sources.get_source(site["id"])
            del source["last_run"]
            source.update({field: "2000-01-01T00:00:00+00:00" for field in clocks})
            self.sources._write("UPDATE sources SET body=? WHERE id=?", (json.dumps(source), site["id"]))
            self.sources._schedule_due()
            return self.sources.list_runs()[0]
        self.assertEqual((first["trigger"], first["mode"]), ("initial", "full"))
        finish(first)
        self.assertIsNotNone(self.sources.get_source(site["id"])["last_full_at"])
        daily = due("next_sync_at")
        self.assertEqual((daily["trigger"], daily["mode"]), ("scheduled", "incremental"))
        finish(daily)
        self.assertIsNotNone(self.sources.get_source(site["id"])["last_incremental_at"])
        weekly = due("next_sync_at", "next_full_at")
        self.assertEqual(weekly["mode"], "full")
        finish(weekly)
        self.sources._schedule_due()
        self.assertEqual(len(self.sources.list_runs()), 3)

    def test_changing_preferences_leaves_existing_index_in_place(self):
        site = self.create()
        self.sources.collect_source(site["id"])
        old = self.sources.get_source(site["id"])
        updated = self.sources.update_source(site["id"], {"name": "updated", "full_interval_days": 30})
        self.assertFalse(updated["initial_full_pending"])
        self.assertEqual(updated["last_full_at"], old["last_full_at"])
        self.assertGreater(updated["next_full_at"], rs.now())
        for interval in (-1, 1, True, 7.0, "14"):
            with self.subTest(interval=interval), self.assertRaises(rs.ResourceError):
                self.sources.update_source(site["id"], {"full_interval_days": interval})

    def test_add_to_running_service_schedules_first_scan_only_once(self):
        self.sources.start()
        site = self.create(sync_interval_hours=0)
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            runs = self.sources.list_runs(site["id"])
            if runs and runs[0]["status"] == "completed":
                break
            time.sleep(.01)
        self.assertEqual([(r["mode"], r["trigger"], r["status"]) for r in runs], [("full", "initial", "completed")])
        self.sources._schedule_due()
        self.assertEqual(len(self.sources.list_runs(site["id"])), 1)

    def test_failed_initial_is_not_enqueued_again_each_scheduler_tick(self):
        site = self.create(full_interval_days=7)
        self.pages.fail.add(BASE+"1.html")
        self.pages.failure_status = 503
        self.sources._schedule_due()
        first = self.sources.list_runs()[0]
        self.sources._collect(site, first)
        self.assertEqual(self.sources.get_run(first["id"])["status"], "failed")
        for _ in range(3):
            self.sources._schedule_due()
        self.assertEqual(len(self.sources.list_runs()), 1)
        stored = self.sources.get_source(site["id"])
        self.assertFalse(stored["initial_full_pending"])
        self.assertIsNone(stored["last_full_at"])
        self.assertGreater(stored["next_sync_at"], rs.now())
        self.assertGreater(stored["next_full_at"], rs.now())

    def test_same_host_expansion_follows_unvisited_list_past_repeated_old_article(self):
        site = self.sources.create_source({"name": "Game index", "seed_urls": [BASE+"ps4"], "qr_enabled": False})
        pages = {BASE+"ps4": '<a href="/101.html">Existing</a>', BASE+"101.html": "<h1>Existing</h1>",
                 BASE+"ps5": '<a href="/101.html">Existing</a><a href="/101.html">Existing</a><a href="/ps5/page/2">Next</a>',
                 BASE+"ps5/page/2": '<a href="/101.html">Existing</a><a href="/101.html">Existing</a><a href="/102.html">New</a>',
                 BASE+"102.html": "<h1>New</h1>"}
        calls = []
        def fetch(url, **_):
            calls.append(url)
            return rs.FetchResult(url, pages[url].encode(), "text/html")
        with patch.object(self.pages, "fetch", side_effect=fetch):
            self.sources.collect_source(site["id"], "full")
            updated = self.sources.update_source(site["id"], {"seed_urls": [BASE+"ps4", BASE+"ps5"]})
            self.assertFalse(updated["initial_full_pending"])
            self.sources._schedule_due()
            run = self.sources.list_runs()[0]
            self.assertEqual(run["mode"], "incremental")
            calls.clear()
            self.sources._collect(updated, run)
            self.assertEqual(self.sources.get_run(run["id"])["status"], "completed")
            self.assertCountEqual(calls, [BASE+"ps4", BASE+"ps5", BASE+"ps5/page/2", BASE+"102.html"])
        moved = self.sources.update_source(site["id"], {"seed_urls": ["https://other.example.org/"]})
        self.assertTrue(moved["initial_full_pending"])
        self.assertIsNone(moved["last_incremental_at"])
        self.assertEqual(len(self.sources.list_runs()), 2)
        self.assertEqual(self.sources.db.execute("SELECT COUNT(*) FROM source_seen_pages").fetchone()[0], 0)
        self.sources._schedule_due()
        self.assertEqual(self.sources.list_runs()[0]["mode"], "full")

    def test_direct_article_seed_only_upserts_when_its_content_changes(self):
        site = self.create()
        saved = []
        self.sources.catalog_upsert = saved.append
        markup = '<h1>PS5 demo</h1><a href="https://pan.baidu.com/s/1SyntheticShareForTests">Download</a>'
        def fetch(url, **_):
            return rs.FetchResult(url, markup.encode(), "text/html")
        with patch.object(self.pages, "fetch", side_effect=fetch):
            self.assertEqual(self.sources.collect_source(site["id"], "full")["items_saved"], 1)
            self.assertEqual(self.sources.collect_source(site["id"], "incremental")["items_saved"], 0)
            markup = markup.replace("PS5 demo", "PS5 updated demo")
            self.assertEqual(self.sources.collect_source(site["id"], "incremental")["items_saved"], 1)
        self.assertEqual([item["title"] for item in saved], ["PS5 demo", "PS5 updated demo"])

    def test_changed_article_is_retried_following_temporary_detail_failure(self):
        site = self.sources.create_source({"name": "Index", "seed_urls": [BASE+"ps4"], "qr_enabled": False})
        label = "Original title"
        fail = False
        calls = []
        def fetch(url, **_):
            calls.append(url)
            if url.endswith("5.html") and fail:
                raise rs.ResourceError("upstream failed", 502, 503)
            body = '<a href="/5.html">'+label+'</a>' if url.endswith("ps4") else "<h1>"+label+"</h1>"
            return rs.FetchResult(url, body.encode(), "text/html")
        with patch.object(self.pages, "fetch", side_effect=fetch):
            self.sources.collect_source(site["id"], "full")
            label, fail = "Updated title", True
            self.assertEqual(self.sources.collect_source(site["id"], "incremental")["status"], "partial")
            calls.clear()
            fail = False
            self.assertEqual(self.sources.collect_source(site["id"], "incremental")["status"], "completed")
            self.assertEqual(calls, [BASE+"ps4", BASE+"5.html"])

    def test_index_changes_and_new_articles_trigger_only_needed_requests(self):
        site = self.sources.create_source({"name": "Game index", "seed_urls": [BASE + "ps5"], "qr_enabled": False})
        pages = {BASE+"ps5": '<a href="/101.html"><img src="/cover.jpg"></a><a href="/101.html">One</a><a href="/102.html">Two</a>'
                 '<a href="/ps5/page/2">next</a><a href="/ps5/page/9">last</a>',
                 BASE+"ps5/page/2": '<a href="/103.html">Three</a>', BASE+"ps5/page/9": "",
                 **{BASE+f"{i}.html": f"<h1>PS5 game {i}</h1>" for i in range(101, 105)}}
        calls = []
        def fetch(url, **_):
            calls.append(url)
            return rs.FetchResult(url, pages[url].encode(), "text/html")
        with patch.object(self.pages, "fetch", side_effect=fetch):
            full = self.sources.collect_source(site["id"], "full")
            self.assertEqual(full["pages_fetched"], 6)
            calls.clear()
            stable = self.sources.collect_source(site["id"], "incremental")
            self.assertEqual(calls, [BASE+"ps5"])
            self.assertEqual(stable["pages_skipped"], 2)
            calls.clear()
            pages[BASE+"ps5"] = pages[BASE+"ps5"].replace("One", "One updated") + '<a href="/104.html">Four</a>'
            changed = self.sources.collect_source(site["id"], "incremental")
            self.assertEqual(changed["status"], "completed")
            self.assertCountEqual(calls, [BASE+"ps5", BASE+"ps5/page/2", BASE+"101.html", BASE+"104.html"])
            calls.clear()
            self.sources.collect_source(site["id"], "incremental")
            self.assertEqual(calls, [BASE+"ps5"])

    def test_migration_reuses_prior_full_frontier_without_refetch_or_restarting_initial(self):
        site = self.create()
        first = self.sources.collect_source(site["id"])
        body = self.sources.get_source(site["id"])
        for key in ("last_run", "initial_full_pending", "next_full_at", "last_full_at", "last_incremental_at", "full_interval_days"):
            body.pop(key)
        body["sync_interval_hours"] = 6
        self.sources._write("UPDATE sources SET body=? WHERE id=?", (json.dumps(body), site["id"]))
        self.sources._write("DELETE FROM source_seen_pages", ())
        self.sources.close()
        self.sources = rs.ResourceSources(self.temp.name, fetcher=self.pages, request_delay=0)
        migrated = self.sources.get_source(site["id"])
        self.assertFalse(migrated["initial_full_pending"])
        self.assertEqual(migrated["sync_interval_hours"], 24)
        self.assertEqual(migrated["last_full_at"], first["finished_at"])
        self.assertEqual(self.sources.db.execute("SELECT COUNT(*) FROM source_seen_pages").fetchone()[0], 4)
        self.sources._schedule_due()
        self.assertEqual(len(self.sources.list_runs()), 1)

    def test_legacy_finished_history_keeps_counts_and_gets_new_display_fields(self):
        source = self.create()
        old = {"id": "legacy", "source_id": source["id"], "status": "completed", "pages_fetched": 3,
               "pages_attempted": 3, "items_found": 1, "items_saved": 1, "errors": [], "warnings": [],
               "created_at": rs.now(), "started_at": rs.now(), "finished_at": rs.now(), "bytes_fetched": 100}
        self.sources._save_run(old)
        result = self.sources.get_run("legacy")
        self.assertEqual(result["pages_fetched"], 3)
        self.assertEqual(result["mode"], "limited")
        self.assertEqual(result["trigger"], "manual")
        self.assertEqual(result["pages_pending"], 0)
        self.assertFalse(result["incomplete"])

    def test_failed_pages_are_visible_and_do_not_erase_successful_pages(self):
        self.pages.fanout = True
        self.pages.fail.add(BASE + "2.html")
        result = self.sources.collect_source(self.create()["id"])
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["pages_failed"], 1)
        self.assertEqual(result["pages_fetched"], 3)
        self.assertEqual(result["pages_pending"], 0)

    def test_upstream_403_uses_status_code_and_pauses_full_crawl_until_resume(self):
        self.pages.fanout = True
        self.pages.fail.add(BASE + "2.html")
        self.pages.failure_status = 403
        source = self.create()
        result = self.sources.collect_source(source["id"])
        self.assertEqual(result["status"], "paused")
        self.assertTrue(result["incomplete"])
        self.assertEqual(result["pages_failed"], 1)
        self.assertIn("403", result["stop_reason"])
        self.assertEqual(len(self.pages.calls), 2)
        self.pages.fail.clear()
        self.sources.resume_run(result["id"])
        complete = await_status(self.sources, result["id"], {"completed"})
        self.assertEqual(complete["pages_pending"], 0)
        self.assertEqual(complete["pages_failed"], 0)
        self.assertEqual(complete["pages_fetched"], 4)

    def test_search_import_uses_shared_cache_and_catalog_callback(self):
        source = self.create()
        saved = []
        self.sources.catalog_upsert = saved.append
        item = {"title": "PS4 Homebrew", "source_url": BASE + "1.html",
                "share_url": "https://pan.baidu.com/s/1ExampleHomebrew?pwd=abcd",
                "option_label": "DLC complete package", "format_hint": "pkg"}
        imported = self.sources.save_imported_items(source["id"], [item])
        self.assertEqual(len(saved), 1)
        self.assertEqual(imported[0]["share_pwd"], "abcd")
        self.assertEqual(imported[0]["source_id"], source["id"])
        self.assertEqual(imported[0]["option_label"], "DLC complete package")
        self.assertEqual(imported[0]["format_hint"], "pkg")
        self.assertTrue(imported[0]["file_verification_required"])
        self.assertEqual(self.sources.cache_stats()["items"], 1)
        self.sources.save_imported_items(source["id"], [item])
        self.assertEqual(self.sources.cache_stats()["items"], 1)
        self.assertEqual(self.pages.calls, [])
        for changes in ({"source_url": "http://127.0.0.1/a"}, {"source_url": "https://foreign.example/1.html"},
                        {"share_url": "https://evil.example/download"}, {"cover": "https://external.example/picture.png"},
                        {"share_pwd": "bad-value"}):
            with self.subTest(changes=changes), self.assertRaises(rs.ResourceError):
                self.sources.save_imported_items(source["id"], [{**item, **changes}])


class SharedCoverTests(unittest.TestCase):
    def test_close_does_not_close_db_while_an_import_owns_cover_lock(self):
        entered, release = threading.Event(), threading.Event()
        errors = []
        class Fetcher:
            def fetch(self, url, **kwargs):
                entered.set()
                release.wait(3)
                return rs.FetchResult(url, b"safe-image", "image/png")
        with tempfile.TemporaryDirectory() as directory:
            sources = rs.ResourceSources(directory, fetcher=Fetcher(), request_delay=0)
            def import_cover():
                try:
                    sources.cover_for_url(BASE + "cover.png")
                except Exception as exc:
                    errors.append(exc)
            with patch.object(sources.cover_cache, "save", return_value="/covers/" + "a" * 64 + ".jpg"):
                importer = threading.Thread(target=import_cover)
                importer.start()
                self.assertTrue(entered.wait(2))
                closer = threading.Thread(target=sources.close)
                closer.start()
                time.sleep(0.05)
                self.assertFalse(sources.closed)
                release.set()
                importer.join(2)
                closer.join(2)
            self.assertFalse(errors)
            self.assertTrue(sources.closed)
            with self.assertRaises(rs.ResourceError):
                sources.cover_for_url(BASE + "cover.png")

    def test_shared_url_cache_ttl_and_concurrent_imports(self):
        class Fetcher:
            calls = 0
            def fetch(self, url, **kwargs):
                self.calls += 1
                time.sleep(0.02)
                return rs.FetchResult(url, b"safe-image-fixture", "image/png")
        with tempfile.TemporaryDirectory() as directory:
            fetcher = Fetcher()
            sources = rs.ResourceSources(directory, fetcher=fetcher, request_delay=0)
            try:
                with patch.object(sources.cover_cache, "save", return_value="/covers/" + "a" * 64 + ".jpg"), \
                     patch.object(sources.cover_cache, "path", return_value=True):
                    outputs = []
                    workers = [threading.Thread(target=lambda: outputs.append(sources.cover_for_url(BASE + "cover.png"))) for _ in range(4)]
                    for thread in workers:
                        thread.start()
                    for thread in workers:
                        thread.join()
                    self.assertEqual(len(outputs), 4)
                    self.assertEqual(fetcher.calls, 1)
                    sources._write("UPDATE source_cover_urls SET fetched_at=0", ())
                    sources.cover_for_url(BASE + "cover.png")
                    self.assertEqual(fetcher.calls, 2)
                    with self.assertRaises(rs.ResourceError):
                        sources.cover_for_url("http://127.0.0.1/private")
            finally:
                sources.close()


if __name__ == "__main__":
    unittest.main()
