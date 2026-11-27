"""Baidu digest representation compatibility; no network or account access."""
import unittest
from pathlib import Path
from unittest.mock import patch

import server
from archive_support import ArchiveError, ArchiveCancelled
import test_archive_pipeline as pipeline_tests


ENCODED = "5c0072772qd98621aad0f21dd3aceb04"
DECODED = "a3724bce5d2337105a0726ebabf3b77a"


class BaiduDigestTests(unittest.TestCase):
    def test_observed_encoded_digest_and_existing_plain_hex(self):
        self.assertEqual(server.normalize_baidu_md5(ENCODED), DECODED)
        self.assertEqual(server.normalize_baidu_md5(ENCODED.upper()), DECODED)
        for digest in (DECODED, DECODED.upper(), "d41d8cd98f00b204e9800998ecf8427e"):
            self.assertEqual(server.normalize_baidu_md5(digest), digest.lower())

    def test_unrecognized_encoding_remains_unverifiable(self):
        malformed = [None, 1, b"f" * 32, "", " " + ENCODED, ENCODED + "\n", ENCODED[:-1],
                     ENCODED + "0", ENCODED[:9] + "w" + ENCODED[10:],
                     "q" + ENCODED[1:], ENCODED[:8] + "q2" + ENCODED[10:],
                     "５" + ENCODED[1:]]
        for value in malformed:
            with self.subTest(value=value):
                self.assertEqual(server.normalize_baidu_md5(value), "")

    def test_cloud_adapter_normalizes_only_metadata_representation(self):
        raw = {"fs_id": 541918916660547, "server_filename": "sample.rar", "path": "/stage/sample.rar",
               "size": 246105567, "isdir": False, "md5": ENCODED}
        client = server.BaiduClient()
        with patch.object(client, "call", return_value=[raw]) as call:
            item = client.cloud_files("/stage")[0]
        call.assert_called_once_with(["ls", "/stage"])
        self.assertEqual(item["md5"], DECODED)
        self.assertEqual(item["md5_encoding"], "baidu_obfuscated")
        self.assertEqual(item["md5_raw"], ENCODED)
        self.assertEqual(item["fs_id"], "541918916660547")
        self.assertEqual(item["size"], 246105567)
        self.assertEqual(item["path"], "/stage/sample.rar")
        self.assertFalse(item["supported"])


class ArchiveDigestVerificationTests(unittest.TestCase):
    setUp = pipeline_tests.ArchivePipelineTests.setUp
    tearDown = pipeline_tests.ArchivePipelineTests.tearDown
    new = pipeline_tests.ArchivePipelineTests.new
    execute_job = pipeline_tests.ArchivePipelineTests.execute_job
    restart = pipeline_tests.ArchivePipelineTests.restart

    def obfuscated(self):
        self.baidu.files = [server.normalize_item({**item, "md5": ENCODED}) for item in self.baidu.files]

    def test_plain_wrong_digest_still_blocks_extraction_and_install(self):
        # Plain hex metadata never gains the archive-only fallback.
        for item in self.baidu.files:
            item["md5"] = ""
        real_list = self.baidu.cloud_files
        self.baidu.cloud_files = lambda path: [server.normalize_item({**item, "md5": DECODED}) for item in real_list(path)]
        result = self.execute_job(self.new())
        self.assertEqual(result["phase"], "failed")
        self.assertIn("下载分卷的大小或 MD5 校验失败", result["error"])
        self.assertEqual(self.extractor.extract_calls, [])
        self.assertEqual(self.engine.install_calls, [])
        self.assertFalse(result.get("download_verified"))

    def test_encoded_metadata_requires_whole_archive_crc_before_verification(self):
        self.obfuscated()
        job_id = self.new()
        def pending():
            job = self.app.db.get_job(job_id)
            self.assertTrue(all(v["download_complete"] for v in job["archive_files"]))
            self.assertTrue(all(not v["verified"] for v in job["archive_files"]))
            self.assertFalse(job["download_verified"])
            self.assertEqual(job["extraction"]["state"], "verifying_crc")
            self.assertEqual(job["archive"]["downloaded_volumes"], 2)
            self.assertEqual(job["download"]["bytes"], job["download"]["total_bytes"])
            self.assertNotIn("verification_note", job["archive"])
        self.extractor.on_verify = pending
        result = self.execute_job(job_id)
        self.assertEqual(result["phase"], "completed", result["error"])
        self.assertEqual(len(self.extractor.verify_calls), 1)
        self.assertTrue(all(v["verified"] for v in result["archive_files"]))
        self.assertEqual(result["archive"]["verification_method"], "archive_crc_sha256")
        self.assertIn("百度编码值未作为文件 MD5", result["archive"]["verification_note"])
        self.assertEqual(len(self.engine.install_calls), 1)

    def test_crc_failure_keeps_only_completed_downloads_and_blocks_install(self):
        self.obfuscated()
        self.extractor.verify_error = ArchiveError("CRC 错误")
        result = self.execute_job(self.new())
        self.assertEqual(result["phase"], "failed")
        self.assertTrue(all(v["download_complete"] and not v["verified"] for v in result["archive_files"]))
        self.assertFalse(result["download_verified"])
        self.assertNotIn("verification_method", result["archive"])
        self.assertEqual(self.extractor.extract_calls, [])
        self.assertEqual(self.engine.install_calls, [])

    def test_crc_samples_and_each_completed_volume_are_persisted_before_extraction(self):
        self.obfuscated()
        job_id = self.new()
        samples = []
        update = self.app.db.update
        def observe(identity, **changes):
            result = update(identity, **changes)
            if identity == job_id and "extraction" in changes:
                samples.append(dict(result["extraction"]))
            return result
        with patch.object(self.app.db, "update", side_effect=observe):
            result = self.execute_job(job_id)
        self.assertEqual(result["phase"], "completed", result["error"])
        crc = [s for s in samples if s["state"] == "verifying_crc"]
        self.assertEqual([s["percent"] for s in crc], [None, 37])
        volumes = [s for s in samples if s["state"] == "verifying_volumes"]
        self.assertEqual([s["checked_volumes"] for s in volumes], [0, 1, 2])
        self.assertTrue(all(s["total_volumes"] == 2 and s["percent"] is None for s in volumes))
        self.assertLess(samples.index(volumes[-1]), next(i for i, s in enumerate(samples) if s["state"] == "extracting"))

    def test_crc_cancel_never_marks_volumes_verified(self):
        self.obfuscated()
        job_id = self.new()
        self.extractor.on_verify = lambda: self.app.cancel_events[job_id].set()
        result = self.execute_job(job_id)
        self.assertEqual(result["phase"], "cancelled")
        self.assertTrue(all(not v["verified"] for v in result["archive_files"]))
        self.assertEqual(self.engine.install_calls, [])

    def test_completed_unverified_volumes_reused_after_restart_and_password_retry(self):
        self.obfuscated()
        self.extractor.expected_password = "right"
        job_id = self.new(archive_password="wrong")
        first = self.execute_job(job_id)
        self.assertTrue(all(v["download_complete"] and not v["verified"] for v in first["archive_files"]))
        self.app.db.update(job_id, phase="inspecting_archive")
        self.restart()
        self.assertEqual(self.app.db.get_job(job_id)["phase"], "interrupted")
        self.app.action(job_id, "retry", {"archive_password": "right"})
        result = self.execute_job(job_id)
        self.assertEqual(result["phase"], "completed", result["error"])
        self.assertEqual(len(self.baidu.download_calls), 2)
        self.assertEqual(len(self.baidu.transfer_calls), 2)

    def test_changed_volume_during_crc_blocks_verification_and_install(self):
        self.obfuscated()
        job_id = self.new()
        def change():
            volume = self.app.db.get_job(job_id)["archive_files"][0]
            Path(volume["local_path"]).write_bytes(b"x" * volume["size"])
        self.extractor.on_verify = change
        result = self.execute_job(job_id)
        self.assertEqual(result["phase"], "failed")
        self.assertTrue(all(not v["verified"] for v in result["archive_files"]))
        self.assertEqual(self.extractor.extract_calls, [])
        self.assertEqual(self.engine.install_calls, [])

    def test_mixed_metadata_keeps_any_plain_hex_digest_mandatory(self):
        real_list = self.baidu.cloud_files
        # The share has a plain but incorrect digest, cloud has obfuscated data.
        self.baidu.files = [server.normalize_item({**item, "md5": DECODED}) for item in self.baidu.files]
        self.baidu.cloud_files = lambda path: [server.normalize_item({**item, "md5": ENCODED}) for item in real_list(path)]
        result = self.execute_job(self.new())
        self.assertEqual(result["phase"], "failed")
        self.assertIn("大小或 MD5 校验失败", result["error"])
        # Conversely a plain cloud digest still must match the downloaded bytes.
        self.obfuscated()
        self.baidu.cloud_files = lambda path: [server.normalize_item({**item, "md5": DECODED}) for item in real_list(path)]
        result = self.execute_job(self.new())
        self.assertEqual(result["phase"], "failed")
        self.assertIn("大小或 MD5 校验失败", result["error"])
        self.assertEqual(self.extractor.verify_calls, [])
        self.assertEqual(self.engine.install_calls, [])

    def test_forged_encoding_flag_without_raw_marker_does_not_enable_fallback(self):
        for item in self.baidu.files:
            item["md5"] = ""
        real_list = self.baidu.cloud_files
        self.baidu.cloud_files = lambda path: [{**item, "md5": DECODED, "md5_encoding": "baidu_obfuscated", "md5_raw": DECODED} for item in real_list(path)]
        result = self.execute_job(self.new())
        self.assertEqual(result["phase"], "failed")
        self.assertIn("未提供可识别", result["error"])
        self.assertEqual(self.baidu.download_calls, [])

    def test_old_decoded_record_refreshes_provenance_from_same_share_identity(self):
        self.obfuscated()
        job_id = self.new()
        record = self.app.db.get_job(job_id)
        for volume in record["archive_files"]:
            volume.pop("md5_encoding")
            volume.pop("md5_raw")
        self.app.db.update(job_id, archive_files=record["archive_files"])
        result = self.execute_job(job_id)
        self.assertEqual(result["phase"], "completed", result["error"])
        self.assertTrue(all(v["md5_encoding"] == "baidu_obfuscated" for v in result["archive_files"]))
        self.assertEqual(result["archive"]["verification_method"], "archive_crc_sha256")

    def test_missing_and_mismatched_cloud_digests_have_distinct_errors(self):
        real_list = self.baidu.cloud_files
        self.baidu.cloud_files = lambda path: [{**item, "md5": ""} for item in real_list(path)]
        missing = self.execute_job(self.new())
        self.assertIn("未提供可识别", missing["error"])
        self.baidu.cloud_files = lambda path: [{**item, "md5": DECODED} for item in real_list(path)]
        mismatched = self.execute_job(self.new())
        self.assertIn("与分享不符", mismatched["error"])
        self.assertEqual(self.baidu.download_calls, [])
        self.assertEqual(self.engine.install_calls, [])


if __name__ == "__main__":
    unittest.main()
