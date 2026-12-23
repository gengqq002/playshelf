"""Real-byte hashing, cancellation and one required pre-install read pass."""
import copy
import hashlib
import itertools
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

import server
import test_server as fixtures


class FileHashProgressTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "sample.pkg"
        self.data = b"a" * (4 * 1024 * 1024) + b"b" * (4 * 1024 * 1024) + b"tail"
        self.path.write_bytes(self.data)

    def tearDown(self):
        self.temp.cleanup()

    def test_real_bytes_match_digests_and_progress_has_intermediate_samples(self):
        updates = []
        result = server.file_hashes(self.path, progress=updates.append)
        self.assertEqual(result, (len(self.data), hashlib.md5(self.data).hexdigest(), hashlib.sha256(self.data).hexdigest()))
        self.assertEqual([x["bytes"] for x in updates], [0, 4*1024*1024, 8*1024*1024, len(self.data)])
        self.assertTrue(all(x["total_bytes"] == len(self.data) for x in updates))
        self.assertEqual(updates[-1]["percent"], 100)

    def test_event_cancel_stops_between_blocks_without_a_false_100(self):
        cancel, updates = threading.Event(), []
        def progress(value):
            updates.append(value)
            if value["bytes"]:
                cancel.set()
        with self.assertRaises(server.Cancelled):
            server.file_hashes(self.path, cancel=cancel, progress=progress)
        self.assertEqual(updates[-1]["bytes"], 4*1024*1024)
        self.assertLess(updates[-1]["percent"], 100)

    def test_callable_cancel_is_checked_before_reading(self):
        updates = []
        with self.assertRaises(server.StoreError):
            server.file_hashes(self.path, cancel=lambda: (_ for _ in ()).throw(server.StoreError("stopping")), progress=updates.append)
        self.assertEqual(updates, [])

    def test_changed_size_or_mtime_never_emits_success(self):
        for change_size in (False, True):
            with self.subTest(change_size=change_size):
                self.path.write_bytes(self.data)
                updates = []
                def progress(value):
                    updates.append(value)
                    if value["bytes"] == 0:
                        before = self.path.stat()
                        if change_size:
                            with self.path.open("ab") as output:
                                output.write(b"changed")
                        os.utime(self.path, ns=(before.st_atime_ns, before.st_mtime_ns+1_000_000_000))
                with self.assertRaisesRegex(server.StoreError, "变化"):
                    server.file_hashes(self.path, progress=progress)
                self.assertFalse(any(x["percent"] == 100 for x in updates))

    def test_hardlinked_file_is_rejected_before_progress(self):
        other = self.path.with_name("other.pkg")
        try:
            os.link(self.path, other)
        except OSError as exc:
            self.skipTest(str(exc))
        updates = []
        with self.assertRaises(server.StoreError):
            server.file_hashes(self.path, progress=updates.append)
        self.assertEqual(updates, [])

    def test_empty_file_finishes_without_division_by_zero(self):
        self.path.write_bytes(b"")
        updates = []
        self.assertEqual(server.file_hashes(self.path, progress=updates.append)[0], 0)
        self.assertEqual([x["percent"] for x in updates], [0, 100])


class JobHashProgressTests(unittest.TestCase):
    setUp = fixtures.StoreCase.setUp
    tearDown = fixtures.StoreCase.tearDown
    new_job = fixtures.StoreCase.new_job

    def ready_job(self):
        identity = self.new_job(mode="download")
        self.app.run_job(identity)
        job = self.app.db.get_job(identity)
        self.assertEqual(job["phase"], "ready_to_install", job["error"])
        return identity

    def test_public_progress_is_real_and_does_not_reset_finished_stages(self):
        identity = self.ready_job()
        job = self.app.db.get_job(identity)
        final = Path(job["local_path"])
        data = b"x" * (8*1024*1024+7)
        final.write_bytes(data)
        old = {key: copy.deepcopy(job.get(key)) for key in ("download", "extraction", "transfer")}
        captured = []
        original = server.file_hashes
        def measured(path, **kwargs):
            callback = kwargs["progress"]
            def progress(value):
                callback(value)
                captured.append(self.app.public_job(self.app.db.get_job(identity))["verification"])
            return original(path, **{**kwargs, "progress": progress})
        with patch.object(server, "file_hashes", side_effect=measured), patch.object(server.time, "monotonic", side_effect=itertools.count()):
            result = self.app._hash_file(identity, final, "archive_volume", "校验第 1 / 19 卷")
        current = self.app.db.get_job(identity)
        self.assertEqual(result[0], len(data))
        self.assertTrue(any(0 < value["bytes"] < len(data) for value in captured))
        self.assertEqual(current["verification"]["state"], "completed")
        self.assertEqual(current["verification"]["label"], "校验第 1 / 19 卷")
        self.assertEqual(current["verification"]["file_name"], final.name)
        for key, value in old.items():
            self.assertEqual(current.get(key), value)

    def test_ready_package_install_has_one_full_hash_pass_and_one_submission(self):
        identity = self.ready_job()
        self.app.action(identity, "install")
        with patch.object(server, "file_hashes", wraps=server.file_hashes) as hashes:
            self.app.run_job(identity)
        job = self.app.db.get_job(identity)
        self.assertEqual(job["phase"], "completed", job["error"])
        self.assertEqual(hashes.call_count, 1)
        self.assertEqual(len(self.engine.install_calls), 1)
        self.assertEqual(job["verification"]["operation"], "preinstall_package")

    def test_download_only_reuse_still_rehashes(self):
        identity = self.ready_job()
        self.app.db.update(identity, phase="failed")
        self.app.action(identity, "retry")
        with patch.object(server, "file_hashes", wraps=server.file_hashes) as hashes:
            self.app.run_job(identity)
        self.assertEqual(hashes.call_count, 1)
        self.assertEqual(self.app.db.get_job(identity)["phase"], "ready_to_install")
        self.assertEqual(self.engine.install_calls, [])

    def test_same_inode_same_size_corruption_still_fails_before_install(self):
        identity = self.ready_job()
        job = self.app.db.get_job(identity)
        Path(job["local_path"]).write_bytes(b"!"*job["file"]["size"])
        self.app.action(identity, "install")
        self.app.run_job(identity)
        current = self.app.db.get_job(identity)
        self.assertEqual(current["phase"], "failed")
        self.assertEqual(current["verification"]["state"], "failed")
        self.assertEqual(current["verification"]["percent"], 100)
        self.assertEqual(self.engine.install_calls, [])
        self.assertFalse(current.get("installation_verified"))
        self.assertTrue(Path(current["local_path"]).is_file())

    def test_separate_run_cannot_reuse_a_previous_hash_pass(self):
        identity = self.ready_job()
        self.engine.preflight_state = "unknown"
        self.app.action(identity, "install")
        with patch.object(server, "file_hashes", wraps=server.file_hashes) as hashes:
            self.app.run_job(identity)
            self.app.action(identity, "retry")
            self.app.run_job(identity)
        self.assertEqual(hashes.call_count, 2)
        self.assertEqual(self.engine.install_calls, [])

    def test_download_digest_mismatch_at_100_percent_is_failed_not_verified(self):
        identity = self.new_job()
        self.baidu.download_hook = lambda path, *_: Path(path).write_bytes(b"!" * len(fixtures.PAYLOAD))
        self.app.run_job(identity)
        job = self.app.db.get_job(identity)
        self.assertEqual(job["phase"], "failed")
        self.assertIn("MD5", job["error"])
        self.assertEqual(job["verification"]["percent"], 100)
        self.assertEqual(job["verification"]["state"], "failed")
        self.assertFalse(job.get("download_verified"))
        self.assertEqual(self.engine.install_calls, [])
        _, final, temporary = self.app.job_paths(job)
        self.assertFalse(final.exists())
        self.assertEqual(temporary.stat().st_size, len(fixtures.PAYLOAD))

    def test_restart_does_not_leave_old_hash_progress_running(self):
        identity = self.new_job()
        self.app.db.update(identity, phase="verifying", verification={"state": "hashing", "bytes": 10, "percent": 50})
        self.app.close()
        self.app.db.conn.close()
        self.app = server.create_app(self.config, self.baidu, self.engine)
        job = self.app.db.get_job(identity)
        self.assertEqual(job["phase"], "interrupted")
        self.assertEqual(job["verification"]["state"], "interrupted")
        self.assertEqual(job["verification"]["bytes"], 10)

    def test_cancel_while_hashing_keeps_partial_progress_and_does_not_install(self):
        identity = self.new_job()
        original = server.file_hashes
        def cancelling(path, **kwargs):
            callback = kwargs["progress"]
            def progress(value):
                callback(value)
                self.app.action(identity, "cancel")
            return original(path, **{**kwargs, "progress": progress})
        with patch.object(server, "file_hashes", side_effect=cancelling):
            self.app.run_job(identity)
        job = self.app.db.get_job(identity)
        self.assertEqual(job["phase"], "cancelled")
        self.assertEqual(job["verification"]["state"], "cancelled")
        self.assertEqual(job["verification"]["bytes"], 0)
        self.assertEqual(self.engine.install_calls, [])

    def test_shutdown_during_hash_marks_interrupted_without_installing(self):
        identity = self.new_job()
        original = server.file_hashes
        def stopping(path, **kwargs):
            callback = kwargs["progress"]
            def progress(value):
                callback(value)
                self.app.stop_event.set()
            return original(path, **{**kwargs, "progress": progress})
        with patch.object(server, "file_hashes", side_effect=stopping):
            self.app.run_job(identity)
        job = self.app.db.get_job(identity)
        self.assertEqual(job["phase"], "interrupted")
        self.assertEqual(job["verification"]["state"], "interrupted")
        self.assertEqual(self.engine.install_calls, [])

    def test_hash_error_updates_status_and_preserves_download_file(self):
        identity = self.new_job()
        original = server.file_hashes
        def changing(path, **kwargs):
            callback = kwargs["progress"]
            def progress(value):
                callback(value)
                if not value["bytes"]:
                    with Path(path).open("ab") as output:
                        output.write(b"changed")
            return original(path, **{**kwargs, "progress": progress})
        with patch.object(server, "file_hashes", side_effect=changing):
            self.app.run_job(identity)
        job = self.app.db.get_job(identity)
        self.assertEqual(job["phase"], "failed")
        self.assertEqual(job["verification"]["state"], "failed")
        self.assertEqual(self.engine.install_calls, [])
        _, _, temporary = self.app.job_paths(job)
        self.assertTrue(temporary.is_file())


if __name__ == "__main__":
    unittest.main()
