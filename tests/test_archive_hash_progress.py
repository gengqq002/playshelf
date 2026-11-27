"""Archive hash passes expose real bytes without weakening reuse/CRC checks."""
from contextlib import contextmanager
import hashlib
import itertools
from pathlib import Path
import unittest
from unittest.mock import patch

import server
import test_archive_pipeline as pipeline
from test_baidu_md5 import ENCODED


class ArchiveHashProgressTests(unittest.TestCase):
    setUp = pipeline.ArchivePipelineTests.setUp
    tearDown = pipeline.ArchivePipelineTests.tearDown
    new = pipeline.ArchivePipelineTests.new
    execute_job = pipeline.ArchivePipelineTests.execute_job

    def large_volumes(self):
        for item in self.baidu.files:
            data = bytes([int(item["fs_id"]) % 251]) * (12 * 1024 * 1024 + 7)
            self.baidu.content[item["fs_id"]] = data
            item.update(size=len(data), md5=hashlib.md5(data).hexdigest())

    def obfuscated(self):
        self.baidu.files = [server.normalize_item({**item, "md5": ENCODED}) for item in self.baidu.files]

    @contextmanager
    def observe(self, on_sample=None):
        samples, original = [], self.app.db.update
        def update(job_id, **changes):
            result = original(job_id, **changes)
            if "verification" in changes:
                sample = dict(result["verification"])
                samples.append(sample)
                if on_sample:
                    on_sample(job_id, sample)
            return result
        # Real hashing remains unchanged; deterministic elapsed time allows each
        # 4 MiB sample through persistence throttling without wall-clock sleeps.
        with patch.object(self.app.db, "update", side_effect=update), \
                patch("server.time.monotonic", side_effect=itertools.count(1000).__next__):
            yield samples

    def test_new_download_hash_emits_real_bytes_before_publication(self):
        self.large_volumes()
        job_id = self.new(mode="download")
        with self.observe() as samples:
            job = self.execute_job(job_id)
        self.assertEqual(job["phase"], "ready_to_install", job["error"])
        for index in range(2):
            label = f"校验下载的第 {index + 1} / 2 卷"
            rows = [s for s in samples if s["label"] == label and s["state"] == "hashing"]
            size = self.baidu.files[index]["size"]
            self.assertEqual([s["bytes"] for s in rows], [0, 4 * 1024 ** 2, 8 * 1024 ** 2, 12 * 1024 ** 2, size])
            self.assertTrue(all(s["total_bytes"] == size for s in rows))
            self.assertEqual(rows[-1]["percent"], 100)
            self.assertTrue(all(s["operation"] == "archive_volume" for s in rows))
        self.assertEqual(len(self.baidu.download_calls), 2)
        self.assertEqual(self.engine.install_calls, [])

    def test_reuse_hash_emits_real_bytes_without_redownloading(self):
        self.large_volumes()
        job_id = self.new(mode="download")
        self.app.archives._download(job_id, 0)
        before = self.app.db.get_job(job_id)["archive_files"][0]
        with self.observe() as samples:
            self.app.archives._download(job_id, 0)
        self.assertEqual(len(self.baidu.download_calls), 1)
        self.assertEqual(len(self.baidu.transfer_calls), 1)
        rows = [s for s in samples if s["state"] == "hashing"]
        self.assertEqual(rows[0]["bytes"], 0)
        self.assertTrue(any(0 < s["percent"] < 100 for s in rows))
        self.assertEqual(rows[-1]["bytes"], before["size"])
        self.assertTrue(all(s["label"] == "复核第 1 / 2 卷" for s in rows))
        self.assertEqual(server.file_identity(Path(before["local_path"])), before["file_identity"])

    def test_crc_success_rechecks_every_volume_before_extracting(self):
        self.large_volumes()
        self.obfuscated()
        job_id = self.new(mode="download")
        with self.observe() as samples:
            job = self.execute_job(job_id)
        self.assertEqual(job["phase"], "ready_to_install", job["error"])
        self.assertEqual(len(self.extractor.verify_calls), 1)
        for index in range(2):
            rows = [s for s in samples if s["label"].startswith(f"CRC 后复核第 {index + 1} / 2 卷")]
            self.assertEqual(rows[-1]["state"], "completed")
            if self.app._hash_cache_supported:
                self.assertTrue(rows[-1]["reused"])
                self.assertIsNone(rows[-1]["bytes"])
                self.assertFalse(any(s["state"] == "hashing" for s in rows))
            else:
                self.assertTrue(any(0 < s["percent"] < 100 for s in rows))
                self.assertEqual(rows[-1]["bytes"], self.baidu.files[index]["size"])
        self.assertTrue(all(v["verified"] for v in job["archive_files"]))
        self.assertEqual(len(self.extractor.extract_calls), 1)

    def test_crc_does_not_replace_post_crc_digest_comparison(self):
        self.obfuscated()
        job_id = self.new()
        def change():
            volume = self.app.db.get_job(job_id)["archive_files"][0]
            Path(volume["local_path"]).write_bytes(b"x" * volume["size"])
        self.extractor.on_verify = change
        with self.observe() as samples:
            job = self.execute_job(job_id)
        self.assertEqual(job["phase"], "failed")
        self.assertIn("分卷校验失败", job["error"])
        self.assertEqual(job["verification"]["state"], "failed")
        self.assertTrue(any(s["label"].startswith("CRC 后复核") for s in samples))
        self.assertFalse(any(v["verified"] for v in job["archive_files"]))
        self.assertEqual(self.extractor.extract_calls, [])
        self.assertEqual(self.engine.install_calls, [])

    def test_download_digest_mismatch_marks_completed_read_as_failed_validation(self):
        self.baidu.files[0]["md5"] = "0" * 32
        job = self.execute_job(self.new())
        self.assertEqual(job["phase"], "failed")
        self.assertIn("大小或 MD5 校验失败", job["error"])
        self.assertEqual(job["verification"]["state"], "failed")
        self.assertEqual(job["verification"]["percent"], 100)
        self.assertFalse(job["archive_files"][0].get("download_complete"))
        self.assertEqual(self.extractor.extract_calls, [])
        self.assertEqual(self.engine.install_calls, [])

    def cancel_on_hash(self, prefix, stop=False):
        def observe(job_id, sample):
            if sample["label"].startswith(prefix) and sample["state"] == "hashing" and sample["bytes"] > 0:
                if stop:
                    self.app.stop_event.set()
                else:
                    self.app.action(job_id, "cancel")
        return observe

    def test_cancel_new_volume_hash_retains_owned_partial_without_publishing(self):
        self.large_volumes()
        job_id = self.new()
        with self.observe(self.cancel_on_hash("校验下载的")) as samples:
            job = self.execute_job(job_id)
        volume = job["archive_files"][0]
        self.assertEqual(job["phase"], "cancelled")
        self.assertFalse(volume.get("download_complete"))
        self.assertFalse(Path(volume["local_path"]).exists())
        self.assertTrue(Path(volume["temporary_path"]).is_file())
        self.assertEqual(samples[-1]["state"], "cancelled")
        self.assertLess(samples[-1]["percent"], 100)
        self.assertEqual(self.engine.install_calls, [])

    def test_cancel_reuse_hash_retains_previously_completed_volume(self):
        self.large_volumes()
        job_id = self.new()
        self.app.archives._download(job_id, 0)
        first = self.app.db.get_job(job_id)["archive_files"][0]
        with self.observe(self.cancel_on_hash("复核第")) as samples:
            job = self.execute_job(job_id)
        self.assertEqual(job["phase"], "cancelled")
        self.assertEqual(len(self.baidu.download_calls), 1)
        self.assertEqual(server.file_identity(Path(first["local_path"])), first["file_identity"])
        self.assertTrue(job["archive_files"][0]["download_complete"])
        self.assertEqual(samples[-1]["state"], "cancelled")
        self.assertEqual(self.extractor.extract_calls, [])

    def test_shutdown_during_reuse_hash_is_interrupted_not_failed(self):
        self.large_volumes()
        job_id = self.new()
        self.app.archives._download(job_id, 0)
        with self.observe(self.cancel_on_hash("复核第", stop=True)) as samples:
            job = self.execute_job(job_id)
        self.assertEqual(job["phase"], "interrupted")
        self.assertEqual(samples[-1]["state"], "interrupted")
        self.assertEqual(len(self.baidu.download_calls), 1)
        self.assertTrue(Path(job["archive_files"][0]["local_path"]).is_file())

    def test_cancel_post_crc_hash_never_marks_unverified_volumes_verified(self):
        self.large_volumes()
        self.obfuscated()
        job_id = self.new()
        # A changed timestamp invalidates a live proof and forces the cancellable
        # full read; unchanged volumes no longer need this redundant disk pass.
        def touch():
            volume = self.app.db.get_job(job_id)["archive_files"][0]
            path = Path(volume["local_path"])
            import os
            before = path.stat()
            os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns + 1_000_000_000))
        self.extractor.on_verify = touch
        with self.observe(self.cancel_on_hash("CRC 后复核")) as samples:
            job = self.execute_job(job_id)
        self.assertEqual(job["phase"], "cancelled")
        self.assertTrue(all(v["download_complete"] and not v["verified"] for v in job["archive_files"]))
        self.assertEqual(samples[-1]["state"], "cancelled")
        self.assertEqual(self.extractor.extract_calls, [])
        self.assertEqual(self.engine.install_calls, [])

    def test_ready_archive_install_hashes_package_once_and_before_install(self):
        job_id = self.new(mode="download")
        self.assertEqual(self.execute_job(job_id)["phase"], "ready_to_install")
        self.app.action(job_id, "install")
        original = self.app._hash_file
        calls = []
        def read(identity, path, operation="reuse_package", label=""):
            self.assertEqual(self.engine.install_calls, [])
            calls.append((Path(path), operation))
            return original(identity, path, operation, label)
        with patch.object(self.app, "_hash_file", side_effect=read):
            job = self.execute_job(job_id)
        self.assertEqual(job["phase"], "completed", job["error"])
        self.assertEqual(calls, [(Path(job["local_path"]), "preinstall_package")])
        self.assertEqual(len(self.baidu.download_calls), 2)
        self.assertEqual(len(self.extractor.extract_calls), 1)
        self.assertEqual(len(self.engine.install_calls), 1)

    def test_ready_download_only_archive_still_verifies_package_contents(self):
        job_id = self.new(mode="download")
        job = self.execute_job(job_id)
        target = Path(job["local_path"])
        target.write_bytes(b"x" * target.stat().st_size)
        with patch.object(self.app, "_hash_file", wraps=self.app._hash_file) as read:
            job = self.execute_job(job_id)
        self.assertEqual(job["phase"], "failed")
        self.assertIn("本地文件与任务校验记录不符", job["error"])
        self.assertEqual(read.call_count, 1)
        self.assertEqual(self.engine.install_calls, [])

    def test_reuse_without_job_id_preserves_cleanup_hash_and_does_not_publish_progress(self):
        job_id = self.new(mode="download")
        self.app.archives._download(job_id, 0)
        job = self.app.db.get_job(job_id)
        volume = job["archive_files"][0]
        with patch.object(self.app, "_hash_file", side_effect=AssertionError("Cleanup must not alter task progress")), \
                patch("server.file_hashes", wraps=server.file_hashes) as read:
            self.assertTrue(self.app.archives._reuse_volume(volume, Path(volume["local_path"])))
        self.assertEqual(read.call_count, 1)
        self.assertEqual(self.app.db.get_job(job_id)["verification"], job["verification"])


if __name__ == "__main__":
    unittest.main()
