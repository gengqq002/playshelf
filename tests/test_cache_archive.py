"""Archive cache ownership regressions; fake tasks and temporary files only."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import server
from cache_manager import CacheError
from test_server import FakeBaidu, FakeEngine, FILE, SHARE


class ArchiveCacheTests(unittest.TestCase):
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

    def fixture(self, phase="awaiting_package"):
        jobid = self.app.create_job({"share_url": SHARE, "share_pwd": "62b2", "file": FILE,
                                     "mode": "download"})["id"]
        directory, final, _ = self.app.job_paths(self.app.db.get_job(jobid), create=True)
        first, second = directory / "game.part01.rar", directory / "game.part02.rar"
        first.write_bytes(b"first volume")
        second.write_bytes(b"second volume")
        self.app.db.update(jobid, phase=phase, archive_files=[
            {"local_path": str(first), "temporary_path": str(directory / ".game.part01.rar.part")},
            {"local_path": str(second), "temporary_path": str(directory / ".game.part02.rar.part")}])
        return jobid, directory, final, first, second

    def relative(self, path):
        return path.relative_to(self.app.root).as_posix()

    def test_waiting_selection_allows_confirmed_cleanup_and_marks_task_invalid(self):
        jobid, directory, _, _, _ = self.fixture()
        preview = self.app.cache.preview({"paths": [jobid]})
        self.assertIn("尚未安装", " ".join(preview["warnings"]))
        result = self.app.cache.clean(preview)
        self.assertTrue(result["ok"])
        self.assertFalse(directory.exists())
        self.assertTrue(self.app.db.get_job(jobid)["cleaned_at"])

    def test_removing_any_volume_invalidates_retry_even_if_package_remains(self):
        jobid, _, final, first, second = self.fixture("failed")
        final.write_bytes(b"already extracted package")
        self.app.db.update(jobid, local_path=str(final))
        result = self.app.cache.clean(self.app.cache.preview({"paths": [self.relative(second)]}))
        self.assertTrue(result["ok"])
        self.assertTrue(first.exists())
        self.assertTrue(final.exists())
        self.assertFalse(second.exists())
        self.assertTrue(self.app.db.get_job(jobid)["cleaned_at"])
        with self.assertRaises(server.StoreError):
            self.app.action(jobid, "retry")

    def test_new_archive_work_phases_and_active_waiting_task_remain_protected(self):
        jobid, directory, _, _, _ = self.fixture()
        for phase in ("inspecting_archive", "extracting"):
            self.app.db.update(jobid, phase=phase)
            with self.subTest(phase=phase), self.assertRaises(CacheError):
                self.app.cache.preview({"paths": [jobid]})
        self.app.db.update(jobid, phase="awaiting_package")
        self.app.active_jobs.add(jobid)
        with self.assertRaises(CacheError):
            self.app.cache.preview({"paths": [jobid]})
        self.app.active_jobs.discard(jobid)
        self.app.db.update(jobid, install_attempted=True, installation_verified=False)
        with self.assertRaises(CacheError):
            self.app.cache.preview({"paths": [jobid]})
        self.assertTrue(directory.exists())

    def test_extraction_temp_and_volume_temp_are_essential(self):
        for which in ("extraction_temp", "volume_temp"):
            with self.subTest(which=which):
                jobid, directory, _, _, _ = self.fixture("failed")
                temporary = directory / "visible-test-owned.tmp"
                temporary.write_bytes(b"incomplete bytes")
                job = self.app.db.get_job(jobid)
                if which == "extraction_temp":
                    self.app.db.update(jobid, extraction_temp=str(temporary))
                else:
                    volumes = job["archive_files"]
                    volumes[1]["temporary_path"] = str(temporary)
                    self.app.db.update(jobid, archive_files=volumes)
                self.app.cache.clean(self.app.cache.preview({"paths": [self.relative(temporary)]}))
                self.assertTrue(self.app.db.get_job(jobid)["cleaned_at"])
                with self.assertRaises(server.StoreError):
                    self.app.action(jobid, "retry")

    def test_selected_package_path_can_differ_from_original_filename(self):
        jobid, directory, _, first, second = self.fixture("failed")
        selected = directory / "selected-output.pkg"
        selected.write_bytes(b"selected package")
        self.app.db.update(jobid, local_path=str(selected))
        self.app.cache.clean(self.app.cache.preview({"paths": [self.relative(selected)]}))
        self.assertTrue(first.exists())
        self.assertTrue(second.exists())
        self.assertTrue(self.app.db.get_job(jobid)["cleaned_at"])

    def test_partial_volume_cleanup_invalidates_before_later_failure(self):
        jobid, _, _, first, second = self.fixture("failed")
        preview = self.app.cache.preview({"paths": [self.relative(first), self.relative(second)]})
        original = self.app.cache._remove_item
        calls = []
        def remove(item):
            calls.append(item["path"])
            if len(calls) == 2:
                raise PermissionError("test failure")
            original(item)
        with patch.object(self.app.cache, "_remove_item", side_effect=remove):
            result = self.app.cache.clean(preview)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["removed_files"], 1)
        self.assertFalse(first.exists())
        self.assertTrue(second.exists())
        job = self.app.db.get_job(jobid)
        self.assertTrue(job["cleaned_at"])
        self.assertIn("部分清理", job["cleanup_error"])

    def test_unrelated_note_does_not_invalidate_archive_task(self):
        jobid, directory, _, first, second = self.fixture("failed")
        note = directory / "note.txt"
        note.write_text("unrelated")
        # A corrupt/out-of-scope record must never broaden this task's ownership.
        self.app.db.update(jobid, extraction_temp=str(self.base / "outside.tmp"))
        self.app.cache.clean(self.app.cache.preview({"paths": [self.relative(note)]}))
        self.assertTrue(first.exists())
        self.assertTrue(second.exists())
        self.assertIsNone(self.app.db.get_job(jobid)["cleaned_at"])

    def test_waiting_task_change_after_preview_rejects_all_deletion(self):
        jobid, _, _, first, _ = self.fixture()
        preview = self.app.cache.preview({"paths": [self.relative(first)]})
        self.app.db.update(jobid, phase="queued")
        with self.assertRaises(CacheError):
            self.app.cache.clean(preview)
        self.assertTrue(first.exists())


if __name__ == "__main__":
    unittest.main()
