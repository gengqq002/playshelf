"""Static public-page adapter for 2468c's article/download-card markup.

No networking, cookies, script execution, or downloads. Image URLs remain subject
to the caller's PublicFetcher checks. QR service query data is treated as text.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from html.parser import HTMLParser
import re
from urllib.parse import parse_qs, urljoin, urlsplit

from resource_links import download_anchor, resource_link, text_urls


VOID = {"img", "meta", "link", "input", "br", "hr", "source", "wbr", "area", "base", "embed", "param"}
IGNORED = {"script", "style", "noscript"}
BLOCK = {"p", "div", "li", "br", "section", "h1", "h2", "h3", "tr"}
TITLE_ID = re.compile(r"(?<![A-Za-z0-9])([A-Z]{4}\d{5})(?![A-Za-z0-9])", re.I)
DECLARED_TITLE_ID = re.compile(
    r"(?:游戏\s*(?:编号|ID)|Title[\s_-]*ID|标题[\s_-]*ID)\s*[:：=]?\s*([A-Z]{4}\d{5})(?![A-Za-z0-9])", re.I)


@dataclass
class Node:
    tag: str
    attrs: dict = field(default_factory=dict)
    children: list = field(default_factory=list)
    parent: object = None
    svg_position: tuple | None = None

    def has(self, name):
        return name in self.attrs.get("class", "").split()

    def walk(self):
        yield self
        for child in self.children:
            if isinstance(child, Node):
                yield from child.walk()

    def text(self):
        if self.tag in IGNORED:
            return ""
        result = "".join(c.text() if isinstance(c, Node) else c for c in self.children)
        return result + ("\n" if self.tag in BLOCK else "")


class Parser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = Node("document")
        self.stack = [self.root]
        self.count = 0

    def handle_starttag(self, tag, attrs):
        self.count += 1
        if self.count > 20000 or len(self.stack) > 128:
            raise ValueError("page structure exceeds bounds")
        node = Node(tag, {k: v or "" for k, v in attrs}, parent=self.stack[-1])
        if tag == "svg":
            node.svg_position = self.getpos()
        self.stack[-1].children.append(node)
        if tag not in VOID:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_endtag(self, tag):
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                del self.stack[index:]
                break

    def handle_data(self, text):
        if not any(n.tag in IGNORED for n in self.stack):
            self.stack[-1].children.append(text)


def clean(value, limit=300):
    return " ".join(value.split())[:limit]


def _qr_literal(src):
    """Known service only, exactly one literal data value; never fetch the URL."""
    try:
        parsed = urlsplit(src)
        if (parsed.scheme not in {"http", "https"} or parsed.hostname != "api.qrserver.com"
                or parsed.username or parsed.password or parsed.port not in (None, 80, 443)
                or parsed.path.rstrip("/") != "/v1/create-qr-code"):
            return None
        values = parse_qs(parsed.query, max_num_fields=20).get("data", [])
        return values[0] if len(values) == 1 and len(values[0]) <= 4096 else None
    except (ValueError, TypeError):
        return None


def _ancestor(node, class_name, stop):
    while node is not None:
        if node.has(class_name):
            return node
        if node is stop:
            break
        node = node.parent
    return None


def _image_url(node, base):
    src = (node.attrs.get("data-src") or node.attrs.get("data-original")
           or node.attrs.get("data-lazy-src") or node.attrs.get("src") or "")
    return urljoin(base, src) if src else ""


def _cover_url(value):
    try:
        parsed = urlsplit(value)
        return (parsed.scheme in {"http", "https"} and bool(parsed.hostname)
                and not parsed.username and not parsed.password
                and parsed.port in (None, 80, 443))
    except ValueError:
        return False


def _option_format(remark):
    """Classify explicit card labels only; a page-wide FPKG/ZSTD is not evidence.

    Merely mentioning an extraction tool is ambiguous. Keep unknown or mixed
    entries for actual file browsing, which remains the final format check.
    """
    token = r"(?<![A-Za-z0-9]){name}(?![A-Za-z0-9])"
    package = bool(re.search(token.format(name=r"(?:FPKG|PKG)"), remark, re.I))
    zstd = bool(re.search(token.format(name="ZSTD"), remark, re.I))
    if package:
        return "mixed" if zstd else "pkg"
    if re.search(r"(?:非|不是|并非|不含|不提供|不支持)\s*ZSTD", remark, re.I):
        return "unknown"
    explicit_zstd = bool(re.search(
        r"(?<![A-Za-z0-9])ZSTD\s*(?:格式|版本?|压缩(?:包|格式)?)"
        r"|(?:格式|版本?)\s*[:：=]\s*ZSTD(?![A-Za-z0-9])"
        r"|^\s*(?:备注\s*[:：])?\s*ZSTD\s*$", remark, re.I))
    return "zstd" if explicit_zstd else "unknown"


def adapt_page(document, url, page_dict):
    """Return a copied page dictionary. Foreign sites are unchanged.

    Existing links are retained for bounded crawling. Only a matching main
    article can produce resources. ``share_options`` and each share's optional
    ``option_label`` preserve legacy page notes. ``variant_labels`` retain each
    share's own card remarks without inheriting page-wide format/version lists.
    A URL is excluded only when every observed card explicitly offers ZSTD.
    """
    try:
        parsed_url = urlsplit(url)
    except ValueError:
        return page_dict
    if parsed_url.hostname not in {"2468c.com", "www.2468c.com"}:
        return page_dict
    output = dict(page_dict)
    output.update(shares=[], images=[], cover_urls=[], share_options=[], resource_page=False,
                  ignored_formats_count=0, unsupported_shares=[])
    match = re.fullmatch(r"/(\d+)\.html", parsed_url.path)
    if not match or not isinstance(document, str) or len(document) > 2 * 1024 * 1024:
        return output
    parser = Parser()
    try:
        parser.feed(document)
    except (ValueError, RecursionError):
        return output
    articles = [n for n in parser.root.walk() if n.tag == "article" and
                n.attrs.get("id") == "post-" + match[1] and n.has("article-content")]
    if len(articles) != 1:
        return output
    article = articles[0]
    bodies = [n for n in article.walk() if n.has("entry-content")]
    if len(bodies) != 1:
        return output
    body = bodies[0]
    text = body.text()
    positions, cursor = {}, [0]

    def measure(node):
        positions[id(node)] = cursor[0]
        if node.tag in IGNORED:
            return
        for child in node.children:
            if isinstance(child, Node):
                measure(child)
            else:
                cursor[0] += len(child)
        if node.tag in BLOCK:
            cursor[0] += 1

    measure(body)
    output.update(resource_page=True, text=text)
    headings = [n for n in article.walk() if n.tag == "h1" and n.has("entry-title")]
    if len(headings) == 1:
        output["title"] = clean(headings[0].text(), 200)
    meta = {n.attrs.get("property", n.attrs.get("name", "")).lower(): n.attrs.get("content", "")
            for n in parser.root.walk() if n.tag == "meta"}
    categories = " ".join(n.text() for n in article.walk()
                          if n.tag == "a" and "category" in n.attrs.get("rel", "").split())
    categories += " " + " ".join("PS" + version for version in ("4", "5")
                                  if any(c in {"category-ps" + version, "category-ps" + version + "game"}
                                         for c in article.attrs.get("class", "").split()))
    platform_text = " ".join((meta.get("keywords", ""), categories, text[:1500], output.get("title", "")))
    platforms = ["PS" + version for version in ("4", "5")
                 if re.search(r"(?<![A-Za-z0-9])(?:PS\s*|PlayStation\s*)" + version +
                              r"(?![A-Za-z0-9])", platform_text, re.I)]
    output["platform"] = " / ".join(platforms) if platforms else "待识别"
    body_title_ids = {value.upper() for value in TITLE_ID.findall(text)}
    declared_title_ids = {value.upper() for value in DECLARED_TITLE_ID.findall(text)}
    # A page can describe several regional packages. Its first identifier is
    # never proof that every separate download option has that identifier.
    page_title_id = next(iter(body_title_ids)) if len(body_title_ids) == 1 and body_title_ids == declared_title_ids else ""
    output["title_id"] = page_title_id
    output["title_id_scope"] = "page_unique" if page_title_id else "unknown"

    facts = []
    for key in ("游戏版本", "格式", "平台版本"):
        fact = re.search(re.escape(key) + r"\s*[:：]\s*([^\n]{1,140})", text)
        if fact:
            facts.append(key + "：" + clean(fact[1], 140))
    groups = [n for n in body.walk() if n.has("bdp-container")]
    labels = {}
    for group in groups:
        label = "；".join(clean(n.text(), 200) for n in group.walk()
                         if n.has("bdp-remark-badge") and _ancestor(n, "bdp-container", body) is group)
        labels[id(group)] = label[:250]
    details = list(dict.fromkeys(facts + [v for v in labels.values() if v]))
    # Preserve technical/download notes, not a copied narrative description.
    output["description"] = ("页面标注：" + "；".join(details))[:500] if details else clean(
        meta.get("description") or output.get("description", ""), 500)

    shares = {}
    format_evidence = {}
    variant_labels = {}
    variant_title_ids = {}
    contexts = {}

    def context_text(node):
        key = id(node)
        if key not in contexts:
            # Stop after 2000 characters instead of constructing an entire
            # subtree for every image/anchor in a long article.
            parts, remaining, stack = [], 2000, [node]
            while stack and remaining:
                item = stack.pop()
                if isinstance(item, str):
                    chunk = item[:remaining]
                    parts.append(chunk)
                    remaining -= len(chunk)
                elif item.tag not in IGNORED:
                    if item.tag in BLOCK:
                        stack.append("\n")
                    stack.extend(reversed(item.children))
            contexts[key] = "".join(parts)
        return contexts[key]

    def add(value, node, context, allow_direct=False):
        share = resource_link(value, context, allow_direct=allow_direct)
        if not share:
            return
        group = _ancestor(node, "bdp-container", body)
        raw_label = labels.get(id(group), "") if group else ""
        identity = share["share_url"]
        format_evidence.setdefault(identity, set()).add(_option_format(raw_label))
        # Keep empty labels as explicit unknown evidence. A second card for the
        # same URL must not inherit the first card's format or the whole page.
        per_url_labels = variant_labels.setdefault(identity, [])
        if raw_label not in per_url_labels:
            per_url_labels.append(raw_label)
        card = _ancestor(node, "bdp-card", body)
        local_text = raw_label
        if card is not None and _ancestor(card, "bdp-container", body) is group:
            local_text += " " + context_text(card)
        variant_title_ids.setdefault(identity, set()).update(value.upper() for value in TITLE_ID.findall(local_text))
        label = "；".join(dict.fromkeys([x for x in [*facts[:2], raw_label] if x]))[:300]
        if label:
            share["option_label"] = label
        old = shares.get(share["share_url"])
        if old:
            if old.get("share_pwd") and share["share_pwd"] and old["share_pwd"] != share["share_pwd"]:
                # Conflicting codes are shown as unknown rather than guessed.
                old["share_pwd"] = ""
                old["password_conflict"] = True
            elif not old.get("share_pwd") and not old.get("password_conflict"):
                old["share_pwd"] = share["share_pwd"]
            if label and label not in old.get("option_label", ""):
                old["option_label"] = clean(old.get("option_label", "") + "；" + label, 500)
        else:
            shares[share["share_url"]] = share

    images = []
    inline_svgs = {image["svg_position"]: image for image in page_dict.get("images", []) if "svg_position" in image}
    for node in body.walk():
        if node.tag not in {"a", "img", "svg"}:
            continue
        card = _ancestor(node, "bdp-card", body)
        context = context_text(card or node.parent or body)
        if node.tag == "a":
            href = node.attrs.get("href")
            if href and not href.startswith(("#", "?s=")):
                try:
                    target = urljoin(url, href)
                except ValueError:
                    continue
                add(target, node, context, download_anchor(node.text(), node.attrs))
        if node.tag in {"img", "svg"}:
            if node.tag == "svg":
                if node.svg_position not in inline_svgs:
                    continue
                image = dict(inline_svgs[node.svg_position])
            else:
                image = {"url": _image_url(node, url), "alt": node.attrs.get("alt", ""),
                         "class": node.attrs.get("class", ""), "id": node.attrs.get("id", "")}
            literal = _qr_literal(image["url"]) if node.tag == "img" else None
            if literal:
                add(literal, node, context)
                image["qr_literal"] = True
            group = _ancestor(node, "bdp-container", body)
            label = labels.get(id(group), "") if group else ""
            if group and _option_format(label) == "zstd":
                # Never let generic QR decoding re-import a filtered card.
                continue
            image["position"] = positions[id(node)]
            if card:
                image.update(qr_hint=True, qr_context=context)
                ids = set(value.upper() for value in TITLE_ID.findall(label + " " + context))
                variant_id = next(iter(ids)) if len(ids) == 1 else page_title_id if not ids else ""
                scope = "variant" if len(ids) == 1 else "page_unique" if variant_id else "unknown"
                image["qr_variant"] = {"variant_labels": [label], "variant_label": label,
                                       "variant_title_id": variant_id, "title_id_scope": scope,
                                       "format_hint": _option_format(label), "file_verification_required": True,
                                       "format_evidence_scope": "variant",
                                       "option_label": clean("；".join(x for x in [*facts[:2], label] if x), 300)}
            images.append(image)
    # Plain URL text inside the body is also public; ignore script source.
    for node in body.walk():
        for child in node.children:
            if isinstance(child, str):
                for target, _, _ in text_urls(child):
                    add(target, node, context_text(node))
    accepted, unsupported = [], []
    for share_url, share in shares.items():
        evidence = format_evidence[share_url]
        local_labels = variant_labels[share_url]
        local_ids = variant_title_ids[share_url]
        too_many_labels = len(local_labels) > 30
        if too_many_labels:
            # Do not truncate away a conflicting or unknown option and then
            # present the surviving subset as authoritative format evidence.
            local_labels = [""]
        if too_many_labels:
            scoped_title_id, title_id_scope = "", "unknown"
        elif len(local_ids) == 1:
            scoped_title_id, title_id_scope = next(iter(local_ids)), "variant"
        elif not local_ids and page_title_id:
            scoped_title_id, title_id_scope = page_title_id, "page_unique"
        else:
            scoped_title_id, title_id_scope = "", "unknown"
        share.update(variant_labels=local_labels, variant_label=clean("；".join(x for x in local_labels if x), 500),
                     variant_title_id=scoped_title_id, title_id_scope=title_id_scope,
                     format_evidence_scope="variant")
        if evidence == {"zstd"}:
            unsupported.append({**share, "option_label": share.get("option_label", ""),
                                "format_hint": "zstd", "reason": "下载卡片仅标注 ZSTD 格式"})
            continue
        if "mixed" in evidence or ({"pkg", "zstd"} <= evidence):
            format_hint = "mixed"
        elif "pkg" in evidence:
            format_hint = "pkg"
        else:
            format_hint = "unknown"
        share.update(format_hint=format_hint, file_verification_required=True)
        accepted.append(share)
    output["shares"] = accepted
    output["share_options"] = [dict(s) for s in accepted]
    output["unsupported_shares"] = unsupported
    output["ignored_formats_count"] = len(unsupported)
    output["images"] = images
    covers = [urljoin(url, meta[k]) for k in ("og:image", "twitter:image", "twitter:image:src") if meta.get(k)]
    for image in images:
        hint = " ".join(image.get(k, "") for k in ("alt", "class", "id", "url")).lower()
        if any(word in hint for word in ("qrserver", "qrcode", "qr-code", "二维码", "avatar", "logo", "emoji")):
            continue
        if _cover_url(image["url"]):
            covers.append(image["url"])
    output["cover_urls"] = list(dict.fromkeys(x for x in covers if _cover_url(x)))[:3]
    return output
