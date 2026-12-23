"""Real adapter/state integration with synthetic downloads; no LAN access."""
import copy
import hashlib
from pathlib import Path, PurePosixPath
import unittest
from unittest.mock import patch

import fnos_download as fn
import server
from cache_manager import CacheError
import test_archive_pipeline as archive_fixtures
from test_fnos_download import FakeFnos
from test_fnos_store import configured_store, MARKER
from test_server import FILE, PAYLOAD, SHARE


class MultiVolumeFnos(FakeFnos):
    def __init__(self, mapping, baidu):
        super().__init__(mapping, {}, b"")
        self.baidu = baidu
        self.fail_second_submission = False
        self.failed_second = False
        self.share_calls = []
        self.on_submit = None
        self.on_move = None
        self.personal = {}
        self.cloud_mkdir("/我的资源")

    def cloud_mkdir(self, path, **kwargs):
        assert path not in self.personal
        self.personal[path] = {"fs_id": str(len(self.personal) + 1), "server_filename": PurePosixPath(path).name,
                               "path": path, "size": 0, "isdir": 1}

    def ls(self, folder, *, page=1, limit=100, **kwargs):
        assert folder == "/" or self.personal[folder]["isdir"] == 1
        items = [entry for path, entry in sorted(self.personal.items()) if str(PurePosixPath(path).parent) == folder]
        return {"list": copy.deepcopy(items[(page - 1) * limit:page * limit])}

    def cloud_move(self, source, dest_dir, **kwargs):
        target = dest_dir + "/" + PurePosixPath(source).name
        assert self.personal[dest_dir]["isdir"] == 1 and target not in self.personal
        if self.on_move:
            self.on_move(source, target)
        self.personal[target] = {**self.personal.pop(source), "path": target}

    def file_ls(self, remote):
        return [{"name": ".playshelf-map-" + MARKER, "size": 32}]

    def info(self, fsids, **kwargs):
        raise AssertionError("The fnOS account cannot look up a bdpan account's personal file ID")

    def share_save(self, url, remote, fsid, *, password="", cancel=None):
        file = next(v for v in self.baidu.files if v["fs_id"] == fsid)
        self.share_calls.append((url, password, fsid))
        self.payload = self.baidu.content[fsid]
        self.cloud = {**file, "path": "/我的资源/" + file["name"], "fs_id": str(int(fsid) + 50000)}
        self.personal[self.cloud["path"]] = {"path": self.cloud["path"], "server_filename": file["name"],
            "fs_id": self.cloud["fs_id"], "size": file["size"], "isdir": 0,
            "md5": hashlib.md5(self.payload).hexdigest()}
        if self.on_submit:
            self.on_submit(remote, fsid)
        result = super().submit_download(remote, self.cloud["fs_id"], cancel=cancel)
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
        self.assertTrue(self.baidu.browse_calls)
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
        with patch.object(self.app.db, "update", side_effect=observe), \
             patch.object(self.baidu, "browse", side_effect=AssertionError("unexpected CLI browse after creation")):
            job = self.run_job(identity)
        self.assertEqual(job["phase"], "completed", job["error"])
        self.assertTrue(job["installation_verified"])
        self.assertEqual(self.baidu.transfer_calls, [])
        self.assertEqual(self.baidu.download_calls, [])
        self.assertEqual(self.fnos.share_calls, [(SHARE, "62b2", item["fs_id"]) for item in self.baidu.files])
        self.assertEqual(len(self.fnos.submissions), 2)
        self.assertEqual(set(job["fnos_downloads"]), {"archive_0", "archive_1"})
        self.assertTrue(all(v["phase"] == "handed_off" for v in job["fnos_downloads"].values()))
        self.assertEqual(len(self.engine.install_calls), 1)
        self.assertTrue(any(0 < value["bytes"] < value["total_bytes"] for value in snapshots))
        self.assertEqual(snapshots[-1]["bytes"], sum(len(v) for v in self.baidu.content.values()))
        for volume in job["archive_files"]:
            self.assertTrue(Path(volume["local_path"]).is_file())
            self.assertEqual(Path(volume["local_path"]).stat().st_nlink, 1)

    def test_fnos_files_exact_new_cloud_id_after_verified_nas_handoff(self):
        self.prepare()
        identity = self.new(mode="download")
        moved = []
        def after_handoff(source, target):
            operations = self.app.db.get_job(identity)["fnos_downloads"]
            operation = next(v for v in operations.values() if v.get("actual_cloud_path") == source)
            self.assertTrue(operation.get("handoff_final_identity"))
            self.assertEqual(operation["phase"], "handed_off")
            self.assertTrue(Path(operation["temporary"]).is_file())
            moved.append((source, target, operation["source_metadata"]["fs_id"]))
        self.fnos.on_move = after_handoff
        job = self.run_job(identity)
        self.assertEqual(job["phase"], "ready_to_install", job["error"])
        self.assertEqual(len(moved), 2)
        for source, target, fsid in moved:
            self.assertNotIn(source, self.fnos.personal)
            self.assertTrue(target.startswith("/PS5/"))
            self.assertEqual(self.fnos.personal[target]["fs_id"], fsid)
        self.assertTrue(all(op["cloud_filing"]["status"] == "filed" for op in job["fnos_downloads"].values()))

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
        self.assertEqual(self.baidu.transfer_calls, [])
        self.assertEqual(self.baidu.download_calls, [])
        self.assertEqual([fsid for _, _, fsid in self.fnos.share_calls], ["101", "102"])

    def test_single_package_uses_original_share_without_private_cloud_transfer(self):
        self.prepare()
        file = {**FILE, "md5": hashlib.md5(PAYLOAD).hexdigest()}
        self.baidu.files = [file]
        self.baidu.content = {file["fs_id"]: PAYLOAD}
        identity = self.new(file=file, archive=False, mode="download")
        self.assertTrue(self.baidu.browse_calls)
        with patch.object(self.baidu, "browse", side_effect=AssertionError("unexpected CLI browse after creation")):
            job = self.run_job(identity)
        self.assertEqual(job["phase"], "ready_to_install", job["error"])
        self.assertEqual(self.fnos.share_calls, [(SHARE, "62b2", file["fs_id"])])
        self.assertEqual(self.baidu.transfer_calls, [])
        self.assertEqual(self.baidu.download_calls, [])

    def test_restart_reconciles_pre_upgrade_volume_and_uses_share_for_next_volume(self):
        self.prepare()
        identity = self.new()
        job = self.app.db.get_job(identity)
        volume = job["archive_files"][0]
        folder = job["cloud_dir"] + "/vol-1"
        cloud = {**volume, "fs_id": "5101", "path": folder + "/" + volume["name"]}
        self.app.archives._save_volume(identity, 0, cloud_verified=True, cloud_attempted=True,
                                       cloud_dir=folder, cloud_file=cloud)
        self.baidu.cloud[folder] = cloud
        self.fnos.cloud = cloud
        self.fnos.payload = self.baidu.content[volume["fs_id"]]
        mapping = self.app.fnos.mapping()
        stage = mapping.local_root / ("op-" + "a" * 32)
        stage.mkdir()
        remote = mapping.to_remote(stage)
        FakeFnos.submit_download(self.fnos, remote, cloud["fs_id"])
        _, temporary = self.app.archives._paths(job, volume)
        legacy = {"version": 1, "operation_key": identity + "-archive_0", "account_uk": "101",
                  "cloud": {k: cloud[k] for k in ("fs_id", "path", "name", "size")},
                  "stage_dir": str(stage), "remote_dir": remote, "temporary": str(temporary),
                  "phase": "submitted", "submit_attempted": True}
        self.app.db.update(identity, fnos_downloads={"archive_0": legacy})
        with patch.object(self.fnos, "info", side_effect=lambda *a, **kw: FakeFnos.info(self.fnos, *a, **kw)):
            result = self.run_job(identity)
        self.assertEqual(result["phase"], "completed", result["error"])
        self.assertEqual(self.fnos.share_calls, [(SHARE, "62b2", "102")])
        self.assertEqual(len(self.fnos.submissions), 2)
        self.assertEqual(self.baidu.transfer_calls, [])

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
