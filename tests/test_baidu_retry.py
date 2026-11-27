"""Bounded retries use synthetic archives; no network, credentials or real waits."""
from collections import Counter
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import server
from test_archive_pipeline import ArchiveBaidu, Extractor
from test_server import FakeBaidu, FakeEngine, FILE, PAYLOAD, SHARE


TRANSIENT = "百度工具：检测远端路径失败: scene: list: file list: baidupan: API error errno=20013"


class ClassificationTests(unittest.TestCase):
    def test_explicit_temporary_errors_only(self):
        temporary = (TRANSIENT, "file list: API error errno=20013", "HTTP 429", "HTTP status: 503",
                     "status code 599", "read tcp: connection reset by peer", "i/o timeout",
                     "context deadline exceeded", "TLS handshake timeout", "百度工具执行超时")
        for message in temporary:
            with self.subTest(message=message):
                self.assertTrue(server.retryable_baidu_error(server.StoreError(message, 502)))
        permanent = ("API error errno=31066", "API error errno=20013 errno=110", "unknown failure",
                     "百度工具执行失败（退出码 1）", "授权失效 HTTP 503", "验证码 HTTP 429",
                     "captcha HTTP 429", "password incorrect HTTP 500", "HTTP 401: i/o timeout",
                     "file not found HTTP 500", "文件大小或 MD5 校验失败", "NAS 空间不足 HTTP 500")
        for message in permanent:
            with self.subTest(message=message):
                self.assertFalse(server.retryable_baidu_error(server.StoreError(message, 502)))
        self.assertFalse(server.retryable_baidu_error(server.StoreError("API error errno=20013", 502), "download"))
        self.assertTrue(server.retryable_baidu_error(server.StoreError(TRANSIENT, 502), "download"))
        self.assertFalse(server.retryable_baidu_error(server.StoreError("HTTP 500", 409)))
        self.assertFalse(server.retryable_baidu_error(server.BaiduRetryExhausted(TRANSIENT, 502)))

    def test_nonzero_exit_preserves_structured_error_not_arbitrary_stderr(self):
        with self.assertRaises(server.StoreError) as error:
            server.parse_cli_json(json.dumps({"code": 1, "error": TRANSIENT}), 1)
        self.assertTrue(server.retryable_baidu_error(error.exception, "download"))
        with self.assertRaises(server.StoreError) as error:
            server.parse_cli_json("HTTP 503", 1)
        self.assertFalse(server.retryable_baidu_error(error.exception))


class RetryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        (root / "downloads").mkdir()
        self.config = server.Config(ps5_addr="192.168.1.100", data_dir=root / "state", download_root=root / "downloads",
                                    baidu_retry_delays=(0, 0, 0), cloud_timeout=0, poll_interval=0,
                                    console_timeout=0, install_timeout=0)
        self.baidu, self.engine, self.extractor = ArchiveBaidu(), FakeEngine(), Extractor()
        self.app = server.create_app(self.config, self.baidu, self.engine)
        self.app.archives.extractor = self.extractor

    def tearDown(self):
        self.app.close()
        self.app.db.conn.close()
        self.temp.cleanup()

    def new(self, **overrides):
        data = {"share_url": SHARE, "share_pwd": "62b2", "file": dict(self.baidu.files[0]),
                "archive": True, "archive_password": "", "mode": "download_install", "retain_hours": 24}
        data.update(overrides)
        return self.app.create_job(data)["id"]

    def run_job(self, job_id):
        self.app.run_job(job_id)
        return self.app.db.get_job(job_id)

    def restart(self):
        self.app.close()
        self.app.db.conn.close()
        self.app = server.create_app(self.config, self.baidu, self.engine)
        self.app.archives.extractor = self.extractor

    def failing_download(self, failures=1, message=TRANSIENT):
        original = self.baidu.download
        attempts = Counter()
        def download(remote, local, cancel, progress):
            name = Path(remote).name
            attempts[name] += 1
            self.assertFalse(Path(local).exists(), "Only this current volume's owned partial is removed before retry")
            if name.endswith("part02.rar") and attempts[name] <= failures:
                Path(local).write_bytes(b"part")
                progress("下载中 50% (1 MB/s)")
                raise server.StoreError(message, 502)
            return original(remote, local, cancel, progress)
        return attempts, download

    def test_download_recovers_preserving_first_volume_and_transfer_submission(self):
        job_id = self.new()
        attempts, download = self.failing_download(2)
        observed = []
        def wait(job_id, until):
            job = self.app.db.get_job(job_id)
            observed.append(self.app.public_job(job))
            self.assertEqual(job["archive"]["downloaded_volumes"], 1)
            self.assertGreater(job["download"]["bytes"], self.baidu.files[0]["size"])
            self.assertIsNone(job["error"])
            self.assertTrue(self.app.public_job(job)["can_cancel"])
        with patch.object(self.baidu, "download", side_effect=download), patch.object(self.app, "_wait_baidu_retry", side_effect=wait):
            job = self.run_job(job_id)
        self.assertEqual(job["phase"], "completed", job["error"])
        self.assertEqual(attempts, {"game.part01.rar": 1, "game.part02.rar": 3})
        self.assertEqual(len(self.baidu.transfer_calls), 2)
        self.assertEqual(len(self.engine.install_calls), 1)
        self.assertEqual([j["retry"]["attempt"] for j in observed], [1, 2])
        self.assertEqual(job["retry"]["state"], "recovered")
        self.assertEqual(job["archive"]["downloaded_volumes"], 2)
        self.assertEqual(job["download"]["percent"], 100)

    def test_exhausted_download_retains_volumes_manual_retry_uses_new_budget(self):
        job_id = self.new()
        attempts, download = self.failing_download(10)
        with patch.object(self.baidu, "download", side_effect=download):
            job = self.run_job(job_id)
        self.assertEqual(job["phase"], "failed")
        self.assertEqual(attempts, {"game.part01.rar": 1, "game.part02.rar": 4})
        self.assertEqual(job["retry"]["state"], "exhausted")
        self.assertEqual(job["retry"]["attempt"], 3)
        self.assertEqual(job["archive"]["downloaded_volumes"], 1)
        self.assertTrue(Path(job["archive_files"][0]["local_path"]).is_file())
        self.assertTrue(Path(job["archive_files"][1]["temporary_path"]).is_file())
        self.assertEqual(len(self.baidu.transfer_calls), 2)
        self.assertEqual(self.engine.install_calls, [])
        self.app.action(job_id, "retry")
        self.assertEqual(self.app.db.get_job(job_id)["baidu_retry_state"], {})
        job = self.run_job(job_id)
        self.assertEqual(job["phase"], "completed", job["error"])
        self.assertEqual(len(self.baidu.transfer_calls), 2)
        self.assertEqual([Path(call[0]).name for call in self.baidu.download_calls].count("game.part01.rar"), 1)

    def test_cloud_query_exhaustion_escapes_poll_without_repeating_transfer(self):
        job_id = self.new()
        with patch.object(self.baidu, "cloud_files", side_effect=server.StoreError("file list: errno=20013", 502)) as listing:
            job = self.run_job(job_id)
        self.assertEqual(listing.call_count, 4)
        self.assertEqual(job["phase"], "failed")
        self.assertEqual(job["retry"]["state"], "exhausted")
        self.assertEqual(len(self.baidu.transfer_calls), 1)
        self.assertEqual(self.baidu.download_calls, [])

    def test_transfer_write_is_not_automatically_replayed(self):
        job_id = self.new()
        with patch.object(self.baidu, "transfer", side_effect=server.StoreError("HTTP 503", 502)) as transfer:
            job = self.run_job(job_id)
        self.assertEqual(transfer.call_count, 1)
        self.assertEqual(job["phase"], "failed")
        self.assertTrue(job["archive_files"][0]["cloud_attempted"])
        self.assertFalse(job.get("retry"))

    def test_cancel_while_waiting_never_starts_retry_or_overwrites_cancel(self):
        job_id = self.new()
        attempts, download = self.failing_download(10)
        def cancel(job_id, until):
            self.app.action(job_id, "cancel")
            self.app._checkpoint(job_id)
        with patch.object(self.baidu, "download", side_effect=download), patch.object(self.app, "_wait_baidu_retry", side_effect=cancel):
            job = self.run_job(job_id)
        self.assertEqual(job["phase"], "cancelled")
        self.assertIsNone(job["error"])
        self.assertEqual(attempts["game.part02.rar"], 1)
        self.assertEqual(job["archive"]["downloaded_volumes"], 1)
        self.restart()
        self.assertEqual(self.app.db.get_job(job_id)["phase"], "cancelled")

    def test_permanent_error_after_temporary_error_stops_immediately(self):
        job_id = self.new()
        responses = [server.StoreError("HTTP 503", 502), server.StoreError("百度授权不可用", 503)]
        with patch.object(self.baidu, "cloud_files", side_effect=responses) as listing:
            job = self.run_job(job_id)
        self.assertEqual(listing.call_count, 2)
        self.assertEqual(job["phase"], "failed")
        self.assertIn("授权", job["error"])
        self.assertEqual(job["retry"]["attempt"], 1)

    def test_share_query_recovers_before_transfer(self):
        job_id = self.new()
        original = self.baidu.browse
        calls = []
        def browse(*args):
            calls.append(args)
            if len(calls) == 1:
                raise server.StoreError("HTTP 429", 502)
            return original(*args)
        with patch.object(self.baidu, "browse", side_effect=browse):
            job = self.run_job(job_id)
        self.assertEqual(job["phase"], "completed", job["error"])
        self.assertEqual(len(calls), 2)
        self.assertEqual(job["retry"]["state"], "recovered")

    def test_wait_deadlines_follow_15_45_120_and_public_state_has_no_secrets(self):
        job_id = self.new()
        self.config.baidu_retry_delays = (15, 45, 120)
        observed = []
        def wait(job_id, until):
            job = self.app.public_job(self.app.db.get_job(job_id))
            self.assertEqual(job["retry"]["state"], "waiting")
            self.assertEqual(job["retry"]["next_retry_at"], until)
            self.assertIsNone(job["error"])
            observed.append(round(until - time.time()))
        with patch.object(self.app, "_wait_baidu_retry", side_effect=wait):
            with self.assertRaises(server.BaiduRetryExhausted):
                self.app._baidu_call(job_id, "test", "目录查询", lambda: (_ for _ in ()).throw(
                    server.StoreError("HTTP 503 https://private.invalid access_token=secret", 502)))
        self.assertEqual(observed, [15, 45, 120])
        public = json.dumps(self.app.public_job(self.app.db.get_job(job_id)))
        self.assertNotIn("secret", public)
        self.assertNotIn("private.invalid", public)
        self.assertNotIn("baidu_retry_state", public)

    def test_restart_waiting_budget_survives_share_validation_and_recovered_public_record(self):
        job_id = self.new()
        self.app.archives._download(job_id, 0)
        pending = {"state": "waiting", "attempt": 2, "max_attempts": 3, "next_retry_at": time.time() - 1,
                   "operation": "下载第 2 卷", "message": TRANSIENT}
        self.app.db.update(job_id, phase="interrupted", retry={**pending, "state": "recovered"},
                           baidu_retry_state={"archive:download:1": pending})
        self.restart()
        self.assertEqual(self.app.db.get_job(job_id)["phase"], "queued")
        attempts, download = self.failing_download(10)
        with patch.object(self.baidu, "download", side_effect=download):
            job = self.run_job(job_id)
        self.assertEqual(attempts["game.part02.rar"], 2)
        self.assertEqual(attempts["game.part01.rar"], 0)
        self.assertEqual(job["retry"]["attempt"], 3)
        self.assertEqual(job["retry"]["state"], "exhausted")
        self.assertEqual(len(self.baidu.transfer_calls), 2)

    def test_running_attempt_is_consumed_across_repeated_restarts(self):
        job_id = self.new()
        record = {"state": "running", "attempt": 3, "max_attempts": 3, "next_retry_at": None,
                  "operation": "读取分卷分享目录", "message": TRANSIENT}
        self.app.db.update(job_id, phase="validating", retry=record, baidu_retry_state={"archive:share:1": record})
        self.restart()
        with patch.object(self.baidu, "browse", side_effect=AssertionError("Budget must not restart")):
            job = self.run_job(job_id)
        self.assertEqual(job["phase"], "failed")
        self.assertEqual(job["retry"]["state"], "exhausted")
        self.assertEqual(self.baidu.transfer_calls, [])
        self.restart()
        self.assertEqual(self.app.db.get_job(job_id)["phase"], "failed")

    def test_wait_uses_persisted_remaining_deadline(self):
        job_id = self.new()
        deadline = time.time() + 37
        record = {"state": "waiting", "attempt": 2, "max_attempts": 3, "next_retry_at": deadline,
                  "operation": "读取分享目录", "message": TRANSIENT}
        self.app.db.update(job_id, baidu_retry_state={"operation": record})
        with patch.object(self.app, "_wait_baidu_retry") as waiting:
            self.assertEqual(self.app._baidu_call(job_id, "operation", "读取分享目录", lambda: 123), 123)
        waiting.assert_called_once_with(job_id, deadline)
        self.assertEqual(self.app.db.get_job(job_id)["retry"]["attempt"], 2)

    def test_install_submission_is_not_retried(self):
        job_id = self.new()
        with patch.object(self.engine, "install", side_effect=server.StoreError("HTTP 503", 502)) as install:
            job = self.run_job(job_id)
        self.assertEqual(install.call_count, 1)
        self.assertEqual(job["phase"], "failed")
        self.assertFalse(job.get("retry"))

    def test_cloud_md5_change_during_retry_never_redownloads_or_retransfers(self):
        job_id = self.new()
        attempts, download = self.failing_download(1)
        def wait(job_id, until):
            for item in self.baidu.cloud.values():
                if item["name"].endswith("part02.rar"):
                    item["md5"] = "0" * 32
        with patch.object(self.baidu, "download", side_effect=download), patch.object(self.app, "_wait_baidu_retry", side_effect=wait):
            job = self.run_job(job_id)
        self.assertEqual(job["phase"], "failed")
        self.assertIn("MD5", job["error"])
        self.assertEqual(attempts["game.part02.rar"], 1)
        self.assertEqual(job["archive"]["downloaded_volumes"], 1)
        self.assertEqual(len(self.baidu.transfer_calls), 2)
        self.assertEqual(self.engine.install_calls, [])

    def test_http401_after_download_failure_stops_without_redownload(self):
        job_id = self.new()
        attempts, download = self.failing_download(1)
        original = self.baidu.cloud_files
        def cloud(path):
            if attempts["game.part02.rar"]:
                raise server.StoreError("HTTP 401", 502)
            return original(path)
        with patch.object(self.baidu, "download", side_effect=download), patch.object(self.baidu, "cloud_files", side_effect=cloud):
            job = self.run_job(job_id)
        self.assertEqual(job["phase"], "failed")
        self.assertIn("401", job["error"])
        self.assertEqual(attempts["game.part02.rar"], 1)
        self.assertEqual(len(self.baidu.transfer_calls), 2)
        self.assertEqual(self.engine.install_calls, [])

    def test_download_hash_mismatch_is_not_retried(self):
        job_id = self.new()
        def corrupt(remote, local, cancel, progress):
            Path(local).write_bytes(b"corrupt")
        with patch.object(self.baidu, "download", side_effect=corrupt) as download:
            job = self.run_job(job_id)
        self.assertEqual(job["phase"], "failed")
        self.assertIn("MD5", job["error"])
        self.assertEqual(download.call_count, 1)
        self.assertEqual(len(self.baidu.transfer_calls), 1)
        self.assertFalse(job.get("retry"))

    def test_nested_query_retry_restores_outer_running_progress(self):
        job_id = self.new()
        attempts, original_download = self.failing_download(1)
        original_cloud = self.baidu.cloud_files
        query_failed = [False]
        def cloud(path):
            if attempts["game.part02.rar"] and not query_failed[0]:
                query_failed[0] = True
                raise server.StoreError("HTTP 503", 502)
            return original_cloud(path)
        def download(*args):
            if attempts["game.part02.rar"]:
                retry = self.app.db.get_job(job_id)["retry"]
                self.assertEqual(retry["state"], "running")
                self.assertEqual(retry["operation"], "下载第 2 卷")
            return original_download(*args)
        with patch.object(self.baidu, "download", side_effect=download), patch.object(self.baidu, "cloud_files", side_effect=cloud):
            job = self.run_job(job_id)
        self.assertEqual(job["phase"], "completed", job["error"])
        self.assertTrue(query_failed[0])
        self.assertEqual(len(self.baidu.transfer_calls), 2)

    def test_single_package_download_query_retry_has_no_repeated_transfer(self):
        single = FakeBaidu()
        self.app.baidu = single
        job_id = self.app.create_job({"share_url": SHARE, "file": dict(FILE), "mode": "download"})["id"]
        count = [0]
        def download(local, progress, cancel):
            count[0] += 1
            self.assertFalse(Path(local).exists())
            if count[0] == 1:
                Path(local).write_bytes(b"partial")
                raise server.StoreError(TRANSIENT, 502)
            Path(local).write_bytes(PAYLOAD)
        single.download_hook = download
        job = self.run_job(job_id)
        self.assertEqual(job["phase"], "ready_to_install", job["error"])
        self.assertEqual(count[0], 2)
        self.assertEqual(len(single.transfer_calls), 1)
        self.assertEqual(job["retry"]["state"], "recovered")


if __name__ == "__main__":
    unittest.main()
