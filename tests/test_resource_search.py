"""Search fixtures never contact a website, cloud account or console."""
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from resource_sources import ResourceSources, ResourceError, FetchResult
from resource_search import ResourceSearch
from catalog_view import build_catalog_view
from resource_links import resource_link
from source_discovery import build_search_url


HOST = "https://www.example.org"
SHARE = "https://pan.baidu.com/s/1SyntheticShareForTests"


def results_html(start=1, count=2, extra=""):
    cards = "".join(f'<article><h2 class="entry-title"><a href="/{n}.html">PS4 游戏 {n}</a></h2></article>'
                    for n in range(start, start + count))
    return '<html><body class="search search-results"><main>' + cards + extra + '</main></body></html>'


class Fetcher:
    def __init__(self):
        self.pages = {}
        self.calls = []
        self.gate = None

    def fetch(self, url, **kwargs):
        self.calls.append(url)
        if self.gate:
            self.gate.wait(2)
        value = self.pages.get(url, "<html><body><main></main></body></html>")
        if isinstance(value, Exception):
            raise value
        return FetchResult(url, value.encode(), "text/html")


class SearchCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.fetcher = Fetcher()
        self.catalog = {}
        self.sources = ResourceSources(Path(self.temp.name) / "sources", fetcher=self.fetcher,
                                       catalog_upsert=lambda item: self.catalog.update({item["id"]: item}), request_delay=0)
        self.source = self.sources.create_source({"name": "示例站", "seed_urls": [HOST], "qr_enabled": False})
        self.search = ResourceSearch(Path(self.temp.name) / "search", self.sources)
        self.url = build_search_url(self.source, "游戏")
        self.fetcher.pages[self.url] = results_html()
        self.fetcher.pages[HOST + "/1.html"] = f'<html><h1>PS4 游戏 1</h1><a href="{SHARE}?pwd=abcd">百度</a></html>'

    def tearDown(self):
        if self.fetcher.gate:
            self.fetcher.gate.set()
        self.search.close()
        self.sources.close()
        self.temp.cleanup()

    def wait(self, job, condition=lambda j: j["status"] not in {"queued", "running"}):
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            current = self.search.get(job["id"])
            if condition(current):
                return current
            time.sleep(.01)
        self.fail("background worker did not finish")

    def test_background_search_returns_before_network_and_never_imports(self):
        self.fetcher.gate = threading.Event()
        started = time.monotonic()
        job = self.search.enqueue({"query": "游戏"})
        self.assertLess(time.monotonic() - started, .3)
        self.assertEqual(self.catalog, {})
        self.fetcher.gate.set()
        job = self.wait(job)
        self.assertEqual(job["status"], "completed")
        self.assertEqual(len(job["results"]), 2)
        self.assertNotIn("config", job)
        self.assertEqual(self.catalog, {})
        self.assertEqual(self.fetcher.calls, [self.url])

    def test_observed_pagination_more_than_twenty_deduplicated(self):
        next_url = build_search_url(self.source, "游戏", 2)
        self.fetcher.pages[self.url] = results_html(1, 20, '<a class="page-numbers" href="/page/2?s=游戏">2</a>')
        self.fetcher.pages[next_url] = results_html(20, 15, '<a class="page-numbers" href="/?s=游戏">1</a>')
        job = self.wait(self.search.enqueue({"query": "游戏"}))
        self.assertEqual(len(job["results"]), 34)
        self.assertEqual(len(set(r["id"] for r in job["results"])), 34)
        self.assertEqual(job["sources"][0]["pages_fetched"], 2)
        self.assertEqual(len(self.fetcher.calls), 2)

    def test_import_is_opt_in_idempotent_and_uses_shared_cache(self):
        job = self.wait(self.search.enqueue({"query": "游戏"}))
        result = job["results"][0]
        with patch.object(self.sources, "cache_cover", return_value="") as cache:
            self.search.import_result(job["id"], result["id"])
            job = self.wait(job, lambda j: j["results"][0]["import_status"] == "imported")
            cache.assert_called_once()
        self.assertEqual(len(self.catalog), 1)
        self.assertEqual(len(self.sources.cached_items()), 1)
        item = next(iter(self.catalog.values()))
        self.assertEqual(item["share_url"], SHARE)
        self.assertEqual(item["share_pwd"], "abcd")
        before = list(self.fetcher.calls)
        again = self.search.import_result(job["id"], result["id"])
        self.assertEqual(again["import_status"], "imported")
        self.assertEqual(self.fetcher.calls, before)

    def test_mixed_detail_import_retains_channels_passwords_and_file_links(self):
        magnet = "magnet:?xt=urn:btih:" + "a" * 40 + "&dn=Demo&tr=udp%3A%2F%2Ftracker.example.org"
        file = "https://cdn.example.org/Demo.fpkg?signature=abc%2Fdef&index=1"
        self.fetcher.pages[HOST + "/1.html"] = (
            '<h1>PS5 Demo</h1><p><a href="https://pan.quark.cn/s/example?pwd=ab12">夸克</a></p>'
            '<p>https://115.com/s/TestShare 提取码：ef34</p>'
            f'<p><a href="{file.replace("&", "&amp;")}">FPKG</a></p>'
            f'<p>{magnet.replace("&", "&amp;")}</p>'
            '<p><a href="/files/demo.torrent">种子</a></p>')
        job = self.wait(self.search.enqueue({"query": "游戏"}))
        self.search.import_result(job["id"], job["results"][0]["id"])
        self.wait(job, lambda j: j["results"][0]["import_status"] == "imported")
        group, = build_catalog_view(list(self.catalog.values()))["games"]
        variants = {item["provider"]: item for item in group["variants"]}
        self.assertCountEqual(variants, ["quark", "115", "direct", "magnet", "torrent"])
        self.assertEqual(variants["quark"]["share_pwd"], "ab12")
        self.assertEqual(variants["115"]["share_pwd"], "ef34")
        self.assertEqual(variants["direct"]["share_url"], file)
        self.assertEqual(variants["direct"]["package_formats"], ["FPKG"])
        self.assertEqual(variants["magnet"]["share_url"], magnet)
        self.assertEqual(variants["torrent"]["share_url"], HOST + "/files/demo.torrent")
        self.assertEqual({v["source_url"] for v in variants.values()}, {HOST + "/1.html"})
        self.assertEqual(self.fetcher.calls, [self.url, HOST + "/1.html"])

    def test_search_card_with_external_file_imports_without_fetching_the_file(self):
        file = "https://cdn.example.org/content?filename=Demo.torrent"
        html = results_html(count=1).replace("/1.html", file)
        self.fetcher.pages[self.url] = html
        job = self.wait(self.search.enqueue({"query": "游戏"}))
        result, = job["results"]
        self.search.import_result(job["id"], result["id"])
        self.wait(job, lambda j: j["results"][0]["import_status"] == "imported")
        item, = self.catalog.values()
        self.assertEqual(item["provider"], "torrent")
        self.assertEqual(item["share_url"], file)
        self.assertEqual(item["source_url"], self.url)
        self.assertEqual(self.fetcher.calls, [self.url])

    def test_opaque_signed_link_requires_explicit_download_action(self):
        direct = "https://cdn.example.org/download?id=synthetic&sig=a%2Fb"
        self.assertIsNone(resource_link(direct))
        self.assertEqual(resource_link(direct, allow_direct=True)["share_url"], direct)
        self.fetcher.pages[HOST + "/1.html"] = (
            '<header><a href="/downloads">下载</a></header><h1>PS4 Demo</h1>'
            '<a href="/news">其他新闻</a><a href="' + direct.replace("&", "&amp;") + '">下载文件</a>')
        job = self.wait(self.search.enqueue({"query": "游戏"}))
        self.search.import_result(job["id"], job["results"][0]["id"])
        self.wait(job, lambda j: j["results"][0]["import_status"] == "imported")
        item, = build_catalog_view(list(self.catalog.values()))["items"]
        self.assertEqual((item["share_url"], item["provider"], item["format_status"], item["delivery"]),
                         (direct, "direct", "unknown", "unknown"))

    def test_link_validation_and_hybrid_magnet_preserve_addresses(self):
        hybrid = ("magnet:?xt=urn:btih:" + "A" * 32 + "&xt=urn:btmh:1220" + "ae" * 32
                  + "&tr=https%3A%2F%2Ftracker.example%2Fa&tr=https%3A%2F%2Ftracker.example%2Fb")
        self.assertEqual(resource_link(hybrid), {"provider": "magnet", "share_url": hybrid, "share_pwd": ""})
        for value in ("magnet:?dn=x", "magnet:?xt=urn:btih:short", "magnet://host?xt=urn:btih:" + "a" * 40,
                      "http://127.0.0.1/private.pkg", "ftp://downloads.example/file.torrent",
                      "https://public.example/readme.html", "javascript:alert(1)",
                      "https://downloads.example/document.pdf"):
            with self.subTest(value=value):
                self.assertIsNone(resource_link(value))
        self.assertIsNone(resource_link("https://pan.quark.cn/s/example", password="longer"))

    def test_no_supported_share_reports_failure_without_catalog_write(self):
        job = self.wait(self.search.enqueue({"query": "游戏"}))
        result = job["results"][1]
        self.search.import_result(job["id"], result["id"])
        job = self.wait(job, lambda j: j["results"][1]["import_status"] == "failed")
        self.assertIn("文件直链", job["results"][1]["import_error"])
        self.assertEqual(self.catalog, {})

    def test_partial_failure_preserves_other_source_results(self):
        source2 = self.sources.create_source({"name": "另一站", "seed_urls": ["https://other.example.org"], "qr_enabled": False})
        self.fetcher.pages[build_search_url(source2, "游戏")] = ResourceError("访问限制", 403)
        job = self.wait(self.search.enqueue({"query": "游戏"}))
        self.assertEqual(job["status"], "partial")
        self.assertEqual(len(job["results"]), 2)
        self.assertEqual({s["status"] for s in job["sources"]}, {"completed", "failed"})

    def test_remote_access_restriction_stops_remaining_pagination(self):
        self.fetcher.pages[self.url] = results_html(extra='<a class="page-numbers" href="/page/2?s=游戏">2</a><a class="page-numbers" href="/page/3?s=游戏">3</a>')
        next_url = build_search_url(self.source, "游戏", 2)
        for code in (403, 429):
            with self.subTest(code=code):
                self.fetcher.calls.clear()
                self.fetcher.pages[next_url] = ResourceError("站点限制", 502, status_code=code)
                job = self.wait(self.search.enqueue({"query": "游戏"}))
                self.assertEqual(job["status"], "partial")
                self.assertEqual(self.fetcher.calls, [self.url, next_url])

    def test_invalid_query_selection_and_disabled_import(self):
        for value in ("", "x" * 101, "a\n", 1):
            with self.assertRaises(ResourceError):
                self.search.enqueue({"query": value})
        for ids in ([], ["unknown"], "x"):
            with self.assertRaises(ResourceError):
                self.search.enqueue({"query": "游戏", "source_ids": ids})
        job = self.wait(self.search.enqueue({"query": "游戏"}))
        self.sources.update_source(self.source["id"], {"enabled": False})
        with self.assertRaises(ResourceError):
            self.search.import_result(job["id"], job["results"][0]["id"])
        self.assertEqual(self.catalog, {})

    def test_restart_retains_results_and_marks_unfinished_work_retryable(self):
        job = self.wait(self.search.enqueue({"query": "游戏"}))
        def pending(j):
            j["status"] = "running"
            j["results"][0]["import_status"] = "importing"
        self.search._update(job["id"], pending)
        self.search.close()
        self.search = ResourceSearch(Path(self.temp.name) / "search", self.sources)
        restored = self.search.get(job["id"])
        self.assertEqual(restored["status"], "interrupted")
        self.assertEqual(restored["results"][0]["import_status"], "failed")
        self.assertEqual(len(restored["results"]), 2)

    def test_missing_records_and_empty_results(self):
        with self.assertRaises(ResourceError):
            self.search.get("f" * 32)
        job = self.wait(self.search.enqueue({"query": "没有"}))
        self.assertEqual(job["status"], "completed")
        self.assertEqual(job["results"], [])
        with self.assertRaises(ResourceError):
            self.search.import_result(job["id"], "f" * 32)


if __name__ == "__main__":
    unittest.main()
