"""Synthetic fixtures use observed public markup, not copied article prose."""
import copy
import unittest
from urllib.parse import quote

from site_2468c_adapter import adapt_page


URL = "https://2468c.com/12345.html"
SHARE = "https://pan.baidu.com/s/1TestShareABCDE"
COVER = "https://img.odbgo.com/i/test/cover.jpg"
OTHER = "https://pan.baidu.com/s/1SyntheticSecondShare"


def qr(value, host="api.qrserver.com", extra=""):
    return ('<img alt="百度网盘二维码" src="https://' + host +
            '/v1/create-qr-code/?size=150x150&amp;data=' + quote(value, safe="") + extra + '">')


def card(value, label="原始 PKG v01.00", code="ab12"):
    return ('<div class="bdp-container"><div class="bdp-header">'
            '<div class="bdp-remark-badge">' + label + '</div>'
            '<button class="bdp-toggle-btn">点击显示下载</button></div>'
            '<div class="bdp-content-box" style="display:none"><div class="bdp-grid">'
            '<div class="bdp-card bdp-baidu"><div class="bdp-qrcode-box">' + qr(value) +
            '</div><div class="bdp-pwd-box">提取码：<strong>' + code +
            '</strong></div></div></div></div></div>')


def article(content, extra_head="", extra_body=""):
    return ('<!doctype html><html><head><meta name="keywords" content="PS5 资源, FPKG">'
            '<link rel="icon" href="https://ig.2468c.com/site.png">' + extra_head + '</head>'
            '<body><nav>PS4 资源 <a href="' + OTHER + '">广告</a></nav>'
            '<main><article id="post-12345" class="article-content">'
            '<header><h1 class="entry-title">测试游戏 Demo</h1></header>'
            '<div class="entry-content u-text-format u-clearfix">' + content + '</div>'
            '</article></main><aside><img class="wp-image-999" src="https://2468c.com/advert.jpg">'
            '<a href="' + OTHER + '">广告</a></aside>' + extra_body + '</body></html>')


BASE = {"title": "generic title", "description": "generic description", "platform": "待识别",
        "title_id": "", "text": "whole page", "shares": [{"share_url": OTHER, "share_pwd": ""}],
        "images": [{"url": "https://2468c.com/advert.jpg"}],
        "cover_urls": ["https://2468c.com/advert.jpg"],
        "links": [{"url": "/12345.html", "rel": "", "text": "测试游戏", "position": 0}]}


class AdapterTests(unittest.TestCase):
    def adapt(self, document, url=URL):
        return adapt_page(document, url, copy.deepcopy(BASE))

    def test_observed_hidden_download_card_needs_no_click_or_qr_download(self):
        doc = article('<p><img src="' + COVER + '" alt="123.jpg"></p>'
                      '<p>平台：PlayStation5<br>游戏版本：v01.002.001<br>'
                      '游戏编号：PPSA12345<br>格式：FPKG/ZSTD</p>' + card(SHARE + '?pwd=ab12'))
        page = self.adapt(doc)
        self.assertEqual(page["title"], "测试游戏 Demo")
        self.assertEqual(page["platform"], "PS5")
        self.assertEqual(page["title_id"], "PPSA12345")
        self.assertEqual(page["cover_urls"][0], COVER)
        self.assertEqual(len(page["shares"]), 1)
        self.assertEqual(page["shares"][0]["share_url"], SHARE)
        self.assertEqual(page["shares"][0]["share_pwd"], "ab12")
        self.assertIn("FPKG/ZSTD", page["description"])
        self.assertIn("v01.002.001", page["shares"][0]["option_label"])
        self.assertNotIn("advert.jpg", " ".join(page["cover_urls"]))
        self.assertNotIn("site.png", " ".join(page["cover_urls"]))

    def test_homepage_keeps_crawl_links_but_never_creates_sidebar_item(self):
        page = self.adapt(article(card(SHARE)), "https://2468c.com/")
        self.assertFalse(page["resource_page"])
        self.assertEqual(page["shares"], [])
        self.assertEqual(page["images"], [])
        self.assertEqual(page["cover_urls"], [])
        self.assertEqual(page["links"], BASE["links"])

    def test_wrong_or_duplicate_article_id_fails_closed(self):
        doc = article(card(SHARE))
        self.assertFalse(self.adapt(doc.replace('post-12345', 'post-22222'))["resource_page"])
        self.assertFalse(self.adapt(doc + doc)["resource_page"])

    def test_foreign_host_is_unchanged(self):
        for url in ("https://8rom.com/12345.html", "https://2468c.com.evil.test/12345.html"):
            value = copy.deepcopy(BASE)
            self.assertIs(adapt_page(article(card(SHARE)), url, value), value)

    def test_www_host_supported(self):
        self.assertTrue(self.adapt(article(card(SHARE)), "https://www.2468c.com/12345.html")["resource_page"])

    def test_platform_chinese_boundary_and_category_class(self):
        doc = article(card(SHARE)).replace('PS5 资源, FPKG', 'PS5资源')
        self.assertEqual(self.adapt(doc)["platform"], "PS5")
        doc = doc.replace('PS5资源', '').replace('class="article-content"', 'class="article-content category-ps4"')
        self.assertEqual(self.adapt(doc)["platform"], "PS4")

    def test_multiple_download_options_keep_their_codes_and_labels(self):
        second = "https://pan.baidu.com/s/1SecondTestShare"
        doc = article(card(SHARE, "文件夹版", "abcd") + card(second, "FPKG 版", "xy89"))
        page = self.adapt(doc)
        self.assertEqual([s["share_pwd"] for s in page["shares"]], ["abcd", "xy89"])
        self.assertEqual([s["option_label"] for s in page["shares"]], ["文件夹版", "FPKG 版"])
        self.assertEqual(page["share_options"], page["shares"])

    def test_variant_formats_are_scoped_even_when_page_lists_every_format(self):
        second = "https://pan.baidu.com/s/1SecondTestShare"
        page = self.adapt(article('<p>游戏版本：v01.00/v02.00<br>格式：文件夹/exFAT/FPKG/ZSTD</p>'
                                  + card(SHARE, "v01.00 exFAT 格式")
                                  + card(second, "v02.00 FPKG 格式，RAR 分卷压缩")))
        first, second = page["shares"]
        self.assertEqual(first["variant_labels"], ["v01.00 exFAT 格式"])
        self.assertEqual(first["variant_label"], "v01.00 exFAT 格式")
        self.assertNotIn("FPKG", first["variant_label"])
        self.assertEqual(second["variant_labels"], ["v02.00 FPKG 格式，RAR 分卷压缩"])
        self.assertEqual(second["format_evidence_scope"], "variant")
        self.assertIn("exFAT/FPKG/ZSTD", first["option_label"])

    def test_page_with_multiple_identifiers_does_not_assign_first_to_every_variant(self):
        second = "https://pan.baidu.com/s/1SecondTestShare"
        page = self.adapt(article('<p>游戏编号：PPSA18463 / PPSA14486</p>'
                                  + card(SHARE, "PPSA14486 v01.800.905 FPKG")
                                  + card(second, "原始 PKG")))
        self.assertEqual(page["title_id"], "")
        self.assertEqual(page["title_id_scope"], "unknown")
        first, other = page["shares"]
        self.assertEqual(first["variant_title_id"], "PPSA14486")
        self.assertEqual(first["title_id_scope"], "variant")
        self.assertEqual(other["variant_title_id"], "")
        self.assertEqual(other["title_id_scope"], "unknown")

    def test_unique_declared_page_identifier_is_labeled_as_page_evidence(self):
        page = self.adapt(article('<p>游戏编号：PPSA12345</p>' + card(SHARE, "FPKG 格式")))
        self.assertEqual(page["title_id"], "PPSA12345")
        self.assertEqual(page["shares"][0]["variant_title_id"], "PPSA12345")
        self.assertEqual(page["shares"][0]["title_id_scope"], "page_unique")
        incidental = self.adapt(article('<p>相关游戏 PPSA12345</p>' + card(SHARE, "FPKG 格式")))
        self.assertEqual(incidental["title_id"], "")
        self.assertEqual(incidental["shares"][0]["variant_title_id"], "")

    def test_same_share_retains_separate_scoped_labels_and_unknown_evidence(self):
        page = self.adapt(article('<p>格式：FPKG/ZSTD</p>' + card(SHARE, "FPKG 格式")
                                  + card(SHARE, "") + card(SHARE, "FPKG 格式")))
        share = page["shares"][0]
        self.assertEqual(share["variant_labels"], ["FPKG 格式", ""])
        self.assertEqual(share["variant_label"], "FPKG 格式")
        self.assertEqual(share["format_evidence_scope"], "variant")

    def test_multiple_variant_identifiers_are_not_reduced_to_the_first(self):
        page = self.adapt(article(card(SHARE, "PPSA14486 FPKG") + card(SHARE, "PPSA18463 PKG")))
        self.assertEqual(page["shares"][0]["variant_title_id"], "")
        self.assertEqual(page["shares"][0]["title_id_scope"], "unknown")

    def test_identifier_in_the_matching_download_card_is_variant_evidence(self):
        download = card(SHARE, "FPKG 格式").replace('class="bdp-card bdp-baidu">',
                                                   'class="bdp-card bdp-baidu"><p>游戏编号：PPSA14486</p>')
        page = self.adapt(article('<p>游戏编号：PPSA18463 / PPSA14486</p>' + download))
        self.assertEqual(page["title_id"], "")
        self.assertEqual(page["shares"][0]["variant_title_id"], "PPSA14486")
        self.assertEqual(page["shares"][0]["title_id_scope"], "variant")

    def test_unscoped_direct_link_does_not_inherit_global_package_format(self):
        page = self.adapt(article('<p>格式：FPKG/ZSTD</p><p><a href="' + SHARE + '">下载</a></p>'))
        share = page["shares"][0]
        self.assertEqual(share["variant_labels"], [""])
        self.assertEqual(share["variant_label"], "")
        self.assertEqual(share["format_evidence_scope"], "variant")

    def test_excessive_distinct_labels_become_unknown_instead_of_partial_evidence(self):
        cards = "".join(card(SHARE, f"下载入口 {index}") for index in range(30))
        page = self.adapt(article(cards + card(SHARE, "PPSA12345 FPKG 格式")))
        share = page["shares"][0]
        self.assertEqual(share["variant_labels"], [""])
        self.assertEqual(share["variant_label"], "")
        self.assertEqual(share["variant_title_id"], "")
        self.assertEqual(share["title_id_scope"], "unknown")

    def test_global_mixed_format_does_not_keep_a_zstd_only_card(self):
        zstd_share = "https://pan.baidu.com/s/1ZstdOnlyTestShare"
        doc = article('<p>格式：FPKG/ZSTD</p>' + card(SHARE, "fpkg格式") + card(zstd_share, "zstd格式"))
        page = self.adapt(doc)
        self.assertEqual([s["share_url"] for s in page["shares"]], [SHARE])
        self.assertEqual(page["shares"][0]["format_hint"], "pkg")
        self.assertTrue(page["shares"][0]["file_verification_required"])
        self.assertEqual(page["ignored_formats_count"], 1)
        self.assertEqual(page["unsupported_shares"][0]["share_url"], zstd_share)
        self.assertEqual(page["unsupported_shares"][0]["format_hint"], "zstd")

    def test_same_url_with_pkg_and_zstd_entry_is_kept_in_either_order(self):
        for labels in (("zstd格式", "fpkg格式"), ("fpkg格式", "zstd格式")):
            with self.subTest(labels=labels):
                page = self.adapt(article("".join(card(SHARE, label) for label in labels)))
                self.assertEqual(len(page["shares"]), 1)
                self.assertEqual(page["shares"][0]["format_hint"], "mixed")
                self.assertEqual(page["ignored_formats_count"], 0)
                self.assertEqual(page["unsupported_shares"], [])

    def test_mixed_unknown_or_tool_reference_is_retained_for_file_verification(self):
        for label in ("FPKG/ZSTD 格式", "下载地址", "需要 zstd 工具处理", "此链接仅支持 12.xx 系统", "不是 ZSTD 格式"):
            with self.subTest(label=label):
                page = self.adapt(article(card(SHARE, label)))
                self.assertEqual(len(page["shares"]), 1)
                self.assertTrue(page["shares"][0]["file_verification_required"])
                self.assertEqual(page["ignored_formats_count"], 0)

    def test_same_url_unknown_entry_prevents_confident_exclusion(self):
        page = self.adapt(article(card(SHARE, "zstd格式") + card(SHARE, "下载地址")))
        self.assertEqual(len(page["shares"]), 1)
        self.assertEqual(page["shares"][0]["format_hint"], "unknown")

    def test_zstd_only_qr_is_removed_from_generic_qr_fallback(self):
        for label in ("备注：zstd格式", "格式：ZSTD", "ZSTD", "ZSTD 压缩包"):
            with self.subTest(label=label):
                page = self.adapt(article(card(SHARE, label)))
                self.assertEqual(page["shares"], [])
                self.assertEqual(page["images"], [])
                self.assertEqual(page["ignored_formats_count"], 1)

    def test_duplicate_zstd_only_links_count_unique_urls(self):
        page = self.adapt(article(card(SHARE, "zstd格式") + card(SHARE, "ZSTD 版本")))
        self.assertEqual(page["ignored_formats_count"], 1)
        self.assertEqual(len(page["unsupported_shares"]), 1)

    def test_nested_group_uses_its_own_remark_only(self):
        other = "https://pan.baidu.com/s/1NestedPkgTestShare"
        outer = card(SHARE, "ZSTD 格式")
        outer = outer.rsplit('</div>', 1)[0] + card(other, "FPKG 格式") + '</div>'
        page = self.adapt(article(outer))
        self.assertEqual([s["share_url"] for s in page["shares"]], [other])
        self.assertEqual(page["ignored_formats_count"], 1)

    def test_supported_resources_from_exact_qr_service_parameter(self):
        quark = "https://pan.quark.cn/s/example"
        self.assertEqual(self.adapt(article(card(quark)))["shares"][0]["provider"], "quark")
        invalid = ["https://pan.quark.cn/home", "http://127.0.0.1/secret",
                   "javascript:alert(1)", "https://pan.baidu.com.evil.test/s/1TestShareABCDE",
                   "https://user@pan.baidu.com/s/1TestShareABCDE"]
        for value in invalid:
            with self.subTest(value=value):
                self.assertEqual(self.adapt(article(card(value)))["shares"], [])
        for image in (qr(SHARE, "untrusted.test"), qr(SHARE, extra="&amp;data=" + quote(SHARE)),
                      qr(SHARE).replace("create-qr-code", "unrelated")):
            self.assertEqual(self.adapt(article(image))["shares"], [])

    def test_script_strings_and_sidebar_qr_are_not_resources(self):
        page = self.adapt(article('<script>location.href="' + SHARE + '";</script>',
                                 extra_body=card(SHARE)))
        self.assertEqual(page["shares"], [])

    def test_direct_body_anchor_and_plain_text_supported(self):
        for content in ('<p><a href="' + SHARE + '">下载</a> 提取码：abcd</p>',
                        '<p>' + SHARE + ' 提取码：abcd</p>'):
            page = self.adapt(article(content))
            self.assertEqual(page["shares"][0]["share_url"], SHARE)
            self.assertEqual(page["shares"][0]["share_pwd"], "abcd")

    def test_duplicate_conflicting_codes_are_not_guessed(self):
        page = self.adapt(article(card(SHARE + '?pwd=abcd') + card(SHARE + '?pwd=xy89')))
        self.assertEqual(len(page["shares"]), 1)
        self.assertEqual(page["shares"][0]["share_pwd"], "")
        self.assertTrue(page["shares"][0]["password_conflict"])

    def test_head_cover_retained_but_sidebar_images_never_promoted(self):
        cover = "https://img.odbgo.com/head-cover.jpg"
        page = self.adapt(article(card(SHARE), extra_head='<meta property="og:image" content="' + cover + '">'))
        self.assertEqual(page["cover_urls"], [cover])

    def test_body_image_offset_refers_to_scoped_text(self):
        page = self.adapt(article('<p>first paragraph</p>' + card(SHARE)))
        position = page["images"][0]["position"]
        self.assertGreater(position, 0)
        self.assertIn("提取码", page["text"][position:position + 100])

    def test_no_input_mutation(self):
        before = copy.deepcopy(BASE)
        adapt_page(article(card(SHARE)), URL, BASE)
        self.assertEqual(BASE, before)

    def test_excessively_deep_markup_fails_closed(self):
        page = self.adapt(article("<div>" * 150 + card(SHARE) + "</div>" * 150))
        self.assertFalse(page["resource_page"])

    def test_many_images_share_bounded_context(self):
        doc = article('<p>' + 'x' * 100000 + '<img src="/demo.jpg">' * 1000 + '</p>' + card(SHARE))
        page = self.adapt(doc)
        self.assertEqual(page["shares"][0]["share_url"], SHARE)
        self.assertEqual(len(page["images"]), 1001)


if __name__ == "__main__":
    unittest.main()
