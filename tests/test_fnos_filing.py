"""Cloud filing uses only the newly downloaded account-bound object."""
import copy
from pathlib import PurePosixPath
import unittest
from unittest.mock import Mock

from fnos_download import FnosDownloader, FnosError


class FnosFilingTests(unittest.TestCase):
    source = "/我的资源/part01.rar"
    directory = "/PS5/Sample-12345678"
    target = directory + "/part01.rar"

    def setUp(self):
        self.client = Mock()
        self.client.status.return_value = {"authorized": True, "appUser": {"uk": 11}, "baiduUser": {"uk": 11}}
        self.cloud = {"/我的资源": {"path": "/我的资源", "fs_id": "1", "isdir": 1}}
        self.client.ls.side_effect = lambda folder, **_: {"list": [
            dict(item) for path, item in self.cloud.items() if str(PurePosixPath(path).parent) == folder]}
        self.client.cloud_mkdir.side_effect = lambda path, **_: self.cloud.update(
            {path: {"path": path, "fs_id": str(100 + len(self.cloud)), "isdir": 1}})
        self.client.cloud_move.side_effect = self.move
        self.downloader = object.__new__(FnosDownloader)
        self.downloader.client = self.client
        self.downloader.page_size, self.downloader.max_pages = 100, 10
        self.item = {"fs_id": "88", "path": self.source, "server_filename": "part01.rar", "isdir": 0,
                     "size": 10, "md5": "b" * 32}
        self.state = {"account_uk": "11", "archive_dir": self.directory, "source_metadata": self.item,
                      "filing_source_absent": self.downloader._share_name_available("part01.rar", None)}
        self.cloud[self.source] = dict(self.item)

    def move(self, source, directory, **kwargs):
        self.assertEqual(self.state["cloud_filing"]["status"], "move_intent")
        self.assertEqual(directory, self.directory)
        self.cloud[self.target] = {**self.cloud.pop(source), "path": self.target}

    def file(self):
        return self.downloader._finish_filing(self.state, self.state.update, {"download_complete": True}, None)

    def test_new_file_is_moved_once_and_verified_after_lost_response(self):
        def move_losing_response(source, directory, **kwargs):
            self.move(source, directory)
            raise FnosError("timeout")
        self.client.cloud_move.side_effect = move_losing_response
        first = self.file()
        self.assertEqual(first["cloud_filing"]["path"], self.target)
        self.assertEqual(self.cloud[self.target]["fs_id"], "88")
        self.assertNotIn(self.source, self.cloud)
        self.assertEqual(self.file(), first)
        self.client.cloud_move.assert_called_once()

    def test_unknown_submission_is_only_reconciled_on_retry(self):
        self.client.cloud_move.side_effect = FnosError("timeout")
        for _ in range(2):
            with self.assertRaises(FnosError) as result:
                self.file()
            self.assertEqual(result.exception.code, "cloud_move_unknown")
        self.client.cloud_move.assert_called_once()
        self.move(self.source, self.directory)
        self.assertEqual(self.file()["cloud_filing"]["status"], "filed")
        self.client.cloud_move.assert_called_once()

    def test_preexisting_file_replacement_and_destination_conflict_are_left_alone(self):
        self.assertFalse(self.downloader._share_name_available("part01.rar", None))
        for scenario in ("preexisting", "legacy", "replacement", "conflict"):
            with self.subTest(scenario=scenario):
                self.state.pop("cloud_filing", None)
                self.state["filing_source_absent"] = scenario != "preexisting"
                if scenario == "legacy":
                    del self.state["filing_source_absent"]
                self.cloud[self.source] = {**self.item, "fs_id": "99" if scenario == "replacement" else "88"}
                if scenario == "conflict":
                    self.cloud[self.target] = {**self.item, "fs_id": "99", "path": self.target}
                prior_source = copy.deepcopy(self.cloud[self.source])
                self.assertEqual(self.file()["cloud_filing"]["status"], "not_moved")
                self.assertEqual(self.cloud[self.source], prior_source)
        self.client.cloud_move.assert_not_called()

    def test_different_account_and_invalid_folder_fail_before_moving(self):
        self.state["account_uk"] = "99"
        with self.assertRaises(FnosError):
            self.file()
        self.state["archive_dir"] = "/PS5/../unexpected"
        with self.assertRaises(FnosError):
            self.file()
        self.client.cloud_move.assert_not_called()
