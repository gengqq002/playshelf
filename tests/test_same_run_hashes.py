"""Reuse live content proofs without trusting a previous run or changed bytes."""
import os
from pathlib import Path
import unittest
from unittest.mock import patch

import server
import test_server as regular
import test_archive_pipeline as archives
from test_baidu_md5 import ENCODED


class PackageProofTests(unittest.TestCase):
    setUp = regular.StoreCase.setUp
    tearDown = regular.StoreCase.tearDown
    new_job = regular.StoreCase.new_job

    def test_fresh_download_install_avoids_only_the_second_full_read(self):
        job_id = self.new_job()
        with patch.object(server, "file_hashes", wraps=server.file_hashes) as read:
            self.app.run_job(job_id)
        job = self.app.db.get_job(job_id)
        self.assertEqual(job["phase"], "completed", job["error"])
        self.assertEqual(read.call_count, 1 if self.app._hash_cache_supported else 2)
        self.assertEqual(len(self.engine.install_calls), 1)
        self.assertTrue(job["installation_verified"])
        self.assertIsNone(self.app._hash_proofs(job_id))
        self.assertNotIn("same_run_unchanged", str({k: v for k, v in job.items() if k != "verification"}))

    def test_platform_without_reliable_change_time_remains_conservative(self):
        self.app._hash_cache_supported = False
        job_id = self.new_job()
        with patch.object(server, "file_hashes", wraps=server.file_hashes) as read:
            self.app.run_job(job_id)
        self.assertEqual(self.app.db.get_job(job_id)["phase"], "completed")
        self.assertEqual(read.call_count, 2)

    def test_waiting_console_cannot_submit_a_changed_file(self):
        job_id = self.new_job()
        original = self.engine.preflight
        def change(*args):
            job = self.app.db.get_job(job_id)
            path = Path(job["local_path"])
            before = path.stat()
            path.write_bytes(b"!" * before.st_size)
            os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns + 1_000_000_000))
            return original(*args)
        with patch.object(self.engine, "preflight", side_effect=change):
            self.app.run_job(job_id)
        job = self.app.db.get_job(job_id)
        self.assertEqual(job["phase"], "failed")
        self.assertIn("等待安装期间", job["error"])
        self.assertFalse(job.get("install_attempted"))
        self.assertEqual(self.engine.install_calls, [])

    @unittest.skipUnless(os.name == "posix", "POSIX change time is required for live proof reuse")
    def test_mutation_between_hash_and_publish_does_not_rebind_old_digests(self):
        job_id = self.new_job()
        original = self.app._hash_file
        def change(identity, path, *args, **kwargs):
            result = original(identity, path, *args, **kwargs)
            before = Path(path).stat()
            Path(path).write_bytes(b"!" * before.st_size)
            os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
            return result
        with patch.object(self.app, "_hash_file", side_effect=change):
            self.app.run_job(job_id)
        job = self.app.db.get_job(job_id)
        self.assertEqual(job["phase"], "failed")
        self.assertIn("安装包发生变化", job["error"])
        self.assertFalse(job["download_verified"])
        self.assertEqual(self.engine.install_calls, [])
        _, final, temporary = self.app.job_paths(job)
        self.assertFalse(final.exists())
        self.assertTrue(temporary.exists())


class ArchiveProofTests(unittest.TestCase):
    setUp = archives.ArchivePipelineTests.setUp
    tearDown = archives.ArchivePipelineTests.tearDown
    new = archives.ArchivePipelineTests.new
    execute_job = archives.ArchivePipelineTests.execute_job
    restart = archives.ArchivePipelineTests.restart

    def streamed_output_proof(self):
        original = self.extractor.extract
        def extract(entry, candidate, target, **kwargs):
            result = original(entry, candidate, target, **kwargs)
            return {**result, "file_signature": server.file_signature(target)}
        return patch.object(self.extractor, "extract", side_effect=extract)

    def obfuscated(self):
        self.baidu.files = [server.normalize_item({**item, "md5": ENCODED}) for item in self.baidu.files]

    def test_complete_test_retained_but_unchanged_volumes_and_streamed_package_are_not_reread(self):
        self.obfuscated()
        job_id = self.new()
        with self.streamed_output_proof(), patch.object(server, "file_hashes", wraps=server.file_hashes) as read:
            job = self.execute_job(job_id)
        self.assertEqual(job["phase"], "completed", job["error"])
        self.assertEqual(read.call_count, 2 if self.app._hash_cache_supported else 5)
        self.assertEqual(len(self.extractor.verify_calls), 1)
        self.assertEqual(len(self.extractor.extract_calls), 1)
        self.assertEqual(len(self.engine.install_calls), 1)
        self.assertTrue(job["installation_verified"])
        if self.app._hash_cache_supported:
            self.assertTrue(job["verification"]["reused"])
            self.assertIsNone(job["verification"]["bytes"])
            self.assertIsNone(job["verification"]["percent"])

    def test_extractor_without_live_output_proof_keeps_the_package_hash_pass(self):
        job_id = self.new()
        with patch.object(server, "file_hashes", wraps=server.file_hashes) as read:
            job = self.execute_job(job_id)
        self.assertEqual(job["phase"], "completed", job["error"])
        self.assertEqual(read.call_count, 3)

    def test_retry_and_restart_do_not_trust_a_previous_streamed_output_proof(self):
        job_id = self.new(mode="download")
        with self.streamed_output_proof():
            job = self.execute_job(job_id)
        self.assertEqual(job["phase"], "ready_to_install")
        self.restart()
        self.app.action(job_id, "install")
        with patch.object(server, "file_hashes", wraps=server.file_hashes) as read:
            job = self.execute_job(job_id)
        self.assertEqual(job["phase"], "completed", job["error"])
        self.assertEqual(read.call_count, 1)
        self.assertEqual(len(self.baidu.download_calls), 2)

    def test_changed_output_after_stream_hash_is_rejected_before_publication(self):
        job_id = self.new()
        original = self.extractor.extract
        def change(entry, candidate, target, **kwargs):
            result = original(entry, candidate, target, **kwargs)
            signature = server.file_signature(target)
            info = Path(target).stat()
            Path(target).write_bytes(b"!" * info.st_size)
            os.utime(target, ns=(info.st_atime_ns, info.st_mtime_ns + 1_000_000_000))
            return {**result, "file_signature": signature}
        with patch.object(self.extractor, "extract", side_effect=change):
            job = self.execute_job(job_id)
        self.assertEqual(job["phase"], "failed")
        self.assertFalse(job["download_verified"])
        self.assertIn("校验后文件发生变化", job["error"])
        self.assertEqual(self.engine.install_calls, [])

    @unittest.skipUnless(os.name == "posix", "POSIX ctime must detect a restored mtime")
    def test_same_size_corruption_with_restored_mtime_invalidates_volume_proof(self):
        self.obfuscated()
        job_id = self.new()
        def change():
            volume = self.app.db.get_job(job_id)["archive_files"][0]
            path = Path(volume["local_path"])
            info = path.stat()
            path.write_bytes(b"!" * info.st_size)
            os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns))
        self.extractor.on_verify = change
        with patch.object(server, "file_hashes", wraps=server.file_hashes) as read:
            job = self.execute_job(job_id)
        self.assertEqual(job["phase"], "failed")
        self.assertEqual(read.call_count, 3)
        self.assertFalse(any(v["verified"] for v in job["archive_files"]))
        self.assertEqual(self.extractor.extract_calls, [])
        self.assertEqual(self.engine.install_calls, [])

    @unittest.skipUnless(os.name == "posix", "POSIX proof reuse path")
    def test_cancellation_at_cached_comparison_does_not_mark_volumes_verified(self):
        self.obfuscated()
        job_id = self.new()
        original = self.app.db.update
        def cancel(identity, **changes):
            result = original(identity, **changes)
            if changes.get("verification", {}).get("reused"):
                self.app.cancel_events[job_id].set()
            return result
        with patch.object(self.app.db, "update", side_effect=cancel):
            job = self.execute_job(job_id)
        self.assertEqual(job["phase"], "cancelled")
        self.assertFalse(any(v["verified"] for v in job["archive_files"]))
        self.assertEqual(self.extractor.extract_calls, [])
        self.assertEqual(self.engine.install_calls, [])


if __name__ == "__main__":
    unittest.main()
