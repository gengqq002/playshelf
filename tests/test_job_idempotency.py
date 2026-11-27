"""Idempotent queue submission and stable FIFO with mock cloud adapters."""
from concurrent.futures import ThreadPoolExecutor
import copy
import json
import threading
import unittest
from unittest.mock import patch

import server
import test_server as fixtures
from test_archive_pipeline import ArchiveBaidu


REQUEST_ID = "5604b031-2534-4dd4-8808-6b689c68e5a7"


class JobSubmissionTests(unittest.TestCase):
    setUp = fixtures.StoreCase.setUp
    tearDown = fixtures.StoreCase.tearDown

    def body(self, **changes):
        data = {"share_url": fixtures.SHARE, "share_pwd": "62b2", "file": dict(fixtures.FILE),
                "title": "Synthetic game", "mode": "download", "request_id": REQUEST_ID}
        data.update(changes)
        return data

    def restart(self):
        self.app.close()
        self.app.db.conn.close()
        self.app = server.create_app(self.config, self.baidu, self.engine)

    def test_replay_returns_existing_job_without_remote_validation(self):
        data = self.body()
        first = self.app.create_job(data)
        with patch.object(self.baidu, "browse", side_effect=AssertionError("Replay must not query cloud")):
            repeated = self.app.create_job(copy.deepcopy(data))
        self.assertEqual(first, repeated)
        self.assertEqual(len(self.app.db.items("jobs")), 1)

    def test_request_id_and_private_fingerprint_persist_across_restart(self):
        # A non-hex extraction code cannot accidentally occur inside a UUID.
        data = self.body(share_pwd="Z9qX")
        first = self.app.create_job(data)
        self.restart()
        with patch.object(self.baidu, "browse", side_effect=AssertionError("No cloud validation on replay")):
            self.assertEqual(self.app.create_job(data)["id"], first["id"])
        record = self.app.db.get_job(first["id"])
        self.assertEqual(record["request_id"], REQUEST_ID)
        self.assertRegex(record["request_fingerprint"], r"^[a-f0-9]{64}$")
        public = json.dumps(self.app.public_job(record))
        for private in ("request_id", "request_fingerprint", "share_pwd", "Z9qX"):
            self.assertNotIn(private, public)

    def test_same_id_changed_parameters_are_rejected_before_remote_validation(self):
        data = self.body()
        self.app.create_job(data)
        variants = [self.body(mode="download_install"), self.body(title="other"),
                    self.body(share_pwd="1234"), self.body(retain_hours=48),
                    self.body(share_url="https://pan.baidu.com/s/1DifferentSyntheticShare")]
        for key, value in (("name", "other.pkg"), ("path", "/other.pkg"), ("size", 1), ("fs_id", "123")):
            changed = copy.deepcopy(data)
            changed["file"][key] = value
            variants.append(changed)
        with patch.object(self.baidu, "browse", side_effect=AssertionError("Conflict must not query cloud")):
            for changed in variants:
                with self.subTest(changed=changed), self.assertRaises(server.StoreError) as caught:
                    self.app.create_job(changed)
                self.assertEqual(caught.exception.status, 409)
        self.assertEqual(len(self.app.db.items("jobs")), 1)

    def test_concurrent_same_request_has_one_validation_and_one_job(self):
        original = self.baidu.browse
        entered, release = threading.Event(), threading.Event()
        def delayed(*args):
            entered.set()
            self.assertTrue(release.wait(3))
            return original(*args)
        with patch.object(self.baidu, "browse", side_effect=delayed) as browse, ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(self.app.create_job, self.body())
            self.assertTrue(entered.wait(3))
            second = pool.submit(self.app.create_job, self.body())
            release.set()
            results = [first.result(timeout=3), second.result(timeout=3)]
        self.assertEqual(results[0]["id"], results[1]["id"])
        self.assertEqual(browse.call_count, 1)
        self.assertEqual(len(self.app.db.items("jobs")), 1)

    def test_creation_does_not_hold_control_lock_during_cloud_validation(self):
        existing = self.app.create_job(self.body())
        original = self.baidu.browse
        entered, release = threading.Event(), threading.Event()
        def delayed(*args):
            entered.set()
            self.assertTrue(release.wait(3))
            return original(*args)
        with patch.object(self.baidu, "browse", side_effect=delayed), ThreadPoolExecutor(max_workers=2) as pool:
            creating = pool.submit(self.app.create_job, self.body(request_id=REQUEST_ID + "2",
                                    share_url="https://pan.baidu.com/s/1SecondSyntheticShare"))
            self.assertTrue(entered.wait(3))
            cancellation = pool.submit(self.app.action, existing["id"], "cancel")
            try:
                self.assertEqual(cancellation.result(timeout=1)["phase"], "cancelled")
            finally:
                release.set()
            creating.result(timeout=3)

    def test_invalid_request_id_does_not_query_or_create(self):
        for value in (None, 42, "", "a" * 15, "a" * 129, "../invalid-id-value", "valid-but-with space"):
            with self.subTest(value=value), self.assertRaises(server.StoreError):
                self.app.create_job(self.body(request_id=value))
        self.assertEqual(self.baidu.browse_calls, [])
        self.assertEqual(self.app.db.items("jobs"), [])

    def test_unknown_fields_and_numeric_fsid_do_not_change_effective_request(self):
        first = self.app.create_job(self.body())
        data = self.body(ignored="not an effective option")
        data["file"].update(fs_id=int(fixtures.FILE["fs_id"]), ignored="unused")
        self.assertEqual(self.app.create_job(data)["id"], first["id"])
        self.assertEqual(len(self.baidu.browse_calls), 1)

    def test_settings_changes_do_not_invalidate_omitted_default_replay(self):
        data = self.body()
        first = self.app.create_job(data)
        self.app.db.set_setting("retain_hours", 48)
        self.app.db.set_setting("download_subdir", "later-default")
        repeated = self.app.create_job(data)
        self.assertEqual(repeated["id"], first["id"])
        self.assertEqual(repeated["retain_hours"], 24)

    def test_terminal_request_replays_and_new_id_can_create_intentional_new_job(self):
        data = self.body()
        first = self.app.create_job(data)
        self.app.db.update(first["id"], phase="failed", error="test failure")
        self.assertEqual(self.app.create_job(data)["phase"], "failed")
        second = self.app.create_job(self.body(request_id=REQUEST_ID + "2"))
        self.assertNotEqual(first["id"], second["id"])
        self.assertEqual(len(self.app.db.items("jobs")), 2)

    def test_old_client_duplicate_behavior_remains_unchanged(self):
        data = self.body()
        del data["request_id"]
        first = self.app.create_job(data)
        with self.assertRaises(server.StoreError) as caught:
            self.app.create_job(data)
        self.assertEqual(caught.exception.status, 409)
        self.assertNotIn("request_id", self.app.db.get_job(first["id"]))

    def test_failed_validation_does_not_reserve_request_id(self):
        self.baidu.browse_error = True
        with self.assertRaises(server.StoreError):
            self.app.create_job(self.body())
        self.assertEqual(self.app.db.items("jobs"), [])
        self.baidu.browse_error = False
        self.app.create_job(self.body())
        self.assertEqual(len(self.app.db.items("jobs")), 1)

    def test_archive_request_replay_and_password_conflict(self):
        self.app.baidu = ArchiveBaidu()
        data = self.body(file=dict(self.app.baidu.files[0]), archive=True, archive_password="private-password")
        first = self.app.create_job(data)
        self.app.db.update(first["id"], archive_password="", filename="extracted.pkg", phase="ready_to_install")
        with patch.object(self.app.archives, "validate", side_effect=AssertionError("No second archive query")):
            self.assertEqual(self.app.create_job(data)["id"], first["id"])
            with self.assertRaises(server.StoreError) as caught:
                self.app.create_job({**data, "archive_password": "different-password"})
            self.assertEqual(caught.exception.status, 409)
        self.assertNotIn("private-password", json.dumps(first))

    def test_fifo_same_second_survives_job_updates(self):
        with patch.object(server, "timestamp", return_value="2026-11-27T00:00:00+00:00"):
            ids = [self.app.create_job(self.body(request_id=REQUEST_ID + str(index),
                   share_url=f"https://pan.baidu.com/s/1SyntheticShare{index}"))["id"] for index in range(3)]
        self.assertEqual([j["id"] for j in self.app.db.items("jobs")], list(reversed(ids)))
        before = self.app.db.conn.execute("SELECT rowid FROM jobs WHERE id=?", (ids[0],)).fetchone()[0]
        self.app.db.update(ids[0], error=None)
        after = self.app.db.conn.execute("SELECT rowid FROM jobs WHERE id=?", (ids[0],)).fetchone()[0]
        self.assertEqual(before, after)
        consumed = []
        def consume(job_id):
            consumed.append(job_id)
            self.app.db.update(job_id, phase="completed")
            if len(consumed) == 3:
                self.app.stop_event.set()
        with patch.object(self.app, "run_job", side_effect=consume):
            self.app._worker()
        self.assertEqual(consumed, ids)


class JobSubmissionHttpTests(unittest.TestCase):
    setUp = fixtures.HttpCase.setUp
    tearDown = fixtures.HttpCase.tearDown
    request = fixtures.HttpCase.request

    def test_authenticated_http_replay_and_parameter_conflict(self):
        body = {"share_url": fixtures.SHARE, "file": dict(fixtures.FILE), "mode": "download", "request_id": REQUEST_ID}
        self.assertEqual(self.request("POST", "/api/jobs", body)[0], 401)
        status, _, result = self.request("POST", "/api/jobs", body, self.app.token)
        self.assertEqual(status, 201)
        first = json.loads(result)
        status, _, result = self.request("POST", "/api/jobs", body, self.app.token)
        self.assertEqual(status, 201)
        self.assertEqual(json.loads(result)["id"], first["id"])
        self.assertEqual(len(self.baidu.browse_calls), 1)
        changed = {**body, "mode": "download_install"}
        self.assertEqual(self.request("POST", "/api/jobs", changed, self.app.token)[0], 409)
        self.assertEqual(len(self.app.db.items("jobs")), 1)


if __name__ == "__main__":
    unittest.main()
