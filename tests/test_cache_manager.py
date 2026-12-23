import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import server
from cache_manager import CacheError
from test_server import FakeBaidu, FakeEngine, FILE, SHARE


class CacheTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        (self.base / "downloads").mkdir()
        self.app = server.create_app(server.Config(ps5_addr="192.168.1.100", data_dir=self.base / "state", download_root=self.base / "downloads",
                                                   cloud_timeout=0, poll_interval=0, console_timeout=0, install_timeout=0),
                                     FakeBaidu(), FakeEngine())

    def tearDown(self):
        self.app.close()
        self.app.db.conn.close()
        self.temp.cleanup()

    def job(self, mode="download"):
        return self.app.create_job({"share_url": SHARE, "share_pwd": "62b2", "file": FILE, "mode": mode})["id"]

    def fixture(self):
        folder = self.app.root / "manual-fixture"
        folder.mkdir()
        (folder / "demo.pkg").write_bytes(b"owned test only")
        return folder

    def test_preview_then_clean_is_exact_and_single_use(self):
        folder = self.fixture()
        outside = self.base / "keep.txt"
        outside.write_text("keep")
        p = self.app.cache.preview({"paths": [folder.name]})
        self.assertTrue(folder.exists())
        self.assertEqual(p["total_bytes"], 15)
        result = self.app.cache.clean(p)
        self.assertEqual(result["removed_files"], 1)
        self.assertFalse(folder.exists())
        self.assertTrue(outside.exists())
        with self.assertRaises(CacheError):
            self.app.cache.clean(p)

    def test_changed_and_replaced_files_fail_before_any_delete(self):
        folder = self.fixture()
        p = self.app.cache.preview({"paths": [folder.name]})
        (folder / "demo.pkg").write_bytes(b"changed")
        with self.assertRaises(CacheError):
            self.app.cache.clean(p)
        self.assertTrue((folder / "demo.pkg").exists())

    def test_cleaned_job_is_hidden_only_when_its_own_metadata_remains(self):
        self.app.change_settings({"download_subdir": "games"})
        jobid = self.job(mode="download_install")
        job = self.app.db.get_job(jobid)
        directory, final, _ = self.app.job_paths(job, create=True)
        self.app.db.update(jobid, phase="completed", cleaned_at="2026-03-01T00:00:00Z")
        marker = directory / ".owner"
        self.assertEqual(self.app.cache.list("games")["entries"], [])
        self.assertEqual(self.app.cache.list("")["entries"][0]["name"], "games")
        (directory / "volumes").mkdir()
        self.assertEqual(self.app.cache.list("games")["cleaned_directories"], 1)
        self.assertTrue(marker.is_file())
        for remaining in [final, directory / "volumes" / ".partial.rar", directory / "notes.txt"]:
            with self.subTest(remaining=remaining.name):
                remaining.write_bytes(b"")
                self.assertEqual(self.app.cache.list("games")["entries"][0]["name"], jobid)
                remaining.unlink()
        marker.write_text("x" * len(job["owner"]))
        self.assertEqual(self.app.cache.list("games")["entries"][0]["name"], jobid)
        marker.write_text(job["owner"])
        self.app.db.update(jobid, phase="failed")
        self.assertEqual(self.app.cache.list("games")["entries"][0]["name"], jobid)

    def test_protected_roots_and_traversal(self):
        for value in ("", "/tmp", "../state", ".engine-staging", "x/../y", "x\\y", ".ps5-store-storage-id"):
            with self.subTest(value=value), self.assertRaises(CacheError):
                self.app.cache.preview({"paths": [value]})

    def test_queued_active_and_uncertain_install_protected(self):
        jobid = self.job()
        job = self.app.db.get_job(jobid)
        self.app.job_paths(job, create=True)
        for changes in ({"phase": "queued"}, {"phase": "failed", "install_attempted": True}):
            self.app.db.update(jobid, **changes)
            with self.assertRaises(CacheError):
                self.app.cache.preview({"paths": [jobid]})
        self.app.db.update(jobid, phase="cancelled", install_attempted=False)
        self.app.active_jobs.add(jobid)
        with self.assertRaises(CacheError):
            self.app.cache.preview({"paths": [jobid]})

    def test_job_cleanup_preserves_history_disables_reuse(self):
        jobid = self.job()
        self.app.run_job(jobid)
        preview = self.app.cache.preview({"paths": [jobid]})
        self.assertIn("尚未安装", " ".join(preview["warnings"]))
        self.app.cache.clean(preview)
        self.assertTrue(self.app.db.get_job(jobid)["cleaned_at"])
        with self.assertRaises(server.StoreError):
            self.app.action(jobid, "install")

    def skipped_base_files(self, receipts=None):
        jobid, directory, final, temporary = self.failed_job_files(with_temporary=True)
        self.app.db.update(jobid, phase="skipped", component_role="base", download_skipped=True,
                           installation_verified=True, download_verified=False, download_backend="fnos",
                           installation={"state": "existing_verified", "reused": True, "verdict": "reused"},
                           fnos_downloads=receipts or {})
        return jobid, directory, final, temporary

    def test_skipped_base_preview_explains_residual_cleanup_and_preserves_history(self):
        jobid, directory, final, temporary = self.skipped_base_files({
            "first": {"submit_attempted": True, "phase": "handed_off"},
            "second": {"submit_attempted": True, "phase": "paused", "pause_confirmed": True}})
        before = self.app.db.get_job(jobid)
        preview = self.app.cache.preview({"paths": [jobid]})
        warnings = " ".join(preview["warnings"])
        self.assertIn("已复用本体", warnings)
        self.assertIn("残余缓存", warnings)
        self.assertIn("保留任务记录", warnings)
        self.assertNotIn("尚未安装成功", warnings)
        self.assertNotIn("需要新建下载任务", warnings)
        self.assertTrue(self.app.cache.clean(preview)["ok"])
        self.assertFalse(directory.exists())
        self.assertFalse(final.exists())
        self.assertFalse(temporary.exists())
        after = self.app.db.get_job(jobid)
        self.assertEqual(after["phase"], "skipped")
        self.assertEqual(after["installation"], before["installation"])
        self.assertTrue(after["installation_verified"])
        self.assertTrue(after["download_skipped"])
        self.assertFalse(after["download_verified"])
        self.assertTrue(after["cleaned_at"])
        self.assertIsNone(after["cleanup_at"])

    def test_skipped_base_unconfirmed_remote_writes_block_manual_cleanup(self):
        jobid, directory, final, temporary = self.skipped_base_files()
        for remote_phase in ("downloading", "pause_unknown", "paused", "stopped", "failed"):
            self.app.db.update(jobid, fnos_downloads={
                "single": {"submit_attempted": True, "phase": remote_phase, "pause_confirmed": False}})
            with self.subTest(remote_phase=remote_phase):
                with self.assertRaisesRegex(CacheError, "尚未确认停写"):
                    self.app.cache.preview({"paths": [jobid]})
                item = next(item for item in self.app.cache.list()["entries"] if item["job_id"] == jobid)
                self.assertFalse(item["can_delete"])
                self.assertTrue(final.exists())
                self.assertTrue(temporary.exists())
        self.assertTrue(directory.exists())
        self.assertIsNone(self.app.db.get_job(jobid)["cleaned_at"])

    def test_skipped_base_remote_stop_is_rechecked_at_confirm_time(self):
        jobid, directory, final, temporary = self.skipped_base_files({
            "single": {"submit_attempted": True, "phase": "paused", "pause_confirmed": True}})
        preview = self.app.cache.preview({"paths": [jobid]})
        changed = self.app.db.get_job(jobid)
        changed["fnos_downloads"]["single"]["pause_confirmed"] = False
        # Keep updated_at constant to ensure the final remote-state guard itself
        # prevents deletion, independently of the preview revision check.
        self.app.db.save_job(changed)
        with self.assertRaisesRegex(CacheError, "尚未确认停写"):
            self.app.cache.clean(preview)
        self.assertTrue(directory.exists())
        self.assertTrue(final.exists())
        self.assertTrue(temporary.exists())

    def test_mixed_skipped_and_failed_cleanup_keeps_both_explanations(self):
        skipped, _, _, _ = self.skipped_base_files()
        failed, _, _, _ = self.failed_job_files()
        preview = self.app.cache.preview({"paths": [skipped, failed]})
        warnings = " ".join(preview["warnings"])
        self.assertIn("已复用本体", warnings)
        self.assertIn("尚未安装成功", warnings)
        self.assertEqual(self.app.db.get_job(failed)["phase"], "failed")

    def failed_job_files(self, with_package=True, with_temporary=False):
        jobid = self.job()
        job = self.app.db.get_job(jobid)
        directory, final, temporary = self.app.job_paths(job, create=True)
        if with_package:
            final.write_bytes(b"partial unverified package")
        if with_temporary:
            temporary.write_bytes(b"partial download")
        self.app.db.update(jobid, phase="failed")
        return jobid, directory, final, temporary

    def fail_nth_removal(self, number):
        original = self.app.cache._remove_item
        calls = []

        def remove(item):
            calls.append(item["path"])
            if len(calls) == number:
                raise PermissionError("simulated second-object deletion failure")
            original(item)

        return patch.object(self.app.cache, "_remove_item", side_effect=remove)

    def test_second_object_failure_immediately_disables_first_job_retry(self):
        jobid, directory, final, _ = self.failed_job_files()
        other = self.fixture()
        preview = self.app.cache.preview({"paths": [jobid, other.name]})
        with self.fail_nth_removal(2):
            result = self.app.cache.clean(preview)
        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["removed_files"], 1)
        self.assertEqual(result["removed_bytes"], len(b"partial unverified package"))
        self.assertTrue(result["requires_refresh"])
        self.assertFalse(final.exists())
        self.assertTrue(directory.exists())
        self.assertTrue((other / "demo.pkg").exists())
        job = self.app.db.get_job(jobid)
        self.assertTrue(job["cleaned_at"])
        self.assertIn("部分清理", job["cleanup_error"])
        self.assertFalse(job["download_verified"])
        with self.assertRaises(server.StoreError):
            self.app.action(jobid, "retry")
        with self.assertRaises(CacheError):
            self.app.cache.clean(preview)

    def test_first_removal_failure_marks_no_job_cleaned(self):
        jobid, _, final, _ = self.failed_job_files()
        preview = self.app.cache.preview({"paths": [jobid]})
        with self.fail_nth_removal(1):
            result = self.app.cache.clean(preview)
        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["removed_files"], 0)
        self.assertEqual(result["removed_directories"], 0)
        self.assertTrue(final.exists())
        self.assertIsNone(self.app.db.get_job(jobid)["cleaned_at"])
        self.assertIsNone(self.app.db.get_job(jobid)["cleanup_error"])

    def test_partial_temporary_or_owner_removal_disables_retry(self):
        for with_temporary in (True, False):
            with self.subTest(with_temporary=with_temporary):
                jobid, directory, _, temporary = self.failed_job_files(
                    with_package=False, with_temporary=with_temporary)
                preview = self.app.cache.preview({"paths": [jobid]})
                with self.fail_nth_removal(2):
                    result = self.app.cache.clean(preview)
                self.assertEqual(result["status"], "partial")
                self.assertEqual(result["removed_files"], 1)
                self.assertTrue(directory.exists())
                self.assertFalse(temporary.exists() if with_temporary else (directory / ".owner").exists())
                self.assertTrue(self.app.db.get_job(jobid)["cleaned_at"])
                with self.assertRaises(server.StoreError):
                    self.app.action(jobid, "retry")

    def test_removing_incidental_file_does_not_invalidate_download(self):
        jobid, directory, final, _ = self.failed_job_files()
        note = directory / "note.txt"
        note.write_text("unrelated note")
        preview = self.app.cache.preview({"paths": [f"{jobid}/note.txt"]})
        result = self.app.cache.clean(preview)
        self.assertTrue(result["ok"])
        self.assertFalse(note.exists())
        self.assertTrue(final.exists())
        self.assertIsNone(self.app.db.get_job(jobid)["cleaned_at"])

    def test_finishing_partial_cleanup_clears_error_without_restoring_retry(self):
        jobid, directory, _, _ = self.failed_job_files()
        preview = self.app.cache.preview({"paths": [jobid]})
        with self.fail_nth_removal(2):
            self.app.cache.clean(preview)
        cleaned_at = self.app.db.get_job(jobid)["cleaned_at"]
        result = self.app.cache.clean(self.app.cache.preview({"paths": [jobid]}))
        self.assertTrue(result["ok"])
        self.assertFalse(directory.exists())
        job = self.app.db.get_job(jobid)
        self.assertEqual(job["cleaned_at"], cleaned_at)
        self.assertIsNone(job["cleanup_error"])
        with self.assertRaises(server.StoreError):
            self.app.action(jobid, "retry")

    def test_restart_preview_does_not_survive(self):
        folder = self.fixture()
        p = self.app.cache.preview({"paths": [folder.name]})
        self.app.cache.previews.clear()
        with self.assertRaises(CacheError):
            self.app.cache.clean(p)

    def test_subdir_is_pinned_per_job_and_retention_switch(self):
        old = self.job()
        self.app.change_settings({"download_subdir": "new-cache/packages", "auto_cleanup": False})
        self.app.db.update(old, phase="cancelled")
        new = self.job(mode="download_install")
        self.app.run_job(new)
        oldjob = self.app.db.get_job(old)
        newjob = self.app.db.get_job(new)
        self.assertEqual(oldjob["download_subdir"], "")
        _, target, _ = self.app.job_paths(newjob)
        self.assertEqual(target.parent.parent, self.app.root / "new-cache/packages")
        self.app.db.update(new, cleanup_at=0)
        self.app.cleanup_once()
        self.assertTrue(target.exists())
        self.app.change_settings({"auto_cleanup": True})
        self.app.cleanup_once()
        self.assertFalse(target.exists())

    def test_symlink_and_hardlink_are_not_removed(self):
        folder = self.fixture()
        try:
            os.symlink(self.base / "state", folder / "escape", target_is_directory=True)
        except OSError:
            pass
        else:
            with self.assertRaises(CacheError):
                self.app.cache.preview({"paths": [folder.name]})
            (folder / "escape").unlink()
        os.link(folder / "demo.pkg", folder / "linked.pkg")
        with self.assertRaises(CacheError):
            self.app.cache.preview({"paths": [folder.name]})


if __name__ == "__main__":
    unittest.main()
