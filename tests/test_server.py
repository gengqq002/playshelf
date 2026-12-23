"""Protocol and ownership tests. No real bdpan, accounts, or PS5 connections."""
import hashlib
import base64
import http.client
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import server


SHARE = "https://pan.baidu.com/s/1SyntheticShareForTests"
PAYLOAD = b"a harmless fake package used only by mocked adapters" * 100
NAME = "CD0000-CDRR00001_00-CHIPANDDALEPS400.PKG"
FILE = {"fs_id": "897211749520026", "name": NAME, "path": "/games/ps4/" + NAME,
        "size": len(PAYLOAD), "is_dir": False, "supported": True, "md5": ""}
FINGERPRINT = "5" * 64


class FakeBaidu:
    def __init__(self):
        self.browse_calls = []
        self.transfer_calls = []
        self.download_calls = []
        self.cloud_calls = 0
        self.cloud_missing = False
        self.cloud_wrong_size = False
        self.corrupt_download = False
        self.browse_error = False
        self.actual_file = dict(FILE)
        self.download_hook = None
        self.cloud_dir = None
        self.auth_calls = 0

    def auth_status(self):
        self.auth_calls += 1
        return True

    def browse(self, url, password, path, page):
        self.browse_calls.append((url, password, path, page))
        if self.browse_error:
            raise server.StoreError("分享已失效", 502)
        return {"items": [dict(self.actual_file)], "path": path, "page": page, "has_more": False}

    def transfer(self, url, password, fsid, target, cancel):
        self.transfer_calls.append((url, password, fsid, target))
        self.cloud_dir = target
        return {"status": "submitted", "task_id": "submitted-is-not-completed"}

    def cloud_files(self, target):
        self.cloud_calls += 1
        if self.cloud_missing:
            return []
        return [{**FILE, "path": target + "/" + NAME,
                 "size": len(PAYLOAD) + int(self.cloud_wrong_size),
                 "md5": hashlib.md5(PAYLOAD).hexdigest()}]

    def download(self, remote, local, cancel, progress):
        self.download_calls.append((remote, local))
        if self.download_hook:
            self.download_hook(local, progress, cancel)
            return
        progress("下载中 50% |example| (2.5/5 kB, 28 MB/s)")
        Path(local).write_bytes(b"bad" if self.corrupt_download else PAYLOAD)
        progress("下载中 100% |example| (5/5 kB, 28 MB/s)")
        return {"code": 0, "error": "", "data": {"local": str(local)}}


class FakeEngine:
    def __init__(self):
        self.install_calls = []
        self.preflight_calls = 0
        self.status_calls = 0
        self.readiness_calls = 0
        self.version_calls = 0
        self.present = False
        self.registered = True
        self.artifacts = []
        self.complete_inventory = True
        self.preflight_state = "not_installed"
        self.final_phase = "done"
        self.final_verdict = "installed"
        self.failure_reason = "sony_refused"
        self.finish_with_mismatch = False
        self.install_error = False

    def version(self):
        self.version_calls += 1
        return {"version": "12.6.30"}

    def request(self, path, data=None, timeout=15):
        if path == "/api/mgmt/call" and data["method"] == 56:
            entries = [{"title_id": "CDRR00001", "name": "Chip and Dale", "app_id": 0}] if self.present and self.registered else []
            raw = {"apps": entries, "source": "sqlite", "more": False, "total": len(entries), "next": len(entries)}
            return {"ok": True, "result": {"kind": "bytes", "body_b64": base64.b64encode(json.dumps(raw).encode()).decode()}}
        raise AssertionError("Unexpected fake Engine request: " + path)

    def readiness(self, address):
        self.readiness_calls += 1
        return {"ready": True}

    def volumes(self, address):
        return {"volumes": [{"path": "/mnt/ext1", "writable": True}]}

    def parse(self, path):
        return {"total_size": len(PAYLOAD), "head": {"title_id": "CDRR00001",
                "content_id": "CD0000-CDRR00001_00-CHIPANDDALEPS400", "category": "gd",
                "app_ver": "01.00", "fingerprint": FINGERPRINT, "package_type": "PS4GD"}}

    def artifact(self):
        return {"path": "/mnt/ext1/user/app/CDRR00001/app.pkg", "size": len(PAYLOAD),
                "fingerprint": FINGERPRINT, "content_id": "CD0000-CDRR00001_00-CHIPANDDALEPS400"}

    def apps(self, address):
        return {"incomplete": not self.complete_inventory, "registered_unavailable": False,
                "titles": [{"title_id": "CDRR00001"}] if self.present else []}

    def installed(self, address, title_id):
        return {"title_id": title_id, "artifacts": self.artifacts}

    def preflight(self, address, package, size):
        self.preflight_calls += 1
        return {"state": self.preflight_state}

    def install(self, address, path, package):
        self.install_calls.append((address, path, package))
        if self.install_error:
            raise server.StoreError("模拟提交超时", 504)
        return {"job": "test-engine-job", "ok": True}

    def job_status(self, job_id):
        self.status_calls += 1
        if self.final_phase == "done" and self.final_verdict == "installed":
            self.present = True
            self.artifacts = [self.artifact()]
            if self.finish_with_mismatch:
                self.artifacts[0]["fingerprint"] = "0" * 64
        return {"phase": self.final_phase, "verdict": self.final_verdict, "code": 0,
                "reason": self.failure_reason if self.final_phase == "failed" else None,
                "metrics": {"total_bytes": len(PAYLOAD), "served_bytes": len(PAYLOAD), "sony_rc": 0}}


class StoreCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        (root / "downloads").mkdir()
        (root / "web").mkdir()
        (root / "web" / "index.html").write_text("<!doctype html><title>test</title>", encoding="utf-8")
        self.config = server.Config(ps5_addr="192.168.1.100", data_dir=root / "state", download_root=root / "downloads",
                                    web_dir=root / "web", cloud_timeout=0, poll_interval=0,
                                    console_timeout=0, install_timeout=0)
        self.baidu = FakeBaidu()
        self.engine = FakeEngine()
        self.app = server.create_app(self.config, self.baidu, self.engine)

    def tearDown(self):
        self.app.close()
        self.app.db.conn.close()
        self.temp.cleanup()

    def new_job(self, **kwargs):
        data = {"share_url": SHARE, "share_pwd": "62b2", "file": dict(FILE),
                "title": "测试", "mode": "download_install", "retain_hours": 24}
        data.update(kwargs)
        return self.app.create_job(data)["id"]

    def test_complete_pipeline_and_actual_path(self):
        job_id = self.new_job()
        self.app.run_job(job_id)
        job = self.app.db.get_job(job_id)
        self.assertEqual(job["phase"], "completed", job["error"])
        self.assertEqual(job["installation"]["path"], "/mnt/ext1/user/app/CDRR00001/app.pkg")
        self.assertFalse(job["installation"]["reused"])
        self.assertEqual(job["transfer"]["bytes"], len(PAYLOAD))
        self.assertGreater(job["cleanup_at"], time.time() + 86390)
        target = self.baidu.transfer_calls[0][3]
        self.assertTrue(target.startswith("/apps/bdpan/PS5/"))
        self.assertFalse(target.endswith("/"))
        _, final, _ = self.app.job_paths(job)
        self.assertEqual(final.read_bytes(), PAYLOAD)
        self.assertEqual(job["local_md5"], hashlib.md5(PAYLOAD).hexdigest())

    def test_submitted_is_not_download_success_and_retry_does_not_resubmit(self):
        self.baidu.cloud_missing = True
        job_id = self.new_job()
        self.app.run_job(job_id)
        job = self.app.db.get_job(job_id)
        self.assertEqual(job["phase"], "failed")
        self.assertIn("未核验", job["error"])
        self.assertFalse(self.baidu.download_calls)
        self.app.action(job_id, "retry")
        self.app.run_job(job_id)
        self.assertEqual(len(self.baidu.transfer_calls), 1)
        self.assertEqual(self.engine.install_calls, [])

    def test_disk_package_without_system_registration_never_completes(self):
        self.engine.present = True
        self.engine.artifacts = [self.engine.artifact()]
        self.engine.registered = False
        jobid = self.new_job()
        self.app.run_job(jobid)
        job = self.app.db.get_job(jobid)
        self.assertEqual(job["phase"], "failed")
        self.assertIn("注册", job["error"])
        self.assertFalse(job.get("installation_verified"))
        self.assertIsNone(job["cleanup_at"])
        self.assertEqual(self.engine.install_calls, [])

    def test_unknown_install_blocks_console_mutation(self):
        jobid = self.new_job()
        self.app.db.update(jobid, phase="failed", install_attempted=True)
        with self.assertRaises(server.StoreError) as caught:
            self.app.console_mutation("preview", {"action": "uninstall", "title_id": "CDRR00001"})
        self.assertEqual(caught.exception.status, 409)

    def test_only_default_source_and_deletion_persists_after_restart(self):
        sources = self.app.sources.list_sources()
        self.assertEqual(len(sources), 1)
        self.assertEqual(sources[0]["seed_urls"], ["https://2468c.com/"])
        self.assertEqual(self.app.db.items("catalog"), [])
        self.app.sources.delete_source(sources[0]["id"])
        self.app.close()
        self.app.db.conn.close()
        self.app = server.create_app(self.config, self.baidu, self.engine)
        self.assertEqual(self.app.sources.list_sources(), [])

    def test_server_relists_and_rejects_client_forgery(self):
        for change in ({"size": 1}, {"fs_id": "999999"}, {"path": "/evil/" + NAME}):
            with self.subTest(change=change), self.assertRaises(server.StoreError):
                self.new_job(file={**FILE, **change})
        self.assertEqual(self.app.db.items("jobs"), [])

    def test_relist_on_worker_detects_changed_share(self):
        job_id = self.new_job()
        self.baidu.actual_file["size"] += 1
        self.app.run_job(job_id)
        self.assertEqual(self.app.db.get_job(job_id)["phase"], "failed")
        self.assertFalse(self.baidu.transfer_calls)

    def test_md5_failure_prevents_installation(self):
        self.baidu.corrupt_download = True
        job_id = self.new_job()
        self.app.run_job(job_id)
        job = self.app.db.get_job(job_id)
        self.assertEqual(job["phase"], "failed")
        self.assertIn("MD5", job["error"])
        self.assertFalse(self.engine.install_calls)
        self.assertFalse(self.app.job_paths(job)[1].exists())

    def test_encoded_baidu_identifier_requires_an_independent_package_proof(self):
        from package_integrity import PackageIntegrityError

        raw = "000000000g" + "0" * 22
        encoded = {"md5_raw": raw, "md5_encoding": "baidu_obfuscated",
                   "md5": server.normalize_baidu_md5(raw)}
        self.baidu.actual_file.update(encoded)
        cloud_files = self.baidu.cloud_files
        self.baidu.cloud_files = lambda target: [{**cloud_files(target)[0], **encoded}]
        for valid in (False, True):
            with self.subTest(valid=valid):
                job_id = self.new_job(mode="download")
                def inspect(path, *, progress, cancel):
                    self.assertEqual(Path(path).read_bytes(), PAYLOAD)
                    cancel()
                    progress(120, 120)
                    if not valid:
                        raise PackageIntegrityError("安装包未通过完整镜像校验")
                    return {"method": "ps5_fih_full", "ok": True, "checks": 12,
                            "verified_bytes": 120, "content_id": "TEST01234"}
                with patch("package_integrity.verify_fih", side_effect=inspect) as verifier:
                    self.app.run_job(job_id)
                verifier.assert_called_once()
                job = self.app.db.get_job(job_id)
                self.assertEqual(job["phase"], "ready_to_install" if valid else "failed", job["error"])
                _, final, temporary = self.app.job_paths(job)
                self.assertEqual(final.exists(), valid)
                self.assertEqual(temporary.exists(), not valid)
                self.assertEqual(bool(job.get("download_verified")), valid)
                if valid:
                    self.assertEqual(self.app.public_job(job)["verification_method"], "package_integrity")
                    self.assertNotEqual(job["local_md5"], job["cloud_file"]["md5"])
                    self.assertEqual(job["local_md5"], hashlib.md5(PAYLOAD).hexdigest())

    def test_plain_or_malformed_checksum_cannot_fall_back_to_package_check(self):
        raw = "000000000g" + "0" * 22
        encoded = {"md5_raw": raw, "md5_encoding": "baidu_obfuscated",
                   "md5": server.normalize_baidu_md5(raw)}
        cases = [({"md5": "1" * 32}, encoded), (encoded, {"md5": "1" * 32}),
                 ({}, {"md5": "1" * 32}), ({}, {**encoded, "md5_raw": "bad"})]
        for selected, cloud in cases:
            with self.subTest(cloud=cloud), patch("package_integrity.verify_fih") as verify:
                with self.assertRaises(server.StoreError):
                    self.app._verify_download_checksum("unused", None, "0" * 32, selected, cloud)
                verify.assert_not_called()

    def encoded_fih_download(self):
        raw = "000000000g" + "0" * 22
        encoded = {"md5_raw": raw, "md5_encoding": "baidu_obfuscated",
                   "md5": server.normalize_baidu_md5(raw)}
        self.baidu.actual_file.update(encoded)
        original = self.baidu.cloud_files
        self.baidu.cloud_files = lambda target: [{**original(target)[0], **encoded}]
        payload = b"\x7fFIH\x01\x00\x03\x00" + PAYLOAD[8:]
        self.baidu.download_hook = lambda local, *_: Path(local).write_bytes(payload)
        proof = {"method": "ps5_fih_full", "ok": True, "checks": 12,
                 "verified_bytes": len(payload) - 256, "content_id": "CD0000-CDRR00001_00-CHIPANDDALEPS400",
                 "scan_method": "single_pass", "file_size": len(payload), "hashed_bytes": len(payload),
                 "md5": hashlib.md5(payload).hexdigest(), "sha256": hashlib.sha256(payload).hexdigest()}
        return payload, proof

    def test_encoded_fih_hashes_and_install_precheck_share_one_full_scan(self):
        payload, proof = self.encoded_fih_download()
        self.app._hash_cache_supported = True
        job_id = self.new_job()
        observed = []
        def inspect(path, *, progress, cancel):
            self.assertEqual(Path(path).read_bytes(), payload)
            cancel()
            progress(len(payload), len(payload))
            observed.append(self.app.db.get_job(job_id)["verification"])
            return proof
        with patch("package_integrity.verify_fih", side_effect=inspect), patch("server.file_hashes") as hashes:
            self.app.run_job(job_id)
        hashes.assert_not_called()
        job = self.app.db.get_job(job_id)
        self.assertEqual(job["phase"], "completed", job.get("error"))
        self.assertEqual(len(self.engine.install_calls), 1)
        self.assertEqual(job["sha256"], proof["sha256"])
        self.assertEqual(job["local_md5"], proof["md5"])
        self.assertEqual(observed[0]["progress_scope"], "whole_file")
        self.assertLess(observed[0]["percent"], 100)

    def test_legacy_fih_helper_keeps_whole_file_hash_fallback(self):
        payload, proof = self.encoded_fih_download()
        legacy = {key: proof[key] for key in ("method", "ok", "checks", "verified_bytes", "content_id")}
        job_id = self.new_job(mode="download")
        with patch("package_integrity.verify_fih", return_value=legacy), patch("server.file_hashes", wraps=server.file_hashes) as hashes:
            self.app.run_job(job_id)
        self.assertEqual(hashes.call_count, 1)
        job = self.app.db.get_job(job_id)
        self.assertEqual(job["phase"], "ready_to_install", job.get("error"))
        self.assertEqual(job["sha256"], hashlib.sha256(payload).hexdigest())

    def test_fused_integrity_failure_keeps_partial_and_never_installs(self):
        from package_integrity import PackageIntegrityError
        self.encoded_fih_download()
        job_id = self.new_job()
        with patch("package_integrity.verify_fih", side_effect=PackageIntegrityError("数据块损坏")), patch("server.file_hashes") as hashes:
            self.app.run_job(job_id)
        hashes.assert_not_called()
        job = self.app.db.get_job(job_id)
        self.assertEqual(job["phase"], "failed")
        self.assertFalse(job.get("download_verified"))
        _, final, temporary = self.app.job_paths(job)
        self.assertTrue(temporary.exists())
        self.assertFalse(final.exists())
        self.assertEqual(self.engine.install_calls, [])

    def test_fused_proof_cannot_authorize_changed_file_or_different_content(self):
        for change_file in (True, False):
            with self.subTest(change_file=change_file):
                payload, proof = self.encoded_fih_download()
                job_id = self.new_job()
                def inspect(path, **kwargs):
                    if change_file:
                        before = Path(path).stat()
                        Path(path).write_bytes(payload[:-1] + b"x")
                        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns + 1_000_000_000))
                        return proof
                    return {**proof, "content_id": "DIFFERENT_CONTENT"}
                with patch("package_integrity.verify_fih", side_effect=inspect):
                    self.app.run_job(job_id)
                job = self.app.db.get_job(job_id)
                self.assertEqual(job["phase"], "failed", job.get("error"))
                self.assertFalse(job.get("install_attempted"))
                self.assertFalse(self.engine.install_calls)

    def test_preflight_conflict_blocks_install(self):
        for state in ("unknown", "installed", "conflict", "version_conflict"):
            with self.subTest(state=state):
                self.engine.preflight_state = state
                job_id = self.new_job()
                self.app.run_job(job_id)
                self.assertEqual(self.app.db.get_job(job_id)["phase"], "failed")
        self.assertFalse(self.engine.install_calls)

    def test_existing_different_fingerprint_blocks_install(self):
        self.engine.present = True
        self.engine.artifacts = [{**self.engine.artifact(), "fingerprint": "0" * 64}]
        job_id = self.new_job()
        self.app.run_job(job_id)
        self.assertEqual(self.app.db.get_job(job_id)["phase"], "failed")
        self.assertEqual(self.engine.preflight_calls, 0)
        self.assertFalse(self.engine.install_calls)

    def test_same_fingerprint_is_verified_reuse_without_fake_transfer(self):
        self.engine.present = True
        self.engine.artifacts = [self.engine.artifact()]
        job_id = self.new_job()
        self.app.run_job(job_id)
        job = self.app.db.get_job(job_id)
        self.assertEqual(job["phase"], "completed")
        self.assertTrue(job["installation"]["reused"])
        self.assertEqual(job["transfer"]["bytes"], 0)
        self.assertIsNone(job["transfer"]["percent"])
        self.assertFalse(self.engine.install_calls)

    def test_engine_failed_is_immediate_terminal_and_preserves_file(self):
        for reason in ("cancelled", "sony_refused"):
            with self.subTest(reason=reason):
                self.engine.final_phase = "failed"
                self.engine.failure_reason = reason
                job_id = self.new_job(retain_hours=0)
                self.app.run_job(job_id)
                job = self.app.db.get_job(job_id)
                self.assertEqual(job["phase"], "failed")
                self.assertIn(reason, job["error"])
                self.assertTrue(self.app.job_paths(job)[1].exists())
                self.assertFalse(job.get("installation_verified"))

    def test_done_does_not_skip_installed_fingerprint_check(self):
        self.engine.finish_with_mismatch = True
        job_id = self.new_job(retain_hours=0)
        self.app.run_job(job_id)
        job = self.app.db.get_job(job_id)
        self.assertEqual(job["phase"], "failed")
        self.assertTrue(self.app.job_paths(job)[1].exists())
        self.assertIsNone(job["cleanup_at"])

    def test_incomplete_inventory_blocks_install(self):
        self.engine.complete_inventory = False
        job_id = self.new_job()
        self.app.run_job(job_id)
        self.assertFalse(self.engine.install_calls)
        self.assertIn("库存不完整", self.app.db.get_job(job_id)["error"])

    def test_uncertain_install_post_is_not_replayed(self):
        self.engine.install_error = True
        job_id = self.new_job()
        self.app.run_job(job_id)
        self.assertEqual(len(self.engine.install_calls), 1)
        self.app.action(job_id, "retry")
        self.app.run_job(job_id)
        self.assertEqual(len(self.engine.install_calls), 1)
        self.assertIn("结果未知", self.app.db.get_job(job_id)["error"])

    def test_old_unverified_job_is_not_replayed_or_reclassified_as_reused(self):
        for verdict in ("unverified", "may_not_launch"):
            with self.subTest(verdict=verdict):
                self.engine.present = False
                self.engine.artifacts = []
                self.engine.final_verdict = verdict
                job_id = self.new_job(retain_hours=0)
                self.app.run_job(job_id)
                calls = len(self.engine.install_calls)
                self.assertEqual(self.app.db.get_job(job_id)["phase"], "failed")
                # Sony may have written a matching package despite an uncertain verdict.
                self.engine.present = True
                self.engine.artifacts = [self.engine.artifact()]
                self.app.action(job_id, "retry")
                self.app.run_job(job_id)
                job = self.app.db.get_job(job_id)
                self.assertEqual(job["phase"], "failed")
                self.assertEqual(len(self.engine.install_calls), calls)
                self.assertIsNone(job["cleanup_at"])
                self.assertTrue(self.app.job_paths(job)[1].exists())

    def test_download_only_then_install_without_live_share(self):
        job_id = self.new_job(mode="download")
        self.app.run_job(job_id)
        self.assertEqual(self.app.db.get_job(job_id)["phase"], "ready_to_install")
        self.assertFalse(self.engine.install_calls)
        self.baidu.browse_error = True
        self.app.action(job_id, "install")
        self.app.run_job(job_id)
        self.assertEqual(self.app.db.get_job(job_id)["phase"], "completed")
        self.assertEqual(len(self.baidu.download_calls), 1)

    def test_unknown_existing_file_never_overwritten(self):
        job_id = self.new_job()
        job = self.app.db.get_job(job_id)
        _, final, _ = self.app.job_paths(job, create=True)
        final.write_bytes(b"user content")
        self.app.run_job(job_id)
        self.assertEqual(final.read_bytes(), b"user content")
        self.assertFalse(self.baidu.transfer_calls)

    def test_cancel_download_and_reject_install_cancel(self):
        job_id = self.new_job()
        self.app.action(job_id, "cancel")
        self.app.run_job(job_id)
        self.assertEqual(self.app.db.get_job(job_id)["phase"], "cancelled")
        self.assertFalse(self.baidu.transfer_calls)
        self.app.db.update(job_id, phase="installing", engine_job="a")
        with self.assertRaises(server.StoreError) as context:
            self.app.action(job_id, "cancel")
        self.assertEqual(context.exception.status, 409)

    def test_public_cancel_capability_matches_action_for_all_task_states(self):
        job_id = self.new_job()
        for phase in sorted(server.RUNNING | server.TERMINAL | {"queued", "awaiting_package"}):
            for engine_job, attempted in ((None, False), ("engine-job", False), (None, True)):
                with self.subTest(phase=phase, engine_job=bool(engine_job), attempted=attempted):
                    job = self.app.db.update(job_id, phase=phase, engine_job=engine_job, install_attempted=attempted)
                    capability = self.app.public_job(job)["can_cancel"]
                    self.assertIsInstance(capability, bool)
                    if capability:
                        result = self.app.action(job_id, "cancel")
                        self.assertEqual(result["phase"], "cancelled")
                        self.assertIs(result["can_cancel"], False)
                    else:
                        with self.assertRaises(server.StoreError) as error:
                            self.app.action(job_id, "cancel")
                        self.assertEqual(error.exception.status, 409)

    def test_reboot_marks_running_interrupted_without_resubmission(self):
        job_id = self.new_job()
        self.app.db.update(job_id, phase="transferring_cloud", cloud_attempted=True)
        another = server.create_app(self.config, FakeBaidu(), FakeEngine())
        try:
            self.assertEqual(another.db.get_job(job_id)["phase"], "interrupted")
            self.assertEqual(another.baidu.transfer_calls, [])
            self.assertEqual(another.token, self.app.token)
        finally:
            another.close()
            another.db.conn.close()

    def test_cleanup_removes_only_verified_owned_file_after_retention(self):
        job_id = self.new_job()
        self.app.run_job(job_id)
        job = self.app.db.get_job(job_id)
        directory, final, _ = self.app.job_paths(job)
        stranger = directory / "user-library.pkg"
        stranger.write_bytes(b"keep me")
        self.app.cleanup_once(now=job["cleanup_at"] - 1)
        self.assertTrue(final.exists())
        self.app.cleanup_once(now=job["cleanup_at"] + 1)
        self.assertFalse(final.exists())
        self.assertTrue(stranger.exists())
        self.assertTrue(directory.exists())
        self.assertIsNotNone(self.app.db.get_job(job_id)["cleaned_at"])

    def test_immediate_and_forever_retention(self):
        immediate = self.new_job(retain_hours=0)
        self.app.run_job(immediate)
        self.assertIsNotNone(self.app.db.get_job(immediate)["cleaned_at"])
        forever = self.new_job(retain_hours=-1)
        self.app.run_job(forever)
        job = self.app.db.get_job(forever)
        self.assertIsNone(job["cleanup_at"])
        self.app.cleanup_once(now=time.time() + 10**9)
        self.assertTrue(self.app.job_paths(job)[1].exists())

    def test_cleanup_keeps_changed_file_and_uninstalled_download(self):
        downloaded = self.new_job(mode="download", retain_hours=0)
        self.app.run_job(downloaded)
        self.app.cleanup_once(now=time.time() + 10**9)
        self.assertTrue(self.app.job_paths(self.app.db.get_job(downloaded))[1].exists())
        installed = self.new_job()
        self.app.run_job(installed)
        job = self.app.db.get_job(installed)
        final = self.app.job_paths(job)[1]
        final.write_bytes(b"different user file")
        self.app.cleanup_once(now=job["cleanup_at"] + 1)
        self.assertEqual(final.read_bytes(), b"different user file")
        self.assertIsNotNone(self.app.db.get_job(installed)["cleanup_error"])

    def test_cleanup_preserves_replaced_file_even_with_identical_contents(self):
        job_id = self.new_job()
        self.app.run_job(job_id)
        job = self.app.db.get_job(job_id)
        directory, final, _ = self.app.job_paths(job)
        replacement = directory / "replacement.pkg"
        replacement.write_bytes(PAYLOAD)
        final.unlink()
        replacement.rename(final)
        self.app.cleanup_once(now=job["cleanup_at"] + 1)
        self.assertTrue(final.exists())
        self.assertIsNotNone(self.app.db.get_job(job_id)["cleanup_error"])

    def test_missing_storage_marker_blocks_writes(self):
        (self.config.download_root / ".ps5-store-storage-id").unlink()
        with self.assertRaises(server.StoreError):
            self.new_job()
        self.assertEqual(self.app.db.items("jobs"), [])

    def test_symlink_task_directory_is_rejected(self):
        job_id = self.new_job()
        job = self.app.db.get_job(job_id)
        outside = Path(self.temp.name) / "outside"
        outside.mkdir()
        try:
            (self.config.download_root / job_id).symlink_to(outside, target_is_directory=True)
        except OSError:
            self.skipTest("OS does not permit test symlinks")
        self.app.run_job(job_id)
        self.assertEqual(self.app.db.get_job(job_id)["phase"], "failed")
        self.assertEqual(list(outside.iterdir()), [])

    def test_status_caches_readonly_probes(self):
        first = self.app.status()
        self.assertTrue(first["engine"]["online"])
        for _ in range(4):
            self.app.status()
        self.assertEqual(self.engine.version_calls, 1)
        self.assertEqual(self.baidu.auth_calls, 1)

    def test_public_job_does_not_expose_private_tool_state(self):
        job_id = self.new_job()
        response = self.app.public_job(self.app.db.get_job(job_id))
        for key in ("share_pwd", "owner", "cloud_task_id", "engine_job", "sha256", "local_path"):
            self.assertNotIn(key, response)

    def test_progress_uses_cli_not_preallocated_file(self):
        def preallocated(local, progress, cancel):
            Path(local).write_bytes(PAYLOAD)
            job = self.app.db.get_job(job_id)
            self.assertEqual(job["download"]["bytes"], 0)
            progress("下载中 12% (1/5 kB, 28 MB/s)")
            # A first log event updates the DB even though the file has full size.
            job = self.app.db.get_job(job_id)
            self.assertEqual(job["download"]["percent"], 12)
            self.assertLess(job["download"]["bytes"], len(PAYLOAD))
        self.baidu.download_hook = preallocated
        job_id = self.new_job(mode="download")
        self.app.run_job(job_id)
        self.assertEqual(self.app.db.get_job(job_id)["phase"], "ready_to_install")


class ValidationCase(unittest.TestCase):
    def test_share_url_restrictions(self):
        for url in ("http://pan.baidu.com/s/abcdef", "https://pan.baidu.com.evil.test/s/abcdef",
                    "https://evil.test@pan.baidu.com/s/abcdef", "https://pan.baidu.com:81/s/abcdef",
                    "https://pan.baidu.com/s/%2e%2e", "https://pan.baidu.com/share/init?surl=x",
                    "file:///etc/passwd", "https://127.0.0.1/s/abcdef"):
            with self.subTest(url=url), self.assertRaises(server.StoreError):
                server.normalize_share(url)
        self.assertEqual(server.normalize_share(SHARE + "?pwd=62b2"), (SHARE, "62b2"))

    def test_filename_and_remote_path_restrictions(self):
        for name in ("../x.pkg", "..\\x.pkg", "x/y.pkg", "/x.pkg", "C:x.pkg", ".hidden.pkg", "x.pkg\x00", "x.pkg ", "CON.pkg"):
            with self.subTest(name=name), self.assertRaises(server.StoreError):
                server.valid_filename(name)
        for path in ("/a/../x.pkg", "relative/x.pkg", "/a\\x.pkg", "/a//x.pkg"):
            with self.subTest(path=path), self.assertRaises(server.StoreError):
                server.share_path(path)
        self.assertTrue(server.supported_filename("我的游戏.PKG"))
        self.assertFalse(server.supported_filename("bundle.zip"))

    def test_only_lan_console_ips(self):
        for address in ("8.8.8.8", "127.0.0.1", "0.0.0.0", "169.254.1.2", "example.com", "::1", "224.0.0.1"):
            with self.subTest(address=address), self.assertRaises(server.StoreError):
                server.valid_console_address(address)
        self.assertEqual(server.valid_console_address("192.168.1.100"), "192.168.1.100")

    def test_cli_exit_zero_business_failure(self):
        for obj in ({"error": "mkdir errno=20013"}, {"code": 1, "message": "failure"},
                    {"code": 0, "data": {"error": "failed"}}, {"status": "authorization_required", "auth_url": "secret"}):
            with self.subTest(obj=obj), self.assertRaises(server.StoreError):
                server.parse_cli_json(json.dumps(obj), 0)
        self.assertEqual(server.parse_cli_json('{"status":"submitted","task_id":"x"}')["status"], "submitted")
        with self.assertRaises(server.StoreError):
            server.parse_cli_json('{"code":0}', 1)

    def test_error_redacts_links_and_credentials(self):
        value = server.safe_error("bad https://private.test/dlink?token=supersecret access_token=abcdef")
        self.assertNotIn("supersecret", value)
        self.assertNotIn("abcdef", value)

    def test_progress_decimal_mb_and_integer_percent(self):
        result = server.download_progress("下载中 49% |log| (50/100 MB, 28 MB/s)", 100466688)
        self.assertEqual(result["speed_bps"], 28000000)
        self.assertEqual(result["percent"], 49)
        self.assertIsNone(server.download_progress("allocated 100 MB", 100466688))

    def test_engine_installs_with_safe_options(self):
        engine = server.EngineClient()
        package = FakeEngine().parse("unused")["head"]
        with patch.object(engine, "request", return_value={"ok": True, "job": "x"}) as call:
            engine.install("192.168.1.100", Path("/downloads/job/game.pkg"), package)
        path, payload = call.call_args.args
        self.assertEqual(path, "/api/pkg/install")
        self.assertEqual(payload["options"], {"delete_source_copy_after": False,
                         "console_path_fallback": False, "allow_destructive_reinstall": False})

    def test_publish_never_overwrites_existing_destination(self):
        with tempfile.TemporaryDirectory() as directory:
            source, target = Path(directory) / "a.part", Path(directory) / "a.pkg"
            source.write_bytes(b"new")
            target.write_bytes(b"existing user file")
            with self.assertRaises(OSError):
                server.publish_without_replace(source, target)
            self.assertEqual(target.read_bytes(), b"existing user file")
            self.assertEqual(source.read_bytes(), b"new")

    def test_baidu_adapter_preserves_large_string_ids_and_exact_arguments(self):
        class Runner:
            def run(self, argv, **kwargs):
                self.argv = argv
                return {"dir": "/games/ps4", "page": 1, "has_more": False,
                        "items": [{"fs_id": "9999999999999999999", "name": NAME,
                                   "path": "/games/ps4/" + NAME, "size": len(PAYLOAD), "is_dir": False}]}
        runner = Runner()
        client = server.BaiduClient(runner=runner)
        value = client.browse(SHARE, "62b2", "/games/ps4", 1)
        self.assertEqual(value["items"][0]["fs_id"], "9999999999999999999")
        self.assertTrue(value["items"][0]["supported"])
        self.assertEqual(runner.argv[:4], ["bdpan", "transfer", "list", SHARE])
        self.assertIn("--source-dir", runner.argv)
        self.assertIn("--json", runner.argv)

    def test_runner_drains_progress_and_checks_business_errors(self):
        runner = server.CommandRunner()
        progress = []
        script = 'import sys; sys.stderr.write("download 50% (1/2 MB, 5 MB/s)\\r"); sys.stderr.flush(); print(\'{"code":0,"error":""}\')'
        result = runner.run([sys.executable, "-c", script], timeout=5, progress=progress.append)
        self.assertEqual(result["code"], 0)
        self.assertTrue(any("50%" in line for line in progress))
        with self.assertRaises(server.StoreError):
            runner.run([sys.executable, "-c", 'print(\'{"error":"mkdir errno=20013"}\')'], timeout=5)

    def test_runner_cancel_terminates_child(self):
        event = threading.Event()
        timer = threading.Timer(0.15, event.set)
        timer.start()
        started = time.monotonic()
        try:
            with self.assertRaises(server.Cancelled):
                server.CommandRunner().run([sys.executable, "-c", "import time; time.sleep(30)"], timeout=5, cancel=event)
        finally:
            timer.cancel()
        self.assertLess(time.monotonic() - started, 4)


class HttpCase(unittest.TestCase):
    def setUp(self):
        StoreCase.setUp(self)
        self.httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(self.app))
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(2)
        StoreCase.tearDown(self)

    def request(self, method, path, body=None, token=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.httpd.server_port, timeout=3)
        headers = {"Content-Type": "application/json"}
        if token:
            headers["X-Store-Token"] = token
        connection.request(method, path, json.dumps(body) if body is not None else None, headers)
        response = connection.getresponse()
        raw = response.read()
        result = (response.status, dict(response.getheaders()), raw)
        connection.close()
        return result

    def test_auth_health_static_and_login(self):
        self.assertEqual(self.request("GET", "/api/health")[0], 200)
        self.assertEqual(self.request("GET", "/")[0], 200)
        self.assertEqual(self.request("GET", "/api/catalog")[0], 401)
        self.assertEqual(self.request("POST", "/api/login", {}, "wrong")[0], 401)
        status, headers, body = self.request("POST", "/api/login", {}, self.app.token)
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(body)["ok"])
        self.assertNotIn("Access-Control-Allow-Origin", headers)
        status, _, body = self.request("GET", "/api/catalog", token=self.app.token)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["items"], [])

    def test_remote_search_and_source_control_routes(self):
        identity = "a" * 32
        result_id = "b" * 32
        search_path = "/api/resource-searches"
        self.assertEqual(self.request("POST", search_path, {"query": "游戏"})[0], 401)
        with patch.object(self.app.resource_search, "enqueue", return_value={"id": identity, "status": "queued"}) as enqueue:
            status, _, body = self.request("POST", search_path, {"query": "游戏"}, self.app.token)
            self.assertEqual(status, 202)
            self.assertEqual(json.loads(body)["status"], "queued")
            enqueue.assert_called_once_with({"query": "游戏"})
        with patch.object(self.app.resource_search, "get", return_value={"id": identity, "results": []}):
            self.assertEqual(self.request("GET", search_path + "/" + identity, token=self.app.token)[0], 200)
        with patch.object(self.app.resource_search, "import_result", return_value={"id": result_id, "import_status": "queued"}) as importing:
            status, _, body = self.request("POST", search_path + "/" + identity + "/results/" + result_id + "/import", {}, self.app.token)
            self.assertEqual(status, 202)
            self.assertEqual(json.loads(body)["id"], result_id)
            importing.assert_called_once_with(identity, result_id)
        for action in ("pause", "resume", "cancel"):
            with patch.object(self.app.sources, action + "_run", return_value={"id": identity}) as method:
                self.assertEqual(self.request("POST", "/api/source-runs/" + identity + "/" + action, {}, self.app.token)[0], 200)
                method.assert_called_once_with(identity)

    def test_manual_resource_channels_and_torrent_round_trip(self):
        import base64

        samples = {
            "baidu": SHARE, "quark": "https://pan.quark.cn/s/exampleShare?pwd=abcd",
            "115": "https://115.com/s/exampleShare?password=abcd",
            "magnet": "magnet:?xt=urn:btih:" + "12" * 20,
            "torrent": "https://example.org/demo.torrent",
            "direct": "https://example.org/download?id=demo",
        }
        for provider, url in samples.items():
            with self.subTest(provider=provider):
                status, _, result = self.request("POST", "/api/catalog", {"title": "Example", "share_url": url}, self.app.token)
                self.assertEqual(status, 201, result)
                self.assertEqual(json.loads(result)["provider"], provider)
        seed = b"d4:infod6:lengthi1e4:name4:demo12:piece lengthi16384e6:pieces20:" + b"p" * 20 + b"ee"
        payload = {"title": "Example", "filename": "示例.torrent", "content": base64.b64encode(seed).decode()}
        path = "/api/catalog/torrents"
        self.assertEqual(self.request("POST", path, payload)[0], 401)
        status, _, body = self.request("POST", path, payload, self.app.token)
        self.assertEqual(status, 201, body)
        file_url = json.loads(body)["share_url"]
        self.assertEqual(self.request("GET", file_url)[0], 401)
        status, headers, result = self.request("GET", file_url, token=self.app.token)
        self.assertEqual((status, result), (200, seed))
        self.assertEqual(headers["Content-Type"], "application/x-bittorrent")
        self.assertIn("attachment;", headers["Content-Disposition"])
        self.assertEqual(self.request("POST", path, {**payload, "content": "YWJj"}, self.app.token)[0], 400)
        self.assertEqual(self.request("POST", path, {**payload, "filename": "../wrong.torrent"}, self.app.token)[0], 400)
        items = json.loads(self.request("GET", "/api/catalog", token=self.app.token)[2])
        variants = items["games"][0]["variants"]
        self.assertEqual({v["provider"] for v in variants}, set(samples))
        self.assertTrue(any(v.get("torrent_filename") == "示例.torrent" and v["share_url"] == file_url for v in variants))
        self.assertEqual(self.app.db.items("jobs"), [])

    def test_console_cover_requires_auth_and_keeps_cache_after_settings(self):
        path = '/api/console/apps/CUSA04692/cover'
        with patch.object(self.app.console, 'cover', return_value={'cover': '/covers/' + 'a'*64 + '.jpg'}) as cover:
            self.assertEqual(self.request('GET', path)[0], 401)
            cover.assert_not_called()
            status, _, raw = self.request('GET', path, token=self.app.token)
            self.assertEqual(status, 200)
            self.assertTrue(json.loads(raw)['cover'].startswith('/covers/'))
            cover.assert_called_once_with('CUSA04692')
        self.app.change_settings({'console_cleanup_roots': ['/data/ps5-store']})
        self.assertIs(self.app.console.cover_cache, self.app.sources.cover_cache)

    def test_catalog_groups_variants_without_rewriting_source_records(self):
        for index, label in enumerate(("01.800.700 FPKG 格式", "01.800.905 PKG 格式", "01.000 文件夹格式")):
            self.app.db.add_catalog({"id": "variant-" + str(index), "title": "Demo Game", "platform": "PS5",
                                     "title_id": "PPSA12345", "share_url": "https://pan.baidu.com/s/1ExampleShare" + str(index),
                                     "option_label": "游戏版本：01.000/01.800；格式：文件压缩包/exFAT/FPKG/ZSTD；备注：" + label})
        before = self.app.db.items("catalog")
        status, _, body = self.request("GET", "/api/catalog", token=self.app.token)
        result = json.loads(body)
        self.assertEqual(status, 200)
        self.assertEqual(len(result["items"]), 3)
        self.assertEqual(len(result["games"]), 1)
        game = result["games"][0]
        self.assertEqual(game["supported_count"], 2)
        self.assertEqual(game["unsupported_count"], 1)
        self.assertEqual(set(game["package_formats"]), {"PKG", "FPKG"})
        self.assertEqual(game["title_ids"], [])
        self.assertEqual(self.app.db.items("catalog"), before)

    def test_api_and_static_traversal_are_rejected(self):
        self.assertEqual(self.request("GET", "/api/nonexistent")[0], 401)
        for path in ("/%2e%2e/state/admin-token", "/.hidden", "/../state/admin-token"):
            self.assertEqual(self.request("GET", path)[0], 404)

    def test_source_delete_is_authenticated_and_preserves_resources_and_jobs(self):
        source = self.app.sources.list_sources()[0]
        resource = self.app.add_catalog({"title": "保留的资源", "share_url": SHARE})
        job = self.app.create_job({"share_url": SHARE, "file": FILE, "mode": "download"})
        path = "/api/sources/" + source["id"] + "/delete"
        self.assertEqual(self.request("POST", path, {})[0], 401)
        status, _, body = self.request("POST", path, {}, self.app.token)
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(body)["deleted"])
        self.assertTrue(json.loads(body)["cache_retained"])
        self.assertEqual(self.app.sources.list_sources(), [])
        self.assertEqual(self.app.db.items("catalog")[0]["id"], resource["id"])
        self.assertEqual(self.app.db.get_job(job["id"])["phase"], "queued")


if __name__ == "__main__":
    unittest.main()
