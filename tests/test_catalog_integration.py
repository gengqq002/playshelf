"""Scoped parser evidence survives crawl and explicit import persistence."""
from pathlib import Path
import tempfile
import unittest

from resource_sources import FetchResult, ResourceSources
from test_site_2468c_adapter import article, card, URL, SHARE


class CatalogEvidenceTests(unittest.TestCase):
    def test_crawl_keeps_variant_evidence_and_does_not_copy_first_article_id(self):
        content = article('<p>游戏编号：PPSA11111 / PPSA22222</p>'
                          + card(SHARE, "v01.00 FPKG 格式 PPSA22222"))
        class Fetcher:
            def fetch(self, url, **kwargs):
                return FetchResult(url, content.encode(), "text/html")
        with tempfile.TemporaryDirectory() as directory:
            saved = []
            sources = ResourceSources(directory, fetcher=Fetcher(), catalog_upsert=saved.append, request_delay=0)
            try:
                source = sources.create_source({"name": "test", "seed_urls": [URL], "qr_enabled": False,
                                                "max_pages": 1, "max_depth": 0})
                sources.collect_source(source["id"])
                self.assertEqual(len(saved), 1)
                self.assertEqual(saved[0]["variant_title_id"], "PPSA22222")
                self.assertEqual(saved[0]["title_id"], "PPSA22222")
                self.assertEqual(saved[0]["variant_labels"], ["v01.00 FPKG 格式 PPSA22222"])
                self.assertEqual(saved[0]["format_evidence_scope"], "variant")
            finally:
                sources.close()

    def test_explicit_import_preserves_scoped_fields_and_unknown_id(self):
        with tempfile.TemporaryDirectory() as directory:
            sources = ResourceSources(Path(directory))
            try:
                source = sources.create_source({"name": "test", "seed_urls": [URL]})
                value = {"source_url": URL, "share_url": SHARE, "title": "test", "platform": "PS5",
                         "title_id": "PPSA11111", "variant_title_id": "", "title_id_scope": "unknown",
                         "variant_labels": ["FPKG 格式", ""], "variant_label": "FPKG 格式",
                         "format_evidence_scope": "variant"}
                item = sources.save_imported_items(source["id"], [value])[0]
                self.assertEqual(item["title_id"], "")
                self.assertEqual(item["variant_labels"], value["variant_labels"])
                self.assertEqual(sources.cached_items()[0]["title_id_scope"], "unknown")
            finally:
                sources.close()
