"""CLI/path contract tests only; no NAS, account or downloaded resources."""
from pathlib import Path
import copy
import hashlib
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import fnos_download as fn


REMOTE = "/vol1/example/downloads/ps5-store"


class FnosConfigurationTests(unittest.TestCase):
    def test_http_is_explicit_and_arguments_precede_subcommand(self):
        with self.assertRaises(fn.FnosError):
            fn.FnosConfig("192.168.1.4")
        config = fn.FnosConfig("192.168.1.4", allow_insecure_http=True, profile="store")
        self.assertEqual(config.argv(), ["/opt/fnos-cli/fnos-cli", "--profile", "store", "--host", "192.168.1.4",
                                         "--port", "5666", "--scheme", "http", "--allow-insecure-http"])
        self.assertEqual(config.environment(), {"FNOS_CLI_CONFIG_DIR": "/state/fnos-auth", "FNOS_CLI_SESSION_STORAGE": "ask-file"})
        self.assertNotIn("--allow-insecure-http", fn.FnosConfig("fnos.local", scheme="https").argv())
        self.assertNotIn("--profile", fn.FnosConfig("fnos.local", scheme="https").argv())

    def test_invalid_endpoint_profile_and_environment_paths_rejected(self):
        for options in ({"host": "http://host/"}, {"host": "host:5666"}, {"host": "host --help"},
                        {"host": "-host"}, {"host": "host", "port": True}, {"host": "host", "port": 65536},
                        {"host": "host", "profile": "../other"}, {"host": "host", "auth_dir": "/state/../secrets"}):
            with self.subTest(options=options), self.assertRaises(fn.FnosError):
                fn.FnosConfig(**options, scheme="https")

    def test_mapping_stays_inside_admin_boundaries_without_creating_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            local = Path(directory).resolve()
            mapping = fn.FnosMapping(local, REMOTE, allowed_remote_root=REMOTE)
            target = local / "operation" / "archive.part01.rar"
            self.assertEqual(mapping.to_remote(target), REMOTE + "/operation/archive.part01.rar")
            self.assertFalse(target.parent.exists())
            for bad in (local.parent / "outside", local / ".." / "escape", Path("relative/file")):
                with self.subTest(path=str(bad)), self.assertRaises(fn.FnosError):
                    mapping.to_remote(bad)
            with self.assertRaises(fn.FnosError):
                fn.FnosMapping(local, "/vol02/other", allowed_remote_root=REMOTE)
            with self.assertRaises(fn.FnosError):
                fn.FnosMapping(local, "/vol02", allowed_remote_root=REMOTE)

    def test_mapping_refuses_symlink_even_when_it_points_inside_root(self):
        with tempfile.TemporaryDirectory() as directory:
            local = Path(directory).resolve()
            (local / "real").mkdir()
            try:
                (local / "alias").symlink_to(local / "real", target_is_directory=True)
            except OSError:
                self.skipTest("Symbolic links unavailable")
            mapping = fn.FnosMapping(local, REMOTE, allowed_remote_root=REMOTE)
            with self.assertRaises(fn.FnosError):
                mapping.to_remote(local / "alias" / "file.pkg")


class RecordingRunner:
    def __init__(self):
        self.calls = []
        self.response = {"example": "opaque test JSON, not a real task schema"}

    def run(self, argv, **kwargs):
        self.calls.append((argv, kwargs))
        return self.response


class FnosReadClientTests(unittest.TestCase):
    def setUp(self):
        self.runner = RecordingRunner()
        self.client = fn.FnosClient(fn.FnosConfig("fnos.local", allow_insecure_http=True), self.runner)

    def test_read_only_commands_preserve_opaque_response_and_never_request_dlink(self):
        self.assertIs(self.client.status(), self.runner.response)
        self.client.info([541918916660547])
        self.client.ls("/apps/bdpan/job", page=2, limit=200)
        self.client.task_list(state="completed", page=3)
        self.client.task_info("123", state="running")
        arguments = [args[args.index("baidu-netdisk") + 1:] for args, kwargs in self.runner.calls]
        self.assertEqual(arguments[0], ["status"])
        self.assertEqual(arguments[1], ["info", "541918916660547"])
        self.assertEqual(arguments[2], ["ls", "/apps/bdpan/job", "--page", "2", "--limit", "200"])
        self.assertEqual(arguments[3], ["task", "list", "--transfer", "download", "--state", "completed", "--page", "3", "--page-size", "100"])
        self.assertEqual(arguments[4], ["task", "info", "123", "--state", "running", "--page", "1", "--page-size", "100"])
        for argv, options in self.runner.calls:
            self.assertNotIn("--json", argv)
            self.assertNotIn("--yes", argv)
            self.assertNotIn("--dlink", argv)
            self.assertEqual(options["environment"]["FNOS_CLI_SESSION_STORAGE"], "ask-file")

    def test_invalid_remote_inputs_never_reach_cli(self):
        calls = [lambda: self.client.info([True]), lambda: self.client.info(["1 --yes"]),
                 lambda: self.client.info([]), lambda: self.client.ls("/x/../y"),
                 lambda: self.client.ls("//x"), lambda: self.client.ls("/x", limit=1001),
                 lambda: self.client.task_list(state="all"), lambda: self.client.task_info("-1")]
        for call in calls:
            with self.assertRaises(fn.FnosError):
                call()
        self.assertEqual(self.runner.calls, [])

    def test_observed_status_and_task_list_are_returned_without_invented_wrappers(self):
        self.runner.response = {"authorized": True, "authorizationPath": "/app-baidu-netdisk/",
                                "appUser": {"uk": 101, "deviceId": "test-device"},
                                "baiduUser": {"uk": 101, "errno": 0, "vip_type": 2},
                                "iot": {"is_iot_svip": 0}}
        self.assertEqual(self.client.status()["baiduUser"]["vip_type"], 2)
        # Observed CLI 0.6.2: a nonempty list can accompany total=0. Do not
        # truncate it or claim pagination is complete based on that counter.
        self.runner.response = {"list": [{"id": 1, "status": 1, "currentSize": 0, "size": 100466688,
                                         "targetPath": "/vol1/1000/example", "name": "fixture.pkg"}],
                                "statusCount": {"3": 1, "5": 0}, "total": 0}
        self.assertEqual(len(self.client.task_list()["list"]), 1)

    def test_known_business_failures_are_rejected_without_echoing_raw_messages(self):
        for payload, expected in (({"code": 2105, "msg": "secret-value"}, "invalid_local_path"),
                                  ({"data": {"body": {"errno": -6, "errmsg": "secret-value"}}}, "authorization"),
                                  ({"result": "fail", "errmsg": "secret-value"}, "backend_error")):
            self.runner.response = payload
            with self.assertRaises(fn.FnosError) as error:
                self.client.status()
            self.assertEqual(error.exception.code, expected)
            self.assertNotIn("secret-value", str(error.exception))

    def test_observed_write_output_modes_are_command_specific(self):
        self.runner.response = "Created " + REMOTE + "/operation\n"
        self.client.file_mkdir(REMOTE + "/operation")
        self.assertEqual(self.runner.calls[-1][0][-4:], ["file", "mkdir", REMOTE + "/operation", "--yes"])
        self.assertEqual(self.runner.calls[-1][1]["output_format"], "text")
        self.runner.response = None
        self.assertIsNone(self.client.submit_download(REMOTE + "/operation", "123"))
        self.assertEqual(self.runner.calls[-1][0][-7:], ["baidu-netdisk", "download", REMOTE + "/operation", "123", "--conflict", "fail", "--yes"])
        self.assertEqual(self.runner.calls[-1][1]["output_format"], "nullable_json")
        self.client.pause("1")
        self.client.resume("1")
        self.runner.response = "Created another/path"
        with self.assertRaises(fn.FnosError):
            self.client.file_mkdir(REMOTE + "/operation")

    def test_share_save_submits_only_selected_original_share_id(self):
        url = "https://pan.baidu.com/s/1SyntheticShareForTests"
        target = REMOTE + "/operation"
        self.runner.response = None
        self.client.share_save(url, target, "9007199254740993", password="abcd")
        argv, _ = self.runner.calls[-1]
        args = argv[argv.index("baidu-netdisk") + 1:]
        self.assertEqual(args[:3], ["share-save", url, target])
        self.assertEqual(args[args.index("--password") + 1], "abcd")
        self.assertEqual(args[args.index("--fsid") + 1], "9007199254740993")
        self.assertEqual(args.count("--fsid"), 1)
        self.assertIn("--yes", args)
        self.assertNotIn("--all", args)


class FnosRunnerTests(unittest.TestCase):
    def test_null_is_allowed_only_for_explicit_mutation_mode(self):
        runner = fn.FnosCommandRunner()
        with self.assertRaises(fn.FnosError):
            runner.run([sys.executable, "-c", "print('null')"])
        self.assertIsNone(runner.run([sys.executable, "-c", "print('null')"], output_format="nullable_json"))

    @unittest.skipUnless(os.name == "posix", "Production Linux process-group cancellation")
    def test_parent_exit_does_not_escape_timeout_when_child_holds_pipes(self):
        script = "import subprocess,sys; subprocess.Popen([sys.executable,'-c','import time;time.sleep(30)']); print('{}')"
        started = time.monotonic()
        with self.assertRaises(fn.FnosError) as error:
            fn.FnosCommandRunner().run([sys.executable, "-c", script], timeout=.2)
        self.assertEqual(error.exception.code, "timeout")
        self.assertLess(time.monotonic() - started, 2)
    def test_process_uses_existing_cli_environment_and_valid_json_only(self):
        runner = fn.FnosCommandRunner()
        result = runner.run([sys.executable, "-c", "import os,json; print(json.dumps({'value':os.getenv('FNOS_CLI_SESSION_STORAGE')}))"],
                            environment={"FNOS_CLI_SESSION_STORAGE": "ask-file"})
        self.assertEqual(result, {"value": "ask-file"})
        with self.assertRaises(fn.FnosError) as error:
            runner.run([sys.executable, "-c", "print('secret-value')"])
        self.assertEqual(error.exception.code, "invalid_response")
        self.assertNotIn("secret-value", str(error.exception))

    def test_exit_failure_and_output_limit_do_not_become_success(self):
        runner = fn.FnosCommandRunner(max_output_bytes=1024)
        for script, code in (("import sys; print('{}'); sys.exit(1)", "cli_error"),
                             ("print('x'*2048)", "response_too_large")):
            with self.assertRaises(fn.FnosError) as error:
                runner.run([sys.executable, "-c", script])
            self.assertEqual(error.exception.code, code)

    def test_timeout_and_cancel_stop_cli_without_claiming_remote_task_cancellation(self):
        runner = fn.FnosCommandRunner()
        for cancelled in (False, True):
            child = []
            real_popen = subprocess.Popen
            def spawn(*args, **kwargs):
                result = real_popen(*args, **kwargs)
                child.append(result)
                return result
            cancel = threading.Event()
            timer = threading.Timer(.15, cancel.set) if cancelled else None
            if timer:
                timer.start()
            try:
                with patch("fnos_download.subprocess.Popen", side_effect=spawn):
                    with self.assertRaises(fn.FnosCancelled if cancelled else fn.FnosError):
                        runner.run([sys.executable, "-c", "import time; time.sleep(30)"], timeout=.15 if not cancelled else 3, cancel=cancel)
                self.assertIsNotNone(child[0].poll())
            finally:
                if timer:
                    timer.cancel()


class FakeFnos:
    """Shapes recorded from fnOS 1.2.1010 / Baidu application 0.3.5."""
    def __init__(self, mapping, cloud, payload):
        self.mapping, self.cloud, self.payload = mapping, cloud, payload
        self.submissions, self.controls, self.tasks, self.pages = [], [], [], []
        self.states, self.tick, self.paused = [1, 3, 5], 0, False
        self.submit_error, self.hide_tasks, self.bad_child = False, False, False
        self.account_uk = 101
        self.finished = set()

    def status(self, **kwargs):
        return {"authorized": True, "appUser": {"uk": self.account_uk}, "baiduUser": {"uk": self.account_uk, "vip_type": 2}}

    def info(self, fsids, **kwargs):
        return {"errno": 0, "list": [{"fs_id": int(self.cloud["fs_id"]), "filename": self.cloud["name"],
                                      "path": self.cloud["path"], "size": self.cloud["size"], "isdir": 0}]}

    def ls(self, path, *, page=1, **kwargs):
        if page != 1 or path != self.cloud["path"].rsplit("/", 1)[0]:
            return {"errno": 0, "list": []}
        return {"errno": 0, "list": [{"fs_id": int(self.cloud["fs_id"]), "server_filename": self.cloud["name"],
                                      "path": self.cloud["path"], "size": self.cloud["size"], "isdir": 0,
                                      "md5": hashlib.md5(self.payload).hexdigest()}]}

    def local(self, remote):
        return self.mapping.local_root.joinpath(*Path(remote[len(str(self.mapping.remote_root)) + 1:]).parts)

    def file_mkdir(self, remote, **kwargs):
        self.local(remote).mkdir()

    def submit_download(self, remote, fsid, **kwargs):
        self.submissions.append((remote, fsid))
        self.tasks.append({"id": len(self.tasks) + 1, "targetPath": remote, "name": self.cloud["name"],
                           "size": self.cloud["size"], "count": 1, "isDir": False, "autoSync": 0})
        # A full-sized preallocated temporary is not completion evidence.
        (self.local(remote) / (self.cloud["name"] + ".baiduyun.p.downloading")).write_bytes(b"0" * len(self.payload))
        if self.submit_error:
            raise fn.FnosError("模拟提交响应丢失", 504, "timeout")
        return None

    def current_status(self):
        return 4 if self.paused else self.states[min(self.tick, len(self.states) - 1)]

    def task_list(self, state="running", page=1, page_size=100):
        self.pages.append((state, page))
        status = self.current_status()
        values = [] if self.hide_tasks or (state == "completed") != (status == 5) else [
            {**item, "status": status, "currentSize": self.cloud["size"] if status == 5 else self.cloud["size"] // 2,
             "speed": 1234, "failCode": 0} for item in self.tasks]
        offset = (page - 1) * page_size
        return {"list": values[offset:offset + page_size], "statusCount": {"3": len(values), "5": 0}, "total": 0}

    def task_info(self, task_id, **kwargs):
        item = next(task for task in self.tasks if str(task["id"]) == str(task_id))
        status = self.current_status()
        if status == 5 and item["id"] not in self.finished:
            target = self.local(item["targetPath"]) / self.cloud["name"]
            target.write_bytes(self.payload)
            partial = target.with_name(target.name + ".baiduyun.p.downloading")
            if partial.exists():
                partial.unlink()
            self.finished.add(item["id"])
        self.tick += 1
        return {"fileTaskId": item["id"], "name": item["name"], "targetPath": item["targetPath"],
                "startFolderPath": self.cloud["path"].rsplit("/", 1)[0], "total": 1,
                "list": [{"id": item["id"], "fileTaskId": item["id"], "taskId": 10000 + item["id"],
                          "cloudPath": "/wrong-source" if self.bad_child else self.cloud["path"],
                          "savePath": item["targetPath"] + "/" + self.cloud["name"], "name": self.cloud["name"],
                          "size": self.cloud["size"], "isDir": False, "status": status, "speed": 1234,
                          "currentSize": self.cloud["size"] if status == 5 else self.cloud["size"] // 2}]}

    def pause(self, task_id):
        self.controls.append(("pause", task_id))
        self.paused = True

    def resume(self, task_id):
        self.controls.append(("resume", task_id))
        self.paused = False
        self.states, self.tick = [5], 0


class FnosDownloaderTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.stage = self.root / ".fnos-staging"
        self.stage.mkdir()
        (self.root / "job").mkdir()
        self.target = self.root / "job" / ".fixture.part"
        self.payload = b"synthetic download bytes for integration"
        self.cloud = {"fs_id": "123", "path": "/apps/bdpan/job/fixture.rar", "name": "fixture.rar", "size": len(self.payload)}
        remote = "/vol1/1000/PlayShelf-Unraid"
        self.mapping = fn.FnosMapping(self.stage, remote, allowed_remote_root=remote)
        self.client = FakeFnos(self.mapping, self.cloud, self.payload)
        self.downloader = fn.FnosDownloader(self.client, self.mapping, download_root=self.root,
                                             expected_uk=101, poll_interval=0, discovery_timeout=0, pause_timeout=0)
        self.record, self.records, self.samples = None, [], []

    def tearDown(self):
        self.temp.cleanup()

    def save(self, value):
        self.record = copy.deepcopy(value)
        self.records.append(copy.deepcopy(value))

    def run_download(self, **kwargs):
        return self.downloader.download(self.cloud, self.target, "job-volume-1", lambda: copy.deepcopy(self.record),
                                        self.save, progress=kwargs.pop("progress", self.samples.append), **kwargs)

    def test_null_submission_reconciles_source_and_hands_off_only_completed_file(self):
        receipt = self.run_download()
        self.assertEqual(self.target.read_bytes(), self.payload)
        self.assertEqual(receipt["task_id"], "1")
        self.assertTrue(receipt["verification_pending"])
        self.assertEqual(len(self.client.submissions), 1)
        self.assertIn("submit_intent", [record["phase"] for record in self.records])
        self.assertEqual(self.record["phase"], "handed_off")
        self.assertLess(self.samples[0]["percent"], 100)
        self.assertEqual(self.samples[-1]["bytes"], len(self.payload))

    def test_share_save_tracks_fnos_owned_file_without_looking_up_cli_personal_id(self):
        share = {"url": "https://pan.baidu.com/s/1SyntheticShareForTests", "password": "xY7q",
                 "fs_id": self.cloud["fs_id"]}
        self.client.cloud = {**self.cloud, "path": "/我的资源/" + self.cloud["name"], "fs_id": "777777"}
        def accept(url, remote, fsid, **kwargs):
            self.assertEqual((url, fsid, kwargs.get("password")), (share["url"], share["fs_id"], share["password"]))
            return FakeFnos.submit_download(self.client, remote, self.client.cloud["fs_id"])
        with patch.object(self.client, "info", side_effect=AssertionError("personal ID lookup")), \
             patch.object(self.client, "share_save", create=True, side_effect=accept) as save_share:
            receipt = self.run_download(share=share)
            self.assertEqual(save_share.call_count, 1)
        self.assertEqual(self.target.read_bytes(), self.payload)
        self.assertEqual(self.record["cloud"]["fs_id"], share["fs_id"])
        self.assertEqual(receipt["source_metadata"]["md5"], hashlib.md5(self.payload).hexdigest())
        self.assertNotIn(share["password"], str(self.records))

    def test_share_save_rejects_different_file_in_same_native_task_directory(self):
        share = {"url": "https://pan.baidu.com/s/1SyntheticShareForTests", "password": "",
                 "fs_id": self.cloud["fs_id"]}
        self.client.cloud = {**self.cloud, "name": "different.rar", "path": "/我的资源/different.rar"}
        with patch.object(self.client, "share_save", create=True,
                          side_effect=lambda _, remote, fsid, **kw: self.client.submit_download(remote, fsid)):
            with self.assertRaises(fn.FnosError) as error:
                self.run_download(share=share)
        self.assertEqual(error.exception.code, "task_mismatch")
        self.assertEqual(len(self.client.submissions), 1)
        self.assertFalse(self.target.exists())

    def test_nonfinite_or_invalid_speed_cannot_break_progress_json(self):
        for speed in (float("nan"), float("inf"), float("-inf"), -1, True, "unknown"):
            value = self.downloader._progress(self.cloud, {"speed": speed}, {"currentSize": 1})
            self.assertIsNone(value["speed_bps"])

    def test_account_errors_reject_stale_matching_user_ids_before_submission(self):
        normal_status = self.client.status
        for section in ("appUser", "baiduUser"):
            for key, code in (("errno", -6), ("code", 2000), ("errno", True), ("errno", "0")):
                response = normal_status()
                response[section][key] = code
                self.client.status = lambda **kwargs: copy.deepcopy(response)
                with self.subTest(section=section, key=key, code=code), self.assertRaises(fn.FnosError) as error:
                    self.run_download()
                self.assertEqual(error.exception.code, "authorization")
        self.assertEqual(self.client.submissions, [])
        self.assertIsNone(self.record)

    def test_completed_empty_child_is_retried_even_after_a_long_running_download(self):
        self.client.states = [3, 5]
        self.downloader.discovery_timeout = 10
        clock, calls = [0.0], [0]
        real_info = self.client.task_info
        def info(task_id, **kwargs):
            response = real_info(task_id, **kwargs)
            calls[0] += 1
            if calls[0] == 1:
                clock[0] = 3600.0
            elif calls[0] == 2:
                self.assertFalse(self.target.exists())
                response["list"] = []
            else:
                clock[0] += 1
            return response
        self.client.task_info = info
        with patch("fnos_download.time.monotonic", side_effect=lambda: clock[0]):
            self.run_download()
        self.assertEqual(calls[0], 3)
        self.assertEqual(len(self.client.submissions), 1)
        self.assertEqual(self.target.read_bytes(), self.payload)

    def test_completed_empty_child_never_alone_authorizes_handoff_or_resubmission(self):
        self.client.states = [5]
        real_info = self.client.task_info
        self.client.task_info = lambda task_id, **kwargs: {**real_info(task_id, **kwargs), "list": []}
        with self.assertRaises(fn.FnosError) as error:
            self.run_download()
        self.assertEqual(error.exception.code, "submission_unknown")
        self.assertFalse(self.target.exists())
        self.assertTrue(self.record["submit_attempted"])
        self.client.task_info = real_info
        self.run_download()
        self.assertEqual(len(self.client.submissions), 1)

    def test_running_detail_can_be_empty_before_binding_and_while_migrating_to_completed(self):
        self.client.states = [3, 3, 3, 5]
        self.downloader.discovery_timeout = 5
        info = self.client.task_info
        groups = []
        def migrating(task_id, **kwargs):
            groups.append(kwargs["state"])
            response = info(task_id, **kwargs)
            if len(groups) in {1, 3}:
                self.assertEqual(bool(self.record.get("child_task_id")), len(groups) == 3)
                self.assertFalse(self.target.exists())
                response["list"] = []
            return response
        self.client.task_info = migrating
        self.run_download()
        self.assertEqual(groups, ["running", "running", "running", "completed"])
        self.assertEqual(len(self.client.submissions), 1)
        self.assertEqual(self.target.read_bytes(), self.payload)

    def test_running_empty_detail_requires_matching_identity(self):
        self.client.states = [3]
        info = self.client.task_info
        for key in ("fileTaskId", "targetPath", "name", "startFolderPath"):
            for missing in (True, False):
                def empty(task_id, **kwargs):
                    response = {**info(task_id, **kwargs), "list": []}
                    if missing:
                        del response[key]
                    else:
                        response[key] = "unexpected"
                    return response
                self.client.task_info = empty
                with self.subTest(key=key, missing=missing), self.assertRaises(fn.FnosError) as failure:
                    self.run_download()
                self.assertEqual(failure.exception.code, "task_mismatch")
        self.assertFalse(self.target.exists())
        self.assertEqual(len(self.client.submissions), 1)

    def test_pending_empty_detail_honors_cancel_and_overall_timeout(self):
        self.client.states = [3]
        self.downloader.discovery_timeout = 10
        event = threading.Event()
        info = self.client.task_info
        def empty(task_id, **kwargs):
            event.set()
            return {**info(task_id, **kwargs), "list": []}
        self.client.task_info = empty
        with self.assertRaises(fn.FnosCancelled):
            self.run_download(cancel=event)
        self.downloader.timeout = 0
        with self.assertRaises(fn.FnosError) as failure:
            self.run_download()
        self.assertEqual(failure.exception.code, "timeout")
        self.assertFalse(self.target.exists())
        self.assertEqual(len(self.client.submissions), 1)

    def test_empty_completed_detail_with_conflicting_identity_is_a_hard_failure(self):
        self.client.states = [5]
        real_info = self.client.task_info
        self.client.task_info = lambda task_id, **kwargs: {**real_info(task_id, **kwargs), "list": [], "name": "other.pkg"}
        with self.assertRaises(fn.FnosError) as error:
            self.run_download()
        self.assertEqual(error.exception.code, "task_mismatch")
        self.assertFalse(self.target.exists())

    def test_completed_counter_missing_last_block_uses_exact_final_file_and_keeps_raw_progress(self):
        self.payload = b"synthetic content" * 8192
        self.cloud["size"] = len(self.payload)
        self.client.payload, self.client.states = self.payload, [5]
        real_info = self.client.task_info
        def info(task_id, **kwargs):
            response = real_info(task_id, **kwargs)
            response["list"][0]["currentSize"] -= 65536
            return response
        self.client.task_info = info
        receipt = self.run_download()
        self.assertEqual(self.target.read_bytes(), self.payload)
        self.assertTrue(receipt["verification_pending"])
        self.assertEqual(self.record["reported_progress"]["bytes"], len(self.payload) - 65536)
        self.assertEqual(self.samples[-1]["reported_bytes"], len(self.payload) - 65536)
        self.assertEqual(self.samples[-1]["bytes"], len(self.payload))
        self.assertEqual(self.samples[-1]["percent"], 100)
        self.assertEqual(self.samples[-1]["completion_basis"], "fnos_completed_and_local_size")

    def test_preallocated_exact_size_file_cannot_finish_a_running_task(self):
        self.client.states = [3]
        real_submit = self.client.submit_download
        def submit(remote, fsid, **kwargs):
            real_submit(remote, fsid, **kwargs)
            (self.client.local(remote) / self.cloud["name"]).write_bytes(b"0" * len(self.payload))
        self.client.submit_download = submit
        cancel = threading.Event()
        with self.assertRaises(fn.FnosCancelled):
            self.run_download(cancel=cancel, progress=lambda _: cancel.set())
        self.assertEqual(self.record["phase"], "paused")
        self.assertFalse(self.target.exists())

    def test_completed_task_with_wrong_final_size_is_still_rejected(self):
        self.client.states = [5]
        real_info = self.client.task_info
        def info(task_id, **kwargs):
            response = real_info(task_id, **kwargs)
            source = self.client.local(response["targetPath"]) / self.cloud["name"]
            source.write_bytes(self.payload[:-1])
            return response
        self.client.task_info = info
        with self.assertRaises(fn.FnosError) as error:
            self.run_download()
        self.assertEqual(error.exception.code, "incomplete_download")
        self.assertFalse(self.target.exists())

    def test_submit_timeout_then_retry_never_creates_second_task(self):
        self.client.submit_error, self.client.hide_tasks = True, True
        with self.assertRaises(fn.FnosError) as error:
            self.run_download()
        self.assertEqual(error.exception.code, "submission_unknown")
        self.assertTrue(self.record["submit_attempted"])
        self.client.hide_tasks = False
        self.run_download()
        self.assertEqual(len(self.client.submissions), 1)

    def test_persist_failure_prevents_submission(self):
        def fail(_):
            raise RuntimeError("simulated durable store failure")
        with self.assertRaises(RuntimeError):
            self.downloader.download(self.cloud, self.target, "job-volume-1", lambda: None, fail)
        self.assertEqual(self.client.submissions, [])

    def test_cancel_confirms_pause_and_retry_resumes_same_task(self):
        self.client.states = [3]
        cancel = threading.Event()
        with self.assertRaises(fn.FnosCancelled):
            self.run_download(cancel=cancel, progress=lambda _: cancel.set())
        self.assertEqual(self.record["phase"], "paused")
        self.assertTrue(self.record["pause_confirmed"])
        self.assertFalse(self.target.exists())
        self.run_download(cancel=threading.Event())
        self.assertEqual(self.client.controls, [("pause", "1"), ("resume", "1")])
        self.assertEqual(len(self.client.submissions), 1)

    def test_progress_callback_failure_pauses_owned_task(self):
        self.client.states = [3]
        def fail(_):
            raise RuntimeError("progress consumer failed")
        with self.assertRaises(RuntimeError):
            self.run_download(progress=fail)
        self.assertEqual(self.record["phase"], "paused")
        self.assertFalse(self.target.exists())

    def test_mismatched_cloud_account_or_child_never_hands_off(self):
        self.client.account_uk = 102
        with self.assertRaises(fn.FnosError):
            self.run_download()
        self.assertEqual(self.client.submissions, [])
        self.client.account_uk, self.client.bad_child = 101, True
        with self.assertRaises(fn.FnosError) as error:
            self.run_download()
        self.assertEqual(error.exception.code, "task_mismatch")
        self.assertEqual(self.client.controls, [])
        self.assertFalse(self.target.exists())

    def test_total_zero_does_not_truncate_pagination_or_hide_duplicates(self):
        self.downloader.page_size = 1
        original_submit = self.client.submit_download
        def duplicate(remote, fsid, **kwargs):
            original_submit(remote, fsid, **kwargs)
            self.client.tasks.append({**self.client.tasks[0], "id": 2})
        self.client.submit_download = duplicate
        with self.assertRaises(fn.FnosError) as error:
            self.run_download()
        self.assertEqual(error.exception.code, "ambiguous_task")
        self.assertIn(("running", 3), self.client.pages)
        self.assertFalse(self.target.exists())

    def test_existing_destination_and_modified_handoff_are_never_overwritten(self):
        self.target.write_bytes(b"user file")
        with self.assertRaises(fn.FnosError):
            self.run_download()
        self.assertEqual(self.target.read_bytes(), b"user file")
        self.assertEqual(self.client.submissions, [])
        self.target.unlink()
        self.run_download()
        previous = self.target.stat()
        self.target.write_bytes(b"x" * len(self.payload))
        # Some filesystems coalesce immediate timestamp changes. Make the
        # changed identity deterministic; actual content hashing is the caller's
        # mandatory next stage, never claimed by a download receipt.
        os.utime(self.target, ns=(previous.st_atime_ns, previous.st_mtime_ns + 1000000000))
        with self.assertRaises(fn.FnosError) as error:
            self.run_download()
        self.assertEqual(error.exception.code, "handoff_changed")

    def test_completed_handoff_reuses_local_file_after_cloud_file_moves_or_disappears(self):
        self.run_download()
        with patch.object(self.client, "info", side_effect=AssertionError("old cloud file lookup")), \
             patch.object(self.client, "ls", side_effect=AssertionError("old cloud directory lookup")), \
             patch.object(self.client, "task_list", side_effect=AssertionError("completed native task lookup")):
            receipt = self.run_download()
        self.assertEqual(receipt["task_id"], "1")
        self.assertTrue(receipt["verification_pending"])
        self.assertNotIn("source_metadata", receipt)
        self.assertEqual(self.target.read_bytes(), self.payload)
        self.assertEqual(len(self.client.submissions), 1)
        self.assertEqual(self.samples[-1]["percent"], 100)

    def test_completed_handoff_still_rejects_changed_local_file_without_cloud_lookup(self):
        self.run_download()
        previous = self.target.stat()
        self.target.write_bytes(b"x" * len(self.payload))
        os.utime(self.target, ns=(previous.st_atime_ns, previous.st_mtime_ns + 1000000000))
        with patch.object(self.client, "info", side_effect=AssertionError("old cloud lookup")), \
             self.assertRaises(fn.FnosError) as error:
            self.run_download()
        self.assertEqual(error.exception.code, "handoff_changed")
        self.assertEqual(len(self.client.submissions), 1)

    def test_completed_handoff_requires_matching_persisted_operation(self):
        self.run_download()
        original = copy.deepcopy(self.record)
        changes = {"operation_key": "another-task", "account_uk": "102",
                   "cloud": {**self.cloud, "fs_id": "456"}, "temporary": str(self.root / "elsewhere"),
                   "remote_dir": self.record["remote_dir"] + "-changed", "source_kind": "share"}
        for key, value in changes.items():
            self.record = {**copy.deepcopy(original), key: value}
            with self.subTest(field=key), \
                 patch.object(self.client, "info", side_effect=AssertionError("unmatched task cloud lookup")), \
                 self.assertRaises(fn.FnosError) as error:
                self.run_download()
            self.assertEqual(error.exception.code, "state_mismatch")
        self.assertEqual(self.target.read_bytes(), self.payload)
        self.assertEqual(len(self.client.submissions), 1)

    def test_completed_handoff_rechecks_account_and_mapping(self):
        self.run_download()
        self.client.account_uk = 102
        with self.assertRaises(fn.FnosError) as error:
            self.run_download()
        self.assertEqual(error.exception.code, "account_mismatch")
        self.client.account_uk = 101
        with patch.object(self.downloader, "verify_mapping", side_effect=fn.FnosError("mapping changed", 409, "mapping")), \
             self.assertRaises(fn.FnosError) as error:
            self.run_download()
        self.assertEqual(error.exception.code, "mapping")
        self.assertEqual(len(self.client.submissions), 1)

    def test_incomplete_handoff_and_first_download_still_require_cloud_source(self):
        with patch.object(self.client, "info", return_value={"errno": 0, "list": []}), \
             self.assertRaises(fn.FnosError) as error:
            self.run_download()
        self.assertEqual(error.exception.code, "source_missing")
        self.assertEqual(self.client.submissions, [])
        self.run_download()
        complete = copy.deepcopy(self.record)
        for incomplete in ({**complete, "phase": "handoff_intent"},
                           {key: value for key, value in complete.items() if key != "handoff_final_identity"}):
            self.record = copy.deepcopy(incomplete)
            with self.subTest(phase=incomplete["phase"]), \
                 patch.object(self.client, "info", return_value={"errno": 0, "list": []}), \
                 self.assertRaises(fn.FnosError) as error:
                self.run_download()
            self.assertEqual(error.exception.code, "source_missing")
        self.assertEqual(self.target.read_bytes(), self.payload)
        self.assertEqual(len(self.client.submissions), 1)

    def test_restart_after_atomic_link_recovers_owned_handoff_without_resubmit(self):
        original_unlink = Path.unlink
        interrupted = [False]
        def crash(path, *args, **kwargs):
            if path.name == "fixture.rar" and not interrupted[0]:
                interrupted[0] = True
                raise RuntimeError("simulated crash after publish link")
            return original_unlink(path, *args, **kwargs)
        with patch.object(Path, "unlink", crash), self.assertRaises(RuntimeError):
            self.run_download()
        # A process crash would preserve handoff_intent; best-effort pause has
        # only confirmed the already completed native task stopped.
        self.run_download()
        self.assertEqual(self.target.read_bytes(), self.payload)
        self.assertEqual(len(self.client.submissions), 1)

    def interrupt_after_source_unlink(self):
        unlink = Path.unlink
        def interrupt(path, *args, **kwargs):
            result = unlink(path, *args, **kwargs)
            if path.name == self.cloud["name"]:
                raise RuntimeError("interrupted before handoff receipt")
            return result
        with patch.object(Path, "unlink", interrupt), self.assertRaisesRegex(RuntimeError, "before handoff"):
            self.run_download()
        self.assertTrue(self.record.get("handoff_identity"))
        self.assertIsNone(self.record.get("handoff_final_identity"))
        self.assertFalse((Path(self.record["stage_dir"]) / self.cloud["name"]).exists())

    def test_recovery_after_unlink_accepts_recorded_single_link_without_submit(self):
        self.interrupt_after_source_unlink()
        receipt = self.run_download()
        self.assertEqual(receipt["task_id"], "1")
        self.assertEqual(len(self.client.submissions), 1)
        self.assertTrue(self.record["handoff_final_identity"])
        self.assertEqual(self.target.read_bytes(), self.payload)

    def test_recovery_waits_for_link_count_to_settle(self):
        self.interrupt_after_source_unlink()
        alias = self.root / "delayed-unlink"
        os.link(self.target, alias)
        with patch.object(fn.time, "sleep", side_effect=lambda delay: alias.unlink()) as wait:
            self.run_download()
        wait.assert_called_once()
        self.assertEqual(self.target.stat().st_nlink, 1)
        self.assertEqual(self.record["phase"], "handed_off")
        self.assertEqual(len(self.client.submissions), 1)

    def test_recovery_refuses_persistent_extra_link_and_changed_target(self):
        self.interrupt_after_source_unlink()
        alias = self.root / "unrelated-link"
        os.link(self.target, alias)
        with patch.object(fn.time, "sleep"), self.assertRaises(fn.FnosError) as failure:
            self.run_download()
        self.assertEqual(failure.exception.code, "unsafe_file")
        self.assertEqual(alias.read_bytes(), self.payload)
        self.assertIsNone(self.record.get("handoff_final_identity"))
        previous = self.target.stat()
        self.target.unlink()
        self.target.write_bytes(b"x" * len(self.payload))
        os.utime(self.target, ns=(previous.st_atime_ns, previous.st_mtime_ns))
        with self.assertRaises(fn.FnosError) as failure:
            self.run_download()
        self.assertEqual(failure.exception.code, "handoff_changed")
        self.assertEqual(self.target.read_bytes(), b"x" * len(self.payload))
        self.assertEqual(len(self.client.submissions), 1)


if __name__ == "__main__":
    unittest.main()
