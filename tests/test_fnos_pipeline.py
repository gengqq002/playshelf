"""Real adapter/state integration with synthetic downloads; no LAN access."""
import copy
from pathlib import Path
import unittest
from unittest.mock import patch

import fnos_download as fn
import server
from cache_manager import CacheError
import test_archive_pipeline as archive_fixtures
from test_fnos_download import FakeFnos
from test_fnos_store import configured_store, MARKER


class MultiVolumeFnos(FakeFnos):
    def __init__(self, mapping, baidu):
        super().__init__(mapping, {}, b"")
        self.baidu = baidu
        self.fail_second_submission = False
        self.failed_second = False
        self.persisted_submission_checks = []
        self.on_submit = None

    def file_ls(self, remote):
        return [{"name": ".playshelf-map-" + MARKER, "size": 32}]

    def info(self, fsids, **kwargs):
        self.cloud = copy.deepcopy(next(v for v in self.baidu.cloud.values() if str(v["fs_id"]) == str(fsids[0])))
        self.payload = self.baidu.content[self.cloud["fs_id"]]
        return super().info(fsids, **kwargs)

    def submit_download(self, remote, fsid, **kwargs):
        if self.on_submit:
            self.on_submit(remote, fsid)
        result = super().submit_download(remote, fsid, **kwargs)
        if self.fail_second_submission and len(self.submissions) == 2 and not self.failed_second:
            self.failed_second = True
            self.hide_tasks = True
            raise fn.FnosError("模拟飞牛提交结果丢失", 504, "timeout")
        return result


class FnosPipelineTests(unittest.TestCase):
    setUp = archive_fixtures.ArchivePipelineTests.setUp
    tearDown = archive_fixtures.ArchivePipelineTests.tearDown
    new = archive_fixtures.ArchivePipelineTests.new

    def prepare(self):
        self.app.fnos, _ = configured_store(self.app.root, self.config.data_dir)
        self.app.fnos.expected_uk = "101"
        mapping = self.app.fnos.mapping()
        self.fnos = MultiVolumeFnos(mapping, self.baidu)
        self.app.fnos.client = self.fnos
        self.app.change_settings({"download_backend": "fnos"})

    def run_job(self, identity):
        original = fn.FnosDownloader
        def immediate(*args, **kwargs):
            return original(*args, **kwargs, poll_interval=0, discovery_timeout=0, pause_timeout=0)
        with patch.object(fn, "FnosDownloader", side_effect=immediate):
            self.app.run_job(identity)
        return self.app.db.get_job(identity)

    def test_each_volume_has_durable_submit_intent_and_real_byte_progress(self):
        self.prepare()
        identity = self.new()
        snapshots = []
        original = self.app.db.update
        def observe(job_id, **changes):
            result = original(job_id, **changes)
            if "download" in changes:
                snapshots.append(copy.deepcopy(changes["download"]))
            return result
        def check_intent(remote, fsid):
            records = self.app.db.get_job(identity)["fnos_downloads"]
            matches = [r for r in records.values() if r["remote_dir"] == remote]
            self.assertEqual(len(matches), 1)
            self.assertTrue(matches[0]["submit_attempted"])
            self.assertEqual(matches[0]["phase"], "submit_intent")
        self.fnos.on_submit = check_intent
        with patch.object(self.app.db, "update", side_effect=observe):
            job = self.run_job(identity)
        self.assertEqual(job["phase"], "completed", job["error"])
        self.assertTrue(job["installation_verified"])
        self.assertEqual(self.baidu.download_calls, [])
        self.assertEqual(len(self.fnos.submissions), 2)
        self.assertEqual(set(job["fnos_downloads"]), {"archive_0", "archive_1"})
        self.assertTrue(all(v["phase"] == "handed_off" for v in job["fnos_downloads"].values()))
        self.assertEqual(len(self.engine.install_calls), 1)
        self.assertTrue(any(0 < value["bytes"] < value["total_bytes"] for value in snapshots))
        self.assertEqual(snapshots[-1]["bytes"], sum(len(v) for v in self.baidu.content.values()))
        for volume in job["archive_files"]:
            self.assertTrue(Path(volume["local_path"]).is_file())
            self.assertEqual(Path(volume["local_path"]).stat().st_nlink, 1)

    def test_second_volume_unknown_submission_recovers_without_resending_first_or_second(self):
        self.prepare()
        self.fnos.fail_second_submission = True
        identity = self.new()
        first = self.run_job(identity)
        self.assertEqual(first["phase"], "failed")
        self.assertTrue(first["archive_files"][0]["download_complete"])
        self.assertFalse(first["archive_files"][1].get("download_complete"))
        self.assertEqual(first["fnos_downloads"]["archive_1"]["phase"], "submission_unknown")
        self.assertEqual(len(self.fnos.submissions), 2)
        self.assertEqual(self.engine.install_calls, [])
        self.fnos.hide_tasks = False
        self.app.action(identity, "retry")
        job = self.run_job(identity)
        self.assertEqual(job["phase"], "completed", job["error"])
        self.assertEqual(len(self.fnos.submissions), 2)
        self.assertEqual(len(self.baidu.transfer_calls), 2)
        self.assertEqual(self.baidu.download_calls, [])

    def test_completed_handoff_survives_hash_interruption_without_overwrite_or_redownload(self):
        self.prepare()
        identity = self.new()
        original = self.app._hash_file
        stopped = False
        def interrupt(job_id, path, *args, **kwargs):
            nonlocal stopped
            if not stopped:
                stopped = True
                self.app.action(job_id, "cancel")
            return original(job_id, path, *args, **kwargs)
        with patch.object(self.app, "_hash_file", side_effect=interrupt):
            first = self.run_job(identity)
        self.assertEqual(first["phase"], "cancelled")
        target = Path(first["archive_files"][0]["temporary_path"])
        before = server.file_identity(target)
        self.assertEqual(first["fnos_downloads"]["archive_0"]["phase"], "handed_off")
        self.app.db.update(identity, phase="interrupted")
        self.app.action(identity, "retry")
        job = self.run_job(identity)
        self.assertEqual(job["phase"], "completed", job["error"])
        self.assertEqual(server.file_identity(Path(job["archive_files"][0]["local_path"])), before)
        self.assertEqual(len(self.fnos.submissions), 2)

    def test_hidden_fnos_staging_cannot_be_previewed_or_deleted_with_job_cleanup(self):
        self.prepare()
        identity = self.new(retain_hours=0)
        stage = self.app.fnos.root
        active = stage / ("op-" + "f" * 32)
        active.mkdir()
        partial = active / "active.pkg.baiduyun.p.downloading"
        partial.write_bytes(b"active synthetic remote download")
        for relative in (".fnos-staging", str(partial.relative_to(self.app.root)).replace("\\", "/")):
            with self.assertRaises(CacheError):
                self.app.cache.preview({"paths": [relative]})
        self.assertNotIn(".fnos-staging", [entry["name"] for entry in self.app.cache.list()["entries"]])
        job = self.run_job(identity)
        self.assertEqual(job["phase"], "completed", job["error"])
        self.app.cleanup_once()
        self.assertEqual(partial.read_bytes(), b"active synthetic remote download")
        self.assertTrue((stage / (".playshelf-map-" + MARKER)).is_file())



if __name__ == "__main__":
    unittest.main()
