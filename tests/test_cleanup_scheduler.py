"""Real worker timing with synthetic files; no NAS, PS5 or cloud connections."""
import io
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import server
from cache_manager import CacheError
from test_server import FakeBaidu, FakeEngine, FILE, PAYLOAD, SHARE
from test_archive_pipeline import ArchiveBaidu, Extractor


class CleanupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        (root / "downloads").mkdir()
        self.config = server.Config(data_dir=root / "state", download_root=root / "downloads", ps5_addr="192.168.1.100",
            cloud_timeout=0, poll_interval=0, console_timeout=0, install_timeout=0)
        self.baidu, self.engine = FakeBaidu(), FakeEngine()
        self.app = server.create_app(self.config, self.baidu, self.engine)

    def tearDown(self):
        self.app.close()
        self.app.db.conn.close()
        self.temp.cleanup()

    def new(self, **changes):
        return self.app.create_job({"share_url": SHARE, "file": dict(FILE),
            "mode": "download_install", "retain_hours": 24, **changes})["id"]

    def installed(self, **changes):
        identity = self.new(**changes)
        self.app.run_job(identity)
        job = self.app.db.get_job(identity)
        self.assertEqual(job["phase"], "completed", job.get("error"))
        return job, Path(job["local_path"])

    def background(self):
        # Only the real job and cleanup workers run; source sync never contacts
        # the default source site in this isolated fixture.
        self.app.sources.start = lambda: None
        self.app.resource_search.start = lambda: None
        self.app.cleanup_interval = .02
        self.app.start()

    def wait_for(self, predicate, timeout=3):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(.005)
        self.fail("condition did not become true within the bounded test window")

    def test_retention_deadline_runs_while_another_real_download_blocks_worker(self):
        completed, final = self.installed()
        keep = final.parent / "personal-notes.txt"
        keep.write_text("external file", encoding="utf-8")
        self.app.db.update(completed["id"], cleanup_at=time.time() + .2)
        entered, release = threading.Event(), threading.Event()
        def slow_download(local, progress, cancel):
            entered.set()
            if not release.wait(3):
                raise AssertionError("test release missing")
            Path(local).write_bytes(PAYLOAD)
        self.baidu.download_hook = slow_download
        other = self.new(mode="download")
        self.background()
        try:
            self.assertTrue(entered.wait(2))
            self.assertTrue(final.exists())
            self.wait_for(lambda: bool(self.app.db.get_job(completed["id"])["cleaned_at"]))
            self.assertIn(other, self.app.active_jobs)
            self.assertEqual(self.app.db.get_job(other)["phase"], "downloading")
            self.assertFalse(final.exists())
            self.assertEqual(keep.read_text(), "external file")
            self.assertEqual((final.parent / ".owner").read_text().strip(), completed["owner"])
        finally:
            release.set()
            self.wait_for(lambda: other not in self.app.active_jobs)

    def test_due_cleanup_runs_immediately_after_service_restart(self):
        job, final = self.installed()
        self.app.db.update(job["id"], cleanup_at=0)
        self.app.close()
        self.app.db.conn.close()
        self.app = server.create_app(self.config, self.baidu, self.engine)
        self.background()
        self.wait_for(lambda: bool(self.app.db.get_job(job["id"])["cleaned_at"]))
        self.wait_for(lambda: not final.parent.exists())
        retained = self.app.public_job(self.app.db.get_job(job["id"]))
        self.assertEqual(retained["id"], job["id"])
        self.assertEqual(retained["phase"], "completed")
        self.assertEqual(retained["installation"], job["installation"])
        self.assertEqual(retained["cleanup_state"], "cleaned")
        first = self.app.cleanup_worker
        self.app.start()
        self.assertIs(self.app.cleanup_worker, first)

    def test_hashing_releases_control_lock_but_claim_blocks_manual_actions(self):
        job, final = self.installed()
        self.app.db.update(job["id"], cleanup_at=0, cleanup_file_proofs={})
        self.assertEqual(self.app.public_job(self.app.db.get_job(job["id"]))["cleanup_state"], "pending")
        entered, release = threading.Event(), threading.Event()
        original = self.app._reuse_download
        def slow_hash(*args, **kwargs):
            entered.set()
            if not release.wait(3):
                raise AssertionError("test release missing")
            return original(*args, **kwargs)
        with patch.object(self.app, "_reuse_download", side_effect=slow_hash):
            cleaner = threading.Thread(target=self.app.cleanup_once)
            cleaner.start()
            try:
                self.assertTrue(entered.wait(2))
                self.assertEqual(self.app.public_job(self.app.db.get_job(job["id"]))["cleanup_state"], "checking")
                acquired = self.app.control_lock.acquire(timeout=.2)
                self.assertTrue(acquired, "full-file hash blocked all progress/cancel APIs")
                if acquired:
                    self.app.control_lock.release()
                with self.assertRaises(CacheError):
                    self.app.cache.preview({"paths": [job["id"]]})
                with self.assertRaises(server.StoreError):
                    self.app.action(job["id"], "retry")
                # A second timer/manual pass cannot hash/delete it concurrently.
                self.app.cleanup_once()
                self.app.db.set_setting("auto_cleanup", False)
            finally:
                release.set()
                cleaner.join(2)
        self.assertFalse(cleaner.is_alive())
        self.assertTrue(final.exists(), "policy changed during hashing must stop deletion")
        self.assertFalse(self.app.cleanup_jobs)
        self.assertIsNone(self.app.db.get_job(job["id"])["cleaned_at"])

    def test_task_change_during_hash_keeps_file_even_if_updated_at_is_unchanged(self):
        job, final = self.installed()
        self.app.db.update(job["id"], cleanup_at=0)
        original = self.app._cleanup_file
        def change(*args):
            item = original(*args)
            self.app.db.update(job["id"], phase="failed")
            return item
        with patch.object(self.app, "_cleanup_file", side_effect=change):
            self.app.cleanup_once()
        self.assertTrue(final.exists())
        self.assertIsNone(self.app.db.get_job(job["id"])["cleaned_at"])

    def test_file_change_after_hash_is_rechecked_before_deletion(self):
        job, final = self.installed()
        self.app.db.update(job["id"], cleanup_at=0)
        original = self.app._cleanup_file
        def change(*args):
            item = original(*args)
            stamp = final.stat().st_mtime_ns
            os.utime(final, ns=(stamp, stamp + 10_000_000))
            return item
        with patch.object(self.app, "_cleanup_file", side_effect=change):
            self.app.cleanup_once()
        self.assertTrue(final.exists())
        self.assertTrue(self.app.db.get_job(job["id"])["cleanup_error"])

    def test_active_failed_unverified_not_due_disabled_and_forever_are_kept(self):
        job, final = self.installed()
        for changes in [{"phase": "failed", "cleanup_at": 0}, {"phase": "installing", "cleanup_at": 0},
                        {"installation_verified": False, "cleanup_at": 0}, {"download_verified": False, "cleanup_at": 0},
                        {"cleanup_at": time.time() + 1000}, {"cleanup_at": None}, {"cleanup_at": float("nan")}]:
            with self.subTest(changes=changes):
                self.app.db.update(job["id"], **{**job, **changes})
                self.app.cleanup_once()
                self.assertTrue(final.exists())
                self.assertIsNone(self.app.db.get_job(job["id"])["cleaned_at"])
        self.app.db.update(job["id"], **{**job, "cleanup_at": 0})
        self.app.active_jobs.add(job["id"])
        self.app.cleanup_once()
        self.assertTrue(final.exists())
        self.app.active_jobs.clear()
        self.app.db.set_setting("auto_cleanup", False)
        self.app.cleanup_once()
        self.assertTrue(final.exists())

    def test_unconfirmed_fnos_writer_is_kept_then_handoff_allows_cleanup(self):
        job, final = self.installed()
        for phase in ["submitted", "downloading", "pause_unknown", "failed", "stopped"]:
            self.app.db.update(job["id"], cleanup_at=0, download_backend="fnos",
                fnos_downloads={"single": {"submit_attempted": True, "phase": phase}})
            self.app.cleanup_once()
            self.assertTrue(final.exists())
            self.assertIsNone(self.app.db.get_job(job["id"])["cleaned_at"])
        self.app.db.update(job["id"], fnos_downloads={"single": {"submit_attempted": True, "phase": "handed_off"}})
        self.app.cleanup_once()
        self.assertFalse(final.exists())
        self.assertIsNone(self.app.db.get_job(job["id"])["cleanup_error"])

    def test_other_tasks_recorded_reference_prevents_removal(self):
        job, final = self.installed()
        other = self.new(mode="download")
        self.app.db.update(other, phase="ready_to_install", local_path=str(final))
        self.app.db.update(job["id"], cleanup_at=0)
        self.app.cleanup_once()
        self.assertTrue(final.exists())
        self.assertIn("其他任务", self.app.db.get_job(job["id"])["cleanup_error"])

    def test_shutdown_cancels_hashing_and_joins_cleanup_worker(self):
        job, final = self.installed()
        self.app.db.update(job["id"], cleanup_at=0, cleanup_file_proofs={})
        entered = threading.Event()
        def wait_for_shutdown(path, *, cancel=None, **kwargs):
            entered.set()
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                cancel()
                time.sleep(.005)
            self.fail("cleanup hash did not observe shutdown")
        with patch("server.file_hashes", side_effect=wait_for_shutdown):
            self.background()
            self.assertTrue(entered.wait(2))
            self.app.close()
        self.assertFalse(self.app.cleanup_worker.is_alive())
        self.assertFalse(self.app.cleanup_jobs)
        self.assertTrue(final.exists())
        self.assertIsNone(self.app.db.get_job(job["id"])["cleaned_at"])

    def archive(self):
        self.app.baidu = ArchiveBaidu()
        self.app.archives.extractor = Extractor()
        identity = self.app.create_job({"share_url": SHARE, "file": dict(self.app.baidu.files[0]),
            "archive": True, "mode": "download_install", "retain_hours": 24})["id"]
        self.app.run_job(identity)
        job = self.app.db.get_job(identity)
        self.assertEqual(job["phase"], "completed", job.get("error"))
        self.app.db.update(identity, cleanup_at=0)
        return job

    def test_partial_archive_removal_retries_remaining_owned_files(self):
        job = self.archive()
        paths = [Path(job["local_path"])] + [Path(volume["local_path"]) for volume in job["archive_files"]]
        keep = paths[0].parent / "external.txt"
        keep.write_text("keep")
        original = self.app.cache._remove_item
        count = 0
        def second_fails(item):
            nonlocal count
            count += 1
            if count == 2:
                raise OSError("synthetic failure")
            return original(item)
        with patch.object(self.app.cache, "_remove_item", side_effect=second_fails):
            self.app.cleanup_once()
        self.assertFalse(paths[0].exists())
        self.assertTrue(all(path.exists() for path in paths[1:]))
        self.assertIsNone(self.app.db.get_job(job["id"])["cleaned_at"])
        self.assertTrue(self.app.db.get_job(job["id"])["cleanup_error"])
        self.app.cleanup_once()
        self.assertTrue(all(not path.exists() for path in paths))
        self.assertTrue(keep.exists())
        self.assertTrue(self.app.db.get_job(job["id"])["cleaned_at"])
        self.assertIsNone(self.app.db.get_job(job["id"])["cleanup_error"])

    def test_archive_cleanup_does_not_recreate_missing_volume_directory(self):
        job = self.archive()
        volume_directory = Path(job["archive_files"][0]["local_path"]).parent
        for volume in job["archive_files"]:
            Path(volume["local_path"]).unlink()
        volume_directory.rmdir()
        self.app.cleanup_once()
        self.assertFalse(volume_directory.exists())
        self.assertFalse(Path(job["local_path"]).exists())
        self.assertTrue(self.app.db.get_job(job["id"])["cleaned_at"])

    def test_multivolume_cleanup_removes_job_directory_only_after_expiry(self):
        self.app.change_settings({"download_subdir": "games/library"})
        job = self.archive()
        package = Path(job["local_path"])
        task_directory = package.parent
        parent = task_directory.parent
        sibling = parent / "unrelated"
        sibling.mkdir()
        volumes = [Path(volume["local_path"]) for volume in job["archive_files"]]
        self.assertGreater(len(volumes), 1)
        self.app.db.update(job["id"], cleanup_at=1000)
        self.app.cleanup_once(now=999)
        self.assertTrue(package.is_file())
        self.assertTrue(all(path.is_file() for path in volumes))
        self.assertTrue((task_directory / ".owner").is_file())
        self.app.cleanup_once(now=1000)
        self.assertFalse(task_directory.exists())
        self.assertTrue(sibling.is_dir())
        stored = self.app.db.get_job(job["id"])
        self.assertEqual(stored["phase"], "completed")
        self.assertEqual(stored["archive_files"], job["archive_files"])
        self.assertEqual(stored["completed_at"], job["completed_at"])
        self.assertTrue(stored["cleaned_at"])
        self.app.cleanup_once(now=1001)
        self.assertFalse(task_directory.exists())
        self.assertEqual(self.app.db.get_job(job["id"])["cleaned_at"], stored["cleaned_at"])

    def test_untracked_file_inside_volumes_keeps_directory_and_owner(self):
        job = self.archive()
        package = Path(job["local_path"])
        volumes = [Path(volume["local_path"]) for volume in job["archive_files"]]
        keep = volumes[0].parent / ".keep"
        keep.write_bytes(b"not downloaded by this job")
        self.app.cleanup_once()
        self.assertTrue(self.app.db.get_job(job["id"])["cleaned_at"])
        self.assertFalse(package.exists())
        self.assertTrue(all(not path.exists() for path in volumes))
        self.assertEqual(keep.read_bytes(), b"not downloaded by this job")
        self.assertEqual((package.parent / ".owner").read_text().strip(), job["owner"])

    def test_changed_owner_protects_the_directory_and_package(self):
        job, final = self.installed()
        marker = final.parent / ".owner"
        marker.write_text("different owner")
        self.app.cleanup_once(now=job["cleanup_at"] + 1)
        self.assertTrue(final.is_file())
        self.assertEqual(marker.read_text(), "different owner")
        stored = self.app.db.get_job(job["id"])
        self.assertIsNone(stored["cleaned_at"])
        self.assertTrue(stored["cleanup_error"])

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux process mount table")
    def test_bind_mount_inside_task_blocks_cleanup_but_shared_download_mount_allows_it(self):
        self.app.change_settings({"download_subdir": "shared games"})
        job, package = self.installed()
        directory = package.parent
        # A same-device bind mount can bypass os.path.ismount. Model the kernel
        # mount table including escaped spaces, without requiring mount privileges.
        def mount_record(path):
            return b"35 22 8:1 / " + os.fsencode(path).replace(b" ", br"\040") + b" rw - ext4 /dev/test rw\n"
        mounted_paths = [directory.parent, directory.with_name(directory.name + "-other"), package]
        def open_mountinfo(path, *args, **kwargs):
            if path == "/proc/self/mountinfo":
                return io.BytesIO(b"".join(mount_record(p) for p in mounted_paths))
            return open(path, *args, **kwargs)
        with patch.object(server, "open", side_effect=open_mountinfo, create=True):
            self.app.cleanup_once(now=job["cleanup_at"] + 1)
            self.assertTrue(package.is_file())
            self.assertIsNone(self.app.db.get_job(job["id"])["cleaned_at"])
            self.assertIn("挂载", self.app.db.get_job(job["id"])["cleanup_error"])
            mounted_paths.remove(package)
            self.app.cleanup_once(now=job["cleanup_at"] + 2)
            self.assertFalse(directory.exists())
            self.assertTrue(directory.parent.is_dir())
            self.assertTrue(self.app.db.get_job(job["id"])["cleaned_at"])

    def interrupted_rmdir(self):
        job, package = self.installed()
        directory = package.parent
        original = self.app.cache._remove_item
        def fail_final_rmdir(item):
            if item["is_dir"] and self.app.root / item["path"] == directory:
                raise OSError("injected rmdir failure after unlinking marker")
            return original(item)
        self.app.db.update(job["id"], cleanup_at=0)
        with patch.object(self.app.cache, "_remove_item", side_effect=fail_final_rmdir):
            self.app.cleanup_once()
        self.assertTrue(directory.is_dir())
        self.assertEqual(list(directory.iterdir()), [])
        return job, directory

    def test_restart_retries_own_empty_directory_after_owner_has_been_removed(self):
        job, directory = self.interrupted_rmdir()
        self.app.close()
        self.app.db.conn.close()
        self.app = server.create_app(self.config, self.baidu, self.engine)
        self.app.cleanup_once()
        self.assertFalse(directory.exists())
        retained = self.app.db.get_job(job["id"])
        self.assertEqual(retained["phase"], "completed")
        self.assertTrue(retained["cleaned_at"])
        self.assertIsNone(retained["cleanup_error"])

    def test_rmdir_retry_preserves_replacement_even_when_it_is_empty(self):
        job, directory = self.interrupted_rmdir()
        previous = directory.with_name("original-directory")
        directory.rename(previous)
        directory.mkdir()
        self.app.cleanup_once()
        self.assertTrue(directory.is_dir())
        self.assertTrue(previous.is_dir())
        self.assertEqual(self.app.db.get_job(job["id"])["phase"], "completed")

    def test_apply_immediate_policy_to_old_success_does_not_touch_other_tasks(self):
        job, final = self.installed()
        pending = self.new(mode="download")
        self.app.db.set_setting("retain_hours", 0)
        self.assertEqual(self.app.db.get_job(job["id"])["retain_hours"], 24)
        preview = self.app.cache.preview_retention()
        self.assertEqual([entry["job_id"] for entry in preview["entries"]], [job["id"]])
        self.assertTrue(preview["entries"][0]["will_cleanup_now"])
        self.assertTrue(final.exists())
        result = self.app.cache.apply_retention(preview)
        self.assertEqual(result["applied_count"], 1)
        self.assertTrue(final.exists(), "policy confirmation itself must not synchronously delete files")
        self.assertEqual(self.app.db.get_job(pending)["retain_hours"], 24)
        self.assertEqual(self.app.db.get_job(pending)["phase"], "queued")
        self.app.cleanup_once()
        self.assertFalse(final.exists())
        with self.assertRaises(CacheError):
            self.app.cache.apply_retention(preview)

    def test_legacy_completed_time_comes_from_old_deadline_not_latest_update(self):
        job, final = self.installed()
        old_completion = time.time() - 10 * 3600
        self.app.db.update(job["id"], completed_at=None, cleanup_at=old_completion + 24 * 3600)
        self.app.db.set_setting("retain_hours", 12)
        preview = self.app.cache.preview_retention()
        entry = preview["entries"][0]
        self.assertEqual(entry["origin_basis"], "previous_deadline")
        self.assertAlmostEqual(entry["new_cleanup_at"], old_completion + 12 * 3600)
        self.app.cache.apply_retention(preview)
        self.app.cleanup_once()
        self.assertTrue(final.exists())

    def test_legacy_forever_without_completion_date_reports_preview_time(self):
        job, _ = self.installed(retain_hours=-1)
        self.app.db.update(job["id"], completed_at=None)
        self.app.db.set_setting("retain_hours", 1)
        preview = self.app.cache.preview_retention()
        entry = preview["entries"][0]
        self.assertEqual(entry["origin_basis"], "preview_time")
        self.assertAlmostEqual(entry["new_cleanup_at"], entry["retention_origin"] + 3600)
        self.assertIn("预览时间", preview["notice"])

    def test_retention_confirmation_rejects_changed_policy_or_job(self):
        job, final = self.installed()
        self.app.db.set_setting("retain_hours", 0)
        preview = self.app.cache.preview_retention()
        self.app.db.set_setting("auto_cleanup", False)
        with self.assertRaises(CacheError):
            self.app.cache.apply_retention(preview)
        self.assertEqual(self.app.db.get_job(job["id"])["retain_hours"], 24)
        preview = self.app.cache.preview_retention()
        self.app.db.update(job["id"], phase="failed")
        with self.assertRaises(CacheError):
            self.app.cache.apply_retention(preview)
        self.assertTrue(final.exists())

    def test_retention_preview_keeps_unknown_fnos_and_unverified_install(self):
        job, _ = self.installed()
        self.app.db.update(job["id"], download_backend="fnos",
            fnos_downloads={"single": {"submit_attempted": True, "phase": "pause_unknown"}})
        preview = self.app.cache.preview_retention()
        self.assertEqual(preview["candidate_count"], 0)
        self.assertIn("飞牛", preview["skipped"][0]["reason"])
        self.app.db.update(job["id"], download_backend="bdpan", installation_verified=False)
        preview = self.app.cache.preview_retention()
        self.assertEqual(preview["candidate_count"], 0)

    def test_policy_apply_disabled_or_forever_does_not_remove_files(self):
        job, final = self.installed()
        self.app.db.set_setting("retain_hours", 0)
        self.app.db.set_setting("auto_cleanup", False)
        preview = self.app.cache.preview_retention()
        self.assertFalse(preview["entries"][0]["will_cleanup_now"])
        self.app.cache.apply_retention(preview)
        self.app.cleanup_once()
        self.assertTrue(final.exists())
        self.app.db.set_setting("auto_cleanup", True)
        self.app.db.set_setting("retain_hours", -1)
        self.app.cache.apply_retention(self.app.cache.preview_retention())
        self.assertIsNone(self.app.db.get_job(job["id"])["cleanup_at"])
        self.app.cleanup_once(now=time.time() + 10**8)
        self.assertTrue(final.exists())


if __name__ == "__main__":
    unittest.main()
