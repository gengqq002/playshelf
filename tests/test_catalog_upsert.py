"""Source provenance regressions using only an in-memory catalog database."""
import copy
import unittest

from catalog_view import build_catalog_view
from server import Database, StoreApp


SHARE = "https://pan.baidu.com/s/1TestShareABCDE"


def resource(record_id="source-a", source_id="site-a", page="https://2468c.com/11111.html", label="FPKG 格式"):
    return {"id": record_id, "source_id": source_id, "source_name": source_id,
            "source_url": page, "title": "Demo Game", "platform": "PS5", "description": "Source description",
            "share_url": SHARE, "share_pwd": "abcd", "cover": "", "title_id": "",
            "variant_label": label, "variant_labels": [label], "format_evidence_scope": "variant",
            "variant_title_id": "", "title_id_scope": "unknown"}


class CatalogUpsertTests(unittest.TestCase):
    def setUp(self):
        self.app = StoreApp.__new__(StoreApp)
        self.app.db = Database(":memory:")
        self.addCleanup(self.app.db.conn.close)

    def rows(self):
        return self.app.db.items("catalog")

    def test_repeat_sync_updates_one_source_record_and_replaces_stale_evidence(self):
        first = resource(label="FPKG 格式")
        self.app.upsert_resource(first)
        updated = resource(label="PKG 格式")
        updated["share_url"] += "?pwd=abcd"
        original = copy.deepcopy(updated)
        self.app.upsert_resource(updated)
        self.app.upsert_resource(updated)
        self.assertEqual(updated, original)
        self.assertEqual(len(self.rows()), 1)
        self.assertEqual(self.rows()[0]["id"], first["id"])
        self.assertEqual(self.rows()[0]["variant_labels"], ["PKG 格式"])
        self.assertEqual(self.rows()[0]["share_url"], SHARE)

    def test_same_share_from_different_pages_and_sites_keeps_all_evidence(self):
        records = [resource(label="FPKG 格式"),
                   resource("source-b", page="https://2468c.com/22222.html", label="exFAT 格式"),
                   resource("source-c", "site-b", "https://example.com/game", "PKG 格式")]
        for item in records + records:
            self.app.upsert_resource(item)
        self.assertEqual(len(self.rows()), 3)
        game = build_catalog_view(self.rows())["games"][0]
        self.assertEqual(game["variant_count"], 1)
        variant = game["variants"][0]
        self.assertEqual(variant["package_formats"], ["PKG", "FPKG"])
        self.assertEqual(variant["unsupported_formats"], ["exFAT"])
        self.assertEqual(len(variant["sources"]), 3)
        self.assertCountEqual(variant["variant_labels"], [item["variant_label"] for item in records])

    def test_legacy_rewritten_record_id_is_matched_by_provenance(self):
        old = resource("previous-manual-id", label="FPKG 格式")
        old["cover"] = "/covers/old.jpg"
        self.app.db.add_catalog(old)
        current = resource("stable-source-id", label="PKG 格式")
        self.app.upsert_resource(current)
        self.app.upsert_resource(current)
        self.assertEqual(len(self.rows()), 1)
        self.assertEqual(self.rows()[0]["id"], old["id"])
        self.assertEqual(self.rows()[0]["cover"], old["cover"])
        self.assertEqual(self.rows()[0]["variant_labels"], ["PKG 格式"])

    def test_legacy_id_collision_never_overwrites_another_source(self):
        old_b = resource("source-a", "site-b", "https://example.com/game", "exFAT 格式")
        self.app.db.add_catalog(old_b)
        current_a = resource("source-a", label="FPKG 格式")
        self.app.upsert_resource(current_a)
        self.app.upsert_resource(current_a)
        self.assertEqual(len(self.rows()), 2)
        self.assertEqual(next(x for x in self.rows() if x["source_id"] == "site-b"), old_b)
        stored_a = next(x for x in self.rows() if x["source_id"] == "site-a")
        self.assertNotEqual(stored_a["id"], old_b["id"])
        self.app.upsert_resource(resource("source-b", "site-b", "https://example.com/game", "PKG 格式"))
        self.assertEqual(len(self.rows()), 2)
        self.assertEqual(next(x for x in self.rows() if x["source_id"] == "site-b")["id"], old_b["id"])

    def test_manual_collection_name_survives_without_overwriting_source_evidence(self):
        manual = {"id": "manual", "title": "My Collection", "description": "My notes", "platform": "待识别",
                  "share_url": SHARE, "share_pwd": "abcd", "title_id": "PPSA99999", "cover": ""}
        self.app.db.add_catalog(manual)
        first = resource()
        first["cover"] = "/covers/source.jpg"
        for item in (first, resource("source-b", page="https://2468c.com/22222.html", label="PKG 格式"), resource()):
            self.app.upsert_resource(item)
        self.assertEqual(len(self.rows()), 3)
        self.assertEqual(next(x for x in self.rows() if x["id"] == "manual"),
                         {**manual, "platform": "PS5", "cover": first["cover"]})
        sources = [x for x in self.rows() if x.get("source_id")]
        self.assertTrue(all(x["title"] == manual["title"] and x["description"] == manual["description"] for x in sources))
        self.assertTrue(all(x["variant_title_id"] == "" and x["title_id"] == "" for x in sources))
        self.assertCountEqual([x["variant_labels"] for x in sources], [["FPKG 格式"], ["PKG 格式"]])
        view = build_catalog_view(self.rows())
        self.assertEqual(len(view["games"]), 1)
        self.assertEqual(view["games"][0]["variant_count"], 1)
        self.assertEqual(view["games"][0]["variants"][0]["package_formats"], ["PKG", "FPKG"])

    def test_manual_known_platform_cover_and_original_evidence_remain_unchanged(self):
        manual = {"id": "manual", "title": "My Collection", "platform": "PS4", "share_url": SHARE,
                  "cover": "/covers/manual.jpg", "variant_labels": ["my original note"], "title_id": "CUSA99999"}
        self.app.db.add_catalog(manual)
        source = resource()
        source["cover"] = "/covers/source.jpg"
        self.app.upsert_resource(source)
        self.assertEqual(next(x for x in self.rows() if x["id"] == "manual"), manual)

    def test_unclear_source_platform_does_not_fill_manual_platform(self):
        manual = {"id": "manual", "title": "My Collection", "platform": "待识别", "share_url": SHARE}
        self.app.db.add_catalog(manual)
        source = resource()
        source["platform"] = "probably PS5"
        self.app.upsert_resource(source)
        self.assertEqual(next(x for x in self.rows() if x["id"] == "manual"), manual)


if __name__ == "__main__":
    unittest.main()
