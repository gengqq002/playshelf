"""Retry only a proven pre-submit failure; synthetic fixtures never contact Baidu."""
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import server
from archive_jobs import ArchiveJobs
from test_archive_pipeline import ArchiveBaidu, Extractor
from test_server import FakeEngine, SHARE


TRUSTED = next(iter(ArchiveJobs.TRANSFER_PRECHECK_BINARIES))
PRECHECK = ArchiveJobs.TRANSFER_PRECHECK_ERROR


class TransferPrecheckTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        (root / "downloads").mkdir()
        self.config = server.Config(ps5_addr="192.168.1.100", data_dir=root / "state", download_root=root / "downloads",
                                    baidu_retry_delays=(0, 0, 0), cloud_timeout=0, poll_interval=0,
                                    console_timeout=0, install_timeout=0)
        self.baidu, self.engine = ArchiveBaidu(), FakeEngine()
        self.app = server.create_app(self.config, self.baidu, self.engine)
        self.app.archives.extractor = Extractor()

    def tearDown(self):
        self.app.close()
        self.app.db.conn.close()
        self.temp.cleanup()

    def new(self):
        return self.app.create_job({"share_url": SHARE, "share_pwd": "62b2", "file": dict(self.baidu.files[0]),
                                    "archive": True, "mode": "download_install"})["id"]

    def run_job(self, job_id):
        self.app.run_job(job_id)
        return self.app.db.get_job(job_id)

    def restart(self):
        self.app.close()
        self.app.db.conn.close()
        self.app = server.create_app(self.config, self.baidu, self.engine)
        self.app.archives.extractor = Extractor()

    def flaky_transfer(self, job_id, failures):
        original, attempts = self.baidu.transfer, Counter()
        def transfer(url, password, fsid, target, cancel):
            attempts[fsid] += 1
            state = self.app.db.get_job(job_id)["archive_files"][int(fsid) - 101]
            self.assertEqual(state["cloud_submission_state"], "unknown", "Intent must be durable before writes")
            if fsid == "102" and attempts[fsid] <= failures:
                raise server.StoreError(PRECHECK, 502)
            return original(url, password, fsid, target, cancel)
        return attempts, transfer

    def test_recovers_preserving_completed_volume_and_real_submission_receipt(self):
        job_id = self.new()
        attempts, transfer = self.flaky_transfer(job_id, 2)
        waiting = []
        def wait(job_id, until):
            job = self.app.db.get_job(job_id)
            volume = job["archive_files"][1]
            self.assertEqual(volume["cloud_submission_state"], "precheck_failed")
            self.assertEqual(volume["cloud_submission_binary_sha256"], TRUSTED)
            self.assertEqual(job["archive"]["downloaded_volumes"], 1)
            self.assertTrue(Path(job["archive_files"][0]["local_path"]).is_file())
            waiting.append(job["retry"]["attempt"])
        with patch.object(self.app.archives, "_transfer_binary_identity", return_value=TRUSTED), \
                patch.object(self.baidu, "transfer", side_effect=transfer), \
                patch.object(self.app, "_wait_baidu_retry", side_effect=wait):
            job = self.run_job(job_id)
        self.assertEqual(job["phase"], "completed", job["error"])
        self.assertEqual(attempts, {"101": 1, "102": 3})
        self.assertEqual(len(self.baidu.transfer_calls), 2, "Only successful prechecks reach actual submissions")
        self.assertEqual(len(self.baidu.download_calls), 2)
        self.assertEqual(len(self.engine.install_calls), 1)
        self.assertEqual(waiting, [1, 2])
        self.assertEqual(job["retry"]["state"], "recovered")
        self.assertEqual(job["archive_files"][1]["cloud_task_id"], "transfer-102")
        self.assertEqual(job["archive_files"][1]["cloud_status"], "submitted")
        self.assertEqual(job["archive_files"][1]["cloud_submission_state"], "submitted")
        public = json.dumps(self.app.public_job(job))
        self.assertNotIn(TRUSTED, public)
        self.assertNotIn("transfer-102", public)

    def test_exhausted_precheck_keeps_first_volume_and_manual_retry_can_resume(self):
        job_id = self.new()
        attempts, transfer = self.flaky_transfer(job_id, 10)
        with patch.object(self.app.archives, "_transfer_binary_identity", return_value=TRUSTED), \
                patch.object(self.baidu, "transfer", side_effect=transfer):
            job = self.run_job(job_id)
        self.assertEqual(attempts, {"101": 1, "102": 4})
        self.assertEqual(job["phase"], "failed")
        self.assertEqual(job["retry"]["attempt"], 3)
        self.assertEqual(job["archive_files"][1]["cloud_submission_state"], "precheck_failed")
        self.assertEqual(len(self.baidu.download_calls), 1)
        first = job["archive_files"][0]
        self.assertEqual(server.file_identity(Path(first["local_path"])), first["file_identity"])
        self.assertEqual(self.engine.install_calls, [])
        self.app.action(job_id, "retry")
        with patch.object(self.app.archives, "_transfer_binary_identity", return_value=TRUSTED):
            resumed = self.run_job(job_id)
        self.assertEqual(resumed["phase"], "completed", resumed["error"])
        self.assertEqual(len(self.baidu.download_calls), 2)
        self.assertEqual(len(self.baidu.transfer_calls), 2)

    def test_unknown_errors_do_not_repeat_transfer_and_leave_unknown_intent(self):
        errors = [server.StoreError("file list: baidupan: API error errno=20013", 502),
                  server.StoreError(PRECHECK.replace("mkdir check", "mkdir"), 502),
                  server.StoreError(PRECHECK + " HTTP 401", 502),
                  server.StoreError(PRECHECK, 504), server.StoreError("HTTP 503", 502),
                  server.StoreError("百度工具执行超时", 504),
                  server.StoreError("百度工具未返回有效 JSON；任务结果未确认", 502)]
        for error in errors:
            with self.subTest(error=str(error), status=error.status):
                job_id = self.new()
                with patch.object(self.app.archives, "_transfer_binary_identity", return_value=TRUSTED), \
                        patch.object(self.baidu, "transfer", side_effect=error) as transfer:
                    job = self.run_job(job_id)
                self.assertEqual(transfer.call_count, 1)
                self.assertEqual(job["archive_files"][0]["cloud_submission_state"], "unknown")
                self.assertFalse(job.get("retry"))

    def test_exact_error_from_unrecognized_binary_is_not_proof(self):
        job_id = self.new()
        with patch.object(self.app.archives, "_transfer_binary_identity", return_value=None), \
                patch.object(self.baidu, "transfer", side_effect=server.StoreError(PRECHECK, 502)) as transfer:
            job = self.run_job(job_id)
        self.assertEqual(transfer.call_count, 1)
        self.assertEqual(job["archive_files"][0]["cloud_submission_state"], "unknown")

    def test_binary_changed_during_request_does_not_authorize_retry(self):
        job_id = self.new()
        with patch.object(self.app.archives, "_transfer_binary_identity", side_effect=[TRUSTED, None]), \
                patch.object(self.baidu, "transfer", side_effect=server.StoreError(PRECHECK, 502)) as transfer:
            job = self.run_job(job_id)
        self.assertEqual(transfer.call_count, 1)
        self.assertEqual(job["archive_files"][0]["cloud_submission_state"], "unknown")

    def test_saved_precheck_proof_requires_same_binary_and_no_submission_evidence(self):
        cases = [{"cloud_submission_binary_sha256": "0" * 64}, {"cloud_task_id": "already-submitted"},
                 {"cloud_status": "submitted"}, {"cloud_verified": True}]
        for updates in cases:
            with self.subTest(updates=updates):
                job_id = self.new()
                record = {"cloud_attempted": True, "cloud_submission_state": "precheck_failed",
                          "cloud_submission_binary_sha256": TRUSTED, **updates}
                self.app.archives._save_volume(job_id, 0, **record)
                with patch.object(self.app.archives, "_transfer_binary_identity", return_value=TRUSTED), \
                        patch.object(self.baidu, "transfer") as transfer:
                    job = self.run_job(job_id)
                self.assertEqual(job["phase"], "failed")
                self.assertIn("不会重新提交", job["error"])
                transfer.assert_not_called()

    def test_binary_change_while_waiting_stops_before_next_select(self):
        job_id = self.new()
        identity = [TRUSTED]
        def wait(*args):
            identity[0] = None
        with patch.object(self.app.archives, "_transfer_binary_identity", side_effect=lambda: identity[0]), \
                patch.object(self.baidu, "transfer", side_effect=server.StoreError(PRECHECK, 502)) as transfer, \
                patch.object(self.app, "_wait_baidu_retry", side_effect=wait):
            job = self.run_job(job_id)
        self.assertEqual(transfer.call_count, 1)
        self.assertEqual(job["phase"], "failed")
        self.assertIn("不会重新提交", job["error"])

    def test_legacy_failed_message_and_empty_directory_never_authorize_resubmission(self):
        for state in (None, "unknown", "submitted"):
            with self.subTest(state=state):
                job_id = self.new()
                self.app.archives._save_volume(job_id, 0, cloud_attempted=True, cloud_submission_state=state)
                self.app.db.update(job_id, error=PRECHECK)
                with patch.object(self.app.archives, "_transfer_binary_identity", return_value=TRUSTED), \
                        patch.object(self.baidu, "transfer") as transfer:
                    job = self.run_job(job_id)
                self.assertEqual(job["phase"], "failed")
                self.assertIn("不会重复提交", job["error"])
                transfer.assert_not_called()

    def test_unknown_submission_recovers_by_reading_existing_cloud_file(self):
        job_id = self.new()
        job = self.app.db.get_job(job_id)
        destination = job["cloud_dir"] + "/vol-1"
        self.baidu.transfer(SHARE, "", "101", destination, None)
        self.app.archives._save_volume(job_id, 0, cloud_attempted=True, cloud_submission_state="unknown")
        pending = {"state": "running", "attempt": 1, "max_attempts": 3, "next_retry_at": None,
                   "operation": "转存第 1 卷前置检查", "message": PRECHECK}
        self.app.db.update(job_id, retry=pending, baidu_retry_state={"archive:transfer:0": pending})
        with patch.object(self.baidu, "transfer") as transfer:
            result = self.app.archives._cloud(job_id, 0)
        self.assertEqual(result["fs_id"], "101")
        transfer.assert_not_called()
        self.assertEqual(self.app.db.get_job(job_id)["retry"]["state"], "recovered")

    def test_restart_keeps_waiting_budget_and_completed_volume(self):
        job_id = self.new()
        self.app.archives._download(job_id, 0)
        self.app.archives._save_volume(job_id, 1, cloud_attempted=True, cloud_submission_state="precheck_failed",
                                       cloud_submission_binary_sha256=TRUSTED)
        pending = {"state": "waiting", "attempt": 2, "max_attempts": 3, "next_retry_at": time.time() - 1,
                   "operation": "转存第 2 卷前置检查", "message": PRECHECK}
        self.app.db.update(job_id, phase="interrupted", retry=pending, baidu_retry_state={"archive:transfer:1": pending})
        self.restart()
        self.assertEqual(self.app.db.get_job(job_id)["phase"], "queued")
        with patch.object(self.app.archives, "_transfer_binary_identity", return_value=TRUSTED), \
                patch.object(self.baidu, "transfer", side_effect=server.StoreError(PRECHECK, 502)) as transfer:
            job = self.run_job(job_id)
        self.assertEqual(transfer.call_count, 2)
        self.assertEqual(job["retry"]["attempt"], 3)
        self.assertEqual(len(self.baidu.download_calls), 1)

    def test_restart_after_uncertain_reserved_attempt_does_not_select_again(self):
        job_id = self.new()
        self.app.archives._save_volume(job_id, 0, cloud_attempted=True, cloud_submission_state="unknown",
                                       cloud_submission_binary_sha256=TRUSTED)
        pending = {"state": "running", "attempt": 1, "max_attempts": 3, "next_retry_at": None,
                   "operation": "转存第 1 卷前置检查", "message": PRECHECK}
        self.app.db.update(job_id, phase="interrupted", retry=pending, baidu_retry_state={"archive:transfer:0": pending})
        self.restart()
        with patch.object(self.app.archives, "_transfer_binary_identity", return_value=TRUSTED), \
                patch.object(self.baidu, "transfer") as transfer:
            job = self.run_job(job_id)
        self.assertEqual(job["phase"], "failed")
        transfer.assert_not_called()

    def test_cancel_waiting_preserves_first_volume_and_never_repeats_select(self):
        job_id = self.new()
        attempts, transfer = self.flaky_transfer(job_id, 10)
        def wait(job_id, until):
            self.app.action(job_id, "cancel")
            self.app._checkpoint(job_id)
        with patch.object(self.app.archives, "_transfer_binary_identity", return_value=TRUSTED), \
                patch.object(self.baidu, "transfer", side_effect=transfer), \
                patch.object(self.app, "_wait_baidu_retry", side_effect=wait):
            job = self.run_job(job_id)
        self.assertEqual(job["phase"], "cancelled")
        self.assertEqual(attempts, {"101": 1, "102": 1})
        self.assertEqual(len(self.baidu.download_calls), 1)
        self.assertTrue(Path(job["archive_files"][0]["local_path"]).is_file())

    def test_unrecognized_response_has_unknown_state_but_is_never_resubmitted(self):
        for response in (None, [], {}, {"ok": True}):
            with self.subTest(response=response):
                job_id = self.new()
                with patch.object(self.baidu, "transfer", return_value=response) as transfer:
                    job = self.run_job(job_id)
                self.assertEqual(job["phase"], "failed")
                self.assertEqual(transfer.call_count, 1)
                self.assertEqual(job["archive_files"][0]["cloud_submission_state"], "unknown")

    def test_cli_zero_exit_error_preserves_exact_proven_chain(self):
        with self.assertRaises(server.StoreError) as caught:
            server.parse_cli_json(json.dumps({"code": 0, "error": PRECHECK.removeprefix("百度工具：")}), 0)
        self.assertTrue(self.app.archives._is_transfer_precheck_error(caught.exception, TRUSTED))
        with patch.object(self.app.archives, "_transfer_binary_identity", return_value=TRUSTED):
            self.assertFalse(self.app.archives._transfer_precheck_retryable(caught.exception), "Proof must be attached by this request")

    def test_executable_identity_hash_is_allowlisted_and_cache_invalidates_after_change(self):
        binary = Path(self.temp.name) / "fake-bdpan"
        binary.write_bytes(b"synthetic version one")
        digest = hashlib.sha256(binary.read_bytes()).hexdigest()
        self.baidu.command = str(binary)
        with patch("archive_jobs.shutil.which", return_value=str(binary)), \
                patch.object(self.app.archives, "TRANSFER_PRECHECK_BINARIES", frozenset({digest})):
            self.assertEqual(self.app.archives._transfer_binary_identity(), digest)
            self.assertEqual(self.app.archives._transfer_binary_identity(), digest)
            before = binary.stat()
            binary.write_bytes(b"synthetic version two")
            os.utime(binary, ns=(before.st_atime_ns, before.st_mtime_ns + 1000000))
            self.assertIsNone(self.app.archives._transfer_binary_identity())
        with patch("archive_jobs.shutil.which", return_value=None):
            self.assertIsNone(self.app.archives._transfer_binary_identity())


if __name__ == "__main__":
    unittest.main()
