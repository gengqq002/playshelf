"""Resource discovery tests: fake public transport; never touch an account."""
import base64
import hashlib
import io
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import resource_sources as rs

try:
    from PIL import Image
except ImportError:
    Image = None


PAGE_URL = "https://www.example.org/1977.html"
SHARE = "https://pan.baidu.com/s/1SyntheticShareForTests"
RELOAD = b'<html><meta charset="utf-8" /><title></title><div></div></html>\n<script> window.location.href ="/1977.html"; </script>\n'
REAL_SHAPE = f"""<!doctype html><html><head>
<meta property="og:title" content="backup title"><meta property="og:image" content="/cover.webp">
<meta name="description" content="公开的 PS4 自制游戏">
</head><body><nav><a href="https://another.example.org/1.html">外站</a></nav>
<h1>PS4 PSV自制游戏——松鼠大战重制版 Chip and Dale: Remastered</h1>
<img src="http://192.168.1.5:2256/private.jpg" class="banner">
<img src="/default.jpg" data-src="/cover.webp" class="wp-image-1978 lazy">
<p>游戏下载（百度网盘）<a href="{SHARE}?pwd=62b2">下载</a></p>
<a href="https://pan.quark.cn/s/example">夸克</a>
</body></html>"""


def image_bytes(color="blue", size=(960, 1440), fmt="PNG"):
    if Image is None:
        return b"not-an-image"
    with Image.new("RGB", size, color) as image:
        output = io.BytesIO()
        image.save(output, format=fmt)
        return output.getvalue()


class FakeFetcher:
    def __init__(self, pages=None):
        self.pages = pages or {PAGE_URL: REAL_SHAPE}
        self.calls = []
        self.fail_html = False
        self.fail_images = False
        self.block = None
        self.active = 0
        self.max_active = 0

    def fetch(self, url, *, kind, allowed_host=None, max_bytes=None):
        # Exercise the same structural gate as the real fetcher in fixtures.
        rs.canonical_url(url, allowed_host)
        self.calls.append((url, kind, allowed_host, max_bytes))
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        try:
            if self.block:
                self.block.wait(1)
            if kind in {"image", "qr"}:
                if self.fail_images:
                    raise rs.ResourceError("模拟封面不可达", 502)
                return rs.FetchResult(url, image_bytes(), "image/png")
            if self.fail_html:
                raise rs.ResourceError("站点返回 HTTP 403；已停止且保留缓存", 502, 403)
            value = self.pages[url]
            if isinstance(value, Exception):
                raise value
            return rs.FetchResult(url, value.encode(), "text/html; charset=utf-8")
        finally:
            self.active -= 1


class ParserTests(unittest.TestCase):
    def test_real_site_html_shape_extracts_both_cloud_shares_and_lazy_cover(self):
        result = rs.parse_page(REAL_SHAPE, PAGE_URL)
        self.assertEqual(result["shares"], [{"share_url": SHARE, "share_pwd": "62b2", "provider": "baidu"},
                         {"share_url": "https://pan.quark.cn/s/example", "share_pwd": "", "provider": "quark"}])
        self.assertTrue(result["title"].startswith("PS4 PSV"))
        self.assertEqual(result["platform"], "PS4")
        self.assertEqual(result["cover_urls"][0], "https://www.example.org/cover.webp")
        self.assertNotIn("http://192.168.1.5:2256/private.jpg", result["cover_urls"])

    def test_plain_text_codes_and_script_literal_without_execution(self):
        document = f'<h1>PS5 Demo</h1><p>链接：{SHARE} 提取码：aB12</p><script>dangerous();</script>'
        result = rs.parse_page(document, PAGE_URL)
        self.assertEqual(result["shares"][0]["share_pwd"], "aB12")
        self.assertEqual(result["platform"], "PS5")
        document = '<script>new QRCode("x", {text:"' + SHARE.replace("/", "\\/") + '?pwd=62b2"})</script>'
        self.assertEqual(rs.parse_page(document, PAGE_URL)["shares"][0]["share_pwd"], "62b2")

    def test_archive_password_is_not_an_extraction_code(self):
        result = rs.parse_page(f'<a href="{SHARE}">下载</a><p>解压密码:abcd</p>', PAGE_URL)
        self.assertEqual(result["shares"][0]["share_pwd"], "")

    def test_multiple_share_codes_stay_associated(self):
        other = "https://pan.baidu.com/s/1OtherShare"
        result = rs.parse_page(f'<a href="{SHARE}?pwd=aaaa">A</a><a href="{other}?pwd=bbbb">B</a>', PAGE_URL)
        self.assertEqual({x["share_url"]: x["share_pwd"] for x in result["shares"]}, {SHARE: "aaaa", other: "bbbb"})
        result = rs.parse_page(f'<p><a href="{SHARE}">A</a> 提取码:aaaa</p><p><a href="{other}">B</a> 提取码:bbbb</p>', PAGE_URL)
        self.assertEqual({x["share_url"]: x["share_pwd"] for x in result["shares"]}, {SHARE: "aaaa", other: "bbbb"})

    def test_bounded_crawl_candidates_exclude_cross_site_and_login(self):
        document = '<a href="/2000.html">game</a><a rel="next" href="/ps4/page/2">next</a><a href="/wp-login.php">login</a><a href="/">home</a><a href="https://evil.example/3.html">outside</a>'
        result = rs.parse_page(document, PAGE_URL)
        links = rs.crawl_links(result, PAGE_URL, "www.example.org")
        self.assertEqual(links, ["https://www.example.org/2000.html", "https://www.example.org/ps4/page/2"])


class FetcherSecurityTests(unittest.TestCase):
    def test_private_and_ambiguous_urls_rejected(self):
        for url in ("http://127.0.0.1/", "http://192.168.1.5/a", "http://169.254.169.254/latest",
                    "http://[::1]/", "http://[::ffff:127.0.0.1]/", "http://100.64.0.1/",
                    "https://user:pass@example.org/", "https://example.org:8000/",
                    "file:///etc/passwd", "http://metadata.google.internal/", "http://224.0.0.1/",
                    "http://example.org\\@127.0.0.1/", "https://example.org/\r\nHost: evil"):
            with self.subTest(url=url), self.assertRaises(rs.ResourceError):
                rs.canonical_url(url)

    def test_dns_mixed_private_public_is_rejected_before_transport(self):
        calls = []
        fetcher = rs.PublicFetcher(resolver=lambda host, port: ["93.184.216.34", "127.0.0.1"],
                                   transport=lambda *args: calls.append(args))
        with self.assertRaises(rs.ResourceError):
            fetcher.fetch(PAGE_URL)
        self.assertEqual(calls, [])

    def test_large_public_dns_answer_is_accepted_and_ipv4_dialed_first(self):
        records = [(rs.socket.AF_INET6, rs.socket.SOCK_STREAM, 6, "", (f"240e:95d::{i:x}", 443, 0, 0))
                   for i in range(1, 65)]
        records.append((rs.socket.AF_INET, rs.socket.SOCK_STREAM, 6, "", ("43.248.188.67", 443)))
        calls = []
        def transport(*args):
            calls.append(args)
            return rs.FetchResult(args[0], b"<html>ok</html>", "text/html")
        fetcher = rs.PublicFetcher(transport=transport)
        with patch.object(rs.socket, "getaddrinfo", return_value=records):
            result = fetcher.fetch(PAGE_URL)
        self.assertEqual(result.status, 200)
        self.assertEqual(calls[0][1][0], "43.248.188.67")
        self.assertEqual(len(calls[0][1]), 16)
        self.assertGreater(calls[0][2], 0)
        self.assertLessEqual(calls[0][2], 12)

    def test_private_address_late_in_large_dns_answer_is_not_hidden_by_dial_limit(self):
        records = [(rs.socket.AF_INET6, rs.socket.SOCK_STREAM, 6, "", (f"240e:95d::{i:x}", 443, 0, 0))
                   for i in range(1, 65)]
        records.append((rs.socket.AF_INET, rs.socket.SOCK_STREAM, 6, "", ("192.168.1.5", 443)))
        calls = []
        fetcher = rs.PublicFetcher(transport=lambda *args: calls.append(args))
        with patch.object(rs.socket, "getaddrinfo", return_value=records), self.assertRaises(rs.ResourceError):
            fetcher.fetch(PAGE_URL)
        self.assertEqual(calls, [])

    def test_more_than_256_unique_dns_addresses_remains_bounded(self):
        calls = []
        fetcher = rs.PublicFetcher(resolver=lambda h, p: [f"240e:95d::{i:x}" for i in range(1, 258)],
                                   transport=lambda *args: calls.append(args))
        with self.assertRaises(rs.ResourceError):
            fetcher.fetch(PAGE_URL)
        self.assertEqual(calls, [])

    def test_redirect_to_private_or_cross_site_is_rejected(self):
        for target in ("http://127.0.0.1/admin", "https://outside.example.org/a"):
            calls = []
            def transport(*args):
                calls.append(args)
                return rs.FetchResult(args[0], b"", "", 302, {"location": target})
            fetcher = rs.PublicFetcher(resolver=lambda h, p: ["93.184.216.34"], transport=transport)
            with self.subTest(target=target), self.assertRaises(rs.ResourceError):
                fetcher.fetch(PAGE_URL, allowed_host="www.example.org")
            self.assertEqual(len(calls), 1)

    def test_each_redirect_resolves_again_and_connection_gets_pinned_ip(self):
        records = iter([["93.184.216.34"], ["127.0.0.1"]])
        calls = []
        def transport(*args):
            calls.append(args)
            return rs.FetchResult(args[0], b"", "", 302, {"location": "/second.html"})
        fetcher = rs.PublicFetcher(resolver=lambda h, p: next(records), transport=transport)
        with self.assertRaises(rs.ResourceError):
            fetcher.fetch(PAGE_URL, allowed_host="www.example.org")
        self.assertEqual(calls[0][1], ["93.184.216.34"])
        self.assertEqual(len(calls), 1)

    def test_forbidden_size_and_mime_are_explicit_failures(self):
        fixtures = [rs.FetchResult(PAGE_URL, b"", "text/html", 403),
                    rs.FetchResult(PAGE_URL, b"x" * 11, "text/html"),
                    rs.FetchResult(PAGE_URL, b"<svg/>", "image/svg+xml")]
        for index, result in enumerate(fixtures):
            fetcher = rs.PublicFetcher(resolver=lambda h, p: ["93.184.216.34"], transport=lambda *a, r=result: r)
            with self.subTest(index=index), self.assertRaises(rs.ResourceError) as error:
                fetcher.fetch(PAGE_URL, kind="image" if index == 2 else "html", max_bytes=10)
            if index == 0:
                self.assertEqual(error.exception.status_code, 403)

    def test_anonymous_self_reload_retries_once_and_counts_both_responses(self):
        calls = []
        def transport(*args):
            calls.append(args)
            if len(calls) == 1:
                return rs.FetchResult(args[0], RELOAD, "text/html;charset=utf8", 403,
                                      set_cookies=("visit=first; Path=/; Secure; HttpOnly; Max-Age=60",
                                                   "server_name_session=second; Path=/; SameSite=Lax"))
            self.assertEqual(args[5], "visit=first; server_name_session=second")
            self.assertLessEqual(args[2], calls[0][2])
            self.assertEqual(args[3], 2048 - len(RELOAD))
            return rs.FetchResult(args[0], b"<h1>page</h1>", "text/html")
        fetcher = rs.PublicFetcher(resolver=lambda h, p: ["93.184.216.34"], transport=transport)
        result = fetcher.fetch(PAGE_URL, max_bytes=2048)
        self.assertEqual(result.bytes_fetched, len(RELOAD) + len(result.body))
        self.assertEqual(result.set_cookies, ())
        self.assertEqual(len(calls), 2)

    def test_cookie_reload_stops_at_second_403_and_never_persists_cookies(self):
        calls = []
        def transport(*args):
            calls.append(args)
            return rs.FetchResult(args[0], RELOAD, "text/html", 403, set_cookies=("visit=first; Path=/",))
        fetcher = rs.PublicFetcher(resolver=lambda h, p: ["93.184.216.34"], transport=transport)
        for _ in range(2):
            with self.assertRaises(rs.ResourceError) as error:
                fetcher.fetch(PAGE_URL)
            self.assertEqual(error.exception.status_code, 403)
        self.assertEqual(len(calls), 4)
        self.assertEqual([len(call) for call in calls], [5, 6, 5, 6])

    def test_only_exact_short_self_reload_with_response_cookie_is_allowed(self):
        invalid = [RELOAD.replace(b"/1977.html", b"https://foreign.example.org/1977.html"),
                   RELOAD.replace(b"/1977.html", b"http://127.0.0.1/admin"),
                   RELOAD.replace(b"/1977.html", b"/other.html"),
                   RELOAD.replace(b"/1977.html", b"http://www.example.org/1977.html"),
                   RELOAD + b"<form><input type=password></form>",
                   RELOAD.replace(b"window.location.href", b"document.cookie"),
                   b"<script>eval('something')</script>", RELOAD + b" " * 2049]
        for body in invalid:
            with self.subTest(body=body[:100]):
                result = rs.FetchResult(PAGE_URL, body, "text/html", 403, set_cookies=("visit=first; Path=/",))
                self.assertEqual(rs.anonymous_retry_cookie(result, PAGE_URL), "")
        for status, mime, cookies in [(403, "text/html", ()), (401, "text/html", ("a=b",)),
                                      (429, "text/html", ("a=b",)), (403, "application/javascript", ("a=b",))]:
            self.assertEqual(rs.anonymous_retry_cookie(rs.FetchResult(PAGE_URL, RELOAD, mime, status, set_cookies=cookies), PAGE_URL), "")

    def test_cookie_attributes_are_scoped_expired_and_size_limited(self):
        cookies = ("foreign=bad; Domain=outside.example.org; Path=/",
                   "parent=bad; Domain=example.org; Path=/", "wrongpath=bad; Path=/1977",
                   "expired=bad; Max-Age=0", "old=bad; Expires=Wed, 09 Jun 2021 10:18:14 GMT",
                   "__Host-bad=value; Secure; Domain=www.example.org; Path=/",
                   "valid=ok; Domain=.www.example.org; Path=/; Secure; Max-Age=30")
        result = rs.FetchResult(PAGE_URL, RELOAD, "text/html", 403, set_cookies=cookies)
        self.assertEqual(rs.anonymous_retry_cookie(result, PAGE_URL), "valid=ok")
        self.assertEqual(rs.anonymous_retry_cookie(result, PAGE_URL, time.time() - 31), "")
        for cookies in [("a=b\r\nX-Injection: bad",), ("a=" + "x" * 4097,), tuple("a=b" for _ in range(17))]:
            result.set_cookies = cookies
            self.assertEqual(rs.anonymous_retry_cookie(result, PAGE_URL), "")
        result.set_cookies = ("a=b; Secure",)
        self.assertEqual(rs.anonymous_retry_cookie(result, PAGE_URL.replace("https:", "http:")), "")

    def test_cookie_retry_revalidates_dns_including_private_rebinding(self):
        records = iter([["93.184.216.34"], ["127.0.0.1"]])
        calls = []
        def transport(*args):
            calls.append(args)
            return rs.FetchResult(args[0], RELOAD, "text/html", 403, set_cookies=("a=b",))
        fetcher = rs.PublicFetcher(resolver=lambda h, p: next(records), transport=transport)
        with self.assertRaises(rs.ResourceError):
            fetcher.fetch(PAGE_URL)
        self.assertEqual(len(calls), 1)

    def test_cookie_is_not_forwarded_through_redirect_or_to_another_host(self):
        calls = []
        def transport(*args):
            calls.append(args)
            if len(calls) == 1:
                return rs.FetchResult(args[0], RELOAD, "text/html", 403, set_cookies=("a=b",))
            if len(calls) == 2:
                self.assertEqual(args[5], "a=b")
                return rs.FetchResult(args[0], b"", "text/html", 302, {"location": "https://cdn.example.org/page"})
            self.assertEqual(len(args), 5)
            return rs.FetchResult(args[0], b"<h1>page</h1>", "text/html")
        fetcher = rs.PublicFetcher(resolver=lambda h, p: ["93.184.216.34"], transport=transport)
        self.assertEqual(fetcher.fetch(PAGE_URL).url, "https://cdn.example.org/page")
        self.assertEqual(len(calls), 3)

    def test_http_redirect_never_downgrades_https(self):
        fetcher = rs.PublicFetcher(resolver=lambda h, p: ["93.184.216.34"],
                                  transport=lambda *a: rs.FetchResult(a[0], b"", "", 302,
                                                                      {"location": "http://www.example.org/other"}))
        with self.assertRaises(rs.ResourceError):
            fetcher.fetch(PAGE_URL)

    def test_http_transport_preserves_multiple_cookies_without_exposing_them_in_headers(self):
        class Response:
            status = 403
            def __init__(self):
                self.body = io.BytesIO(RELOAD)
            def getheaders(self):
                return [("Content-Type", "text/html"), ("Content-Length", str(len(RELOAD))),
                        ("Set-Cookie", "a=b; Path=/"), ("Set-Cookie", "c=d; Path=/")]
            def read1(self, size):
                return self.body.read(size)
        class Connection:
            sock = None
            def __init__(self, *args, **kwargs):
                pass
            def request(self, *args, **kwargs):
                pass
            def getresponse(self):
                return Response()
            def close(self):
                pass
        with patch.object(rs.http.client, "HTTPSConnection", Connection):
            result = rs.PublicFetcher._request(PAGE_URL, ["93.184.216.34"], 1, 4096, "html")
        self.assertEqual(result.set_cookies, ("a=b; Path=/", "c=d; Path=/"))
        self.assertNotIn("set-cookie", result.headers)
        self.assertEqual(result.body, RELOAD)


class SourceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.fetcher = FakeFetcher()
        self.saved = []
        self.sources = rs.ResourceSources(self.temp.name, self.saved.append, self.fetcher, request_delay=0)

    def tearDown(self):
        self.sources.close()
        self.temp.cleanup()

    def create(self, **extra):
        return self.sources.create_source({"name": "测试资源站", "seed_urls": [PAGE_URL], "max_pages": 1, "max_depth": 0, **extra})

    def test_constructor_and_crud_do_not_fetch(self):
        source = self.create()
        self.assertTrue(source["qr_enabled"])
        self.assertEqual(self.fetcher.calls, [])
        self.sources.update_source(source["id"], {"enabled": False})
        with self.assertRaises(rs.ResourceError):
            self.sources.collect_source(source["id"])
        self.assertEqual(len(self.sources.list_sources()), 1)
        self.sources.delete_source(source["id"])
        self.assertEqual(self.sources.list_sources(), [])

    def test_configuration_bounds_and_one_host(self):
        for extra in ({"max_pages": 5001}, {"max_depth": 101}, {"seed_urls": [PAGE_URL, "https://another.example.org/a"]},
                      {"enabled": "yes"}, {"seed_urls": []}, {"max_pages": True}):
            with self.subTest(extra=extra), self.assertRaises(rs.ResourceError):
                self.create(**extra)

    def test_collect_parses_and_imports_catalog(self):
        source = self.create()
        run = self.sources.collect_source(source["id"])
        self.assertEqual(run["status"], "completed")
        self.assertEqual(run["pages_fetched"], 1)
        self.assertEqual(run["items_saved"], 2)
        self.assertEqual(self.saved[0]["share_pwd"], "62b2")
        self.assertEqual(self.saved[0]["source_id"], source["id"])
        self.assertFalse(any("192.168." in x[0] for x in self.fetcher.calls))
        self.assertEqual(self.sources.get_source(source["id"])["last_run"]["id"], run["id"])

    def test_403_preserves_previously_collected_items_and_cover(self):
        source = self.create()
        self.sources.collect_source(source["id"])
        original = self.sources.cached_items(source["id"])
        self.fetcher.fail_html = True
        run = self.sources.collect_source(source["id"])
        self.assertEqual(run["status"], "failed")
        self.assertEqual(run["errors"][0]["status_code"], 403)
        self.assertEqual(original, self.sources.cached_items(source["id"]))
        self.assertEqual(len(self.saved), 2)

    @unittest.skipIf(Image is None, "Pillow is optional on the test host")
    def test_cover_failure_keeps_cached_thumbnail(self):
        source = self.create()
        self.sources.collect_source(source["id"])
        cover = self.sources.cached_items()[0]["cover"]
        self.assertTrue(cover.startswith("/covers/"))
        self.fetcher.fail_images = True
        self.sources._write("UPDATE source_cover_urls SET fetched_at=0", ())
        run = self.sources.collect_source(source["id"])
        self.assertEqual(self.sources.cached_items()[0]["cover"], cover)
        self.assertTrue(any("封面" in x for x in run["warnings"]))

    def test_deletion_keeps_catalog_cache(self):
        source = self.create()
        self.sources.collect_source(source["id"])
        self.sources.delete_source(source["id"])
        self.assertEqual(len(self.sources.cached_items()), 2)
        self.assertEqual(len(self.saved), 2)

    def test_page_limit_depth_and_cross_site_boundary(self):
        self.fetcher.pages[PAGE_URL] += '<a href="/2000.html">next game</a><a href="/3000.html">third game</a><a href="https://evil.example.org/4.html">outside</a>'
        self.fetcher.pages["https://www.example.org/2000.html"] = REAL_SHAPE
        source = self.create(max_pages=2, max_depth=2)
        run = self.sources.collect_source(source["id"])
        pages = [x[0] for x in self.fetcher.calls if x[1] == "html"]
        self.assertEqual(len(pages), 2)
        self.assertNotIn("https://www.example.org/3000.html", pages)
        self.assertTrue(any("页数上限" in x for x in run["warnings"]))

    def test_qr_inline_before_same_site_images_and_multiple_providers_imported(self):
        data = base64.b64encode(image_bytes(size=(50, 50))).decode()
        self.fetcher.pages[PAGE_URL] = f'<h1>PS4 QR Sample</h1><p>提取码：zz99</p><img src="data:image/png;base64,{data}" alt="二维码"><img src="https://evil.example.org/qrcode.png">'
        self.sources.qr_decoder = lambda payload: [SHARE, "https://pan.quark.cn/s/example"]
        source = self.create()
        run = self.sources.collect_source(source["id"])
        self.assertEqual(run["items_saved"], 2)
        self.assertEqual(self.saved[0]["share_pwd"], "zz99")
        self.assertEqual(len(self.fetcher.calls), 1)

    def test_qr_disabled_does_not_fetch_images(self):
        self.fetcher.pages[PAGE_URL] = '<h1>PS4 QR</h1><img src="/qrcode.png">'
        source = self.create(qr_enabled=False)
        run = self.sources.collect_source(source["id"])
        self.assertEqual(run["items_found"], 0)
        self.assertEqual(len(self.fetcher.calls), 1)

    def test_qr_missing_dependency_is_explained(self):
        self.fetcher.pages[PAGE_URL] = '<h1>PS4 QR</h1><img src="/qrcode.png">'
        def unavailable(data):
            raise rs.ResourceError("二维码识别需要 zxing-cpp", 503)
        self.sources.qr_decoder = unavailable
        source = self.create()
        run = self.sources.collect_source(source["id"])
        self.assertTrue(any("zxing-cpp" in value for value in run["warnings"]))
        self.assertEqual(run["items_found"], 0)

    def test_single_worker_and_running_configuration_protection(self):
        first = self.create()
        second = self.create(name="第二站")
        self.fetcher.block = threading.Event()
        run = self.sources.enqueue_sync(first["id"])
        self.sources.enqueue_sync(second["id"])
        with self.assertRaises(rs.ResourceError):
            self.sources.update_source(first["id"], {"enabled": False})
        with self.assertRaises(rs.ResourceError):
            self.sources.delete_source(first["id"])
        self.fetcher.block.set()
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and any(x["status"] in {"queued", "running"} for x in self.sources.list_runs()):
            time.sleep(0.02)
        self.assertEqual(self.fetcher.max_active, 1)
        self.assertEqual(self.sources.get_run(run["id"])["status"], "completed")

    def test_restart_recovers_queued_without_network_until_start(self):
        source = self.create()
        _, run = self.sources._prepare(source["id"])
        self.sources.close()
        self.sources = rs.ResourceSources(self.temp.name, fetcher=self.fetcher)
        self.assertEqual(self.sources.get_run(run["id"])["status"], "queued")
        self.assertEqual(self.fetcher.calls, [])


@unittest.skipIf(Image is None, "Pillow is optional on the test host")
class ImageTests(unittest.TestCase):
    def test_real_qr_roundtrip_when_native_decoder_is_installed(self):
        try:
            import zxingcpp
        except ImportError:
            self.skipTest("native zxing-cpp is verified by the Linux image")
        value = SHARE + "?pwd=62b2"
        rendered = zxingcpp.create_barcode(value, zxingcpp.BarcodeFormat.QRCode).to_image(scale=5)
        shape = rendered.__array_interface__["shape"]
        image = Image.frombytes("L", (shape[1], shape[0]), memoryview(rendered).tobytes())
        output = io.BytesIO()
        image.save(output, format="PNG")
        image.close()
        self.assertIn(value, rs.decode_qr(output.getvalue()))

    def test_thumbnail_is_bounded_jpeg_and_content_addressed(self):
        with tempfile.TemporaryDirectory() as directory:
            cache = rs.CoverCache(directory)
            public = cache.save(image_bytes(size=(1600, 2400), fmt="PNG"))
            path = cache.path(public.rsplit("/", 1)[-1])
            with Image.open(path) as image:
                self.assertEqual(image.format, "JPEG")
                self.assertLessEqual(image.width, 480)
                self.assertLessEqual(image.height, 720)
                self.assertEqual(len(image.getexif()), 0)
            self.assertEqual(path.stem, hashlib.sha256(path.read_bytes()).hexdigest())
            self.assertEqual(cache.stats()["files"], 1)
            self.assertEqual(cache.save(image_bytes(size=(1600, 2400))), public)

    def test_invalid_svg_bomb_and_cover_traversal_rejected(self):
        with self.assertRaises(rs.ResourceError):
            rs.open_image(b'<svg xmlns="http://www.w3.org/2000/svg"><script>bad()</script></svg>')
        with self.assertRaises(rs.ResourceError):
            rs.open_image(image_bytes(size=(100, 100)), max_pixels=100)
        with tempfile.TemporaryDirectory() as directory:
            cache = rs.CoverCache(directory)
            for name in ("../admin-token", "bad.svg", "not-a-hash.jpg"):
                with self.subTest(name=name), self.assertRaises(rs.ResourceError):
                    cache.path(name)


if __name__ == "__main__":
    unittest.main()
