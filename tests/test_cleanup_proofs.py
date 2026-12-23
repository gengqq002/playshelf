"""Completed-file cleanup may reuse identity-bound hashes, never install evidence."""
import os
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

import server
import test_cleanup_scheduler as scheduler


class CleanupProofTests(unittest.TestCase):
    tearDown = scheduler.CleanupTests.tearDown
    new = scheduler.CleanupTests.new
    installed = scheduler.CleanupTests.installed
    archive = scheduler.CleanupTests.archive

    def setUp(self):
        scheduler.CleanupTests.setUp(self)
        # Exercise the Linux production branch on other test hosts as well.
        self.app._hash_cache_supported = True

    def assert_cleaned(self, job, directory):
        current = self.app.db.get_job(job["id"])
        self.assertEqual(current["phase"], "completed")
        self.assertEqual(current["installation"], job["installation"])
        self.assertTrue(current["cleaned_at"])
        self.assertIsNone(current["cleanup_error"])
        self.assertFalse(directory.exists())

    def test_completed_package_cleanup_reuses_live_proof_after_restart(self):
        job, final = self.installed()
        self.assertTrue(job.get("cleanup_file_proofs"))
        self.app.db.update(job["id"], cleanup_at=0)
        self.app.close()
        self.app.db.conn.close()
        self.app = server.create_app(self.config, self.baidu, self.engine)
        self.app._hash_cache_supported = True
        with patch("server.file_hashes", side_effect=AssertionError("repeated cleanup read")):
            self.app.cleanup_once()
        self.assert_cleaned(job, final.parent)

    def test_archive_cleanup_reuses_proofs_for_package_and_every_volume(self):
        job = self.archive()
        paths = [job["local_path"]] + [item["local_path"] for item in job["archive_files"]]
        self.assertTrue(all(self.app._hash_path(path) in job["cleanup_file_proofs"] for path in paths))
        with patch("server.file_hashes", side_effect=AssertionError("repeated archive cleanup read")):
            self.app.cleanup_once()
        self.assert_cleaned(job, Path(job["local_path"]).parent)

    def test_old_records_keep_full_content_check(self):
        job, final = self.installed()
        self.app.db.update(job["id"], cleanup_at=0, cleanup_file_proofs={})
        with patch("server.file_hashes", wraps=server.file_hashes) as read:
            self.app.cleanup_once()
        self.assertEqual(read.call_count, 1)
        self.assert_cleaned(job, final.parent)

    def test_absent_optional_proofs_fall_back_to_content_check(self):
        job, final = self.installed()
        self.app.db.update(job["id"], cleanup_at=0, cleanup_file_proofs=None)
        with patch("server.file_hashes", wraps=server.file_hashes) as read:
            self.app.cleanup_once()
        self.assertEqual(read.call_count, 1)
        self.assert_cleaned(job, final.parent)

    def test_changed_same_size_bytes_are_checked_and_preserved(self):
        job, final = self.installed()
        previous = final.stat()
        final.write_bytes(b"!" * previous.st_size)
        os.utime(final, ns=(previous.st_atime_ns, previous.st_mtime_ns + 1000000000))
        self.app.db.update(job["id"], cleanup_at=0)
        with patch("server.file_hashes", wraps=server.file_hashes) as read:
            self.app.cleanup_once()
        self.assertEqual(read.call_count, 1)
        current = self.app.db.get_job(job["id"])
        self.assertIsNone(current["cleaned_at"])
        self.assertTrue(current["cleanup_error"])
        self.assertTrue(final.exists())

    @unittest.skipUnless(os.name == "posix", "POSIX ctime detects changes with restored mtime")
    def test_restoring_mtime_cannot_reuse_proof_after_content_changes(self):
        job, final = self.installed()
        previous = final.stat()
        final.write_bytes(b"!" * previous.st_size)
        os.utime(final, ns=(previous.st_atime_ns, previous.st_mtime_ns))
        self.app.db.update(job["id"], cleanup_at=0)
        self.app.cleanup_once()
        self.assertTrue(final.exists())
        self.assertIsNone(self.app.db.get_job(job["id"])["cleaned_at"])

    def test_identity_proof_does_not_override_expected_job_digest(self):
        job, final = self.installed()
        self.app.db.update(job["id"], cleanup_at=0, sha256="0" * 64)
        with patch("server.file_hashes", wraps=server.file_hashes) as read:
            self.app.cleanup_once()
        self.assertEqual(read.call_count, 1)
        self.assertTrue(final.exists())
        self.assertIsNone(self.app.db.get_job(job["id"])["cleaned_at"])

    def test_unchanged_proof_still_requires_task_owner_marker(self):
        job, final = self.installed()
        (final.parent / ".owner").write_text("another-owner")
        self.app.db.update(job["id"], cleanup_at=0)
        self.app.cleanup_once()
        self.assertTrue(final.exists())
        self.assertIsNone(self.app.db.get_job(job["id"])["cleaned_at"])

    def test_running_cleanup_worker_keeps_job_worker_free(self):
        worker = Mock()
        worker.is_alive.return_value = True
        job_id = self.new(retain_hours=0)
        with patch.object(self.app, "cleanup_worker", worker), \
             patch.object(self.app, "cleanup_once", side_effect=AssertionError("job worker ran cleanup")):
            self.app.run_job(job_id)
        job = self.app.db.get_job(job_id)
        self.assertEqual(job["phase"], "completed", job.get("error"))
        self.assertTrue(self.app.cleanup_wake.is_set())
        self.app.cleanup_once()
        self.assert_cleaned(job, Path(job["local_path"]).parent)


if __name__ == "__main__":
    unittest.main()
