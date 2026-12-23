import json
import unittest
from unittest.mock import Mock, patch

from archive_jobs import ArchiveJobs
from cloud_library import BDPAN_DISPLAY_ROOT, CloudLibrary, CloudLibraryError, ROOTS
import server


def row(folder, name, identity, *, directory=False, size=9):
    return {"fs_id": identity, "path": folder + "/" + name, "server_filename": name,
            "isdir": int(directory), "size": 0 if directory else size, "md5": "a" * 32,
            "dlink": "secret-url", "access_token": "secret-token"}


class CloudLibraryTests(unittest.TestCase):
    def setUp(self):
        self.app = Mock()
        self.app.archives.public_group = ArchiveJobs.public_group
        self.app.fnos.expected_uk = "101"
        self.app.fnos.client.status.return_value = {"authorized": True, "appUser": {"uk": 101},
                                                    "baiduUser": {"uk": 101}, "iot": {"is_iot_svip": 0}}
        self.library = CloudLibrary(self.app)

    def test_fnos_browse_is_read_only_and_exposes_only_selectable_resources_and_directories(self):
        self.app.fnos.client.ls.return_value = {"list": [
            row("/PS5", "folder", 1, directory=True), row("/PS5", "game.fpkg", 9007199254740993),
            row("/PS5", "readme.txt", 3), row("/PS5", "patch.zip", 4),
            row("/PS5", ".hidden", 5, directory=True), row("/PS5", ".private.zip", 6)]}
        data = self.library.list("fnos", "/")
        self.assertEqual([r["path"] for r in data["items"]], ["/folder", "/game.fpkg"])
        self.assertEqual(data["items"][1]["fs_id"], "9007199254740993")
        self.assertEqual(data["archives"][0]["path"], "/patch.zip")
        self.assertEqual(data["archives"][0]["fs_id"], "4")
        self.assertEqual(data["archives"][0]["first_file"]["path"], "/patch.zip")
        self.assertNotIn("secret-", json.dumps(data))
        self.assertNotIn("md5", json.dumps(data))
        self.assertNotIn(".hidden", json.dumps(data))
        self.assertNotIn(".private", json.dumps(data))
        self.app.fnos.client.cloud_mkdir.assert_not_called()
        self.app.fnos.verify_mapping.assert_not_called()
        self.assertEqual(self.app.baidu.mock_calls, [])

    def test_cli_library_uses_scoped_folder_and_preserves_original_checksum_encoding(self):
        root = ROOTS["bdpan"]
        digest = "f4ab12345g" + "e" * 22
        item = server.normalize_item({**row(BDPAN_DISPLAY_ROOT + "/子目录", "安装.pkg", 42), "md5": digest})
        self.app.baidu.cloud_files.return_value = [item]
        data = self.library.list("bdpan", "/子目录")
        self.assertEqual(data["root"], root)
        self.assertEqual(data["items"][0]["path"], "/子目录/安装.pkg")
        selected, group = self.library.resolve("bdpan", "/子目录/安装.pkg", "42")
        self.assertIsNone(group)
        self.assertEqual(selected["path"], root + "/子目录/安装.pkg")
        self.assertEqual(selected["md5_encoding"], "baidu_obfuscated")
        self.assertEqual(selected["md5_raw"], digest)
        self.app.baidu.cloud_files.assert_called_with(root + "/子目录", start=0, limit=200)
        self.assertEqual(self.app.fnos.client.mock_calls, [])

    def test_cli_finds_complete_archive_across_default_thousand_entry_limit(self):
        root = ROOTS["bdpan"]
        files = [row(root, f"note{i}.txt", i) for i in range(1, 1000)]
        files.extend([row(root, "game.part01.rar", 1000), row(root, "game.part02.rar", 1001)])
        self.app.baidu.cloud_files.side_effect = lambda folder, *, start, limit: files[start:start + limit]
        group = self.library.list("bdpan")["archives"][0]
        self.assertEqual((group["files_count"], group["fs_id"]), (2, "1000"))
        self.assertTrue(group["complete"])
        self.assertEqual([call.kwargs["start"] for call in self.app.baidu.cloud_files.call_args_list],
                         [0, 200, 400, 600, 800, 1000])

    def test_cli_empty_directory_self_entry_is_recognized_only_as_single_exact_directory(self):
        root = ROOTS["bdpan"]
        folder = row(root, "目录", 3, directory=True)
        for prefix in (root, BDPAN_DISPLAY_ROOT):
            self.app.baidu.cloud_files.return_value = [{**folder, "path": prefix + "/目录"}]
            result = self.library.list("bdpan", "/目录")
            self.assertEqual((result["items"], result["archives"], result["has_more"]), ([], [], False))
        root_self = row("/apps/bdpan", "PS5", 1, directory=True)
        real_child = row(root, "PS5", 10, directory=True)
        self.app.baidu.cloud_files.return_value = [real_child]
        self.assertEqual(self.library.list("bdpan")["items"][0]["fs_id"], "10")
        for invalid in ([{**root_self, "isdir": 0}], [{**root_self, "server_filename": "incorrect"}],
                        [root_self, real_child]):
            self.app.baidu.cloud_files.return_value = invalid
            with self.subTest(invalid=invalid), self.assertRaises(CloudLibraryError):
                self.library.list("bdpan")

    def test_remote_split_group_appears_once_and_can_be_selected_only_by_its_anchor(self):
        folder = ROOTS["fnos"] + "/game"
        files = [row(folder, "A.pkg", 1), row(folder, "game.part01.rar", 2),
                 row(folder, "game.part02.rar", 3), row(folder, "z.fpkg", 4)]
        def remote_page(path, *, page, limit):
            self.assertEqual(path, folder)
            start = (page - 1) * limit
            return {"list": files[start:start + limit]}
        self.app.fnos.client.ls.side_effect = remote_page
        with patch("cloud_library.REMOTE_PAGE_SIZE", 2), patch("cloud_library.PAGE_SIZE", 2):
            first = self.library.list("fnos", "/game", 1)
            second = self.library.list("fnos", "/game", 2)
            chosen, group = self.library.resolve("fnos", first["archives"][0]["path"], "2")
            with self.assertRaises(CloudLibraryError):
                self.library.resolve("fnos", "/game/game.part02.rar", "3")
        self.assertTrue(first["has_more"])
        self.assertFalse(second["has_more"])
        self.assertEqual(second["archives"], [])
        self.assertEqual(first["archives"][0]["files_count"], 2)
        self.assertEqual(chosen["path"], folder + "/game.part01.rar")
        self.assertEqual([f["fs_id"] for f in group["members"]], ["2", "3"])

    def test_incomplete_archive_changed_id_and_unsupported_file_cannot_create_job(self):
        self.app.fnos.client.ls.return_value = {"list": [row("/PS5", "game.part01.rar", 2),
            row("/PS5", "game.part03.rar", 3), row("/PS5", "notes.txt", 4), row("/PS5", "A.pkg", 5)]}
        self.assertFalse(self.library.list("fnos")["archives"][0]["complete"])
        for name, identity in (("game.part01.rar", "2"), ("notes.txt", "4"), ("A.pkg", "6")):
            with self.subTest(name=name), self.assertRaises(CloudLibraryError) as err:
                self.library.resolve("fnos", "/" + name, identity)
            self.assertEqual(err.exception.status, 409)

    def test_resolve_fetches_only_missing_archive_digests_with_bound_fnos_account(self):
        files = [row("/PS5", f"game.part0{i}.rar", i) for i in range(1, 4)]
        listed = [{**f, "md5": "" if f["fs_id"] < 3 else f["md5"]} for f in files]
        self.app.fnos.client.ls.return_value = {"list": listed}
        self.app.fnos.client.info.return_value = {"list": [files[1], files[0]]}
        self.library.list("fnos")
        self.app.fnos.client.info.assert_not_called()
        selected, group = self.library.resolve("fnos", "/game.part01.rar", "1")
        self.app.fnos.client.info.assert_called_once_with(["1", "2"])
        self.assertTrue(all(member["md5_encoding"] == "hex" for member in group["members"]))
        self.assertEqual(selected["md5"], "a" * 32)

    def test_resolution_refuses_unavailable_or_changed_checksums_before_download(self):
        file = row("/PS5", "game.pkg", 1)
        self.app.fnos.client.ls.return_value = {"list": [{**file, "md5": ""}]}
        for change in ({"md5": "bad-digest"}, {"size": 100}, {"fs_id": "2"},
                       {"path": "/outside/game.pkg"}, {"isdir": 1}):
            self.app.fnos.client.info.return_value = {"list": [{**file, **change}]}
            with self.subTest(change=change), self.assertRaises(CloudLibraryError):
                self.library.resolve("fnos", "/game.pkg", "1")
        self.app.baidu.cloud_files.return_value = [server.normalize_item({
            **row(ROOTS["bdpan"], "game.pkg", 1), "md5": ""})]
        with self.assertRaises(CloudLibraryError):
            self.library.resolve("bdpan", "/game.pkg", "1")

    def test_rejects_bad_paths_and_wrong_accounts_before_directory_read(self):
        for channel, path in (("fnos", "/../secret"), ("bdpan", "/a//b"), ("bad", "/"),
                              ("fnos", "/a\\b"), ("bdpan", "x")):
            with self.subTest(path=path), self.assertRaises(CloudLibraryError):
                self.library.list(channel, path)
        self.app.fnos.expected_uk = "202"
        with self.assertRaises(CloudLibraryError) as err:
            self.library.list("fnos")
        self.assertEqual(err.exception.status, 409)
        self.app.fnos.client.ls.assert_not_called()
        self.app.baidu.cloud_files.assert_not_called()

    def test_refuses_unexpected_paths_and_repeated_remote_pages(self):
        self.app.fnos.client.ls.return_value = {"list": [row("/Elsewhere", "same.pkg", 1)]}
        with self.assertRaises(CloudLibraryError):
            self.library.resolve("fnos", "/same.pkg", "1")
        self.app.fnos.client.ls.return_value = {"list": [row("/PS5", "same.pkg", 1)], "has_more": 1}
        with self.assertRaises(CloudLibraryError) as err:
            self.library.list("fnos")
        self.assertEqual(err.exception.status, 409)

    def test_read_failure_mentions_correct_root_without_echoing_private_api_response(self):
        self.app.baidu.cloud_files.side_effect = server.StoreError("secret-token", 502)
        with self.assertRaises(CloudLibraryError) as err:
            self.library.list("bdpan")
        self.assertIn(ROOTS["bdpan"], str(err.exception))
        self.assertNotIn("secret-token", str(err.exception))

    def test_worker_rejects_replacement_even_if_obfuscated_volume_size_and_checksum_match(self):
        folder = ROOTS["bdpan"] + "/game"
        original = {**row(folder, "game.part02.rar", 11), "md5": "a" * 9 + "g" + "e" * 22}
        saved = server.normalize_item(original)
        self.app.baidu.cloud_files.return_value = [original]
        self.assertEqual(self.library.verify_baidu_file(saved)["fs_id"], "11")
        self.app.baidu.cloud_files.assert_called_once_with(folder, start=0, limit=200)
        for change in ({"fs_id": 12}, {"size": 10}, {"isdir": 1}, {"md5": ""},
                       {"md5": saved["md5"]}, {"md5": "a" * 9 + "h" + "e" * 22}):
            self.app.baidu.cloud_files.return_value = [{**original, **change}]
            with self.subTest(change=change), self.assertRaises(server.StoreError) as err:
                self.library.verify_baidu_file(saved)
            self.assertEqual(err.exception.status, 409)

    def test_worker_preserves_baidu_list_errors_for_retry_and_refuses_outside_parent(self):
        file = server.normalize_item(row(ROOTS["bdpan"], "game.pkg", 1))
        temporary = server.StoreError("百度工具：检测远端路径失败: list: API error errno=20013", 502)
        self.app.baidu.cloud_files.side_effect = temporary
        for invalid in ("/apps/bdpan/PS5other/game.pkg", ROOTS["bdpan"] + "/../game.pkg"):
            with self.subTest(invalid=invalid), self.assertRaises(server.StoreError):
                self.library.verify_baidu_file({**file, "path": invalid})
        self.app.baidu.cloud_files.assert_not_called()
        with self.assertRaises(server.StoreError) as err:
            self.library.verify_baidu_file(file)
        self.assertIs(err.exception, temporary)


if __name__ == "__main__":
    unittest.main()
