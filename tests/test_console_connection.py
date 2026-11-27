"""Pairing uses mocked engine calls and never contacts a real console."""
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import server
from console_connection import ConsoleConnectionError
from test_server import FakeBaidu, FakeEngine, FILE, SHARE


class PairingEngine(FakeEngine):
    def __init__(self):
        super().__init__()
        self.state = 'none'
        self.ready = True
        self.calls = []
        self.hook = None

    def request(self, path, data=None, timeout=15):
        self.calls.append((path, data))
        if path.startswith('/api/ava1/console?'):
            return {'name': 'Test PS5', 'key': 'a' * 64}
        if path.endswith('/start'):
            self.state = 'code'
        elif path.endswith('/confirm'):
            self.state = 'accepted' if data['code'] == '012345' else 'wrong_code'
        elif path.endswith('/cancel'):
            self.state = 'none'
        return {'state': self.state}

    def readiness(self, address):
        self.readiness_calls += 1
        if self.hook:
            self.hook()
        return {'ready': self.ready}


class ConnectionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        (root/'downloads').mkdir()
        self.engine = PairingEngine()
        self.app = server.create_app(server.Config(data_dir=root/'state', download_root=root/'downloads'), FakeBaidu(), self.engine)
        self.connection = self.app.connection
        self.connection.probe = lambda address, port: True

    def tearDown(self):
        self.app.close()
        self.app.db.conn.close()
        self.temp.cleanup()

    def test_fresh_instance_has_no_saved_address_and_does_not_probe(self):
        self.assertEqual('', self.app.settings()['ps5_addr'])
        self.connection.probe = lambda *args: self.fail('must not probe an unconfigured console')
        result = self.connection.action('status')
        self.assertFalse(result['ready'])
        self.assertEqual([], self.engine.calls)
        self.app.status()
        self.assertEqual(0, self.engine.readiness_calls)

    def test_check_does_not_pair_or_save(self):
        result = self.connection.action('check', {'address': '192.168.1.100'})
        self.assertEqual('none', result['pairing']['state'])
        self.assertFalse(result['ready'])
        self.assertEqual(0, self.engine.readiness_calls)
        self.assertTrue(all(data is None for _, data in self.engine.calls))
        self.assertEqual('', self.app.settings()['ps5_addr'])

    def test_explicit_pair_confirm_save(self):
        data = {'address': '192.168.1.100'}
        self.assertEqual('code', self.connection.action('pair', data)['pairing']['state'])
        result = self.connection.action('confirm', {**data, 'code': '999999'})
        self.assertEqual('wrong_code', result['pairing']['state'])
        self.assertFalse(result['ready'])
        result = self.connection.action('confirm', {**data, 'code': '012345'})
        self.assertTrue(result['ready'])
        self.assertEqual('', self.app.settings()['ps5_addr'])
        result = self.connection.action('save', data)
        self.assertTrue(result['saved'])
        self.assertEqual(data['address'], result['saved_address'])
        self.assertEqual(data['address'], self.app.settings()['ps5_addr'])

    def test_accepted_is_not_ready_and_cannot_save(self):
        self.engine.state, self.engine.ready = 'accepted', False
        with self.assertRaises(ConsoleConnectionError):
            self.connection.action('save', {'address': '192.168.1.100'})
        self.assertEqual('', self.app.settings()['ps5_addr'])

    def test_address_and_code_are_validated_before_network(self):
        for address in ('127.0.0.1', 'example.com', '8.8.8.8', '192.168.1.100:9021'):
            with self.assertRaises(server.StoreError):
                self.connection.action('pair', {'address': address})
        for code in ('１２３４５６', '12345', 123456):
            with self.assertRaises(ConsoleConnectionError):
                self.connection.action('confirm', {'address': '192.168.1.100', 'code': code})
        self.assertEqual([], self.engine.calls)

    def test_active_install_blocks_pairing_and_saving(self):
        with patch.object(self.app.db, 'items', return_value=[{'phase': 'installing'}]):
            for action in ('pair', 'save', 'cancel'):
                with self.assertRaises(ConsoleConnectionError):
                    self.connection.action(action, {'address': '192.168.1.100'})
        self.assertEqual([], self.engine.calls)

    def test_concurrent_address_change_is_not_overwritten(self):
        self.engine.state = 'accepted'
        self.engine.hook = lambda: self.app.db.set_setting('ps5_addr', '192.168.1.101')
        with self.assertRaises(ConsoleConnectionError):
            self.connection.action('save', {'address': '192.168.1.100'})
        self.assertEqual('192.168.1.101', self.app.settings()['ps5_addr'])

    def test_unreachable_helper_and_engine_do_not_report_ready(self):
        self.engine.request = lambda *a, **kw: (_ for _ in ()).throw(server.StoreError('no response', 502))
        result = self.connection.action('check', {'address': '192.168.1.100'})
        self.assertFalse(result['helper']['responding'])
        self.assertFalse(result['ready'])

    def test_malformed_helper_identity_does_not_report_ready(self):
        self.engine.request = lambda *args, **kwargs: {'name': 'Test PS5', 'state': 'accepted'}
        result = self.connection.action('check', {'address': '192.168.1.100'})
        self.assertFalse(result['helper']['responding'])
        self.assertFalse(result['ready'])
        self.assertEqual(0, self.engine.readiness_calls)

    def test_unknown_or_error_pairing_states_never_reach_readiness(self):
        original = self.engine.request
        for state in ['unexpected', ['accepted'], {'state': 'accepted'}]:
            self.engine.state = state
            result = self.connection.action('check', {'address': '192.168.1.100'})
            self.assertFalse(result['ready'])
        self.engine.request = lambda path, *a, **kw: original(path, *a, **kw) if '/console?' in path else {'state': 'accepted', 'error': 'failed'}
        self.assertFalse(self.connection.action('check', {'address': '192.168.1.100'})['ready'])
        self.assertEqual(0, self.engine.readiness_calls)

    def test_unresolved_install_blocks_pairing_even_after_task_failed(self):
        for phase in ('failed', 'interrupted', 'waiting_console'):
            with patch.object(self.app.db, 'items', return_value=[{'phase': phase, 'install_attempted': True, 'installation_verified': False}]):
                with self.assertRaises(ConsoleConnectionError):
                    self.connection.action('pair', {'address': '192.168.1.100'})
        self.assertEqual([], self.engine.calls)

    def test_pairing_mutation_blocks_install_submission_and_releases_after_failure(self):
        self.app.db.set_setting('ps5_addr', '192.168.1.100')
        entered, release = threading.Event(), threading.Event()
        original = self.engine.request
        def block_pair(path, data=None, timeout=15):
            if path.endswith('/start'):
                entered.set()
                if not release.wait(3):
                    raise AssertionError('test release missing')
                raise RuntimeError('PIN 012345 should not be returned')
            if path == '/api/mgmt/call':
                return FakeEngine.request(self.engine, path, data, timeout)
            return original(path, data, timeout)
        self.engine.request = block_pair
        errors = []
        def pair():
            try:
                self.connection.action('pair', {'address': '192.168.1.100'})
            except ConsoleConnectionError as exc:
                errors.append(str(exc))
        worker = threading.Thread(target=pair)
        worker.start()
        try:
            self.assertTrue(entered.wait(2))
            self.assertTrue(self.connection.mutating)
            identity = self.app.create_job({'share_url': SHARE, 'file': FILE, 'mode': 'download_install'})['id']
            self.app.run_job(identity)
            job = self.app.db.get_job(identity)
            self.assertEqual(job['phase'], 'failed')
            self.assertIn('配对', job['error'])
            self.assertFalse(job.get('install_attempted'))
            self.assertEqual([], self.engine.install_calls)
            self.assertTrue(Path(job['local_path']).exists())
        finally:
            release.set()
            worker.join(2)
        self.assertFalse(self.connection.mutating)
        self.assertEqual(len(errors), 1)
        self.assertNotIn('012345', errors[0])

    def test_install_started_during_save_probe_blocks_address_change(self):
        self.engine.state = 'accepted'
        # Change the read-only inventory seen by the final guard after probing.
        with patch.object(self.app.db, 'items', side_effect=[[], [{'phase': 'installing'}]]):
            self.engine.hook = None
            with self.assertRaises(ConsoleConnectionError):
                self.connection.action('save', {'address': '192.168.1.100'})
        self.assertEqual('', self.app.db.setting('ps5_addr'))


if __name__ == '__main__':
    unittest.main()
