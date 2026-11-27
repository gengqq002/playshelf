"""Archive-to-installer integration with synthetic bytes and fake adapters.

No test contacts a cloud account or console, or reads a real game archive.
"""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

import server
from archive_support import ArchiveError, ArchiveCancelled
from test_server import FakeEngine, PAYLOAD, SHARE


class ArchiveBaidu:
    def __init__(self):
        self.content = {"101": b"first synthetic volume" * 7, "102": b"second synthetic volume" * 5}
        self.files = [{"fs_id": identity, "name": f"game.part0{index}.rar", "path": f"/archive/game.part0{index}.rar",
                       "size": len(self.content[identity]), "is_dir": False, "supported": False,
                       "md5": hashlib.md5(self.content[identity]).hexdigest()}
                      for index, identity in enumerate(self.content, 1)]
        self.page_size = 100
        self.browse_calls = []
        self.transfer_calls = []
        self.download_calls = []
        self.cloud = {}
        self.cloud_missing = False
        self.download_failure = None
        self.cancel_during_download = False

    def browse(self, url, password, path, page):
        self.browse_calls.append((url, password, path, page))
        first = (page - 1) * self.page_size
        return {"items": [dict(f) for f in self.files[first:first + self.page_size]],
                "path": path, "page": page, "has_more": first + self.page_size < len(self.files)}

    def transfer(self, url, password, fsid, target, cancel):
        self.transfer_calls.append((url, password, fsid, target))
        original = next(f for f in self.files if f["fs_id"] == fsid)
        self.cloud[target] = {**original, "path": target + "/" + original["name"]}
        return {"status": "submitted", "task_id": "transfer-" + fsid}

    def cloud_files(self, path):
        return [] if self.cloud_missing or path not in self.cloud else [dict(self.cloud[path])]

    def download(self, remote, local, cancel, progress):
        self.download_calls.append((remote, str(local)))
        item = next(value for value in self.cloud.values() if value["path"] == remote)
        progress("下载中 50% (1 MB/s)")
        data = self.content[item["fs_id"]]
        if self.download_failure == len(self.download_calls):
            Path(local).write_bytes(data[:4])
            raise server.StoreError("模拟分卷下载中断", 502)
        Path(local).write_bytes(data)
        if self.cancel_during_download:
            cancel.set()
        progress("下载中 100% (1 MB/s)")
        return {"code": 0}


class Extractor:
    def __init__(self):
        self.entries = [{"id": "package-one", "name": "game.pkg", "path": "nested/game.pkg", "size": len(PAYLOAD)}]
        self.inspect_calls = []
        self.verify_calls = []
        self.verify_error = None
        self.on_verify = None
        self.extract_calls = []
        self.expected_password = None
        self.cancel_during_extract = False

    def inspect(self, entry_path, password="", cancel=None):
        self.inspect_calls.append((str(entry_path), password))
        if self.expected_password is not None and password != self.expected_password:
            raise ArchiveError("解压密码不正确")
        return {"entries": [dict(entry) for entry in self.entries]}

    def verify_archive(self, entry_path, password="", cancel=None, progress=None):
        self.verify_calls.append(str(entry_path))
        manifest = self.inspect(entry_path, password=password, cancel=cancel)
        if progress:
            progress({"percent": 37, "bytes": None, "total_bytes": None})
        if self.on_verify:
            self.on_verify()
        if self.verify_error:
            raise self.verify_error
        return manifest

    def extract(self, entry_path, candidate, target, password="", cancel=None, progress=None):
        self.extract_calls.append((str(entry_path), candidate["id"], str(target)))
        if self.cancel_during_extract:
            Path(target).write_bytes(PAYLOAD[:7])
            cancel.set()
            raise ArchiveCancelled()
        Path(target).write_bytes(PAYLOAD)
        if progress:
            progress({"bytes": len(PAYLOAD), "total_bytes": len(PAYLOAD), "percent": 100})
        return {"size": len(PAYLOAD), "md5": hashlib.md5(PAYLOAD).hexdigest(),
                "sha256": hashlib.sha256(PAYLOAD).hexdigest()}


class ArchivePipelineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        (root / "downloads").mkdir()
        self.config = server.Config(ps5_addr="192.168.1.100", data_dir=root / "state", download_root=root / "downloads",
                                    cloud_timeout=0, poll_interval=0, console_timeout=0, install_timeout=0)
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

    def execute_job(self, job_id):
        self.app.run_job(job_id)
        return self.app.db.get_job(job_id)

    def restart(self):
        self.app.close()
        self.app.db.conn.close()
        self.app = server.create_app(self.config, self.baidu, self.engine)
        self.app.archives.extractor = self.extractor

    def test_two_volumes_to_verified_package_and_original_installer(self):
        job = self.execute_job(self.new())
        self.assertEqual(job["phase"], "completed", job["error"])
        self.assertEqual(len(self.baidu.download_calls), 2)
        self.assertEqual(len(self.baidu.transfer_calls), 2)
        self.assertEqual(len(self.engine.install_calls), 1)
        self.assertEqual(job["archive_source"]["name"], "game.part01.rar")
        self.assertTrue(job["filename"].endswith(".pkg"))
        self.assertEqual(job["file"]["size"], len(PAYLOAD))
        self.assertEqual(job["transfer"]["total_bytes"], len(PAYLOAD))
        self.assertEqual(job["download"]["total_bytes"], sum(f["size"] for f in self.baidu.files))
        self.assertEqual(job["archive"]["downloaded_volumes"], 2)
        self.assertEqual(job["extraction"]["state"], "completed")
        self.assertEqual(Path(job["local_path"]).read_bytes(), PAYLOAD)
        self.assertTrue(job["installation_verified"])

    def test_multiple_packages_wait_for_explicit_saved_candidate(self):
        self.extractor.entries.append({"id": "package-two", "name": "update.fpkg", "path": "patch/update.fpkg", "size": len(PAYLOAD)})
        job_id = self.new()
        job = self.execute_job(job_id)
        self.assertEqual(job["phase"], "awaiting_package")
        self.assertEqual(self.engine.install_calls, [])
        self.assertEqual(self.extractor.extract_calls, [])
        self.assertEqual(len(job["extraction"]["packages"]), 2)
        with self.assertRaises(server.StoreError):
            self.app.archives.select(job_id, {"package_id": "../../not-selected.pkg"})
        self.app.archives.select(job_id, {"package_id": "package-two"})
        job = self.execute_job(job_id)
        self.assertEqual(job["phase"], "completed", job["error"])
        self.assertEqual(self.extractor.extract_calls[0][1], "package-two")
        self.assertEqual(len(self.baidu.download_calls), 2)
        self.assertEqual(len(self.engine.install_calls), 1)

    def test_wrong_password_retry_reuses_verified_volumes_and_keeps_secret_private(self):
        self.extractor.expected_password = "archive-secret-value"
        job_id = self.new(archive_password="wrong-secret-value", mode="download")
        job = self.execute_job(job_id)
        self.assertEqual(job["phase"], "failed")
        public = json.dumps(self.app.public_job(job), ensure_ascii=False)
        self.assertNotIn("wrong-secret-value", public)
        self.assertNotIn("archive_password", public)
        self.app.action(job_id, "retry", {"archive_password": self.extractor.expected_password})
        job = self.execute_job(job_id)
        self.assertEqual(job["phase"], "ready_to_install", job["error"])
        self.assertEqual(job["archive_password"], "")
        self.assertEqual(len(self.baidu.download_calls), 2)
        self.assertEqual(len(self.baidu.transfer_calls), 2)
        self.assertEqual(self.engine.install_calls, [])
        self.assertNotIn(self.extractor.expected_password, json.dumps(self.app.public_job(job)))

    def test_invalid_archive_password_is_rejected_before_large_download(self):
        for password in ("密" * 200, "abc\u200bdef"):
            with self.subTest(password_length=len(password)), self.assertRaises(server.StoreError):
                self.new(archive_password=password)
        self.assertEqual(self.baidu.transfer_calls, [])
        self.assertEqual(self.baidu.download_calls, [])
        self.assertEqual(self.app.db.items("jobs"), [])

    def test_browse_and_validation_collect_members_across_pages(self):
        self.baidu.page_size = 1
        response = self.app.browse({"share_url": SHARE, "path": "/archive", "page": 1})
        self.assertEqual(len(response["items"]), 1)
        self.assertEqual(response["archives"][0]["files_count"], 2)
        job_id = self.new(mode="download")
        self.assertEqual(len(self.app.db.get_job(job_id)["archive_files"]), 2)
        self.assertTrue(any(call[3] == 2 for call in self.baidu.browse_calls))

    def test_missing_middle_volume_is_rejected_before_transfer(self):
        self.baidu.files[1].update(name="game.part03.rar", path="/archive/game.part03.rar")
        self.baidu.page_size = 1
        with self.assertRaises(server.StoreError):
            self.new()
        self.assertEqual(self.baidu.transfer_calls, [])
        self.assertEqual(self.baidu.download_calls, [])

    def test_changed_share_group_is_rejected_before_download(self):
        job_id = self.new()
        self.baidu.files[1]["size"] += 1
        job = self.execute_job(job_id)
        self.assertEqual(job["phase"], "failed")
        self.assertIn("已变化", job["error"])
        self.assertEqual(self.baidu.transfer_calls, [])
        self.assertEqual(self.extractor.inspect_calls, [])

    def test_retry_reuses_completed_volume_and_does_not_resubmit_second_transfer(self):
        self.baidu.download_failure = 2
        job_id = self.new(mode="download")
        job = self.execute_job(job_id)
        self.assertEqual(job["phase"], "failed")
        self.assertTrue(job["archive_files"][0]["verified"])
        self.assertFalse(job["archive_files"][1]["verified"])
        self.baidu.download_failure = None
        self.app.action(job_id, "retry")
        job = self.execute_job(job_id)
        self.assertEqual(job["phase"], "ready_to_install", job["error"])
        self.assertEqual(len(self.baidu.download_calls), 3)
        self.assertEqual(len(self.baidu.transfer_calls), 2)

    def test_unknown_cloud_submission_retries_verification_without_retransfer(self):
        self.baidu.cloud_missing = True
        job_id = self.new(mode="download")
        job = self.execute_job(job_id)
        self.assertEqual(job["phase"], "failed")
        self.assertEqual(len(self.baidu.transfer_calls), 1)
        self.baidu.cloud_missing = False
        self.app.action(job_id, "retry")
        job = self.execute_job(job_id)
        self.assertEqual(job["phase"], "ready_to_install", job["error"])
        self.assertEqual(len(self.baidu.transfer_calls), 2)
        self.assertEqual([call[2] for call in self.baidu.transfer_calls], ["101", "102"])

    def test_changed_verified_volume_blocks_inspection_and_install(self):
        self.baidu.download_failure = 2
        job_id = self.new()
        job = self.execute_job(job_id)
        volume = Path(job["archive_files"][0]["local_path"])
        volume.write_bytes(b"x" * volume.stat().st_size)
        self.baidu.download_failure = None
        self.app.action(job_id, "retry")
        job = self.execute_job(job_id)
        self.assertEqual(job["phase"], "failed")
        self.assertIn("分卷校验失败", job["error"])
        self.assertEqual(self.extractor.inspect_calls, [])
        self.assertEqual(self.engine.install_calls, [])

    def test_success_retention_cleans_all_owned_volumes_and_package_only(self):
        job = self.execute_job(self.new())
        keep = Path(job["local_path"]).parent / "keep.txt"
        keep.write_text("not a task artifact")
        paths = [Path(v["local_path"]) for v in job["archive_files"]] + [Path(job["local_path"])]
        self.assertTrue(all(path.exists() for path in paths))
        self.app.cleanup_once(now=job["cleanup_at"] + 1)
        self.assertTrue(all(not path.exists() for path in paths))
        self.assertTrue(keep.exists())
        self.assertTrue(self.app.db.get_job(job["id"])["cleaned_at"])

    def test_cleanup_rechecks_all_volume_hashes_before_removing_package(self):
        job = self.execute_job(self.new())
        paths = [Path(v["local_path"]) for v in job["archive_files"]] + [Path(job["local_path"])]
        paths[1].write_bytes(b"x" * paths[1].stat().st_size)
        self.app.cleanup_once(now=job["cleanup_at"] + 1)
        self.assertTrue(all(path.exists() for path in paths))
        current = self.app.db.get_job(job["id"])
        self.assertIsNone(current["cleaned_at"])
        self.assertTrue(current["cleanup_error"])

    def test_cancel_during_extract_does_not_publish_or_install(self):
        self.extractor.cancel_during_extract = True
        job = self.execute_job(self.new())
        self.assertEqual(job["phase"], "cancelled")
        self.assertFalse(job["download_verified"])
        self.assertEqual(self.engine.install_calls, [])
        self.assertTrue(Path(job["extraction_temp"]).exists())
        self.assertTrue(all(Path(v["local_path"]).exists() for v in job["archive_files"]))

    def test_restart_during_extraction_requires_retry_and_reuses_downloads(self):
        self.extractor.expected_password = "right"
        job_id = self.new(archive_password="wrong", mode="download")
        self.execute_job(job_id)
        self.app.db.update(job_id, phase="extracting")
        self.restart()
        self.assertEqual(self.app.db.get_job(job_id)["phase"], "interrupted")
        self.app.action(job_id, "retry", {"archive_password": "right"})
        job = self.execute_job(job_id)
        self.assertEqual(job["phase"], "ready_to_install", job["error"])
        self.assertEqual(len(self.baidu.download_calls), 2)
        self.assertEqual(len(self.baidu.transfer_calls), 2)

    def test_waiting_selection_survives_restart_without_automatic_install(self):
        self.extractor.entries.append({"id": "two", "name": "update.pkg", "path": "update.pkg", "size": len(PAYLOAD)})
        job_id = self.new()
        self.execute_job(job_id)
        self.restart()
        job = self.app.db.get_job(job_id)
        self.assertEqual(job["phase"], "awaiting_package")
        self.assertEqual(len(job["extraction"]["packages"]), 2)
        self.assertEqual(self.engine.install_calls, [])


if __name__ == "__main__":
    unittest.main()
