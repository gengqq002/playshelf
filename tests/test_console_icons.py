"""Icon reads use synthetic images and mocked engine responses only."""
import io
import tempfile
import unittest
from email.message import Message
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit
from unittest.mock import Mock, patch

from PIL import Image
from console_manager import ConsoleManager, ConsoleError
from resource_sources import CoverCache, ResourceError
from server import EngineClient, StoreError


def png():
    out = io.BytesIO()
    with Image.new('RGBA', (64, 64), (30, 80, 130, 120)) as image:
        image.save(out, format='PNG')
    return out.getvalue()


class ConsoleIconTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cache = CoverCache(Path(self.tmp.name) / 'covers')
        self.engine = Mock()
        self.engine.request_image.return_value = png()
        self.address = '192.168.1.100'
        self.now = 10
        self.manager = ConsoleManager(self.engine, lambda: self.address,
                                      cover_cache=self.cache, clock=lambda: self.now)

    def test_image_is_decoded_cached_and_reused_without_inventory(self):
        first = self.manager.cover('CUSA04692')
        self.assertEqual(self.manager.cover('CUSA04692'), first)
        self.engine.request.assert_not_called()
        self.engine.request_image.assert_called_once()
        path = self.cache.path(first['cover'].rsplit('/', 1)[1])
        with Image.open(path) as image:
            self.assertEqual(image.format, 'JPEG')
            self.assertEqual(image.size, (64, 64))
        self.assertEqual(parse_qs(urlsplit(self.engine.request_image.call_args.args[0]).query)['size'], ['256'])

    def test_missing_appmeta_uses_fixed_m2_directory(self):
        self.engine.request_image.side_effect = [None, png()]
        self.assertTrue(self.manager.cover('PPSA12345')['cover'])
        second = self.engine.request_image.call_args_list[1].args[0]
        self.assertEqual(urlsplit(second).path, '/api/ps5/game-icon')
        self.assertEqual(parse_qs(urlsplit(second).query)['path'], ['/mnt/ext1/user/app/PPSA12345'])

    def test_no_icon_short_cache_expires(self):
        self.engine.request_image.return_value = None
        self.assertEqual(self.manager.cover('FAKE00000')['cover'], '')
        self.manager.cover('FAKE00000')
        self.assertEqual(self.engine.request_image.call_count, 2)
        self.now += 31
        self.manager.cover('FAKE00000')
        self.assertEqual(self.engine.request_image.call_count, 4)

    def test_host_change_and_cleaned_file_do_not_reuse_stale_mapping(self):
        first = self.manager.cover('CUSA04692')
        self.address = '192.168.1.101'
        self.manager.cover('CUSA04692')
        self.assertEqual(self.engine.request_image.call_count, 2)
        self.cache.path(first['cover'].rsplit('/', 1)[1]).unlink()
        self.manager.cover('CUSA04692')
        self.assertEqual(self.engine.request_image.call_count, 3)

    def test_transient_error_not_negative_cached_and_bad_image_rejected(self):
        self.engine.request_image.side_effect = StoreError('offline', 503)
        with self.assertRaises(StoreError):
            self.manager.cover('CUSA04692')
        self.engine.request_image.side_effect = None
        self.engine.request_image.return_value = b'<html>not an image</html>'
        with self.assertRaises(ResourceError):
            self.manager.cover('CUSA04692')
        self.engine.request_image.return_value = png()
        self.assertTrue(self.manager.cover('CUSA04692')['cover'])

    def test_untrusted_paths_and_hosts_never_reach_engine(self):
        for title in ('../../passwd', 'CUSA04692?path=/data', 'lowercase'):
            with self.assertRaises(ConsoleError):
                self.manager.cover(title)
        self.address = '8.8.8.8'
        with self.assertRaises(ConsoleError):
            self.manager.cover('CUSA04692')
        self.engine.request_image.assert_not_called()


class EngineImageTests(unittest.TestCase):
    path = '/api/ps5/app-icon?addr=192.168.1.100&title_id=CUSA04692&size=256'

    def response(self, content, mime='image/png'):
        response = Mock()
        response.headers = Message()
        response.headers['Content-Type'] = mime
        response.read.return_value = content
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        return response

    def test_binary_icon_and_missing_icon(self):
        content = png()
        with patch('server.urlopen', return_value=self.response(content)) as opening:
            self.assertEqual(EngineClient().request_image(self.path), content)
            self.assertTrue(opening.call_args.args[0].full_url.startswith('http://127.0.0.1:19113/'))
        with patch('server.urlopen', side_effect=HTTPError('url', 404, 'missing', {}, None)):
            self.assertIsNone(EngineClient().request_image(self.path))

    def test_wrong_mime_oversize_and_network_errors_fail(self):
        for response in (self.response(b'{}', 'application/json'), self.response(b'x' * (2*1024*1024+1))):
            with patch('server.urlopen', return_value=response), self.assertRaises(StoreError):
                EngineClient().request_image(self.path)
        for error in (URLError('offline'), HTTPError('url', 500, 'failed', {}, None)):
            with patch('server.urlopen', side_effect=error), self.assertRaises(StoreError):
                EngineClient().request_image(self.path)


if __name__ == '__main__':
    unittest.main()
