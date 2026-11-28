import base64
import shutil
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import quote

import qr_svg
import resource_sources as rs
from test_site_2468c_adapter import URL, SHARE, article, card, qr


class SvgQrTests(unittest.TestCase):
    def test_reject_external_content_and_unbounded_geometry_before_render(self):
        samples = (
            b'<svg><image href="https://example.org/image.png"/></svg>',
            b'<svg><use href="file:///etc/hosts"/></svg>',
            b'<svg><path style="fill:url(https://example.org/paint)"/></svg>',
            b'<svg><script>code</script></svg>',
            b'<svg><g id="loop"><use href="#loop"/></g></svg>',
            b'<!DOCTYPE svg [<!ENTITY sample "test">]><svg>&sample;</svg>',
            (b'<svg>' + b'<g>' * 30 + b'</g>' * 30 + b'</svg>'),
            b'<svg>' + b' ' * qr_svg.MAX_BYTES + b'</svg>',
        )
        with patch.object(qr_svg.subprocess, "run") as renderer:
            for sample in samples:
                with self.subTest(prefix=sample[:40]), self.assertRaises(ValueError):
                    qr_svg.rasterize(sample)
            renderer.assert_not_called()

    def test_local_module_references_allowed_and_extra_attributes_not_forwarded(self):
        data = (b'<svg viewBox="0 0 32 32" onload="unused" xml:base="file:///tmp/">'
                b'<defs><rect id="p" width="1" height="1"/></defs><use href="#p" x="1" y="1"/></svg>')
        rendered = qr_svg.safe_geometry(data)
        self.assertIn(b'#p', rendered)
        self.assertNotIn(b'onload', rendered)
        self.assertNotIn(b'file:', rendered)

    def test_inline_qr_captures_card_scope_and_preserves_its_label(self):
        svg = '<svg aria-label="QR" viewBox="0 0 10 10">\n<rect width="2" height="2"/>\n</svg>'
        doc = article(card(SHARE, "FPKG 原包", "ab12").replace(qr(SHARE), svg) +
                      card(SHARE, "ZSTD 格式", "xy89").replace(qr(SHARE), svg),
                      extra_body='<aside>' + svg + '</aside>')
        page = rs.parse_page(doc, URL)
        image, = page["images"]
        self.assertEqual(base64.b64decode(image["url"].split(",")[1]).decode(), svg)
        self.assertEqual(image["qr_variant"]["variant_label"], "FPKG 原包")
        self.assertIn("ab12", image["qr_context"])
        self.assertNotIn("xy89", image["qr_context"])

    def test_real_svg_roundtrips_all_source_formats_with_mixed_links(self):
        if not shutil.which("rsvg-convert"):
            self.skipTest("librsvg renderer is installed in the release image")
        try:
            import zxingcpp
            from PIL import Image
        except ImportError:
            self.skipTest("native QR dependencies are installed in the release image")
        value = "https://pan.quark.cn/s/ExampleTest?pwd=xy89"
        vector = zxingcpp.create_barcode(value, zxingcpp.BarcodeFormat.QRCode).to_svg()
        inline = vector[vector.index("<svg "):].replace("<svg ", '<svg aria-label="二维码" ', 1)
        variants = [inline, '<figure class="qrcode"><img src="/resource.svg"></figure>',
                    '<img alt="QR" src="data:image/svg+xml;charset=utf-8,' + quote(vector, safe="") + '">',
                    '<img alt="QR" src="data:image/svg+xml;utf8,' + quote(vector, safe="") + '">',
                    '<img alt="QR" src="data:image/svg+xml;base64,' + base64.b64encode(vector.encode()).decode() + '">']
        host = "www.example.org"
        url = "https://" + host + "/100.html"
        calls = []

        def transport(target, addresses, timeout, limit, kind):
            self.assertEqual((target, kind), ("https://" + host + "/resource.svg", "qr"))
            calls.append(target)
            return rs.FetchResult(target, vector.encode(), "image/svg+xml; charset=utf-8")

        with tempfile.TemporaryDirectory() as directory:
            source = rs.ResourceSources(directory, fetcher=rs.PublicFetcher(
                resolver=lambda *_: ["93.184.216.34"], transport=transport), request_delay=0)
            try:
                for index, variant in enumerate(variants):
                    with self.subTest(variant=index):
                        page = rs.parse_page('<h1>PS5 Demo</h1><a href="' + SHARE + '">百度</a>' + variant, url)
                        self.assertEqual(page['shares'][0]['share_url'], SHARE)
                        run = {"warnings": [], "bytes_fetched": 0}
                        items = source._qr_shares(page, url, {"host": host}, run, hinted_only=True)
                        self.assertEqual(run["warnings"], [])
                        self.assertEqual(items, [{"provider": "quark", "share_url": value.split("?")[0], "share_pwd": "xy89"}])
                self.assertEqual(len(calls), 1)
            finally:
                source.close()
