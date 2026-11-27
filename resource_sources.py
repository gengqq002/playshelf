"""Bounded public resource discovery and local thumbnail cache.

This module never logs into websites, follows share links, or downloads games.
Constructing ResourceSources is offline. Call enqueue_sync() explicitly to fetch.
catalog_upsert receives ordinary catalog dictionaries and may preserve local edits.
Pillow is used for safe thumbnail re-encoding; zxing-cpp is an optional QR decoder.
"""
from __future__ import annotations

import base64
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone, timedelta
import hashlib
import html
from html.parser import HTMLParser
import http.client
from http.cookies import SimpleCookie, CookieError
from email.utils import parsedate_to_datetime
import io
import ipaddress
import json
import os
from pathlib import Path
import queue
import re
import secrets
import socket
import sqlite3
import ssl
import threading
import time
from urllib.parse import parse_qs, quote, unquote, urljoin, urlsplit, urlunsplit
import uuid
import warnings

from site_2468c_adapter import adapt_page as adapt_2468c_page


class ResourceError(Exception):
    def __init__(self, message, status=400, status_code=None):
        super().__init__(message)
        self.status = status
        self.status_code = status_code


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def message(exc):
    # Public site URLs can still contain query secrets. Error bodies are never
    # returned and unexpected exception text is not exposed.
    value = str(exc) if isinstance(exc, ResourceError) else "采集发生内部错误"
    value = re.sub(r"https?://\S+", "[网址已省略]", value)
    return " ".join(value.split())[:300]


def checked_int(value, name, low, high):
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ResourceError(f"{name} 必须在 {low}–{high} 之间")
    return value


def public_ip(value):
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        raise ResourceError("资源站解析到了无效 IP", 502)
    if (not address.is_global or address.is_multicast or address.is_reserved
            or address.is_loopback or address.is_unspecified):
        raise ResourceError("禁止访问内网、回环、保留或非公网地址", 400)
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped:
            public_ip(str(address.ipv4_mapped))
        if address.sixtofour or address.teredo:
            raise ResourceError("不支持 IPv6 转换隧道地址", 400)
    return str(address)


def canonical_url(value, allowed_host=None):
    """Structural validation only. DNS is checked and pinned at fetch time."""
    if not isinstance(value, str) or not value or len(value) > 4096:
        raise ResourceError("资源站 URL 无效")
    if any(ord(c) < 32 or ord(c) == 127 for c in value) or "\\" in value:
        raise ResourceError("资源站 URL 包含不安全字符")
    try:
        parsed = urlsplit(value.strip())
        host = (parsed.hostname or "").encode("idna").decode("ascii").lower()
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        if (parsed.scheme not in {"http", "https"} or parsed.username or parsed.password
                or port != (443 if parsed.scheme == "https" else 80) or not host or "%" in host):
            raise ValueError()
    except (ValueError, UnicodeError):
        raise ResourceError("仅支持不含账号信息的标准 HTTP/HTTPS 公网页面")
    if allowed_host and host != allowed_host:
        raise ResourceError("页面或重定向超出了配置的同站范围")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        if ("." not in host or host.endswith((".local", ".localhost", ".internal", ".lan", ".home", ".invalid"))
                or any(not label or len(label) > 63 for label in host.split("."))
                or not re.fullmatch(r"[a-z0-9.-]+", host)):
            raise ResourceError("资源站必须使用有效的公网主机名")
    else:
        public_ip(host)
    netloc = "[" + host + "]" if ":" in host else host
    path = quote(unquote(parsed.path or "/"), safe="/%:@!$&'()*+,;=-._~")
    query = quote(parsed.query, safe="%=&;:+,/?@!$'()*-._~")
    return urlunsplit((parsed.scheme, netloc, path, query, ""))


def resolve_public(host, port, timeout=5):
    output = queue.Queue(maxsize=1)

    def resolve():
        try:
            output.put(socket.getaddrinfo(host, port, type=socket.SOCK_STREAM))
        except OSError:
            output.put(None)

    thread = threading.Thread(target=resolve, name="source-dns", daemon=True)
    thread.start()
    try:
        records = output.get(timeout=timeout)
    except queue.Empty:
        raise ResourceError("资源站 DNS 解析超时", 504)
    if not records:
        raise ResourceError("资源站域名暂时无法解析", 502)
    addresses = list(dict.fromkeys(record[4][0] for record in records))
    if len(addresses) > 256:
        raise ResourceError("资源站 DNS 响应异常", 502)
    # Reject mixed private/public responses as well, rather than choosing a
    # convenient public record and leaving a DNS rebinding opportunity.
    return [public_ip(address) for address in addresses]


@dataclass
class FetchResult:
    url: str
    body: bytes
    content_type: str
    status: int = 200
    headers: dict | None = None
    # Keep anonymous response cookies separate: dict conversion loses repeated
    # Set-Cookie fields. Never include their values in diagnostics or caches.
    set_cookies: tuple[str, ...] = field(default=(), repr=False)
    bytes_fetched: int | None = None


_SELF_RELOAD = re.compile(
    r'''\s*<html>\s*<meta\s+charset=["']utf-8["']\s*/>\s*<title>\s*</title>\s*'''
    r'''<div>\s*</div>\s*</html>\s*<script>\s*window\.location\.href\s*=\s*'''
    r'''(?P<quote>["'])(?P<target>[^"'\\\s<>]+)(?P=quote)\s*;\s*</script>\s*''', re.I)


def anonymous_retry_cookie(result, url, received_at=None):
    """Recognize one tiny, observed same-URL reload, never execute site script.

    Only cookies from this response can be sent, to this exact URL, once. The
    caller's fetch deadline bounds session/persistent cookies alike to seconds.
    """
    mime = result.content_type.split(";", 1)[0].strip().lower()
    if result.status != 403 or mime != "text/html" or not 0 < len(result.body) <= 2048:
        return ""
    try:
        match = _SELF_RELOAD.fullmatch(result.body.decode("utf-8"))
    except UnicodeError:
        return ""
    if not match or not result.set_cookies:
        return ""
    parsed = urlsplit(url)
    try:
        if canonical_url(urljoin(url, match["target"]), parsed.hostname) != url:
            return ""
    except ResourceError:
        return ""
    raw_cookies = result.set_cookies
    if len(raw_cookies) > 16 or sum(len(value) for value in raw_cookies) > 8192:
        return ""
    selected = {}
    timestamp = time.time()
    received_at = timestamp if received_at is None else received_at
    for raw in raw_cookies:
        if not raw or len(raw) > 4096 or any(ord(c) < 32 or ord(c) >= 127 for c in raw):
            return ""
        cookie = SimpleCookie()
        try:
            cookie.load(raw)
        except CookieError:
            return ""
        if len(cookie) != 1:
            return ""
        name, value = next(iter(cookie.items()))
        if (not re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]{1,128}", name)
                or not re.fullmatch(r"[\x21\x23-\x2b\x2d-\x3a\x3c-\x5b\x5d-\x7e]{0,2048}", value.value)):
            return ""
        domain = value["domain"].lower()
        if domain and domain.removeprefix(".") != parsed.hostname:
            continue
        path = value["path"] or (parsed.path.rsplit("/", 1)[0] or "/")
        if not path.startswith("/") or not (parsed.path == path or parsed.path.startswith(path if path.endswith("/") else path + "/")):
            continue
        if value["secure"] and parsed.scheme != "https":
            continue
        if name.startswith("__Secure-") and (not value["secure"] or parsed.scheme != "https"):
            continue
        if name.startswith("__Host-") and (not value["secure"] or parsed.scheme != "https" or domain or value["path"] != "/"):
            continue
        if value["max-age"]:
            if not re.fullmatch(r"-?\d{1,12}", value["max-age"]):
                continue
            if received_at + int(value["max-age"]) <= timestamp:
                selected.pop(name, None)
                continue
        elif value["expires"]:
            try:
                expires = parsedate_to_datetime(value["expires"])
                if expires.tzinfo is None or expires.timestamp() <= timestamp:
                    selected.pop(name, None)
                    continue
            except (ValueError, TypeError, OverflowError):
                continue
        selected[name] = name + "=" + value.value
    header = "; ".join(selected.values())
    return header if len(header) <= 4096 else ""


class PublicFetcher:
    def __init__(self, timeout=12, resolver=None, transport=None):
        self.timeout = timeout
        self.resolver = resolver or resolve_public
        self.transport = transport or self._request

    def fetch(self, url, *, kind="html", allowed_host=None, max_bytes=None):
        limit = max_bytes or (2 * 1024 * 1024 if kind == "html" else 4 * 1024 * 1024)
        current = canonical_url(url, allowed_host)
        deadline = time.monotonic() + self.timeout
        received = 0
        retried = False
        cookie_header = ""
        retry_response = None
        retry_received_at = None
        redirect_hops = 0
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ResourceError("资源站请求超时", 504)
            parsed = urlsplit(current)
            port = 443 if parsed.scheme == "https" else 80
            addresses = (self.resolver(parsed.hostname, port, timeout=min(5, remaining))
                         if self.resolver is resolve_public else self.resolver(parsed.hostname, port))
            if not addresses:
                raise ResourceError("资源站域名未返回公网地址", 502)
            addresses = list(dict.fromkeys(addresses))
            if len(addresses) > 256:
                raise ResourceError("资源站 DNS 响应异常", 502)
            # Validate the entire answer before limiting connection attempts:
            # a private address late in a large response still rejects it.
            addresses = [public_ip(address) for address in addresses]
            # Large CDN AAAA answer sets are legitimate. Prefer IPv4 for NAS
            # networks without reliable IPv6, while retaining the shared timeout
            # in _request and bounding the number of attempted connections.
            addresses.sort(key=lambda address: ipaddress.ip_address(address).version)
            addresses = addresses[:16]
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ResourceError("资源站请求超时", 504)
            if received >= limit:
                raise ResourceError("页面或图片超过大小限制", 413)
            # A cookie is used on only this exact URL retry. It is never retained
            # for redirects, other pages, images, future fetches, or on disk.
            if retry_response is not None:
                cookie_header = anonymous_retry_cookie(retry_response, current, retry_received_at)
                retry_response = None
                if not cookie_header:
                    error = ResourceError("站点临时匿名 Cookie 已失效，已停止且保留缓存", 502, 403)
                    error.bytes_fetched = received
                    raise error
            if cookie_header:
                result = self.transport(current, addresses, remaining, limit - received, kind, cookie_header)
            else:
                result = self.transport(current, addresses, remaining, limit - received, kind)
            cookie_header = ""
            received += result.bytes_fetched if result.bytes_fetched is not None else len(result.body)
            if received > limit:
                raise ResourceError("页面或图片超过大小限制", 413)
            if result.status in {301, 302, 303, 307, 308}:
                location = (result.headers or {}).get("location", "")
                if not location or redirect_hops == 3:
                    raise ResourceError("资源站重定向次数过多或缺少目标", 502)
                target = canonical_url(urljoin(current, location), allowed_host)
                if parsed.scheme == "https" and urlsplit(target).scheme != "https":
                    raise ResourceError("禁止从 HTTPS 降级跳转", 502)
                current = target
                redirect_hops += 1
                continue
            if kind == "html" and result.status == 403 and not retried:
                cookie_header = anonymous_retry_cookie(result, current)
                if cookie_header:
                    retried = True
                    retry_response = result
                    retry_received_at = time.time()
                    continue
            if result.status in {401, 403, 429}:
                error = ResourceError(f"站点返回 HTTP {result.status}；可能需要登录、验证或限制访问，已停止且保留缓存", 502, result.status)
                error.bytes_fetched = received
                raise error
            if result.status != 200:
                raise ResourceError(f"站点返回 HTTP {result.status}", 502, result.status)
            if len(result.body) > limit:
                raise ResourceError("页面或图片超过大小限制", 413)
            mime = result.content_type.split(";", 1)[0].strip().lower()
            if kind == "html" and mime not in {"text/html", "application/xhtml+xml"}:
                raise ResourceError("资源站响应不是 HTML 页面", 415)
            if kind == "image" and mime not in {"image/jpeg", "image/png", "image/webp", "image/gif"}:
                raise ResourceError("仅允许 JPEG、PNG、WebP、GIF 图片，拒绝 SVG 和其他内容", 415)
            return FetchResult(current, result.body, result.content_type, 200, result.headers, bytes_fetched=received)

    @staticmethod
    def _request(url, addresses, timeout, limit, kind, cookie_header=""):
        parsed = urlsplit(url)
        port = 443 if parsed.scheme == "https" else 80
        deadline = time.monotonic() + timeout
        last_error = None
        for address in addresses:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            connected = []

            def pinned_connection(ignored_destination, timeout=remaining, source_address=None, **kwargs):
                sock = socket.create_connection((address, port), timeout=timeout, source_address=source_address)
                connected.append(sock)
                return sock

            if parsed.scheme == "https":
                conn = http.client.HTTPSConnection(parsed.hostname, port, timeout=remaining, context=ssl.create_default_context())
            else:
                conn = http.client.HTTPConnection(parsed.hostname, port, timeout=remaining)
            # Only the already validated literal IP reaches the socket. TLS SNI
            # and certificate verification still use the original hostname.
            conn._create_connection = pinned_connection
            active = [None]

            def interrupt():
                sock = active[0] or conn.sock
                if sock:
                    try:
                        sock.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass

            timer = threading.Timer(remaining, interrupt)
            timer.daemon = True
            timer.start()
            try:
                path = parsed.path + ("?" + parsed.query if parsed.query else "")
                request_headers = {"User-Agent": "PS5NASStore/1.0 resource-indexer",
                             "Accept": "text/html,application/xhtml+xml" if kind == "html" else "image/png,image/jpeg,image/webp,image/gif",
                             "Accept-Encoding": "identity", "Connection": "close"}
                if cookie_header:
                    request_headers["Cookie"] = cookie_header
                conn.request("GET", path, headers=request_headers)
                active[0] = conn.sock
                response = conn.getresponse()
                raw_headers = response.getheaders()
                headers = {k.lower(): v for k, v in raw_headers if k.lower() != "set-cookie"}
                set_cookies = tuple(v for k, v in raw_headers if k.lower() == "set-cookie")
                retry_probe = response.status == 403 and kind == "html" and bool(set_cookies)
                if response.status != 200 and not retry_probe:
                    return FetchResult(url, b"", headers.get("content-type", ""), response.status, headers)
                read_limit = min(limit, 2048) if retry_probe else limit
                if headers.get("content-encoding", "identity").lower() not in {"identity", ""}:
                    raise ResourceError("站点忽略无压缩请求，已拒绝不受限解压", 415)
                try:
                    declared_length = int(headers.get("content-length", "0"))
                    if declared_length < 0:
                        raise ResourceError("站点内容长度无效", 502)
                    if declared_length > read_limit and retry_probe:
                        return FetchResult(url, b"", headers.get("content-type", ""), response.status, headers)
                    if declared_length > read_limit:
                        raise ResourceError("页面或图片超过大小限制", 413)
                except ValueError:
                    raise ResourceError("站点内容长度无效", 502)
                data = bytearray()
                while len(data) <= read_limit:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise ResourceError("页面或图片读取超时", 504)
                    if conn.sock:
                        conn.sock.settimeout(remaining)
                    block = response.read1(min(65536, read_limit + 1 - len(data)))
                    if not block:
                        break
                    data.extend(block)
                if len(data) > read_limit and retry_probe:
                    return FetchResult(url, b"", headers.get("content-type", ""), response.status, headers,
                                       bytes_fetched=len(data))
                if len(data) > read_limit:
                    raise ResourceError("页面或图片超过大小限制", 413)
                if time.monotonic() >= deadline:
                    raise ResourceError("页面或图片读取超时", 504)
                if declared_length and len(data) != declared_length:
                    raise ResourceError("页面或图片传输不完整，未采用截断内容", 502)
                return FetchResult(url, bytes(data), headers.get("content-type", ""), response.status, headers,
                                   set_cookies if retry_probe else (), len(data))
            except ResourceError:
                raise
            except (OSError, http.client.HTTPException) as exc:
                last_error = exc
            finally:
                timer.cancel()
                conn.close()
        raise ResourceError("无法连接资源站或请求超时", 502 if last_error else 504)


BAIDU_RE = re.compile(r"https?://pan\.baidu\.com/s/[A-Za-z0-9_-]{5,100}(?:\?[^\s\"'<>\\]*)?", re.I)
PASSWORD_RE = re.compile(r"(?:提取码|访问码|(?<!解压)(?<!压缩)密码)\s*[:：=]?\s*([A-Za-z0-9]{4})(?![A-Za-z0-9])", re.I)


def baidu_share(value, context=""):
    value = html.unescape(value).strip().rstrip("，。；）)]}")
    try:
        parsed = urlsplit(value)
        if (parsed.hostname != "pan.baidu.com" or parsed.username or parsed.password or parsed.port not in (None, 443, 80)
                or not re.fullmatch(r"/s/[A-Za-z0-9_-]{5,100}", parsed.path)):
            return None
    except ValueError:
        return None
    password = parse_qs(parsed.query).get("pwd", [""])[0]
    if not re.fullmatch(r"[A-Za-z0-9]{4}", password):
        found = PASSWORD_RE.search(context)
        password = found[1] if found else ""
    return {"share_url": "https://pan.baidu.com" + parsed.path, "share_pwd": password}


class PageParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.meta = {}
        self.links = []
        self.images = []
        self.fragments = []
        self.length = 0
        self.stack = []
        self.h1 = []
        self.title = []
        self.anchor = None
        self.ignore = 0

    def handle_starttag(self, tag, attrs):
        attr = dict(attrs)
        if tag in {"script", "style", "noscript"}:
            self.ignore += 1
        if tag not in {"img", "meta", "link", "input", "br", "hr", "source", "wbr", "area", "base", "embed", "param"}:
            self.stack.append(tag)
        if tag == "meta":
            key = (attr.get("property") or attr.get("name") or "").lower()
            if key and key not in self.meta:
                self.meta[key] = attr.get("content", "")
        if tag == "a" and attr.get("href"):
            self.anchor = {"url": attr["href"], "position": self.length, "text": "",
                           "rel": attr.get("rel", ""), "class": attr.get("class", "")}
            self.links.append(self.anchor)
        if tag == "img":
            src = attr.get("data-src") or attr.get("data-original") or attr.get("src") or ""
            if src:
                self.images.append({"url": src, "position": self.length, "alt": attr.get("alt", ""),
                                    "class": attr.get("class", ""), "id": attr.get("id", "")})
        if tag in {"p", "div", "li", "br", "section", "h1", "h2", "h3"}:
            self._append("\n")

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if tag == "a":
            self.anchor = None
        if tag in {"script", "style", "noscript"}:
            self.ignore = max(0, self.ignore - 1)
        if tag in self.stack:
            index = len(self.stack) - 1 - self.stack[::-1].index(tag)
            del self.stack[index:]

    def _append(self, text):
        self.fragments.append(text)
        self.length += len(text)

    def handle_data(self, data):
        if self.ignore:
            return
        self._append(data)
        if "h1" in self.stack:
            self.h1.append(data)
        if "title" in self.stack:
            self.title.append(data)
        if self.anchor is not None:
            self.anchor["text"] += data

    @property
    def text(self):
        return "".join(self.fragments)


def decode_html(result):
    match = re.search(r"charset\s*=\s*[\"']?([\w.-]+)", result.content_type, re.I)
    encoding = match[1] if match else "utf-8"
    if encoding.lower() not in {"utf-8", "utf8", "gbk", "gb2312", "gb18030", "big5", "iso-8859-1", "windows-1252"}:
        encoding = "utf-8"
    return result.body.decode(encoding, errors="replace")


def parse_page(document, url):
    parser = PageParser()
    parser.feed(document)
    text = parser.text
    candidates = []
    direct_links = [link for link in parser.links if "pan.baidu.com" in link["url"]]
    for index, link in enumerate(direct_links):
        start = link["position"]
        end = min(start + 200, direct_links[index + 1]["position"] if index + 1 < len(direct_links) else len(text))
        # A code following another share must not be assigned to this one.
        candidates.append((html.unescape(link["url"]), text[start:end]))
    text_links = list(BAIDU_RE.finditer(text))
    for index, match in enumerate(text_links):
        end = min(match.end() + 150, text_links[index + 1].start() if index + 1 < len(text_links) else len(text))
        candidates.append((match[0], text[match.start():end]))
    # Some sites render QR codes from a data-* attribute or JSON literal. Read
    # their literal URL as data; never execute their JavaScript.
    raw = html.unescape(document).replace("\\/", "/").replace("\\u0026", "&")
    for match in BAIDU_RE.finditer(raw):
        candidates.append((match[0], ""))
    shares = {}
    for value, context in candidates:
        item = baidu_share(value, context)
        if item:
            previous = shares.get(item["share_url"])
            if previous is None or (not previous["share_pwd"] and item["share_pwd"]):
                shares[item["share_url"]] = item
    if len(shares) == 1:
        passwords = set(PASSWORD_RE.findall(text))
        if len(passwords) == 1:
            item = next(iter(shares.values()))
            if not item["share_pwd"]:
                item["share_pwd"] = next(iter(passwords))
    title = " ".join(("".join(parser.h1) or parser.meta.get("og:title") or "".join(parser.title) or "未命名资源").split())[:200]
    description = " ".join((parser.meta.get("description") or parser.meta.get("og:description") or "").split())[:500]
    upper = (title + " " + description[:150]).upper()
    platforms = [p for p in ("PS4", "PS5") if re.search(p, upper)]
    platform = " / ".join(platforms) if platforms else "待识别"
    title_id = re.search(r"\b(?:CUSA|PPSA)\d{5}\b|\b[A-Z]{4}\d{5}\b", text)
    covers = []
    for key in ("og:image", "twitter:image", "twitter:image:src"):
        if parser.meta.get(key):
            covers.append(urljoin(url, parser.meta[key]))
    for image in parser.images:
        label = (image["class"] + " " + image["alt"] + " " + image["id"]).lower()
        if any(word in label for word in ("avatar", "logo", "emoji", "qrcode", "qr-code", "二维码")):
            continue
        if "wp-image" in label or "post-image" in label or "thumbnail" in label or title in image["alt"]:
            covers.append(urljoin(url, image["url"]))
    page = {"title": title, "description": description, "platform": platform,
            "title_id": title_id[0] if title_id else "", "shares": list(shares.values()),
            "cover_urls": list(dict.fromkeys(covers))[:3], "images": parser.images,
            "links": parser.links, "text": text}
    return adapt_2468c_page(document, url, page)


def crawl_links(page, base_url, host):
    result = []
    for link in page["links"]:
        try:
            url = canonical_url(urljoin(base_url, link["url"]), host)
        except ResourceError:
            continue
        parsed = urlsplit(url)
        lowered = parsed.path.lower()
        if any(part in lowered for part in ("wp-admin", "wp-login", "/login", "/logout", "/feed", "/comment", "/cart")):
            continue
        rel = link["rel"].lower().split()
        query = parse_qs(parsed.query)
        pagination = ("next" in rel or bool(re.search(r"/page/\d+/?$", lowered))
                      or any(k in query and all(re.fullmatch(r"\d+", v) for v in query[k]) for k in ("page", "paged")))
        article = bool(re.search(r"/(?:\d+\.html|archives/\d+|posts/[^/]+)/*$", lowered))
        if article or pagination:
            result.append((0 if article else 1, url))
    return list(dict.fromkeys(url for _, url in sorted(result, key=lambda x: x[0])))


def open_image(data, max_pixels=12_000_000):
    try:
        from PIL import Image
    except ImportError:
        raise ResourceError("封面缓存需要安装 Pillow；文字资源已保留", 503)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            image = Image.open(io.BytesIO(data), formats=["JPEG", "PNG", "WEBP", "GIF"])
            if image.width < 1 or image.height < 1 or image.width * image.height > max_pixels or max(image.size) > 10000:
                image.close()
                raise ResourceError("图片尺寸超过安全限制", 413)
            image.seek(0)
            image.load()
            return image
    except ResourceError:
        raise
    except Exception:
        raise ResourceError("图片无法安全解码，已跳过", 415)


def decode_qr(data):
    try:
        import zxingcpp
    except ImportError:
        raise ResourceError("二维码识别需要 zxing-cpp；未绕过登录或验证", 503)
    with open_image(data, max_pixels=5_000_000) as image:
        try:
            return [code.text for code in zxingcpp.read_barcodes(image, formats=zxingcpp.BarcodeFormat.QRCode)][:10]
        except Exception:
            raise ResourceError("二维码图片无法识别", 415)


class CoverCache:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        if self.directory.is_symlink():
            raise ResourceError("封面缓存目录不可为符号链接", 409)
        self.resolved = self.directory.resolve()

    def save(self, data):
        with open_image(data) as source:
            from PIL import Image
            source.thumbnail((480, 720), Image.Resampling.LANCZOS)
            image = Image.new("RGB", source.size, "#f4f4f4")
            if source.mode in {"RGBA", "LA"} or (source.mode == "P" and "transparency" in source.info):
                layer = source.convert("RGBA")
                image.paste(layer, mask=layer.getchannel("A"))
                layer.close()
            else:
                image.paste(source.convert("RGB"))
            output = io.BytesIO()
            image.save(output, format="JPEG", quality=82, optimize=True)
            image.close()
        content = output.getvalue()
        if len(content) > 512 * 1024:
            raise ResourceError("缩略图超出缓存大小限制", 413)
        digest = hashlib.sha256(content).hexdigest()
        filename = digest + ".jpg"
        path = self.directory / filename
        if path.exists() or path.is_symlink():
            if path.is_symlink() or not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                raise ResourceError("封面缓存文件身份不符，未覆盖", 409)
        else:
            temporary = self.directory / (".tmp-" + secrets.token_hex(12))
            try:
                with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
                    f.write(content)
                os.replace(temporary, path)
            finally:
                if temporary.exists():
                    temporary.unlink()
        return "/covers/" + filename

    def path(self, filename):
        if not re.fullmatch(r"[0-9a-f]{64}\.jpg", filename or ""):
            raise ResourceError("封面不存在", 404)
        path = self.directory / filename
        if path.is_symlink() or path.resolve().parent != self.resolved or not path.is_file() or path.stat().st_size > 512 * 1024:
            raise ResourceError("封面不存在", 404)
        return path

    def stats(self):
        sizes = [x.stat().st_size for x in self.directory.iterdir()
                 if re.fullmatch(r"[0-9a-f]{64}\.jpg", x.name) and x.is_file() and not x.is_symlink()]
        return {"files": len(sizes), "bytes": sum(sizes)}


class _CrawlControl(Exception):
    pass


class ResourceSources:
    CONFIG_FIELDS = {"name", "seed_urls", "enabled", "max_pages", "max_depth", "qr_enabled",
                     "sync_mode", "sync_interval_hours"}
    ACTIVE = ("queued", "running", "paused")
    TERMINAL = ("completed", "partial", "failed", "cancelled", "interrupted")
    BATCH_PAGES = 10
    FRONTIER_SAFETY_LIMIT = 200000

    def __init__(self, data_dir, catalog_upsert=None, fetcher=None, qr_decoder=None, request_delay=0.3):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.lock = threading.RLock()
        self.db = sqlite3.connect(self.data_dir / "resource-sources.sqlite3", check_same_thread=False, timeout=20)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS sources(id TEXT PRIMARY KEY, body TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS source_runs(id TEXT PRIMARY KEY, source_id TEXT NOT NULL, status TEXT NOT NULL, body TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS source_items(id TEXT PRIMARY KEY, source_id TEXT NOT NULL, body TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS source_frontier(
                run_id TEXT NOT NULL, url TEXT NOT NULL, depth INTEGER NOT NULL,
                priority INTEGER NOT NULL DEFAULT 20, state TEXT NOT NULL DEFAULT 'pending',
                error TEXT, PRIMARY KEY(run_id,url));
            CREATE INDEX IF NOT EXISTS source_frontier_pending ON source_frontier(run_id,state,priority);
            CREATE TABLE IF NOT EXISTS source_run_items(run_id TEXT NOT NULL,item_id TEXT NOT NULL,
                PRIMARY KEY(run_id,item_id));
            CREATE TABLE IF NOT EXISTS source_cover_urls(url_hash TEXT PRIMARY KEY,url TEXT NOT NULL,
                cover TEXT NOT NULL,fetched_at REAL NOT NULL);
        """)
        self.db.commit()
        self.catalog_upsert = catalog_upsert
        self.fetcher = fetcher or PublicFetcher()
        self.qr_decoder = qr_decoder or decode_qr
        self.cover_cache = CoverCache(self.data_dir / "covers")
        self.request_delay = request_delay
        self.work = queue.Queue()
        self.worker = None
        self.scheduler = None
        self.wake = threading.Event()
        self.scheduler_wake = threading.Event()
        self.stop = threading.Event()
        self.worker_lock = threading.Lock()
        self.collection_lock = threading.Lock()
        self.cover_lock = threading.Lock()
        self.closed = False
        # Crawls are read-only and checkpointed. Recover unfinished requests as
        # pending; explicit user pauses/cancellations remain untouched.
        with self.lock:
            self.db.execute("UPDATE source_frontier SET state='pending' WHERE state='processing'")
            for row in self.db.execute("SELECT body FROM source_runs WHERE status IN ('queued','running')").fetchall():
                run = json.loads(row[0])
                if not self.db.execute("SELECT 1 FROM source_frontier WHERE run_id=? LIMIT 1", (run["id"],)).fetchone():
                    source = self.get_source(run["source_id"])
                    self._seed_frontier(run["id"], source)
                    run.setdefault("source_snapshot", {k: v for k, v in source.items() if k != "last_run"})
                run.update(status="queued", phase="queued", active_since=None, finished_at=None)
                run.setdefault("warnings", []).append("服务重启，已从持久队列恢复；人工暂停的任务不会自动恢复")
                self._save_run(run, force=True)
            self.db.commit()

    def _write(self, sql, values):
        with self.lock, self.db:
            self.db.execute(sql, values)

    def _save_run(self, run, force=False):
        with self.lock:
            if not force:
                row = self.db.execute("SELECT body FROM source_runs WHERE id=?", (run["id"],)).fetchone()
                existing = json.loads(row[0]) if row else {}
                newer_control = existing.get("control_revision", 0) > run.get("control_revision", 0)
                if newer_control or existing.get("status") in {"paused", "cancelled"}:
                    for key in ("status", "phase", "stop_reason", "incomplete", "finished_at", "frontier_limit"):
                        if key in existing:
                            run[key] = existing[key]
                    run["control_revision"] = existing.get("control_revision", 0)
                    # A user may resume while the old worker is checkpointing
                    # the pause. Its stale local paused state must not undo the
                    # newer resume, or falsely complete a remaining frontier.
                    if newer_control and existing.get("status") == "queued" and run.get("active_since"):
                        run.update(status="running", phase="fetching")
            run["updated_at"] = now()
            self._write("INSERT OR REPLACE INTO source_runs VALUES (?,?,?,?)", (run["id"], run["source_id"], run["status"], json.dumps(run, ensure_ascii=False)))

    def _load_run(self, run_id):
        with self.lock:
            row = self.db.execute("SELECT body FROM source_runs WHERE id=?", (run_id,)).fetchone()
        if not row:
            raise ResourceError("采集记录不存在", 404)
        run = json.loads(row[0])
        counts = self._frontier_counts(run_id)
        if counts["pages_discovered"]:
            run.update(counts)
            with self.lock:
                run["items_found"] = run["items_saved"] = self.db.execute("SELECT COUNT(*) FROM source_run_items WHERE run_id=?", (run_id,)).fetchone()[0]
        return run

    def _frontier_counts(self, run_id):
        with self.lock:
            counts = dict(self.db.execute("SELECT state,COUNT(*) FROM source_frontier WHERE run_id=? GROUP BY state", (run_id,)).fetchall())
        return {"pages_discovered": sum(counts.values()),
                "pages_pending": counts.get("pending", 0) + counts.get("processing", 0),
                "pages_failed": counts.get("failed", 0), "pages_fetched": counts.get("visited", 0),
                "pages_attempted": counts.get("visited", 0) + counts.get("failed", 0)}

    def get_run(self, run_id):
        run = self._load_run(run_id)
        defaults = {"mode": "limited", "trigger": "manual", "phase": run["status"],
                    "pages_discovered": run.get("pages_attempted", 0), "pages_pending": 0,
                    "pages_failed": len(run.get("errors", [])), "current_url": "", "stop_reason": "",
                    "incomplete": run["status"] in {"partial", "failed", "interrupted", "cancelled", "paused"}}
        for key, value in defaults.items():
            run.setdefault(key, value)
        elapsed = run.get("elapsed_seconds", 0)
        if run.get("active_since") and run["status"] == "running":
            elapsed += max(0, time.time() - run["active_since"])
        run["elapsed_seconds"] = round(elapsed, 1)
        run.pop("active_since", None)
        run.pop("source_snapshot", None)
        return run

    def list_runs(self, source_id=None, limit=20):
        checked_int(limit, "记录条数", 1, 100)
        with self.lock:
            if source_id:
                rows = self.db.execute("SELECT body FROM source_runs WHERE source_id=? ORDER BY rowid DESC LIMIT ?", (source_id, limit)).fetchall()
            else:
                rows = self.db.execute("SELECT body FROM source_runs ORDER BY rowid DESC LIMIT ?", (limit,)).fetchall()
        return [self.get_run(json.loads(row[0])["id"]) for row in rows]

    def get_source(self, source_id):
        with self.lock:
            row = self.db.execute("SELECT body FROM sources WHERE id=?", (source_id,)).fetchone()
        if not row:
            raise ResourceError("资源站配置不存在", 404)
        source = json.loads(row[0])
        source.setdefault("sync_mode", "limited")
        source.setdefault("sync_interval_hours", 0)
        source.setdefault("next_sync_at", None)
        runs = self.list_runs(source_id, 1)
        source["last_run"] = runs[0] if runs else None
        return source

    def list_sources(self):
        with self.lock:
            rows = self.db.execute("SELECT id FROM sources ORDER BY rowid").fetchall()
        return [self.get_source(row[0]) for row in rows]

    def _configuration(self, data, previous=None):
        if not isinstance(data, dict) or set(data) - self.CONFIG_FIELDS:
            raise ResourceError("资源站配置字段无效")
        config = {"name": "", "seed_urls": [], "enabled": True, "max_pages": 3, "max_depth": 1, "qr_enabled": True,
                  "sync_mode": "limited", "sync_interval_hours": 0}
        if previous:
            config.update({k: previous[k] for k in self.CONFIG_FIELDS if k in previous})
        config.update(data)
        if not isinstance(config["name"], str) or not config["name"].strip() or len(config["name"]) > 120:
            raise ResourceError("资源站名称应为 1–120 字")
        config["name"] = config["name"].strip()
        if not isinstance(config["seed_urls"], list) or not 1 <= len(config["seed_urls"]) <= 5:
            raise ResourceError("请配置 1–5 个明确的起始页面")
        seeds = list(dict.fromkeys(canonical_url(x) for x in config["seed_urls"]))
        hosts = {urlsplit(x).hostname for x in seeds}
        if len(hosts) != 1:
            raise ResourceError("一个资源站的所有起始页面必须属于同一主机名")
        config["seed_urls"] = seeds
        config["host"] = hosts.pop()
        checked_int(config["max_pages"], "采集页数", 1, 5000)
        checked_int(config["max_depth"], "链接深度", 0, 100)
        if not isinstance(config["sync_mode"], str) or config["sync_mode"] not in {"limited", "full"}:
            raise ResourceError("采集模式必须为 limited 或 full")
        if isinstance(config["sync_interval_hours"], bool) or not isinstance(config["sync_interval_hours"], int) or config["sync_interval_hours"] not in (0, 1, 6, 12, 24):
            raise ResourceError("同步周期必须为 0、1、6、12、24 小时")
        if config["sync_mode"] == "limited" and len(seeds) > config["max_pages"]:
            raise ResourceError("采集页数不能小于起始页面数量")
        if not isinstance(config["enabled"], bool) or not isinstance(config["qr_enabled"], bool):
            raise ResourceError("启用和二维码选项必须为布尔值")
        return config

    def create_source(self, data):
        config = self._configuration(data)
        with self.lock:
            if self.db.execute("SELECT COUNT(*) FROM sources").fetchone()[0] >= 50:
                raise ResourceError("最多配置 50 个资源站", 409)
            source = {"id": uuid.uuid4().hex, **config, "created_at": now(), "updated_at": now(),
                      "next_sync_at": self._next_sync(config)}
            self._write("INSERT INTO sources VALUES (?,?)", (source["id"], json.dumps(source, ensure_ascii=False)))
        return self.get_source(source["id"])

    def _assert_idle(self, source_id):
        row = self.db.execute("SELECT id FROM source_runs WHERE source_id=? AND status IN ('queued','running','paused') LIMIT 1", (source_id,)).fetchone()
        if row:
            raise ResourceError("该资源站已有采集任务，请等待完成", 409)

    def update_source(self, source_id, data):
        with self.lock:
            self._assert_idle(source_id)
            old = self.get_source(source_id)
            config = self._configuration(data, old)
            changed_schedule = any(config[k] != old.get(k) for k in ("enabled", "sync_interval_hours"))
            source = {"id": source_id, **config, "created_at": old["created_at"], "updated_at": now(),
                      "next_sync_at": self._next_sync(config) if changed_schedule else old.get("next_sync_at")}
            self._write("UPDATE sources SET body=? WHERE id=?", (json.dumps(source, ensure_ascii=False), source_id))
        return self.get_source(source_id)

    def delete_source(self, source_id):
        with self.lock:
            self.get_source(source_id)
            self._assert_idle(source_id)
            self._write("DELETE FROM sources WHERE id=?", (source_id,))
        return {"id": source_id, "deleted": True, "cache_retained": True}

    @staticmethod
    def _next_sync(source):
        hours = source.get("sync_interval_hours", 0)
        return (datetime.now(timezone.utc) + timedelta(hours=hours)).isoformat(timespec="seconds") if hours and source["enabled"] else None

    def _seed_frontier(self, run_id, source):
        for url in source["seed_urls"]:
            self.db.execute("INSERT OR IGNORE INTO source_frontier(run_id,url,depth,priority,state) VALUES (?,?,0,0,'pending')", (run_id, url))

    def _prepare(self, source_id, trigger="manual"):
        with self.lock:
            source = self.get_source(source_id)
            if not source["enabled"]:
                raise ResourceError("资源站已停用", 409)
            self._assert_idle(source_id)
            run = {"id": uuid.uuid4().hex, "source_id": source_id, "status": "queued", "pages_fetched": 0,
                   "pages_attempted": 0, "items_found": 0, "items_saved": 0, "errors": [], "warnings": [],
                   "created_at": now(), "started_at": None, "finished_at": None, "bytes_fetched": 0}
            run.update(phase="queued", mode=source["sync_mode"], trigger=trigger,
                       current_url="", elapsed_seconds=0, active_since=None, incomplete=False, stop_reason="",
                       control_revision=0,
                       source_snapshot={k: v for k, v in source.items() if k != "last_run"})
            with self.db:
                self._seed_frontier(run["id"], source)
                self._save_run(run, force=True)
                source["next_sync_at"] = self._next_sync(source)
                source.pop("last_run", None)
                self.db.execute("UPDATE sources SET body=? WHERE id=?", (json.dumps(source, ensure_ascii=False), source_id))
            return source, run

    def enqueue_sync(self, source_id):
        source, run = self._prepare(source_id)
        self._start_worker()
        self.wake.set()
        return self.get_run(run["id"])

    def _start_worker(self):
        with self.worker_lock:
            if self.stop.is_set() or self.closed:
                raise ResourceError("采集服务已关闭", 503)
            if not self.worker or not self.worker.is_alive():
                self.worker = threading.Thread(target=self._worker, name="resource-sources", daemon=True)
                self.worker.start()

    def start(self):
        self._start_worker()
        with self.worker_lock:
            if not self.scheduler or not self.scheduler.is_alive():
                self.scheduler = threading.Thread(target=self._scheduler, name="resource-schedule", daemon=True)
                self.scheduler.start()
        self.wake.set()

    def collect_source(self, source_id):
        source, run = self._prepare(source_id)
        while not self.stop.is_set():
            self._collect(source, run)
            run = self._load_run(run["id"])
            if run["status"] != "queued":
                break
        return self.get_run(run["id"])

    def _worker(self):
        try:
            while not self.stop.is_set():
                with self.lock:
                    row = self.db.execute("SELECT body FROM source_runs WHERE status IN ('queued','running') ORDER BY rowid LIMIT 1").fetchone()
                if not row:
                    self.wake.wait(0.5)
                    self.wake.clear()
                    continue
                run = json.loads(row[0])
                source = run.get("source_snapshot") or self.get_source(run["source_id"])
                try:
                    self._collect(source, run)
                except Exception:
                    # Preserve a recoverable checkpoint instead of losing the
                    # queue or repeatedly spinning on an unexpected failure.
                    run.update(status="paused", phase="paused", incomplete=True, stop_reason="后台采集异常，任务已暂停；可恢复重试", active_since=None)
                    self._save_run(run)
        finally:
            if self.stop.is_set() and (not self.scheduler or not self.scheduler.is_alive()):
                self._close_db()

    def _schedule_due(self):
        with self.lock:
            for source in self.list_sources():
                due = source.get("next_sync_at")
                if not source["enabled"] or not source["sync_interval_hours"] or not due or due > now():
                    continue
                try:
                    self._prepare(source["id"], trigger="scheduled")
                except ResourceError as exc:
                    if exc.status != 409:
                        raise
                else:
                    self.wake.set()

    def _scheduler(self):
        try:
            while not self.stop.is_set():
                self._schedule_due()
                self.scheduler_wake.wait(15)
                self.scheduler_wake.clear()
        finally:
            if self.stop.is_set() and (not self.worker or not self.worker.is_alive()):
                self._close_db()

    def pause_run(self, run_id):
        with self.lock:
            run = self._load_run(run_id)
            if run["status"] not in self.ACTIVE:
                raise ResourceError("已结束的采集任务不能暂停", 409)
            run.update(status="paused", phase="paused", stop_reason="已手动暂停", incomplete=True)
            run["control_revision"] = run.get("control_revision", 0) + 1
            self._save_run(run, force=True)
        return self.get_run(run_id)

    def resume_run(self, run_id):
        with self.lock:
            run = self._load_run(run_id)
            if run["status"] != "paused":
                raise ResourceError("只有暂停的采集任务可以恢复", 409)
            run.update(status="queued", phase="queued", stop_reason="", incomplete=False, active_since=None)
            run["control_revision"] = run.get("control_revision", 0) + 1
            run["frontier_limit"] = self._frontier_counts(run_id)["pages_discovered"] + self.FRONTIER_SAFETY_LIMIT
            self.db.execute("UPDATE source_frontier SET state='pending' WHERE run_id=? AND state='processing'", (run_id,))
            for url, error in self.db.execute("SELECT url,error FROM source_frontier WHERE run_id=? AND state='failed'", (run_id,)).fetchall():
                if error and json.loads(error).get("status_code") in {401, 403, 429}:
                    self.db.execute("UPDATE source_frontier SET state='pending',error=NULL WHERE run_id=? AND url=?", (run_id, url))
            self._save_run(run, force=True)
        self._start_worker()
        self.wake.set()
        return self.get_run(run_id)

    def cancel_run(self, run_id):
        with self.lock:
            run = self._load_run(run_id)
            if run["status"] not in self.ACTIVE:
                raise ResourceError("采集任务已经结束", 409)
            run.update(status="cancelled", phase="cancelled", stop_reason="已取消采集，已导入资源及缓存保留", incomplete=True, finished_at=now())
            run["control_revision"] = run.get("control_revision", 0) + 1
            self._save_run(run, force=True)
        self.wake.set()
        return self.get_run(run_id)

    def _close_db(self):
        # Search/import may still be finishing a thumbnail even after the crawl
        # worker has stopped. Lock order matches cover_for_url: cover then DB.
        with self.cover_lock, self.lock:
            if not self.closed:
                self.db.close()
                self.closed = True

    def close(self):
        self.stop.set()
        self.wake.set()
        self.scheduler_wake.set()
        if self.scheduler:
            self.scheduler.join(timeout=2)
        if self.worker:
            self.worker.join(timeout=2)
        if (not self.worker or not self.worker.is_alive()) and (not self.scheduler or not self.scheduler.is_alive()) and not self.collection_lock.locked():
            self._close_db()

    def cache_stats(self):
        with self.lock:
            count = self.db.execute("SELECT COUNT(*) FROM source_items").fetchone()[0]
        covers = self.cover_cache.stats()
        return {"items": count, "covers": covers, "cache_bytes": covers["bytes"]}

    def cover_path(self, filename):
        return self.cover_cache.path(filename)

    def cached_items(self, source_id=None):
        with self.lock:
            if source_id:
                rows = self.db.execute("SELECT body FROM source_items WHERE source_id=?", (source_id,)).fetchall()
            else:
                rows = self.db.execute("SELECT body FROM source_items").fetchall()
        return [json.loads(row[0]) for row in rows]

    def save_imported_items(self, source_id, items):
        """Save explicit search/import results in the same cache as crawls.

        This performs no network requests. catalog_upsert is called once per
        returned item, outside the resource DB lock, and may preserve user edits.
        """
        source = self.get_source(source_id)
        if not isinstance(items, list) or not 1 <= len(items) <= 30:
            raise ResourceError("每次请选择 1–30 个百度资源")
        prepared = []
        for value in items:
            if not isinstance(value, dict):
                raise ResourceError("导入资源字段无效")
            source_url = canonical_url(value.get("source_url", ""), source["host"])
            share_url = value.get("share_url", "")
            share = baidu_share(share_url) if isinstance(share_url, str) else None
            if not share:
                raise ResourceError("仅可导入百度网盘分享")
            password = value.get("share_pwd", share["share_pwd"])
            if not isinstance(password, str) or (password and not re.fullmatch(r"[A-Za-z0-9]{4}", password)):
                raise ResourceError("百度提取码应为 4 位字母或数字")
            identity = hashlib.sha256((source_id + "\0" + source_url + "\0" + share["share_url"]).encode()).hexdigest()[:24]
            item = {"id": "source-" + identity, "source_id": source_id, "source_name": source["name"],
                    "source_url": source_url, **share, "share_pwd": password, "collected_at": now()}
            for key, maximum, default in (("title", 300, "未命名资源"), ("platform", 40, "待识别"),
                                           ("description", 1200, ""), ("title_id", 40, ""),
                                           ("option_label", 500, ""), ("format_hint", 40, "unknown")):
                text = value.get(key, default)
                if not isinstance(text, str) or len(text) > maximum:
                    raise ResourceError("导入资源文字字段过长或无效")
                item[key] = text
            for key, maximum in (("variant_label", 1000), ("variant_title_id", 40),
                                 ("title_id_scope", 40), ("format_evidence_scope", 40)):
                if key in value:
                    text = value[key]
                    if not isinstance(text, str) or len(text) > maximum:
                        raise ResourceError("资源版本字段过长或无效")
                    item[key] = text
            if "variant_labels" in value:
                labels = value["variant_labels"]
                if (not isinstance(labels, list) or len(labels) > 30
                        or any(not isinstance(x, str) or len(x) > 500 for x in labels)):
                    raise ResourceError("资源版本标注列表无效")
                item["variant_labels"] = labels
            if "variant_title_id" in item:
                item["title_id"] = item["variant_title_id"]
            item["file_verification_required"] = True
            cover = value.get("cover", "")
            if not isinstance(cover, str):
                raise ResourceError("导入封面字段无效")
            if cover:
                if not isinstance(cover, str) or not cover.startswith("/covers/"):
                    raise ResourceError("导入封面必须来自本地图片缓存")
                self.cover_cache.path(cover[len("/covers/"):])
            item["cover"] = cover
            prepared.append(item)
        output = []
        for item in prepared:
            with self.lock:
                old = self.db.execute("SELECT body FROM source_items WHERE id=?", (item["id"],)).fetchone()
                if old and not item["cover"]:
                    item["cover"] = json.loads(old[0]).get("cover", "")
                self._write("INSERT OR REPLACE INTO source_items VALUES (?,?,?)",
                            (item["id"], source_id, json.dumps(item, ensure_ascii=False)))
            if self.catalog_upsert:
                self.catalog_upsert(dict(item))
            output.append(item)
        return output

    def _fetch(self, url, kind, run, host=None):
        if self.stop.is_set():
            raise _CrawlControl()
        if run.get("id") and self._load_run(run["id"])["status"] in {"paused", "cancelled"}:
            raise _CrawlControl()
        if self.request_delay:
            self.stop.wait(self.request_delay)
        if self.stop.is_set():
            raise _CrawlControl()
        try:
            result = self.fetcher.fetch(url, kind=kind, allowed_host=host,
                                        max_bytes=2 * 1024 * 1024 if kind == "html" else 4 * 1024 * 1024)
        except ResourceError as exc:
            run["bytes_fetched"] += getattr(exc, "bytes_fetched", 0)
            raise
        run["bytes_fetched"] += result.bytes_fetched if result.bytes_fetched is not None else len(result.body)
        return result

    def _qr_shares(self, page, url, source, run):
        host = source["host"]
        selected = []
        for image in page["images"]:
            label = " ".join(str(image.get(k, "")) for k in ("alt", "class", "id", "url")).lower()
            if any(x in label for x in ("avatar", "logo", "emoji")):
                continue
            inline = image["url"].startswith("data:image/")
            hint = any(x in label for x in ("qr", "二维码", "百度", "baidu"))
            try:
                candidate = image["url"] if inline else canonical_url(urljoin(url, image["url"]), host)
            except ResourceError:
                continue
            selected.append((0 if inline else 1 if hint else 2, candidate, image["position"]))
        seen = set()
        shares = []
        for _, candidate, position in sorted(selected, key=lambda x: x[0]):
            if candidate in seen:
                continue
            seen.add(candidate)
            if len(seen) > 4:
                break
            try:
                if candidate.startswith("data:"):
                    match = re.fullmatch(r"data:image/(?:png|jpeg|webp|gif);base64,([A-Za-z0-9+/=\s]+)", candidate)
                    if not match or len(match[1]) > 3 * 1024 * 1024:
                        continue
                    data = base64.b64decode(re.sub(r"\s", "", match[1]), validate=True)
                else:
                    data = self._fetch(candidate, "image", run, host).body
                context = page["text"][max(0, position - 80):position + 200]
                for value in self.qr_decoder(data):
                    share = baidu_share(value, context)
                    if share:
                        shares.append(share)
            except _CrawlControl:
                raise
            except Exception as exc:
                warning = "二维码：" + message(exc)
                if warning not in run["warnings"]:
                    run["warnings"].append(warning)
                if isinstance(exc, ResourceError) and exc.status == 503:
                    break
        return shares

    def cover_for_url(self, url, run=None):
        """Thread-safe shared thumbnail URL cache; no cookies or credentials.

        Search/import workers may call this independently of the crawl worker.
        The public fetcher still checks every host, DNS answer and redirect.
        """
        url = canonical_url(url)
        run = run if run is not None else {"bytes_fetched": 0, "warnings": []}
        key = hashlib.sha256(url.encode()).hexdigest()
        with self.cover_lock:
            if self.stop.is_set() or self.closed:
                raise ResourceError("采集服务已关闭", 503)
            with self.lock:
                row = self.db.execute("SELECT cover,fetched_at FROM source_cover_urls WHERE url_hash=? AND url=?", (key, url)).fetchone()
            cached = ""
            if row:
                try:
                    self.cover_cache.path(row[0].rsplit("/", 1)[-1])
                    cached = row[0]
                    if 0 <= time.time() - row[1] < 86400:
                        return cached
                except ResourceError:
                    pass
            try:
                result = self._fetch(url, "image", run)
                cover = self.cover_cache.save(result.body)
            except _CrawlControl:
                raise
            except Exception:
                if cached:
                    run["warnings"].append("封面刷新失败，沿用已有缓存")
                    return cached
                raise
            self._write("INSERT OR REPLACE INTO source_cover_urls VALUES (?,?,?,?)", (key, url, cover, time.time()))
            return cover

    def cache_cover(self, page, run=None):
        return self._cover(page, run if run is not None else {"bytes_fetched": 0, "warnings": []})

    def _cover(self, page, run):
        for url in page["cover_urls"]:
            try:
                return self.cover_for_url(url, run)
            except _CrawlControl:
                raise
            except Exception as exc:
                warning = "封面：" + message(exc)
                if warning not in run["warnings"]:
                    run["warnings"].append(warning)
        return ""

    def _collect(self, source, run):
        try:
            with self.collection_lock:
                self._collect_serial(source, run)
        finally:
            if self.stop.is_set() and not self.worker:
                self._close_db()

    def _collect_serial(self, source, run):
        # Reload after taking collection_lock: pause/cancel may have happened
        # while this run was waiting for a previous batch.
        run = self._load_run(run["id"])
        if run["status"] not in {"queued", "running"}:
            return
        source = run.get("source_snapshot") or source
        run.update(status="running", phase="fetching", started_at=run.get("started_at") or now(),
                   active_since=time.time())
        self._save_run(run)
        full = source.get("sync_mode", "limited") == "full"
        batch_pages = 0
        try:
            while batch_pages < self.BATCH_PAGES and not self.stop.is_set():
                if self._load_run(run["id"])["status"] in {"paused", "cancelled"}:
                    break
                if self._frontier_counts(run["id"])["pages_pending"] == 0:
                    failed = self._frontier_counts(run["id"])["pages_failed"]
                    run["incomplete"] = bool(run.get("incomplete") or failed)
                    run.update(status=("partial" if run["pages_fetched"] else "failed") if failed else ("partial" if run.get("incomplete") else "completed"), phase="finished")
                    break
                if not full and run["pages_attempted"] >= source["max_pages"]:
                    run.update(status="partial", phase="finished", incomplete=True, stop_reason="已达到配置的页数上限")
                    run["warnings"].append("已达到配置的页数上限，未继续遍历")
                    break
                with self.lock, self.db:
                    row = self.db.execute("SELECT url,depth FROM source_frontier WHERE run_id=? AND state='pending' ORDER BY priority,rowid LIMIT 1", (run["id"],)).fetchone()
                    if row:
                        self.db.execute("UPDATE source_frontier SET state='processing' WHERE run_id=? AND url=?", (run["id"], row[0]))
                if not row:
                    # A previous exception can leave a claimed row behind. It
                    # must be retried, never mistaken for an exhausted queue.
                    self._write("UPDATE source_frontier SET state='pending' WHERE run_id=? AND state='processing'", (run["id"],))
                    continue
                url, depth = row
                run.update(current_url=url, phase="fetching")
                self._save_run(run)
                counters = {key: run[key] for key in ("pages_attempted", "pages_fetched", "items_found", "items_saved")}
                run["pages_attempted"] += 1
                try:
                    response = self._fetch(url, "html", run, source["host"])
                    document = decode_html(response)
                    page = parse_page(document, response.url)
                    if full:
                        from source_discovery import is_resource_article
                        if not is_resource_article(document, response.url, source["host"]):
                            page.update(shares=[], images=[], cover_urls=[])
                    run["pages_fetched"] += 1
                    run["phase"] = "processing"
                    shares = list(page["shares"])
                    if source["qr_enabled"] and not shares:
                        shares += self._qr_shares(page, response.url, source, run)
                    shares = list({x["share_url"]: x for x in shares}.values())
                    cover = self._cover(page, run) if shares else ""
                    for share in shares[:30]:
                        identity = hashlib.sha256((source["id"] + "\0" + response.url + "\0" + share["share_url"]).encode()).hexdigest()[:24]
                        item_id = "source-" + identity
                        with self.lock:
                            exists = self.db.execute("SELECT 1 FROM source_run_items WHERE run_id=? AND item_id=?", (run["id"], item_id)).fetchone()
                        if exists:
                            continue
                        item = {"id": item_id, "title": page["title"], "platform": page["platform"],
                                "description": page["description"], **share, "source_url": response.url,
                                "source_id": source["id"], "source_name": source["name"], "cover": cover,
                                "title_id": share.get("variant_title_id", page["title_id"]), "collected_at": now()}
                        with self.lock:
                            old = self.db.execute("SELECT body FROM source_items WHERE id=?", (item_id,)).fetchone()
                        if old and not item["cover"]:
                            item["cover"] = json.loads(old[0]).get("cover", "")
                        self._write("INSERT OR REPLACE INTO source_items VALUES (?,?,?)",
                                    (item_id, source["id"], json.dumps(item, ensure_ascii=False)))
                        if self.catalog_upsert:
                            self.catalog_upsert(dict(item))
                        self._write("INSERT OR IGNORE INTO source_run_items VALUES (?,?)", (run["id"], item_id))
                        run["items_found"] += 1
                        run["items_saved"] += 1
                    if len(shares) > 30:
                        run["warnings"].append("单页最多导入 30 个百度分享，其余未处理")
                        run["incomplete"] = True
                    from source_discovery import discover_links
                    links = discover_links(document, response.url, source["host"], full=full)
                    with self.lock, self.db:
                        if full or depth < source["max_depth"]:
                            for link in links:
                                try:
                                    next_url = canonical_url(link["url"], source["host"])
                                except ResourceError:
                                    continue
                                self.db.execute("INSERT OR IGNORE INTO source_frontier(run_id,url,depth,priority,state) VALUES (?,?,?,?,'pending')",
                                                (run["id"], next_url, depth + 1, link["priority"]))
                        elif links:
                            run["incomplete"] = True
                            run["stop_reason"] = "已达到配置的链接深度"
                        self.db.execute("UPDATE source_frontier SET state='visited',error=NULL WHERE run_id=? AND url=?", (run["id"], url))
                    if self._frontier_counts(run["id"])["pages_discovered"] >= run.get("frontier_limit", self.FRONTIER_SAFETY_LIMIT):
                        run.update(status="paused", phase="paused", incomplete=True, stop_reason="已达到队列安全阈值；所有已发现地址已保留，请检查站点后恢复")
                        break
                except _CrawlControl:
                    run.update(counters)
                    self._write("UPDATE source_frontier SET state='pending' WHERE run_id=? AND url=?", (run["id"], url))
                    break
                except Exception as exc:
                    error = {"url": url, "message": message(exc)}
                    if isinstance(exc, ResourceError) and exc.status_code:
                        error["status_code"] = exc.status_code
                    if len(run["errors"]) < 100:
                        run["errors"].append(error)
                    self._write("UPDATE source_frontier SET state='failed',error=? WHERE run_id=? AND url=?", (json.dumps(error, ensure_ascii=False), run["id"], url))
                    if isinstance(exc, ResourceError) and exc.status_code in {401, 403, 429}:
                        run.update(status="paused" if full else ("partial" if run["pages_fetched"] else "failed"),
                                   phase="paused" if full else "finished", incomplete=True,
                                   stop_reason=f"资源站返回 HTTP {exc.status_code}，已停止请求；请稍后检查站点再恢复")
                        break
                batch_pages += 1
                run["warnings"] = list(dict.fromkeys(run["warnings"]))[:30]
                self._save_run(run)
            if run["status"] == "running":
                # Rotate a completed batch to the tail without losing its
                # frontier. On shutdown queued is recovered automatically.
                run.update(status="queued", phase="queued")
            if run["status"] in self.TERMINAL and not run["items_found"] and run["pages_fetched"]:
                run["warnings"].append("公开 HTML/图片中未找到百度分享；登录、验证码或动态交互内容未绕过")
        except Exception as exc:
            run.update(status="paused", phase="paused", incomplete=True, stop_reason="采集异常，已保留队列；可恢复重试")
            run["errors"] = (run["errors"] + [{"url": "", "message": message(exc)}])[-100:]
        finally:
            self._write("UPDATE source_frontier SET state='pending' WHERE run_id=? AND state='processing'", (run["id"],))
            if run.get("active_since"):
                run["elapsed_seconds"] = run.get("elapsed_seconds", 0) + max(0, time.time() - run["active_since"])
            run["active_since"] = None
            if run["status"] in self.TERMINAL:
                run["finished_at"] = run.get("finished_at") or now()
            elif run["status"] == "queued":
                run["current_url"] = ""
            self._save_run(run)
