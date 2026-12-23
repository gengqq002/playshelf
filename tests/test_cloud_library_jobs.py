"""Exercise personal-library downloads through the application with synthetic accounts."""
import hashlib
from pathlib import Path
import posixpath
import unittest
from unittest.mock import Mock, patch

import fnos_download
from cloud_library import ROOTS
import test_archive_pipeline as archive_fixtures
from test_fnos_download import FakeFnos
from test_fnos_store import MARKER, configured_store
from test_server import FILE, PAYLOAD


class OwnedFnos(FakeFnos):
    def __init__(self, mapping, files, payloads):
        super().__init__(mapping, {}, b"")
        self.files, self.payloads = files, payloads
        self.share_save = Mock(side_effect=AssertionError("share submission for personal resource"))

    def file_ls(self, remote):
        return [{"name": ".playshelf-map-" + MARKER, "size": 32}]

    def ls(self, folder, *, page=1, **options):
        return {"list": [file for file in self.files if posixpath.dirname(file["path"]) == folder and page == 1]}

    def info(self, fsids, **options):
        self.cloud = next(file for file in self.files if file["fs_id"] == fsids[0])
        self.payload = self.payloads[self.cloud["fs_id"]]
        return super().info(fsids, **options)


class CloudLibraryJobTests(unittest.TestCase):
    setUp = archive_fixtures.ArchivePipelineTests.setUp
    tearDown = archive_fixtures.ArchivePipelineTests.tearDown

    def exercise_personal_job(self, channel, *, archive):
        files = self.baidu.files if archive else [{**FILE, "md5": hashlib.md5(PAYLOAD).hexdigest()}]
        if not archive:
            self.baidu.content = {FILE["fs_id"]: PAYLOAD}

        def personal_files(backend):
            return [{**file, "path": ROOTS[backend] + "/game/" + file["name"]} for file in files]
        self.baidu.cloud = {file["path"]: file for file in personal_files("bdpan")}
        def list_personal(path, *, start, limit):
            matching = [file for file in self.baidu.cloud.values() if posixpath.dirname(file["path"]) == path]
            return matching[start:start + limit]
        self.baidu.cloud_files = Mock(side_effect=list_personal)
        self.app.fnos, _ = configured_store(self.app.root, self.config.data_dir)
        self.app.fnos.expected_uk = "101"
        fnos = OwnedFnos(self.app.fnos.mapping(), personal_files("fnos"), self.baidu.content)
        self.app.fnos.client = fnos
        self.app.change_settings({"download_backend": channel})
        with patch.object(self.baidu, "browse", side_effect=AssertionError("personal job opened a share")), \
             patch.object(self.baidu, "transfer", side_effect=AssertionError("personal job copied a share")):
            catalog = self.app.cloud_library.list(channel, "/game")
            selected = catalog["archives"][0] if archive else catalog["items"][0]
            request = {"channel": channel, "path": selected["path"], "fs_id": selected["fs_id"],
                       "mode": "download_install" if archive else "download", "request_id": "owned-library-0123456789"}
            created = self.app.create_job(request, library=True)
            self.app.change_settings({"download_backend": "fnos" if channel == "bdpan" else "bdpan"})
            replay = self.app.create_job(request, library=True)
            self.assertEqual(replay["id"], created["id"])
            adapter = fnos_download.FnosDownloader
            def immediate_tracker(*args, **kw):
                return adapter(*args, **kw, poll_interval=0, discovery_timeout=0)
            with patch.object(fnos_download, "FnosDownloader", side_effect=immediate_tracker):
                self.app.run_job(created["id"])
        job = self.app.db.get_job(created["id"])
        self.assertEqual(job["phase"], "completed" if archive else "ready_to_install", job["error"])
        self.assertEqual(job["source_kind"], "cloud_library")
        self.assertEqual(job["download_backend"], channel)
        self.assertEqual(job["share_url"], "")
        self.assertEqual(job["download"]["percent"], 100)
        self.assertEqual(len(self.engine.install_calls), 1 if archive else 0)
        if archive:
            self.assertEqual([v["path"] for v in job["archive_files"]],
                             [v["path"] for v in personal_files(channel)])
            self.assertTrue(job["installation_verified"])
        else:
            self.assertEqual(Path(job["local_path"]).read_bytes(), PAYLOAD)
        fnos.share_save.assert_not_called()
        if channel == "fnos":
            self.assertEqual([fsid for _, fsid in fnos.submissions], [f["fs_id"] for f in files])
            self.assertEqual(self.baidu.download_calls, [])
            self.baidu.cloud_files.assert_not_called()
        else:
            self.assertEqual([path for path, _ in self.baidu.download_calls], [f["path"] for f in personal_files("bdpan")])
            self.assertEqual(fnos.submissions, [])

    def test_cli_single_package(self):
        self.exercise_personal_job("bdpan", archive=False)

    def test_fnos_single_package(self):
        self.exercise_personal_job("fnos", archive=False)

    def test_cli_split_archive(self):
        self.exercise_personal_job("bdpan", archive=True)

    def test_fnos_split_archive(self):
        self.exercise_personal_job("fnos", archive=True)

    def test_cli_path_replaced_before_or_during_download_never_reaches_installation(self):
        folder = ROOTS["bdpan"] + "/game"
        original = {**FILE, "md5": hashlib.md5(PAYLOAD).hexdigest(), "path": folder + "/" + FILE["name"]}
        for timing in ("before", "during"):
            current = dict(original)
            self.baidu.cloud_files = Mock(side_effect=lambda path, **kw: [dict(current)])
            def write_download(remote, temporary, cancel, progress):
                Path(temporary).write_bytes(PAYLOAD)
                current["fs_id"] = str(int(original["fs_id"]) + 1)
            self.baidu.download = Mock(side_effect=write_download)
            request = {"channel": "bdpan", "path": "/game/" + FILE["name"], "fs_id": FILE["fs_id"],
                       "mode": "download_install"}
            identity = self.app.create_job(request, library=True)["id"]
            if timing == "before":
                current["fs_id"] = str(int(original["fs_id"]) + 1)
            self.app.run_job(identity)
            job = self.app.db.get_job(identity)
            with self.subTest(timing=timing):
                self.assertEqual(job["phase"], "failed")
                self.assertIn("被替换", job["error"])
                self.assertFalse(job.get("download_verified"))
                self.assertEqual(self.baidu.download.call_count, int(timing == "during"))
                self.assertEqual(self.engine.install_calls, [])


if __name__ == "__main__":
    unittest.main()
