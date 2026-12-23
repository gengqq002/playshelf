"""Pure catalog projections; no network, storage mutation or package actions."""
import copy
import json
import unittest

from catalog_view import build_catalog_view, classify_variant


def row(identity="one", title="博德之门 3 Baldur’s Gate III", platform="PS5", label="FPKG 格式", **extra):
    return {"id": identity, "title": title, "platform": platform,
            "share_url": "https://pan.baidu.com/s/1Share" + identity,
            "share_pwd": "abcd", "source_id": "source", "source_name": "奥德标计划",
            "source_url": "https://2468c.com/12345.html", "cover": "/covers/local.jpg",
            "title_id": "PPSA18463", "option_label": label, **extra}


class FormatTests(unittest.TestCase):
    def test_legacy_manual_link_stays_unknown_with_explicit_origin(self):
        item = {"id": "synthetic-manual", "title": "示例模拟游戏", "description": "手动添加",
                "platform": "待识别", "share_url": "https://pan.baidu.com/s/1SyntheticManualLink",
                "source_url": "https://example.org/custom-reference"}
        before = copy.deepcopy(item)
        result = build_catalog_view([item])
        variant, game = result["items"][0], result["games"][0]
        self.assertTrue(variant["is_manual_resource"])
        self.assertTrue(game["is_manual_resource"])
        self.assertTrue(game["variants"][0]["is_manual_resource"])
        self.assertEqual((variant["format_status"], variant["package_formats"], game["platform"]),
                         ("unknown", [], "待识别"))
        self.assertEqual(item, before)
        self.assertEqual(build_catalog_view([item]), result)

    def test_collected_provenance_cannot_be_overridden_by_manual_flag(self):
        for changes in ({"source_id": "configured-source", "source_name": "手动添加"},
                        {"source_id": "", "source_name": "Example resource site"},
                        {"source_id": "", "source_name": "", "source_kind": "dabings"}):
            with self.subTest(changes=changes):
                value = classify_variant(row(is_manual_resource=True, **changes))
                self.assertFalse(value["is_manual_resource"])
        self.assertTrue(classify_variant(row(source_id=None, source_name="", source_kind="manual"))["is_manual_resource"])

    def test_manual_origin_survives_duplicate_share_merge_in_either_order(self):
        manual = row("manual", label="", platform="待识别", source_id=None, source_name="",
                     description="手动添加", title_id="")
        collected = row("collected", label="FPKG 格式", platform="待识别", share_url=manual["share_url"])
        for values in ([manual, collected], [collected, manual]):
            with self.subTest(manual_first=values[0] is manual):
                result = build_catalog_view(values)
                self.assertEqual([item["is_manual_resource"] for item in result["items"]],
                                 [item is manual for item in values])
                game = result["games"][0]
                self.assertEqual(game["variant_count"], 1)
                self.assertTrue(game["is_manual_resource"])
                self.assertTrue(game["variants"][0]["is_manual_resource"])
                self.assertEqual(game["variants"][0]["package_formats"], ["FPKG"])
                self.assertEqual(len(game["variants"][0]["sources"]), 2)

    def test_manual_unknown_and_supported_site_links_remain_separate_variants(self):
        manual = row("manual", label="", source_id=None, source_name="", description="手动添加")
        collected = row("collected", label="PKG 格式")
        game = build_catalog_view([manual, collected])["games"][0]
        self.assertTrue(game["is_manual_resource"])
        self.assertEqual(game["variant_count"], 2)
        variants = {item["id"]: item for item in game["variants"]}
        self.assertTrue(variants["manual"]["is_manual_resource"])
        self.assertEqual(variants["manual"]["format_status"], "unknown")
        self.assertFalse(variants["collected"]["is_manual_resource"])

    def test_pkg_and_fpkg_are_distinct_and_not_substring_matches(self):
        self.assertEqual(classify_variant(row(label="PKG 格式"))["package_formats"], ["PKG"])
        self.assertEqual(classify_variant(row(label="fpkg格式"))["package_formats"], ["FPKG"])
        self.assertEqual(classify_variant(row(label="PKG / FPKG 格式"))["package_formats"], ["PKG", "FPKG"])
        self.assertEqual(classify_variant(row(label="ffpkg 磁盘镜像"))["package_formats"], [])

    def test_old_page_format_prefix_never_labels_each_option_as_pkg(self):
        prefix = "游戏版本：v01.000/01.800.700/01.800.905；格式：文件压缩包/exFAT/FPKG/ZSTD；备注："
        examples = (("v01.800.700 exFAT格式", "unsupported", []),
                    ("v01.000 文件夹格式", "unsupported", []),
                    ("01.800.905 fpkg格式", "supported", ["FPKG"]),
                    ("需要使用解压工具", "unknown", []))
        for label, status, formats in examples:
            with self.subTest(label=label):
                result = classify_variant(row(label=prefix + label))
                self.assertEqual(result["format_status"], status)
                self.assertEqual(result["package_formats"], formats)
                self.assertNotIn("文件压缩包/exFAT", result["variant_label"])

    def test_legacy_local_tail_without_remark_and_page_only_unknown(self):
        result = classify_variant(row(label="游戏版本：v01.002.001；格式：FPKG/ZSTD；fpkg格式"))
        self.assertEqual(result["package_formats"], ["FPKG"])
        only_page = classify_variant(row(label="游戏版本：v01.002.001；格式：FPKG/ZSTD", format_hint="pkg"))
        self.assertEqual(only_page["format_status"], "unknown")
        self.assertEqual(only_page["package_formats"], [])

    def test_new_local_evidence_overrides_old_global_metadata_even_when_empty(self):
        item = row(label="FPKG 格式", format_hint="pkg", variant_label="", variant_labels=[""], format_evidence_scope="variant")
        self.assertEqual(classify_variant(item)["format_status"], "unknown")
        item["variant_labels"] = ["exFAT 格式"]
        self.assertEqual(classify_variant(item)["format_status"], "unsupported")
        item["variant_labels"] = []
        self.assertEqual(classify_variant(item)["format_status"], "unknown")

    def test_single_page_format_supports_legacy_ps4_generic_panel(self):
        for field, expected in (("PKG", "PKG"), ("pkg 格式", "PKG"), ("FPKG格式", "FPKG")):
            with self.subTest(field=field):
                item = row(platform="PS4", label="游戏版本：v01.01；格式：" + field + "；资源下载面板")
                before = copy.deepcopy(item)
                result = classify_variant(item)
                self.assertEqual(result["format_status"], "supported")
                self.assertEqual(result["package_formats"], [expected])
                self.assertEqual(result["page_package_formats"], [expected])
                self.assertEqual(result["variant_labels"], ["资源下载面板"])
                self.assertIn("依据页面单一格式字段", result["format_note"])
                self.assertEqual(item, before)

    def test_single_page_format_supplements_new_empty_evidence_without_rewriting_it(self):
        for labels in ([""], [], ["下载地址"], ["RAR分卷，下载后解压"]):
            with self.subTest(labels=labels):
                item = row(label="游戏版本：v01.01；格式：PKG；资源下载面板",
                           variant_labels=labels, format_evidence_scope="variant")
                result = classify_variant(item)
                self.assertEqual(result["package_formats"], ["PKG"])
                self.assertEqual(result["variant_labels"], labels)
                self.assertFalse(result["unknown_format_evidence"])
        self.assertEqual(result["delivery"], "archive")

    def test_page_fallback_rejects_mixed_partial_and_multiple_format_fields(self):
        for label in ("格式：FPKG/ZSTD/exFAT", "格式：PKG/FPKG", "格式：文件压缩包/PKG",
                      "格式：PKG（分卷）", "格式：PKG；格式：FPKG", "格式：PKG；格式：PKG",
                      "FPKG格式", "资源下载面板；备注：格式：PKG"):
            with self.subTest(label=label):
                result = classify_variant(row(label=label, variant_labels=[""], format_evidence_scope="variant"))
                self.assertEqual(result["format_status"], "unknown")
                self.assertEqual(result["package_formats"], [])
                self.assertEqual(result["page_package_formats"], [])

    def test_local_conflicts_negations_and_conversion_block_page_fallback(self):
        for label in ("exFAT格式", "文件夹版", "非PKG", "不是 PKG/FPKG 格式", "待转换格式",
                      "需转换后安装", "ZSTD格式，需转换为FPKG后安装", "不是 ZSTD 格式"):
            with self.subTest(label=label):
                result = classify_variant(row(label="游戏版本：v01.01；格式：PKG；资源下载面板",
                                              variant_labels=[label], format_evidence_scope="variant"))
                self.assertEqual(result["package_formats"], [])
                self.assertEqual(result["page_package_formats"], [])
        positive = classify_variant(row(label="格式：PKG；备注：FPKG格式"))
        self.assertEqual(positive["package_formats"], ["FPKG"])
        self.assertEqual(positive["page_package_formats"], [])

    def test_archive_input_does_not_imply_installation_format(self):
        unknown = classify_variant(row(label="文件压缩包，RAR 分卷"))
        self.assertEqual((unknown["format_status"], unknown["delivery"]), ("unknown", "archive"))
        supported = classify_variant(row(label="FPKG，RAR分卷，下载后解压"))
        self.assertEqual((supported["format_status"], supported["delivery"]), ("supported", "archive"))
        self.assertIn("下载到 NAS 后解压", supported["format_note"])

    def test_only_explicit_unsupported_formats_are_excluded(self):
        for label in ("exFAT格式", "文件夹版", "Folder format", "ZSTD 格式", "格式：ZSTD", "磁盘镜像 ISO"):
            with self.subTest(label=label):
                item = row(format_evidence_scope="variant", variant_labels=[label])
                self.assertEqual(classify_variant(item)["format_status"], "unsupported")
        for label in ("需要 zstd 工具处理", "不是 ZSTD 格式", "仅支持 12.xx", "下载地址"):
            with self.subTest(label=label):
                item = row(format_evidence_scope="variant", variant_labels=[label])
                self.assertEqual(classify_variant(item)["format_status"], "unknown")

    def test_negated_packages_are_not_positive_badges(self):
        for label in ("不是 FPKG 格式，文件夹版", "不含 PKG，exFAT格式", "FPKG 转 exFAT", "Not FPKG, Folder format", "FPKG 压缩为 ZSTD 格式"):
            with self.subTest(label=label):
                result = classify_variant(row(label=label))
                self.assertEqual(result["format_status"], "unsupported")
                self.assertEqual(result["package_formats"], [])

    def test_parallel_negation_does_not_leave_a_false_positive_format(self):
        for label in ("不是 PKG/FPKG 格式，文件夹版", "非 PKG 或 FPKG，仅 exFAT"):
            with self.subTest(label=label):
                result = classify_variant(row(format_evidence_scope="variant", variant_labels=[label]))
                self.assertEqual(result["package_formats"], [])
                self.assertEqual(result["format_status"], "unsupported")
        separate = classify_variant(row(format_evidence_scope="variant", variant_labels=["非FPKG但含PKG"] ))
        self.assertEqual(separate["package_formats"], ["PKG"])
        self.assertEqual(separate["format_status"], "supported")

    def test_required_conversion_target_is_not_an_offered_package(self):
        for label in ("ZSTD格式，需转换为FPKG后安装", "exFAT格式，需要先转换成PKG", "文件夹版必须转换为PKG后安装"):
            with self.subTest(label=label):
                result = classify_variant(row(format_evidence_scope="variant", variant_labels=[label]))
                self.assertEqual(result["package_formats"], [])
                self.assertEqual(result["format_status"], "unsupported")
        mixed = classify_variant(row(format_evidence_scope="variant", variant_labels=["含FPKG/ZSTD两种格式"]))
        self.assertEqual(mixed["package_formats"], ["FPKG"])
        self.assertEqual(mixed["format_status"], "supported")
        self.assertIn("其他格式", mixed["format_note"])

    def test_no_extraction_note_is_not_an_archive_claim(self):
        for label in ("原始PKG，免解压", "FPKG 单文件，无需解压", "PKG 原文件，未压缩"):
            with self.subTest(label=label):
                self.assertEqual(classify_variant(row(label=label))["delivery"], "file")

    def test_same_share_can_contain_supported_and_other_formats(self):
        item = row(format_evidence_scope="variant", variant_labels=["FPKG 格式", "ZSTD 格式", "文件夹版"])
        result = classify_variant(item)
        self.assertEqual(result["format_status"], "supported")
        self.assertEqual(result["package_formats"], ["FPKG"])
        self.assertIn("还含其他格式", result["format_note"])
        self.assertCountEqual(result["unsupported_formats"], ["ZSTD", "文件夹版"])

    def test_unknown_entrance_prevents_claim_that_whole_share_is_unsupported(self):
        item = row(format_evidence_scope="variant", variant_labels=["ZSTD 格式", ""])
        self.assertEqual(classify_variant(item)["format_status"], "unknown")

    def test_title_id_requires_local_or_unique_page_evidence(self):
        self.assertEqual(classify_variant(row())["title_id"], "")
        local = classify_variant(row(label="PPSA14486 01.800.905 FPKG"))
        self.assertEqual(local["variant_title_id"], "PPSA14486")
        trusted = classify_variant(row(variant_title_id="PPSA14486", title_id_scope="page_unique"))
        self.assertEqual(trusted["title_id"], "PPSA14486")
        conflict = classify_variant(row(label="PPSA14486 / PPSA18463 FPKG"))
        self.assertEqual(conflict["title_id"], "")

    def test_explicit_unknown_id_is_not_reinferred_from_partial_label(self):
        item = row(format_evidence_scope="variant", variant_labels=["PPSA11111 FPKG"],
                   variant_title_id="", title_id_scope="unknown")
        result = classify_variant(item)
        self.assertEqual(result["variant_title_id"], "")
        self.assertEqual(result["title_id_scope"], "unknown")
        legacy = classify_variant(row(label="PPSA11111 FPKG"))
        self.assertEqual(legacy["variant_title_id"], "PPSA11111")

    def test_classification_does_not_mutate_nested_input(self):
        item = row(variant_labels=["FPKG 格式"], format_evidence_scope="variant", extra={"list": [1]})
        before = copy.deepcopy(item)
        result = classify_variant(item)
        result["extra"]["list"].append(2)
        result["variant_labels"].append("another")
        self.assertEqual(item, before)


class CatalogGroupingTests(unittest.TestCase):
    def test_six_game_shares_become_one_game_without_deleting_raw_rows(self):
        rows = [row(str(index), label=label) for index, label in enumerate(
            ("exFAT 格式", "文件夹版", "v01.000 文件夹版", "PPSA14002 FPKG 格式", "01.800.905 文件夹版", "01.800.905 FPKG 格式"))]
        result = build_catalog_view(rows)
        self.assertEqual(len(result["items"]), 6)
        self.assertEqual(len(result["games"]), 1)
        game = result["games"][0]
        self.assertEqual(game["supported_count"], 2)
        self.assertEqual(game["unsupported_count"], 4)
        self.assertEqual(game["package_formats"], ["FPKG"])
        self.assertEqual(result["counts"]["variants"], 6)
        self.assertEqual(game["title_ids"], ["PPSA14002"])

    def test_nfkc_case_whitespace_and_apostrophes_are_safe_exact_normalizations(self):
        rows = [row("a", title="Game ＩＩ  Baldur’s Gate"), row("b", title="game II Baldur's   Gate", source_name="Another")]
        result = build_catalog_view(rows)
        self.assertEqual(len(result["games"]), 1)
        self.assertCountEqual(result["games"][0]["source_names"], ["奥德标计划", "Another"])

    def test_different_platforms_sequels_and_editions_do_not_merge(self):
        rows = [row("a", title="Game", platform="PS4"), row("b", title="Game", platform="PS5"),
                row("c", title="Game II"), row("d", title="Game Deluxe"), row("e", title="另一款游戏")]
        self.assertEqual(len(build_catalog_view(rows)["games"]), 5)
        self.assertEqual(len(build_catalog_view([row("x", title=""), row("y", title="")])["games"]), 2)

    def test_old_shared_title_id_does_not_merge_different_titles(self):
        rows = [row("a", title="Game A", title_id="PPSA18463"), row("b", title="Game B", title_id="PPSA18463")]
        self.assertEqual(len(build_catalog_view(rows)["games"]), 2)

    def test_long_titles_do_not_merge_when_display_prefix_is_identical(self):
        prefix = "同名长标题" * 40
        rows = [row("a", title=prefix + " 第一部"), row("b", title=prefix + " 第二部")]
        result = build_catalog_view(rows)
        self.assertEqual(len(result["games"]), 2)
        self.assertEqual(result["games"][0]["title"], result["games"][1]["title"])
        self.assertNotEqual(result["games"][0]["id"], result["games"][1]["id"])

    def test_duplicate_share_preserves_source_and_unions_scoped_formats(self):
        first = row("a", label="PKG 格式")
        second = row("b", label="FPKG 格式", source_name="Another", source_url="https://example.org/game", share_url=first["share_url"] + "?pwd=abcd")
        result = build_catalog_view([first, second])
        self.assertEqual(len(result["items"]), 2)
        game = result["games"][0]
        self.assertEqual(game["variant_count"], 1)
        self.assertEqual(game["variants"][0]["package_formats"], ["PKG", "FPKG"])
        self.assertEqual(len(game["variants"][0]["sources"]), 2)

    def test_duplicate_share_keeps_single_page_format_explanation(self):
        first = row("a", label="游戏版本：v01.01；格式：PKG；资源下载面板")
        second = row("b", label="格式：PKG", variant_labels=[""], format_evidence_scope="variant",
                     share_url=first["share_url"])
        variant = build_catalog_view([first, second])["games"][0]["variants"][0]
        self.assertEqual(variant["package_formats"], ["PKG"])
        self.assertEqual(variant["page_package_formats"], ["PKG"])
        self.assertIn("依据页面单一格式字段", variant["format_note"])
        self.assertEqual(variant["variant_labels"], ["资源下载面板", ""])

    def test_duplicate_share_conflicting_codes_and_ids_are_not_guessed(self):
        first = row("a", label="PPSA14486 FPKG")
        second = row("b", label="PPSA18463 FPKG", share_url=first["share_url"], share_pwd="zz99")
        result = build_catalog_view([first, second])["games"][0]["variants"][0]
        self.assertEqual(result["share_pwd"], "")
        self.assertTrue(result["password_conflict"])
        self.assertEqual(result["title_id"], "")
        self.assertCountEqual(result["title_ids"], ["PPSA14486", "PPSA18463"])

    def test_supported_then_unknown_then_unsupported_is_stable(self):
        result = build_catalog_view([row("a", label="exFAT格式"), row("b", label="下载地址"),
                                     row("c", label="FPKG格式"), row("d", label="PKG格式")])
        self.assertEqual([v["id"] for v in result["games"][0]["variants"]], ["c", "d", "b", "a"])
        self.assertEqual(result["counts"], {"games": 1, "variants": 4, "supported": 2, "unknown": 1, "unsupported": 1})

    def test_empty_and_non_record_values_do_not_crash(self):
        self.assertEqual(build_catalog_view([])["games"], [])
        self.assertEqual(build_catalog_view([None, "bad"])["counts"]["games"], 0)

    def test_many_duplicate_rows_remain_one_json_serializable_variant(self):
        rows = [row(str(index), label="FPKG格式", share_url="https://pan.baidu.com/s/1SameSharedGame") for index in range(1500)]
        result = build_catalog_view(rows)
        self.assertEqual(result["games"][0]["variant_count"], 1)
        self.assertEqual(result["games"][0]["variants"][0]["variant_labels"], ["FPKG格式"])
        json.dumps(result, ensure_ascii=False)

    def test_projection_keeps_input_and_stable_game_id(self):
        rows = [row("a"), row("b", label="PKG 格式")]
        before = copy.deepcopy(rows)
        first = build_catalog_view(rows)
        second = build_catalog_view(list(reversed(rows)))
        self.assertEqual(first["games"][0]["id"], second["games"][0]["id"])
        first["games"][0]["variants"][0]["share_pwd"] = "changed"
        self.assertEqual(rows, before)


if __name__ == "__main__":
    unittest.main()
