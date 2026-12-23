"""One archive, several real component identities; all I/O stays in test fixtures."""
import copy
import hashlib
import http.client
import json
from pathlib import Path
import tempfile
import threading
import unittest

import server
from archive_support import ArchiveError
from test_archive_pipeline import ArchiveBaidu, Extractor
from test_server import FakeEngine, PAYLOAD, SHARE


class BundleExtractor(Extractor):
    def __init__(self):
        super().__init__()
        self.entries = [{"id": f"addon-{i}", "name": f"addon-{i}.pkg", "path": f"DLC/addon-{i}.pkg",
                         "size": len(PAYLOAD)} for i in range(1, 4)]
        self.fail_member = None
        self.before_extract = None

    def extract(self, entry_path, candidate, target, password="", cancel=None, progress=None):
        if self.before_extract:
            self.before_extract(candidate)
        if candidate["id"] == self.fail_member:
            raise ArchiveError("synthetic extraction interrupted")
        return super().extract(entry_path, candidate, target, password, cancel, progress)


class BundleEngine(FakeEngine):
    """Return bound PS5Upload receipts and distinct DLC Content IDs."""
    def __init__(self, extractor):
        super().__init__()
        self.extractor = extractor
        self.engine_jobs = {}
        self.failed_content = None
        self.status_hook = None

    def parse(self, path):
        name = Path(path).name
        candidate = next(item for item in self.extractor.entries
                         if hashlib.sha256(item["id"].encode()).hexdigest()[:24] in name)
        index = int(candidate["id"].split("-")[-1])
        return {"total_size": len(PAYLOAD), "head": {
            "title_id": "CUSA12345", "content_id": f"UP0000-CUSA12345_00-ADDON{index:011d}",
            "category": "ac", "app_ver": "01.00", "package_type": "PS4AC",
            "fingerprint": hashlib.sha256(candidate["id"].encode()).hexdigest()}}

    def preflight(self, address, package, size):
        exact = any(row["content_id"] == package["content_id"] for row in self.artifacts)
        return {"title_id": package["title_id"], "category": "ac",
                "state": "installed" if exact else "different_version_installed" if self.artifacts else "not_installed",
                "installed_artifacts": copy.deepcopy(self.artifacts)}

    def install(self, address, path, package):
        self.install_calls.append((address, str(path), copy.deepcopy(package)))
        identity = "install-" + package["content_id"]
        self.engine_jobs[identity] = (address, copy.deepcopy(package))
        return {"ok": True, "job": identity}

    def job_status(self, identity):
        address, package = self.engine_jobs[identity]
        if self.status_hook:
            self.status_hook(package)
        failed = package["content_id"] == self.failed_content
        if not failed and not any(item["content_id"] == package["content_id"] for item in self.artifacts):
            self.artifacts.append({"kind": "dlc", "path": "/mnt/ext1/user/addcont/CUSA12345/"
                                   + package["content_id"].split("-")[-1] + "/ac.pkg",
                                   "size": len(PAYLOAD), "content_id": package["content_id"],
                                   "fingerprint": package["fingerprint"]})
        return {"job": identity, "ps5_addr": address, "title_id": package["title_id"],
                "content_id": package["content_id"], "package_type": package["package_type"],
                "route": "stream", "phase": "failed" if failed else "done",
                "verdict": "failed" if failed else "installed", "code": 0,
                "reason": "synthetic failure" if failed else None,
                "metrics": {"total_bytes": len(PAYLOAD), "served_bytes": len(PAYLOAD), "sony_rc": 0}}


class PackageBundleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="playshelf-bundle-tests-")
        root = Path(self.temp.name)
        (root / "downloads").mkdir()
        self.config = server.Config(ps5_addr="192.168.1.100", data_dir=root / "state", download_root=root / "downloads",
                                    cloud_timeout=0, poll_interval=0, console_timeout=0, install_timeout=0)
        self.baidu, self.extractor = ArchiveBaidu(), BundleExtractor()
        self.engine = BundleEngine(self.extractor)
        self.app = server.create_app(self.config, self.baidu, self.engine)
        self.app.archives.extractor = self.extractor

    def tearDown(self):
        self.app.close()
        self.app.db.conn.close()
        self.temp.cleanup()

    def new(self, mode="download_install", role="dlc", retain_hours=24, password=""):
        job_id = self.app.create_job({"share_url": SHARE, "share_pwd": "test", "file": dict(self.baidu.files[0]),
            "title": "Synthetic DLC collection", "archive": True, "archive_password": password,
            "mode": mode, "retain_hours": retain_hours})["id"]
        self.app.db.update(job_id, component_role=role)
        job = self.execute(job_id)
        self.assertEqual(job["phase"], "awaiting_package", job["error"])
        return job_id

    def execute(self, job_id):
        self.app.run_job(job_id)
        return self.app.db.get_job(job_id)

    def select(self, job_id, ids=None):
        return self.app.bundles.select(job_id, {"package_ids": ids or [x["id"] for x in self.extractor.entries]})

    def restart(self):
        self.app.close()
        self.app.db.conn.close()
        self.app = server.create_app(self.config, self.baidu, self.engine)
        self.app.archives.extractor = self.extractor

    def test_three_dlc_packages_share_volumes_and_verify_once_per_run(self):
        # Simulate the deployment's ctime-aware filesystem for this cache test.
        self.app._hash_cache_supported = True
        job_id = self.new(password="archive-test-secret")
        # Exercise saved CRC provenance, which must be freshly verified on a
        # new run but may be reused for unchanged volumes inside that run.
        saved = self.app.db.get_job(job_id)
        for volume in saved["archive_files"]:
            volume["verification_method"] = "archive_crc_sha256"
        self.app.db.update(job_id, archive_files=saved["archive_files"])
        initial_verifications = len(self.extractor.verify_calls)
        self.select(job_id)
        observed = []
        self.extractor.before_extract = lambda _: observed.append(self.app.db.get_job(job_id))
        job = self.execute(job_id)
        self.assertEqual(job["phase"], "completed", job["error"])
        self.assertEqual([item["state"] for item in job["package_bundle"]], ["completed"] * 3)
        self.assertEqual(len(self.engine.install_calls), 3)
        self.assertEqual(len({call[2]["content_id"] for call in self.engine.install_calls}), 3)
        self.assertEqual(len(self.baidu.download_calls), 2)
        self.assertEqual(len(self.baidu.transfer_calls), 2)
        self.assertEqual(len(self.extractor.verify_calls) - initial_verifications, 1)
        self.assertEqual([item["cleanup_at"] for item in observed], [None] * 3)
        self.assertEqual([len([x for x in item["package_bundle"] if x["state"] == "completed"])
                          for item in observed], [0, 1, 2])
        self.assertTrue(job["installation_verified"])
        self.assertTrue(job["cleanup_at"])
        self.assertEqual(job["archive_password"], "")
        public = self.app.public_job(job)
        self.assertEqual(len(public["package_bundle"]), 3)
        self.assertTrue(all(x["installation"]["state"] == "verified" for x in public["package_bundle"]))
        self.assertNotIn("snapshot", json.dumps(public))
        self.assertNotIn("archive-test-secret", json.dumps(public))

    def test_extraction_failure_retry_keeps_completed_member_and_volumes(self):
        job_id = self.new()
        self.select(job_id)
        self.extractor.fail_member = "addon-2"
        job = self.execute(job_id)
        self.assertEqual(job["phase"], "failed")
        self.assertEqual([x["state"] for x in job["package_bundle"]], ["completed", "pending", "pending"])
        first_receipt = copy.deepcopy(job["package_bundle"][0]["snapshot"]["engine_receipt"])
        self.assertIsNone(job["cleanup_at"])
        self.extractor.fail_member = None
        self.app.action(job_id, "retry")
        job = self.execute(job_id)
        self.assertEqual(job["phase"], "completed", job["error"])
        self.assertEqual(len(self.engine.install_calls), 3)
        self.assertEqual([call[1] for call in self.extractor.extract_calls], ["addon-1", "addon-2", "addon-3"])
        self.assertEqual(len(self.baidu.download_calls), 2)
        self.assertEqual(job["package_bundle"][0]["snapshot"]["engine_receipt"], first_receipt)

    def test_restart_rechecks_inflight_second_install_without_resubmission(self):
        job_id = self.new()
        self.select(job_id)
        def stop_on_second(package):
            if package["content_id"].endswith("00000000002"):
                self.app.stop_event.set()
                raise server.StoreError("synthetic restart", 503)
        self.engine.status_hook = stop_on_second
        job = self.execute(job_id)
        self.assertEqual(job["phase"], "interrupted")
        self.assertEqual(len(self.engine.install_calls), 2)
        self.assertEqual(job["package_bundle"][0]["state"], "completed")
        self.assertTrue(job["engine_job"])
        self.restart()
        self.engine.status_hook = None
        self.app.action(job_id, "retry")
        job = self.execute(job_id)
        self.assertEqual(job["phase"], "completed", job["error"])
        self.assertEqual(len(self.engine.install_calls), 3, "saved in-flight receipt must not be submitted again")
        self.assertEqual(len(self.extractor.extract_calls), 3)
        self.assertEqual(len(self.baidu.download_calls), 2)

    def test_download_only_waits_for_all_members_then_installs_existing_outputs(self):
        job_id = self.new(mode="download")
        self.select(job_id)
        job = self.execute(job_id)
        self.assertEqual(job["phase"], "ready_to_install", job["error"])
        self.assertEqual([x["state"] for x in job["package_bundle"]], ["ready"] * 3)
        self.assertEqual(len(self.engine.install_calls), 0)
        self.assertIsNone(job["cleanup_at"])
        outputs = [Path(item["snapshot"]["local_path"]) for item in job["package_bundle"]]
        self.assertTrue(all(path.exists() for path in outputs))
        self.restart()
        self.app.action(job_id, "install")
        self.assertEqual(self.app.db.get_job(job_id)["bundle_current"], "addon-1")
        job = self.execute(job_id)
        self.assertEqual(job["phase"], "completed", job["error"])
        self.assertEqual(len(self.engine.install_calls), 3)
        self.assertEqual(len(self.extractor.extract_calls), 3, "already extracted members must not be extracted again")
        self.assertEqual(len(self.baidu.download_calls), 2)

    def test_member_transitions_keep_bound_console_when_global_default_changes(self):
        job_id = self.new()
        self.app.db.update(job_id, console_address=self.config.ps5_addr)
        self.select(job_id)
        self.engine.status_hook = lambda _: self.app.db.set_setting("ps5_addr", "192.0.2.20")
        job = self.execute(job_id)
        self.assertEqual(job["phase"], "completed", job["error"])
        self.assertEqual([call[0] for call in self.engine.install_calls], [self.config.ps5_addr] * 3)
        self.assertEqual(job["console_address"], self.config.ps5_addr)
        self.assertTrue(all(item["snapshot"]["console_address"] == self.config.ps5_addr
                            for item in job["package_bundle"]))
        self.assertEqual(self.app.db.setting("ps5_addr"), "192.0.2.20")

    def test_prepare_install_does_not_clear_binding_with_old_download_snapshots(self):
        job_id = self.new(mode="download")
        self.select(job_id)
        job = self.execute(job_id)
        self.assertTrue(all(not item["snapshot"].get("console_address") for item in job["package_bundle"]))
        self.app.db.update(job_id, console_address=self.config.ps5_addr)
        self.app.db.set_setting("ps5_addr", "192.0.2.20")
        self.app.action(job_id, "install")
        self.assertEqual(self.app.db.get_job(job_id)["console_address"], self.config.ps5_addr)
        job = self.execute(job_id)
        self.assertEqual(job["phase"], "completed", job["error"])
        self.assertEqual([call[0] for call in self.engine.install_calls], [self.config.ps5_addr] * 3)

    def test_prepare_install_recovers_lost_binding_from_prior_member_snapshot(self):
        job_id = self.new(mode="download")
        self.select(job_id)
        job = self.execute(job_id)
        job["package_bundle"][0]["snapshot"]["console_address"] = self.config.ps5_addr
        self.app.db.update(job_id, package_bundle=job["package_bundle"], console_address=None)
        self.app.db.set_setting("ps5_addr", "192.0.2.20")
        self.app.action(job_id, "install")
        job = self.execute(job_id)
        self.assertEqual(job["phase"], "completed", job["error"])
        self.assertEqual([call[0] for call in self.engine.install_calls], [self.config.ps5_addr] * 3)

    def test_conflicting_snapshot_cannot_rebind_bundle_in_prepare_or_advance(self):
        job_id = self.new(mode="download")
        self.select(job_id)
        job = self.execute(job_id)
        job["package_bundle"][0]["snapshot"]["console_address"] = "192.0.2.20"
        self.app.db.update(job_id, package_bundle=job["package_bundle"], console_address=self.config.ps5_addr)
        before = self.app.db.get_job(job_id)
        with self.assertRaisesRegex(server.StoreError, "不同主机"):
            self.app.bundles.prepare_install(job_id)
        self.assertEqual(self.app.db.get_job(job_id), before)
        # No mutation or resubmission when an older saved member contradicts
        # the current task's fixed console, including download-only members.
        job["package_bundle"][0]["state"] = "completed"
        self.app.db.update(job_id, package_bundle=job["package_bundle"], bundle_current="addon-1",
                           mode="download_install")
        before = self.app.db.get_job(job_id)
        with self.assertRaisesRegex(server.StoreError, "不同主机"):
            self.app.bundles.advance(job_id)
        self.assertEqual(self.app.db.get_job(job_id), before)
        self.assertEqual(self.engine.install_calls, [])

    def test_base_and_update_cannot_select_multiple_versions(self):
        for role in ("base", "update"):
            with self.subTest(role=role):
                job_id = self.new(role=role)
                with self.assertRaises(server.StoreError):
                    self.select(job_id)
                self.assertEqual(self.app.db.get_job(job_id)["phase"], "awaiting_package")
                result = self.select(job_id, ["addon-1"])
                self.assertEqual(len(result["package_bundle"]), 1)
                self.app.action(job_id, "cancel")

    def test_invalid_candidate_lists_do_not_mutate_or_start_tasks(self):
        job_id = self.new()
        for ids in ([], ["addon-1", "addon-1"], ["../../outside.pkg"], "addon-1", [None], ["addon-1"] * 101):
            with self.subTest(ids=ids), self.assertRaises(server.StoreError):
                self.app.bundles.select(job_id, {"package_ids": ids})
            self.assertEqual(self.app.db.get_job(job_id)["phase"], "awaiting_package")
        self.assertEqual(len(self.engine.install_calls), 0)

    def test_retention_removes_every_output_and_volume_but_preserves_task_record(self):
        job_id = self.new()
        self.select(job_id)
        job = self.execute(job_id)
        self.assertEqual(job["phase"], "completed", job["error"])
        outputs = [Path(x["snapshot"]["local_path"]) for x in job["package_bundle"]]
        volumes = [Path(x["local_path"]) for x in job["archive_files"]]
        directory = outputs[0].parent
        self.assertTrue(all(path.exists() for path in outputs + volumes))
        self.app.cleanup_once(now=job["cleanup_at"] + 1)
        self.assertFalse(directory.exists())
        self.assertTrue(all(not path.exists() for path in outputs + volumes))
        saved = self.app.db.get_job(job_id)
        self.assertEqual(saved["phase"], "completed")
        self.assertTrue(saved["cleaned_at"])
        self.assertEqual(len(saved["package_bundle"]), 3)

    def test_changed_earlier_output_aborts_all_cleanup(self):
        job_id = self.new()
        self.select(job_id)
        job = self.execute(job_id)
        outputs = [Path(x["snapshot"]["local_path"]) for x in job["package_bundle"]]
        outputs[0].write_bytes(b"x" * outputs[0].stat().st_size)
        self.app.cleanup_once(now=job["cleanup_at"] + 1)
        self.assertTrue(all(path.exists() for path in outputs))
        self.assertTrue(all(Path(x["local_path"]).exists() for x in job["archive_files"]))
        self.assertIsNone(self.app.db.get_job(job_id)["cleaned_at"])
        self.assertTrue(self.app.db.get_job(job_id)["cleanup_error"])

    def test_zero_retention_cleans_only_after_last_member(self):
        job_id = self.new(retain_hours=0)
        self.select(job_id)
        protected = []
        def inspect_previous(candidate):
            current = self.app.db.get_job(job_id)
            if candidate["id"] != "addon-1":
                protected.append(all(Path(item["snapshot"]["local_path"]).exists()
                    for item in current["package_bundle"] if item["state"] == "completed"))
        self.extractor.before_extract = inspect_previous
        job = self.execute(job_id)
        self.assertEqual(protected, [True, True])
        self.assertEqual(job["phase"], "completed", job["error"])
        self.assertTrue(job["cleaned_at"])
        self.assertFalse(Path(job["local_path"]).parent.exists())
        self.assertEqual(len(self.engine.install_calls), 3)
        self.assertTrue(all(item["state"] == "completed" for item in job["package_bundle"]))

    def test_http_select_packages_keeps_authentication_and_returns_bundle(self):
        job_id = self.new()
        httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(self.app))
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            for token, expected in ((None, 401), (self.app.token, 200)):
                connection = http.client.HTTPConnection("127.0.0.1", httpd.server_port, timeout=3)
                headers = {"Content-Type": "application/json"}
                if token:
                    headers["X-Store-Token"] = token
                connection.request("POST", f"/api/jobs/{job_id}/select-packages",
                    json.dumps({"package_ids": ["addon-1", "addon-2"]}), headers)
                response = connection.getresponse()
                payload = json.loads(response.read())
                connection.close()
                self.assertEqual(response.status, expected, payload)
                if expected == 200:
                    self.assertEqual(payload["phase"], "queued")
                    self.assertEqual(len(payload["package_bundle"]), 2)
        finally:
            httpd.shutdown()
            httpd.server_close()
            thread.join(2)


if __name__ == "__main__":
    unittest.main()
