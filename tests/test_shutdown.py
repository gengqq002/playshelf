"""Shutdown must preserve queue state before terminating the download process."""
import io
from pathlib import Path
import signal
import subprocess
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

import run as supervisor
import server
import test_server as fixtures


class LifecycleTests(unittest.TestCase):
    def test_sigterm_stops_consumption_before_http_shutdown_finishes(self):
        app = Mock()
        app.config = SimpleNamespace(host="127.0.0.1", port=0, data_dir=Path("state"))
        app.stop_event, app.wake = threading.Event(), threading.Event()
        http = Mock()
        handlers = {}
        shutdown_called = threading.Event()
        http.shutdown.side_effect = shutdown_called.set
        def serve():
            handlers[signal.SIGTERM](signal.SIGTERM, None)
            self.assertTrue(app.stop_event.is_set())
            self.assertTrue(app.wake.is_set())
            self.assertTrue(shutdown_called.wait(1))
            app.close.assert_not_called()
        http.serve_forever.side_effect = serve
        with patch.object(server, "create_app", return_value=app), patch.object(server, "ThreadingHTTPServer", return_value=http), \
                patch.object(server.signal, "signal", side_effect=lambda sig, handler: handlers.update({sig: handler})):
            server.main()
        app.close.assert_called_once()

    def test_cancel_after_child_exit_takes_precedence_over_empty_json(self):
        cancel = threading.Event()
        cancel.set()
        process = Mock(stdout=io.BytesIO(b""), stderr=io.BytesIO(b""), returncode=-15)
        process.poll.return_value = -15
        with patch.object(server.subprocess, "Popen", return_value=process), patch.object(server, "parse_cli_json") as parse:
            with self.assertRaises(server.Cancelled):
                server.CommandRunner().run(["fake-bdpan"], cancel=cancel)
        parse.assert_not_called()

    def test_supervisor_closes_store_before_engine(self):
        children = {"engine": Mock(), "store": Mock()}
        with patch.object(supervisor, "stop_child") as stop:
            supervisor.stop_children(children)
        self.assertEqual(stop.call_args_list, [call(children["store"], 12), call(children["engine"], 2)])

    def test_supervisor_waits_for_parent_then_reaps_orphan_group(self):
        child = Mock(pid=123, returncode=None)
        child.poll.return_value = None
        events = []
        child.terminate.side_effect = lambda: events.append("terminate-parent")
        child.wait.side_effect = lambda **kw: events.append("wait-parent")
        def group(pid, sig):
            events.append(("group", sig))
            if sig == 0:
                raise ProcessLookupError()
        with patch.object(supervisor.os, "killpg", side_effect=group, create=True):
            supervisor.stop_child(child, 12)
        self.assertEqual(events[:3], ["terminate-parent", "wait-parent", ("group", signal.SIGTERM)])
        child.wait.assert_any_call(timeout=12)

    def test_supervisor_reaps_group_even_if_parent_already_exited(self):
        child = Mock(pid=123, returncode=0)
        child.poll.return_value = 0
        def group(pid, sig):
            if sig == 0:
                raise ProcessLookupError()
        with patch.object(supervisor.os, "killpg", side_effect=group, create=True) as kill:
            supervisor.stop_child(child, 12)
        child.terminate.assert_not_called()
        self.assertIn(call(123, signal.SIGTERM), kill.call_args_list)

    def test_supervisor_kills_unresponsive_group_after_grace(self):
        child = Mock(pid=123, returncode=None)
        child.poll.return_value = None
        child.wait.side_effect = [subprocess.TimeoutExpired("store", 12), None]
        with patch.object(supervisor.os, "killpg", create=True) as kill, \
                patch.object(supervisor.signal, "SIGKILL", 9, create=True), \
                patch.object(supervisor.time, "monotonic", side_effect=[0, 2]):
            supervisor.stop_child(child, 12)
        child.terminate.assert_called_once()
        self.assertEqual(kill.call_args_list[-1], call(123, 9))


class QueueShutdownTests(unittest.TestCase):
    setUp = fixtures.StoreCase.setUp
    tearDown = fixtures.StoreCase.tearDown
    new_job = fixtures.StoreCase.new_job

    def test_stopping_during_download_preserves_next_queued_job(self):
        jobs = [self.new_job(title="first"), self.new_job(title="second", share_url="https://pan.baidu.com/s/1SecondSyntheticShare")]
        def interrupted(local, progress, cancel):
            self.app.stop_event.set()
            raise server.StoreError("百度工具未返回有效 JSON；任务结果未确认", 502)
        self.baidu.download_hook = interrupted
        self.app._worker()
        phases = [self.app.db.get_job(job)["phase"] for job in jobs]
        self.assertCountEqual(phases, ["interrupted", "queued"])
        self.assertEqual(len(self.baidu.download_calls), 1)
        self.assertEqual(len(self.baidu.transfer_calls), 1)

    def test_stop_during_queue_read_does_not_claim_queued_job(self):
        job_id = self.new_job()
        original = self.app.db.items
        def items(table):
            result = original(table)
            self.app.stop_event.set()
            return result
        with patch.object(self.app.db, "items", side_effect=items):
            self.app._worker()
        self.app.run_job(job_id)
        self.assertEqual(self.app.db.get_job(job_id)["phase"], "queued")
        self.assertEqual(self.baidu.transfer_calls, [])

    def test_close_cancels_cli_before_waiting_for_resource_workers(self):
        job_id = self.new_job()
        self.app._phase(job_id, "downloading")
        def close_resource():
            self.assertTrue(self.app.stop_event.is_set())
            self.assertTrue(self.app.cancel_events[job_id].is_set())
            self.assertTrue(self.app.wake.is_set())
        with patch.object(self.app.resource_search, "close", side_effect=close_resource), \
                patch.object(self.app.sources, "close", side_effect=close_resource):
            self.app.close()


if __name__ == "__main__":
    unittest.main()
