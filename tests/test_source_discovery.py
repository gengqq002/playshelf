"""Synthetic site/navigation fixtures. No network or account access."""
import unittest

from source_discovery import (DiscoveryError, build_search_url, discover_links,
                              is_resource_article, parse_search_results, search_page_links)


HOST = "2468c.com"
BASE = "https://2468c.com/"


def links(*urls):
    return {"links": [{"url": url, "text": "游戏或页码", "rel": "", "class": ""} for url in urls]}


def result_card(title="演示游戏", target="/12345.html", platform="category-ps5game", cover="https://img.odbgo.com/test.jpg"):
    return ('<article id="post-12345" class="post post-grid type-post ' + platform + '">'
            '<div class="entry-media"><a href="' + target + '"><img class="lazyload" data-src="' + cover +
            '" src="data:image/gif;base64,AAAA"></a></div><h2 class="entry-title">'
            '<a href="' + target + '" rel="bookmark">' + title + '</a></h2></article>')


def search_html(cards, after="", body_class="search search-results", wrapper="posts-wrapper"):
    return ('<html><body class="' + body_class + '"><nav>' + result_card("导航广告", "/99999.html") +
            '</nav><main class="site-main"><div class="row ' + wrapper + '">' + cards + '</div>' + after +
            '</main><aside>' + result_card("侧栏", "/88888.html") + '</aside></body></html>')


class DiscoveryTests(unittest.TestCase):
    def discover(self, page, base=BASE, full=True):
        return discover_links(page, base, HOST, full)

    def test_full_home_only_enters_observed_ps_categories(self):
        rows = self.discover(links('/122376.html', '/ps5game', '/ps4', '/ps5game/fpkg', '/ps-vr'))
        self.assertEqual([r['kind'] for r in rows], ['index'] * 4)
        self.assertEqual([r['priority'] for r in rows], [0] * 4)

    def test_format_only_and_unrelated_categories_are_not_explored(self):
        rows = self.discover(links('/ps5game/zstd-lz4', '/ps5game/%e5%90%abexfat', '/gl', '/hj',
                                   '/pc', '/switch', '/novel', '/tag/arbitrary', '/category/anything'))
        self.assertEqual(rows, [])

    def test_pagination_follows_only_actual_links_and_has_no_depth_limit(self):
        rows = self.discover(links('/ps4/page/2', '/ps4/page/3', '/ps4/page/131'), BASE + 'ps4')
        self.assertEqual([r['url'] for r in rows], [BASE + 'ps4/page/' + str(n) for n in (2, 3, 131)])
        self.assertTrue(all(r['kind'] == 'pagination' for r in rows))
        rows = self.discover(links('/ps4/page/130', '/ps4/page/1'), BASE + 'ps4/page/131')
        self.assertEqual({r['url'] for r in rows}, {BASE + 'ps4', BASE + 'ps4/page/130'})
        self.assertNotIn(BASE + 'ps4/page/132', [r['url'] for r in rows])

    def test_page_one_slashes_leading_zero_and_query_aliases_deduplicate(self):
        rows = self.discover(links('/ps4/', '/ps4/page/001/', '/ps4?paged=1', '/ps4/page/002/',
                                   '/ps4?page=02', '/ps4?paged=2'), BASE + '12345.html')
        self.assertEqual([r['url'] for r in rows], [BASE + 'ps4', BASE + 'ps4/page/2'])

    def test_queries_do_not_expand_frontier(self):
        rows = self.discover(links('/ps4?order=date', '/ps4?order=rand', '/?s=demo', '/12345.html?utm_source=x',
                                   '/ps4?paged=2&order=date', '/ps4?paged=2&paged=3', '/?page=0',
                                   '/ps4/page/2?paged=2', '/ps4?paged=2&tracking='))
        self.assertEqual(rows, [])

    def test_search_seed_does_not_enter_crawl(self):
        self.assertEqual(self.discover(links('/ps4', '/12345.html'), BASE + '?s=test'), [])

    def test_scope_rejects_foreign_private_downgrade_credentials_and_fragments(self):
        bad = ('https://other.test/12345.html', '//127.0.0.1/12345.html', 'http://2468c.com/12345.html',
               'https://a@2468c.com/12345.html', 'https://2468c.com:8080/12345.html',
               '/12345.html#comments', '#login', '/ps4/../ps5game', '/ps4/%2e%2e/ps5game',
               '/ps4/%252e%252e/ps5game', '/ps4\\page\\2', '/ps4//page/2', '/ps4/%00')
        self.assertEqual(self.discover(links(*bad)), [])

    def test_no_admin_api_search_media_or_purchases(self):
        self.assertEqual(self.discover(links('/wp-admin', '/wp-json/wp/v2/posts', '/wp-login.php',
                                             '/api/12345.html', '/cart/page/2', '/comments/page/2',
                                             '/ps4/game.pkg', '/images/123.jpg', '/attachment/12345.html')), [])

    def test_full_false_omits_new_indexes_but_keeps_articles_and_pages(self):
        page = search_html(result_card(), '<a href="/ps4">PS4</a><a href="/ps4/page/2">2</a>', body_class='home')
        rows = self.discover(page, full=False)
        self.assertEqual({r['kind'] for r in rows}, {'pagination', 'article'})

    def test_more_than_one_hundred_candidates_are_not_silently_lost(self):
        page = search_html(''.join(result_card(target=f'/{n}.html') for n in range(1000, 1250)), body_class='archive')
        rows = self.discover(page, BASE + 'ps5game')
        self.assertEqual(len(rows), 250)
        self.assertEqual(rows[-1]['url'], BASE + '1249.html')

    def test_unrelated_seed_only_discovers_relevant_navigation(self):
        rows = self.discover(links('/12345.html', '/ps4'), BASE + 'switch')
        self.assertEqual(rows, [{'url': BASE + 'ps4', 'kind': 'index', 'priority': 0}])

    def test_empty_image_only_ad_is_not_an_article(self):
        self.assertEqual(self.discover({'links': [{'url': '/12345.html', 'text': '  '}]}), [])

    def test_generic_wordpress_ps_archives_and_articles(self):
        rows = discover_links(links('/category/ps4-games', '/category/ps4-games/page/12', '/tag/ps5',
                                    '/archives/123', '/posts/demo', '/category/switch'),
                               'https://public.example/', 'public.example')
        self.assertEqual({r['url'] for r in rows}, {'https://public.example/category/ps4-games',
            'https://public.example/category/ps4-games/page/12', 'https://public.example/tag/ps5',
            'https://public.example/archives/123', 'https://public.example/posts/demo'})

    def test_html_input_also_supported_without_network(self):
        rows = self.discover('<a href="/ps4">PS4</a><a href="/12345.html">游戏</a>')
        self.assertEqual(rows, [{'url': BASE + 'ps4', 'kind': 'index', 'priority': 0}])

    def test_known_flat_links_cannot_prove_article_scope(self):
        rows = self.discover(links('/12345.html', '/ps4/page/2'), BASE + 'ps4')
        self.assertEqual([r['url'] for r in rows], [BASE + 'ps4/page/2'])

    def test_category_uses_only_ps_main_title_cards(self):
        page = search_html(result_card('PS4', '/12345.html', 'category-ps4') +
                           result_card('Switch', '/22222.html', 'category-switch') +
                           result_card('unknown', '/33333.html', '') +
                           result_card('mixed', '/44444.html', 'category-ps5game category-pc'),
                           '<div class="related-posts-grid">' + result_card('related', '/77777.html') + '</div>')
        self.assertEqual([r['url'] for r in self.discover(page, BASE + 'ps4')], [BASE + '12345.html'])

    def test_details_never_follow_numeric_related_articles(self):
        page = search_html(result_card(), '<a href="/ps4">PS4</a>')
        self.assertEqual([r['url'] for r in self.discover(page, BASE + '54321.html')], [BASE + 'ps4'])

    def test_full_home_ignores_even_ps_cards_and_global_pagination(self):
        page = search_html(result_card(), '<a href="/ps4">PS4</a><a href="/page/2">2</a>')
        self.assertEqual([r['url'] for r in self.discover(page)], [BASE + 'ps4'])
        self.assertEqual(self.discover(links('/page/2', '/?paged=3')), [])

    def test_resource_article_needs_matching_main_post_and_own_taxonomy(self):
        def detail(category='/ps5game', article_class='article-content', target='12345'):
            return ('<main><article id="post-' + target + '" class="' + article_class + '">'
                    '<header class="entry-header"><h1 class="entry-title">Demo</h1>'
                    '<a rel="category" href="' + category + '">category</a></header></article></main>')
        self.assertTrue(is_resource_article(detail(), BASE + '12345.html', HOST))
        for category in ('/ps4', '/ps5game/fpkg', '/ps-vr'):
            self.assertTrue(is_resource_article(detail(category), BASE + '12345.html', HOST))
        for category in ('/switch', '/pc', '/ps5game?tracking=1', 'https://other.test/ps4'):
            self.assertFalse(is_resource_article(detail(category), BASE + '12345.html', HOST))
        self.assertFalse(is_resource_article(detail(target='99999'), BASE + '12345.html', HOST))
        self.assertFalse(is_resource_article(detail() + detail(), BASE + '12345.html', HOST))
        self.assertFalse(is_resource_article(detail(), BASE + 'ps5game', HOST))
        self.assertFalse(is_resource_article('<aside>' + detail() + '</aside>', BASE + '12345.html', HOST))

    def test_resource_article_category_classes_and_navigation_false_positives(self):
        for category in ('category-ps4', 'category-ps5', 'category-ps5game', 'category-ps-vr'):
            self.assertTrue(is_resource_article('<main><article id="post-12345" class="' + category + '"></article></main>',
                                                BASE + '12345.html', HOST))
        outside = ('<nav><a rel="category" href="/ps4">PS4</a></nav>'
                   '<meta name="keywords" content="PS5"><header class="entry-header">'
                   '<h1 class="entry-title">Ad</h1><a rel="category" href="/ps4">PS4</a></header>')
        main = '<main><article id="post-12345" class="article-content"><h1>PC</h1></article></main>'
        self.assertFalse(is_resource_article(outside + main, BASE + '12345.html', HOST))
        self.assertTrue(is_resource_article('', 'https://public.example/demo', 'public.example'))

    def test_private_host_rejected_before_any_processing(self):
        with self.assertRaises(DiscoveryError):
            discover_links(links('/ps4'), 'http://192.168.1.10/', '192.168.1.10')


class SearchTests(unittest.TestCase):
    def test_build_search_url_escapes_query_and_uses_observed_page_form(self):
        self.assertEqual(build_search_url(BASE + '12345.html', '九日'), BASE + '?s=%E4%B9%9D%E6%97%A5')
        self.assertEqual(build_search_url({'seed_urls': [BASE + 'ps4'], 'host': HOST}, 'VR', 2), BASE + 'page/2?s=VR')
        self.assertEqual(build_search_url(BASE, 'a&b=x'), BASE + '?s=a%26b%3Dx')

    def test_build_search_validates_scope_query_and_page(self):
        for query in ('', ' ', 'x' * 121, 'a\nadmin'):
            with self.subTest(query=query), self.assertRaises(DiscoveryError):
                build_search_url(BASE, query)
        for seed in ('http://127.0.0.1', 'http://192.168.1.1', 'https://user@2468c.com', {'seed_urls': []},
                     {'seed_urls': [BASE], 'host': 'other.test'}):
            with self.subTest(seed=seed), self.assertRaises(DiscoveryError):
                build_search_url(seed, 'x')
        for page in (0, -1, True, '2'):
            with self.assertRaises(DiscoveryError):
                build_search_url(BASE, 'x', page)

    def test_actual_search_markup_yields_only_result_cards(self):
        html = search_html(result_card('测试 PS5', '/12345.html') + result_card('测试 PS4', '/23456.html', 'category-ps4'),
                           '<div class="related-posts-grid">' + result_card('相关推荐', '/77777.html') + '</div>')
        rows = parse_search_results(html, BASE + '?s=demo', HOST)
        self.assertEqual([r['title'] for r in rows], ['测试 PS5', '测试 PS4'])
        self.assertEqual([r['platform'] for r in rows], ['PS5', 'PS4'])
        self.assertEqual(rows[0]['cover_url'], 'https://img.odbgo.com/test.jpg')

    def test_ordinary_homepage_returned_for_search_does_not_create_matches(self):
        html = search_html(result_card(), body_class='home blog')
        self.assertEqual(parse_search_results(html, BASE + '?s=demo', HOST), [])

    def test_other_platforms_and_non_resource_cards_are_excluded(self):
        html = search_html(result_card(platform='category-switch') + result_card(platform='category-gl'))
        self.assertEqual(parse_search_results(html, BASE + '?s=demo', HOST), [])

    def test_search_card_must_be_same_host_html_page(self):
        for target in ('https://other.test/12345.html', '/wp-login.php', '/12345.html?tracking=1', '/12345.html#comments', '/demo.pkg'):
            with self.subTest(target=target):
                self.assertEqual(parse_search_results(search_html(result_card(target=target)), BASE + '?s=demo', HOST), [])

    def test_search_thumbnail_private_or_data_url_is_not_returned(self):
        for cover in ('http://192.168.1.1/secret.jpg', 'data:image/png;base64,AAAA', 'https://user@img.example/a.jpg'):
            with self.subTest(cover=cover):
                rows = parse_search_results(search_html(result_card(cover=cover)), BASE + '?s=demo', HOST)
                self.assertEqual(rows[0]['cover_url'], '')

    def test_search_card_duplicate_url_is_deduplicated(self):
        rows = parse_search_results(search_html(result_card() + result_card()), BASE + '?s=demo', HOST)
        self.assertEqual(len(rows), 1)

    def test_generic_wordpress_search_needs_explicit_result_markup(self):
        html = search_html(result_card(target='/game-title/', platform=''), wrapper='search-results')
        rows = parse_search_results(html, 'https://public.example/?s=demo', 'public.example')
        self.assertEqual(rows[0]['url'], 'https://public.example/game-title')
        self.assertEqual(rows[0]['platform'], '待识别')

    def test_search_pagination_matches_exact_query_and_is_observed_only(self):
        pagination = ('<a class="page-numbers" href="/page/2?s=VR">2</a>'
                      '<a class="next page-numbers" href="/page/2?s=VR">next</a>'
                      '<a class="page-numbers" href="/page/13?s=VR">13</a>'
                      '<a class="page-numbers" href="/page/3?s=PC">other</a>'
                      '<a class="page-numbers" href="/page/4?s=VR&amp;order=rand">sort</a>')
        rows = search_page_links(search_html(result_card(), pagination), BASE + '?s=VR', HOST)
        self.assertEqual(rows, [BASE + 'page/2?s=VR', BASE + 'page/13?s=VR'])

    def test_search_parser_requires_search_url(self):
        for url in (BASE, BASE + '?s=x&s=y', BASE + '?s=x&order=rand', BASE + '12345.html?s=x'):
            with self.subTest(url=url), self.assertRaises(DiscoveryError):
                parse_search_results(search_html(result_card()), url, HOST)


if __name__ == '__main__':
    unittest.main()
