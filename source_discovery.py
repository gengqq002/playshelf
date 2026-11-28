"""Pure, bounded HTML/URL discovery; the caller owns DNS and fetch policy.

Full discovery follows observed PS4/PS5/PSVR index and pagination links. It never
manufactures a range of page URLs. Returned URLs still require canonical_url /
PublicFetcher validation before any request. Search is a separate explicit path.
"""
from __future__ import annotations

import ipaddress
import re
import unicodedata
from urllib.parse import parse_qs, quote, unquote, urlencode, urljoin, urlsplit, urlunsplit

from site_2468c_adapter import Parser
from resource_links import download_anchor, resource_link


KNOWN_HOSTS = {"2468c.com", "www.2468c.com"}
SITE_INDEXES = {"/", "/ps4", "/ps5game", "/ps5game/fpkg", "/ps-vr"}
PLATFORM = re.compile(r"(?<![a-z0-9])(?:ps[ -]?[45]|ps[ -]?vr|playstation[ -]?[45])(?![a-z0-9])", re.I)
BLOCKED_SEGMENTS = re.compile(
    r"(?:^|/)(?:wp-admin|wp-login(?:\.php)?|wp-json|wp-content|wp-includes|api|"
    r"login|logout|signin|signup|register|search|feed|comments?|cart|checkout|"
    r"author|attachment|trackback|pc|switch|nintendo|xbox|novel|books?)(?:/|$)", re.I)
ARTICLE = re.compile(r"/(?:\d+\.html|archives/\d+|posts/[a-zA-Z0-9_-]+)$")
PAGINATION = re.compile(r"(?P<root>.*)/page/(?P<number>\d{1,9})$")
UNRELATED_CATEGORIES = {"category-pc", "category-switch", "category-nintendo",
                        "category-xbox", "category-novel", "category-books"}
PS_CATEGORIES = {"category-ps4", "category-ps5", "category-ps5game", "category-ps-vr"}


class DiscoveryError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def _host(value):
    try:
        host = value.encode("idna").decode("ascii").lower()
    except (AttributeError, UnicodeError):
        raise DiscoveryError("资源站主机名无效") from None
    if (not host or "%" in host or host.endswith((".local", ".localhost", ".internal", ".lan", ".home"))
            or not re.fullmatch(r"[a-z0-9.-]+", host) or "." not in host
            or any(not part or len(part) > 63 for part in host.split("."))):
        raise DiscoveryError("资源站必须是公网主机名")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return host
    if not address.is_global or address.is_reserved or address.is_multicast:
        raise DiscoveryError("不允许内网或保留地址")
    return host


def _url(value, base_url, host, *, allow_fragment=False):
    """Structural same-host normalization, deliberately no DNS or network I/O."""
    if not isinstance(value, str) or not value or len(value) > 4096 or "\\" in value:
        raise DiscoveryError("链接无效")
    if any(unicodedata.category(c) in {"Cc", "Cf"} for c in value):
        raise DiscoveryError("链接含控制字符")
    try:
        raw_path = unquote(urlsplit(value.strip()).path, errors="strict")
        if any(p in {".", ".."} for p in raw_path.split("/")):
            raise DiscoveryError("链接含路径跳转")
        parsed = urlsplit(urljoin(base_url, value.strip()))
        name = _host(parsed.hostname or "")
        if (name != host or parsed.scheme not in {"http", "https"} or parsed.username or parsed.password
                or parsed.port not in (None, 443 if parsed.scheme == "https" else 80)
                or (parsed.fragment and not allow_fragment)):
            raise DiscoveryError("链接不在同站范围")
        if urlsplit(base_url).scheme == "https" and parsed.scheme != "https":
            raise DiscoveryError("不允许降级链接")
        path = unquote(parsed.path or "/", errors="strict")
    except (ValueError, UnicodeError):
        raise DiscoveryError("链接无效") from None
    if ("%" in path or "\\" in path or any(unicodedata.category(c) in {"Cc", "Cf"} for c in path)
            or any(p in {".", ".."} for p in path.split("/")) or "//" in path):
        raise DiscoveryError("链接路径无效")
    path = path.rstrip("/") or "/"
    return parsed.scheme, name, path, parsed.query


def _render(scheme, host, path, query=""):
    return urlunsplit((scheme, host, quote(path, safe="/-._~"), query, ""))


def _index(path, host):
    if host in KNOWN_HOSTS:
        return path in SITE_INDEXES
    if path == "/":
        return True
    if re.fullmatch(r"/(?:ps4|ps5|ps5game|ps-vr|psvr)(?:/(?:fpkg|pkg))?", path, re.I):
        return True
    # WordPress category/tag archives only when their slug says PlayStation.
    match = re.fullmatch(r"/(?:category|tag)/([^/]+)(?:/(?:fpkg|pkg))?", path, re.I)
    return bool(match and PLATFORM.search(match[1]))


def _classification(path, query, host):
    if BLOCKED_SEGMENTS.search(path):
        return None
    pagination = PAGINATION.fullmatch(path)
    root = (pagination["root"] or "/") if pagination else path
    if query:
        try:
            values = parse_qs(query, keep_blank_values=True, max_num_fields=2)
        except ValueError:
            return None
        if len(values) != 1 or next(iter(values)) not in {"page", "paged"} or pagination:
            return None
        numbers = next(iter(values.values()))
        if len(numbers) != 1 or not re.fullmatch(r"\d{1,9}", numbers[0]) or not _index(root, host):
            return None
        number = int(numbers[0])
        if number < 1:
            return None
        path = root if number == 1 else ("" if root == "/" else root) + "/page/" + str(number)
        return (path, "index" if number == 1 else "pagination")
    if pagination:
        number = int(pagination["number"])
        if number < 1 or not _index(root, host):
            return None
        path = root if number == 1 else ("" if root == "/" else root) + "/page/" + str(number)
        return (path, "index" if number == 1 else "pagination")
    if ARTICLE.fullmatch(path):
        return path, "article"
    if _index(path, host):
        return path, "index"
    return None


def _page_links(page):
    if isinstance(page, dict):
        return page.get("links", [])
    if not isinstance(page, str) or len(page) > 2 * 1024 * 1024:
        raise DiscoveryError("页面不是有界 HTML", 413)
    parser = Parser()
    try:
        parser.feed(page)
    except (ValueError, RecursionError):
        raise DiscoveryError("页面结构超出安全范围", 413) from None
    return [{"url": n.attrs["href"], "text": n.text(), "rel": n.attrs.get("rel", ""),
             "class": n.attrs.get("class", "")}
            for n in parser.root.walk() if n.tag == "a" and n.attrs.get("href")]


def _tree(document):
    if not isinstance(document, str) or len(document) > 2 * 1024 * 1024:
        raise DiscoveryError("页面不是有界 HTML", 413)
    parser = Parser()
    try:
        parser.feed(document)
    except (ValueError, RecursionError):
        raise DiscoveryError("页面结构超出安全范围", 413) from None
    return parser.root


def _main_scope(node):
    parents = list(_ancestors(node))
    return (any(n.tag == "main" for n in parents) and not any(
        n.tag in {"aside", "nav", "footer"} or any(n.has(c) for c in
        ("widget", "widget-area", "sidebar", "related-posts", "related-posts-grid"))
        for n in parents))


def _known_page_links(page, base_path, full):
    # A flattened PageParser.links list has lost platform and main/aside scope.
    # It remains usable for allowlisted taxonomy navigation, never articles.
    if isinstance(page, dict):
        return [dict(link, scoped_article=False) for link in _page_links(page) if isinstance(link, dict)]
    tree = _tree(page)
    pagination = PAGINATION.fullmatch(base_path)
    root = (pagination["root"] or "/") if pagination else base_path
    allow_cards = root in SITE_INDEXES - {"/"} or (root == "/" and not full)
    scoped = {}
    if allow_cards:
        for card in tree.walk():
            categories = set(card.attrs.get("class", "").split())
            if (card.tag != "article" or not PS_CATEGORIES.intersection(categories)
                    or UNRELATED_CATEGORIES.intersection(categories) or not _main_scope(card)):
                continue
            if not any(n.has("posts-wrapper") or n.has("cat-posts-wrapper") for n in _ancestors(card)):
                continue
            headings = [n for n in card.walk() if n.tag in {"h1", "h2", "h3"} and n.has("entry-title")]
            if len(headings) != 1:
                continue
            anchors = [n for n in headings[0].walk() if n.tag == "a" and n.attrs.get("href")]
            if len(anchors) == 1 and anchors[0].text().strip():
                # Use stable listing metadata; view counts and relative dates
                # in the rest of the card change even without an article edit.
                dates = [n.attrs["datetime"] for n in card.walk() if n.tag == "time" and n.attrs.get("datetime")]
                scoped[id(anchors[0])] = " ".join([anchors[0].text().strip(), *dates])
    return [{"url": n.attrs["href"], "text": scoped.get(id(n), ""), "scoped_article": id(n) in scoped}
            for n in tree.walk() if n.tag == "a" and n.attrs.get("href")]


def is_resource_article(document, url, host):
    """Require the known site's own detail header to declare a PS taxonomy.

    Navigation, sidebars, keywords and related cards cannot prove ownership.
    Other sites retain their existing parser policy; this is not a network check.
    """
    host = _host(host)
    if host not in KNOWN_HOSTS:
        return True
    _, _, path, query = _url(url, url, host)
    match = re.fullmatch(r"/(\d+)\.html", path)
    if not match or query:
        return False
    tree = _tree(document)
    articles = [n for n in tree.walk() if n.tag == "article"
                and n.attrs.get("id") == "post-" + match[1] and _main_scope(n)]
    if len(articles) != 1:
        return False
    categories = set(articles[0].attrs.get("class", "").split())
    if UNRELATED_CATEGORIES.intersection(categories):
        return False
    if PS_CATEGORIES.intersection(categories):
        return True
    if not articles[0].has("article-content"):
        return False
    for header in articles[0].walk():
        if header.tag != "header" or not header.has("entry-header"):
            continue
        if not any(n.tag == "h1" and n.has("entry-title") for n in header.walk()):
            continue
        for anchor in header.walk():
            if anchor.tag != "a" or "category" not in anchor.attrs.get("rel", "").split():
                continue
            try:
                _, _, category, category_query = _url(anchor.attrs.get("href"), url, host)
            except DiscoveryError:
                continue
            if not category_query and category in SITE_INDEXES - {"/"}:
                return True
    return False


def discover_links(page, base_url, host, full=True, include_hints=False):
    """Return all observed candidates as {url,kind,priority}, ordered stably.

    Priorities: index=0, pagination=10, article=20. No total-page/depth bound is
    imposed here; the persistent frontier handles backpressure and scheduling.
    Search, sort, tracking, arbitrary query combinations, fragments and unrelated
    platform indexes never enter this frontier. full=False omits new indexes.
    """
    host = _host(host)
    scheme, _, base_path, base_query = _url(base_url, base_url, host)
    base_kind = _classification(base_path, base_query, host)
    if base_query and not base_kind:
        return []
    canonical_base = _render(scheme, host, base_kind[0] if base_kind else base_path)
    # A deliberately supplied unrelated index may expose PS navigation; use that
    # navigation only, not its PC/Switch/news article links.
    article_scope = base_kind is not None
    result = {}
    observed = _known_page_links(page, base_path, full) if host in KNOWN_HOSTS else _page_links(page)
    for link in observed:
        if not isinstance(link, dict):
            continue
        try:
            target_scheme, _, path, query = _url(link.get("url"), base_url, host)
        except DiscoveryError:
            continue
        kind = _classification(path, query, host)
        if not kind:
            continue
        path, name = kind
        if (name == "index" and not full) or (name == "article" and not article_scope):
            continue
        if host in KNOWN_HOSTS:
            if name == "article" and not link.get("scoped_article"):
                continue
            # Global home pagination mixes unrelated content. PS taxonomies
            # have their own complete, independently observed pagination.
            if name == "pagination" and PAGINATION.fullmatch(path)["root"] == "":
                continue
        candidate = _render(target_scheme, host, path)
        if candidate == canonical_base:
            continue
        hint = " ".join(str(link.get("text", "")).split())[:1000] if include_hints and name == "article" else ""
        if candidate in result:
            # Many listings link the thumbnail first, then the title.
            if hint and not result[candidate].get("hint"):
                result[candidate]["hint"] = hint
            continue
        result[candidate] = {"url": candidate, "kind": name,
                             "priority": {"index": 0, "pagination": 10, "article": 20}[name]}
        if include_hints and name == "article":
            result[candidate]["hint"] = hint
    return sorted(result.values(), key=lambda item: item["priority"])


def build_search_url(source_or_seed_url, query, page=1):
    """Build an explicit WordPress search URL, never part of full-site discovery."""
    if isinstance(source_or_seed_url, dict):
        seeds = source_or_seed_url.get("seed_urls", [])
        if not seeds:
            raise DiscoveryError("资源站没有起始地址")
        seed = seeds[0]
    else:
        seed = source_or_seed_url
    if not isinstance(query, str) or not query.strip() or len(query) > 120:
        raise DiscoveryError("搜索词应为 1–120 字")
    if any(unicodedata.category(c) in {"Cc", "Cf"} for c in query):
        raise DiscoveryError("搜索词含控制字符")
    if isinstance(page, bool) or not isinstance(page, int) or not 1 <= page <= 1000000:
        raise DiscoveryError("搜索页码无效")
    try:
        host = _host(urlsplit(seed).hostname or "")
        scheme, _, _, _ = _url(seed, seed, host)
    except (TypeError, ValueError):
        raise DiscoveryError("资源站起始地址无效") from None
    if isinstance(source_or_seed_url, dict) and source_or_seed_url.get("host") not in (None, host):
        raise DiscoveryError("资源站地址与主机名不一致")
    path = "/" if page == 1 else "/page/" + str(page)
    return _render(scheme, host, path, urlencode({"s": query.strip()}))


def _ancestors(node):
    while node.parent is not None:
        node = node.parent
        yield node


def _search_tree(document, url, host):
    host = _host(host)
    _, _, path, query = _url(url, url, host)
    try:
        values = parse_qs(query, keep_blank_values=True, max_num_fields=2)
    except ValueError:
        raise DiscoveryError("搜索页面地址无效") from None
    if set(values) != {"s"} or len(values["s"]) != 1 or not values["s"][0].strip():
        raise DiscoveryError("不是明确的站内搜索页面")
    if path != "/" and not re.fullmatch(r"/page/[1-9]\d{0,5}", path):
        raise DiscoveryError("搜索分页地址无效")
    if not isinstance(document, str) or len(document) > 2 * 1024 * 1024:
        raise DiscoveryError("搜索页面超出大小限制", 413)
    parser = Parser()
    try:
        parser.feed(document)
    except (ValueError, RecursionError):
        raise DiscoveryError("搜索页面结构超出安全范围", 413) from None
    return parser.root, host


def parse_search_results(document, url, host):
    """Extract result cards only; [] means no recognized result markup.

    Cover URLs are observations, never fetched here. The caller must run the
    normal public-image fetch policy before caching them.
    """
    tree, host = _search_tree(document, url, host)
    body = next((n for n in tree.walk() if n.tag == "body"), None)
    if body is None:
        return []
    declared_search = body.has("search") or body.has("search-results")
    results = {}
    for article in tree.walk():
        if article.tag != "article" or UNRELATED_CATEGORIES.intersection(article.attrs.get("class", "").split()):
            continue
        ancestors = list(_ancestors(article))
        if not any(n.tag == "main" for n in ancestors):
            continue
        if any(n.tag in {"aside", "nav", "footer"} or
               any(x in n.attrs.get("class", "").split() for x in
                   ("related-posts-grid", "related-posts", "widget", "widget-area", "sidebar")) for n in ancestors):
            continue
        explicit_results = any(n.has("search-results") or n.attrs.get("id") == "search-results" for n in ancestors)
        if not declared_search and not explicit_results:
            continue
        if host in KNOWN_HOSTS and not any(n.has("posts-wrapper") for n in ancestors):
            continue
        categories = article.attrs.get("class", "").split()
        platforms = []
        for number in ("4", "5"):
            if any(c in {"category-ps" + number, "category-ps" + number + "game"} for c in categories):
                platforms.append("PS" + number)
        if "category-ps-vr" in categories or "category-psvr" in categories:
            platforms.append("PSVR")
        if host in KNOWN_HOSTS and not platforms:
            continue
        headings = [n for n in article.walk() if n.tag in {"h1", "h2", "h3"} and n.has("entry-title")]
        if len(headings) != 1:
            continue
        title = " ".join(headings[0].text().split())[:200]
        anchors = [n for n in headings[0].walk() if n.tag == "a" and n.attrs.get("href")]
        if len(anchors) != 1 or not title:
            continue
        if host not in KNOWN_HOSTS:
            try:
                resource = resource_link(urljoin(url, anchors[0].attrs["href"]), article.text()[:2000],
                                         allow_direct=download_anchor(anchors[0].text(), anchors[0].attrs))
            except ValueError:
                resource = None
            if resource:
                # The search result itself is the source. Never visit or crawl
                # an external share, binary file or magnet as an HTML article.
                results.setdefault(resource["share_url"], {"title": title, "url": url,
                    "platform": " / ".join(platforms) if platforms else "待识别",
                    "resource": resource, "cover_url": ""})
                continue
        try:
            scheme, _, target, target_query = _url(anchors[0].attrs["href"], url, host)
        except DiscoveryError:
            continue
        if target_query or BLOCKED_SEGMENTS.search(target) or target == "/":
            continue
        if host in KNOWN_HOSTS and not re.fullmatch(r"/\d+\.html", target):
            continue
        if re.search(r"\.(?:jpg|png|gif|webp|svg|pdf|zip|rar|7z|pkg|fpkg|torrent|exe)$", target, re.I):
            continue
        article_url = _render(scheme, host, target)
        if article_url in results:
            continue
        cover = ""
        for image in article.walk():
            if image.tag != "img":
                continue
            src = (image.attrs.get("data-src") or image.attrs.get("data-original")
                   or image.attrs.get("data-lazy-src") or image.attrs.get("src") or "")
            try:
                candidate = urljoin(url, src)
                cover_host = _host(urlsplit(candidate).hostname or "")
                cover_scheme, _, cover_path, cover_query = _url(candidate, url, cover_host)
                if cover_query or not re.search(r"\.(?:jpg|jpeg|png|webp|gif)$", cover_path, re.I):
                    continue
                cover = _render(cover_scheme, cover_host, cover_path)
                break
            except (DiscoveryError, ValueError):
                continue
        results[article_url] = {"title": title, "url": article_url,
                                "platform": " / ".join(platforms) if platforms else "待识别",
                                "cover_url": cover}
    return list(results.values())


def search_page_links(document, url, host):
    """Observed pagination for the exact search term; no numeric range guessing."""
    tree, host = _search_tree(document, url, host)
    expected = parse_qs(urlsplit(url).query)["s"][0]
    results = {}
    for node in tree.walk():
        if node.tag != "a" or not (node.has("page-numbers") or "next" in node.attrs.get("rel", "").split()):
            continue
        if not any(n.tag == "main" for n in _ancestors(node)):
            continue
        try:
            scheme, _, path, query = _url(node.attrs.get("href"), url, host)
            values = parse_qs(query, keep_blank_values=True, max_num_fields=2)
            if values != {"s": [expected]}:
                continue
            if path != "/" and not re.fullmatch(r"/page/[1-9]\d{0,5}", path):
                continue
            candidate = _render(scheme, host, path, urlencode({"s": expected}))
            if candidate != url:
                results[candidate] = None
        except (DiscoveryError, ValueError):
            continue
    return list(results)
