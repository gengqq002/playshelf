"""Bounded public resource discovery and local thumbnail cache.

Automatic scans never unlock downloads, follow share links, or download games.
Supported account sites keep authentication in a separate private session store.
Constructing ResourceSources is offline. The service scheduler runs new-site and recurring scans.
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
from urllib.parse import parse_qs, quote, unquote, unquote_to_bytes, urljoin, urlsplit, urlunsplit
import uuid
import warnings

from site_2468c_adapter import adapt_page as adapt_2468c_page
import qr_svg
from resource_links import PASSWORD_RE, download_anchor, resource_link, text_urls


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
            if kind in {"image", "qr"} and mime not in {"image/jpeg", "image/png", "image/webp", "image/gif"}:
                if kind != "qr" or mime != "image/svg+xml":
                    raise ResourceError("图片格式不支持", 415)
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
                if kind == "qr":
                    request_headers["Accept"] += ",image/svg+xml"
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


class PageParser(HTMLParser):
    def __init__(self, document=""):
        super().__init__(convert_charrefs=True)
        self.meta = {}
        self.links = []
        self.images = []
        self.fragments = []
        self.literal_urls = []
        self.length = 0
        self.stack = []
        self.h1 = []
        self.title = []
        self.anchor = None
        self.ignore = 0
        self.document = document
        self.svg_lines = None
        self.svg_depth = 0
        self.svg_image = None
        self.qr_containers = []

    def _document_offset(self):
        if self.svg_lines is None:
            self.svg_lines = [0] + [match.end() for match in re.finditer("\n", self.document)]
        line, column = self.getpos()
        return self.svg_lines[line - 1] + column

    def handle_starttag(self, tag, attrs):
        attr = dict(attrs)
        for key, value in attrs:
            if key.startswith("data-") and value and len(value) <= 8192 and value.startswith(("http://", "https://", "magnet:?")):
                self.literal_urls.append(value)
        if tag == "svg" and not self.ignore and self.document:
            if not self.svg_depth:
                self.svg_image = {"svg_start": self._document_offset(), "svg_position": self.getpos(),
                                  "position": self.length, "class": attr.get("class") or "",
                                  "alt": attr.get("aria-label") or "", "id": attr.get("id") or "",
                                  "qr_hint": bool(self.qr_containers)}
            self.svg_depth += 1
        if tag in {"script", "style", "noscript"}:
            self.ignore += 1
        if tag not in {"img", "meta", "link", "input", "br", "hr", "source", "wbr", "area", "base", "embed", "param"}:
            self.stack.append(tag)
            if tag in {"div", "figure", "section", "span", "picture"} and re.search(
                    r"qr(?:code|[-_ ]?code)?\b|二维码", " ".join(attr.get(k) or "" for k in ("class", "id", "aria-label")), re.I):
                self.qr_containers.append(len(self.stack))
        if tag == "meta":
            key = (attr.get("property") or attr.get("name") or "").lower()
            if key and key not in self.meta:
                self.meta[key] = attr.get("content", "")
        if tag == "a" and attr.get("href"):
            self.anchor = {"url": attr["href"], "position": self.length, "text": "",
                           "rel": attr.get("rel", ""), "class": attr.get("class", ""),
                           "download_attr": "download" in attr,
                           "in_navigation": any(t in self.stack for t in ("nav", "aside", "header", "footer"))}
            self.links.append(self.anchor)
        if tag == "img":
            src = attr.get("data-src") or attr.get("data-original") or attr.get("src") or ""
            if src:
                self.images.append({"url": src, "position": self.length, "alt": attr.get("alt", ""),
                                    "class": attr.get("class", ""), "id": attr.get("id", ""),
                                    "qr_hint": bool(self.qr_containers)})
        if tag in {"p", "div", "li", "br", "section", "h1", "h2", "h3"}:
            self._append("\n")

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if tag == "svg" and self.svg_depth:
            self.svg_depth -= 1
            if self.svg_depth == 0:
                image, self.svg_image = self.svg_image, None
                start, end = image.pop("svg_start"), self._document_offset()
                if 0 < end - start <= qr_svg.MAX_BYTES:
                    raw = (self.document[start:end] + "</svg>").encode("utf-8")
                    if len(raw) <= qr_svg.MAX_BYTES:
                        image["url"] = "data:image/svg+xml;base64," + base64.b64encode(raw).decode("ascii")
                        self.images.append(image)
        if tag == "a":
            self.anchor = None
        if tag in {"script", "style", "noscript"}:
            self.ignore = max(0, self.ignore - 1)
        if tag in self.stack:
            index = len(self.stack) - 1 - self.stack[::-1].index(tag)
            del self.stack[index:]
            while self.qr_containers and self.qr_containers[-1] > len(self.stack):
                self.qr_containers.pop()

    def _append(self, text):
        self.fragments.append(text)
        self.length += len(text)

    def handle_data(self, data):
        if self.ignore:
            if "script" in self.stack:
                raw = html.unescape(data).replace("\\/", "/").replace("\\u0026", "&")
                self.literal_urls.extend(target for target, _, _ in text_urls(raw))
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
    parser = PageParser(document)
    parser.feed(document)
    text = parser.text
    candidates = []
    positioned = []
    for link in parser.links:
        if link["url"].lstrip().startswith("#"):
            continue
        try:
            target = urljoin(url, link["url"])
        except ValueError:
            continue
        explicit = (not link["in_navigation"] and
                    (link["download_attr"] or download_anchor(link["text"], {})))
        if resource_link(target, allow_direct=explicit):
            positioned.append((link["position"], link["position"], target, bool(explicit)))
    for target, start, end in text_urls(text):
        if resource_link(target):
            positioned.append((start, end, target, False))
    positioned.sort()
    for index, (start, end, target, explicit) in enumerate(positioned):
        boundary = positioned[index + 1][0] if index + 1 < len(positioned) else len(text)
        candidates.append((target, text[start:min(end + 200, boundary)], explicit))
    # Some sites render QR codes from a data-* attribute or JSON literal. Read
    # their literal URL as data; never execute their JavaScript.
    candidates.extend((target, "", False) for target in parser.literal_urls)
    shares = {}
    for value, context, explicit in candidates:
        item = resource_link(value, context, allow_direct=explicit)
        if item:
            previous = shares.get(item["share_url"])
            if previous is None or (not previous["share_pwd"] and item["share_pwd"]):
                shares[item["share_url"]] = item
    if len(shares) == 1:
        passwords = set(PASSWORD_RE.findall(text))
        if len(passwords) == 1:
            item = next(iter(shares.values()))
            if item["provider"] in {"baidu", "quark", "115"} and not item["share_pwd"]:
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
    if data.removeprefix(b"\xef\xbb\xbf").lstrip().startswith(b"<"):
        try:
            data = qr_svg.rasterize(data)
        except FileNotFoundError as exc:
            raise ResourceError("SVG 二维码识别需要安装 librsvg2-bin", 415) from exc
        except ValueError as exc:
            raise ResourceError(str(exc), 415) from exc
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
                     "sync_mode", "sync_interval_hours", "full_interval_days"}
    ACTIVE = ("queued", "running", "paused")
    TERMINAL = ("completed", "partial", "failed", "cancelled", "interrupted")
    BATCH_PAGES = 10
    FRONTIER_SAFETY_LIMIT = 200000

    def __init__(self, data_dir, catalog_upsert=None, fetcher=None, qr_decoder=None, request_delay=0.3,
                 dabings_client=None):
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
            CREATE TABLE IF NOT EXISTS source_seen_pages(source_id TEXT NOT NULL,url TEXT NOT NULL,
                dirty INTEGER NOT NULL DEFAULT 0, content_hash TEXT, PRIMARY KEY(source_id,url)) WITHOUT ROWID;
            CREATE TABLE IF NOT EXISTS source_listing_hints(source_id TEXT NOT NULL,listing TEXT NOT NULL,
                url TEXT NOT NULL,hint TEXT NOT NULL, PRIMARY KEY(source_id,listing,url)) WITHOUT ROWID;
            CREATE TABLE IF NOT EXISTS source_api_queue(run_id TEXT NOT NULL,remote_id TEXT NOT NULL,
                body TEXT NOT NULL,state TEXT NOT NULL DEFAULT 'pending',
                PRIMARY KEY(run_id,remote_id)) WITHOUT ROWID;
        """)
        self.db.commit()
        self.catalog_upsert = catalog_upsert
        self.fetcher = fetcher or PublicFetcher()
        from site_dabings_adapter import DabingsClient
        self.dabings = dabings_client or DabingsClient(self.data_dir / "source-auth")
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
        self.resolution_lock = threading.RLock()
        self.closed = False
        # Crawls are read-only and checkpointed. Recover unfinished requests as
        # pending; explicit user pauses/cancellations remain untouched.
        with self.lock:
            self._migrate_schedules()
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

    def _migrate_schedules(self):
        for identity, body in self.db.execute("SELECT id,body FROM sources").fetchall():
            source = json.loads(body)
            if "initial_full_pending" in source:
                continue
            has_runs = self.db.execute("SELECT 1 FROM source_runs WHERE source_id=? LIMIT 1", (identity,)).fetchone()
            history = self.db.execute("SELECT body FROM source_runs WHERE source_id=? AND status='completed' ORDER BY rowid DESC",
                                      (identity,))
            completed = next((run for (body,) in history if (run := json.loads(body)).get("mode") == "full"), {})
            history.close()
            # Reuse the old durable frontier. Upgrading an actively used site
            # must not cause another full download of every detail page.
            self.db.execute("""INSERT OR IGNORE INTO source_seen_pages(source_id,url)
                SELECT r.source_id,f.url FROM source_runs r JOIN source_frontier f ON f.run_id=r.id
                WHERE r.source_id=? AND f.state='visited'""", (identity,))
            interval = 24 if source.get("sync_interval_hours") else 0
            source.update(sync_interval_hours=interval, full_interval_days=0, last_full_at=completed.get("finished_at"),
                          initial_full_pending=bool(interval and not has_runs), last_incremental_at=None, next_full_at=None)
            source["next_sync_at"] = self._next_sync(source)
            self.db.execute("UPDATE sources SET body=? WHERE id=?", (json.dumps(source, ensure_ascii=False), identity))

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
            with self.db:
                self.db.execute("INSERT OR REPLACE INTO source_runs VALUES (?,?,?,?)", (run["id"], run["source_id"], run["status"], json.dumps(run, ensure_ascii=False)))
                self._record_completed_scan(run)

    def _load_run(self, run_id):
        with self.lock:
            row = self.db.execute("SELECT body FROM source_runs WHERE id=?", (run_id,)).fetchone()
        if not row:
            raise ResourceError("采集记录不存在", 404)
        run = json.loads(row[0])
        counts = self._frontier_counts(run_id)
        if counts["pages_discovered"] and not run.get("api_catalog"):
            run.update(counts)
            with self.lock:
                run["items_found"] = run["items_saved"] = self.db.execute("SELECT COUNT(*) FROM source_run_items WHERE run_id=?", (run_id,)).fetchone()[0]
        return run

    def _frontier_counts(self, run_id):
        with self.lock:
            counts = dict(self.db.execute("SELECT state,COUNT(*) FROM source_frontier WHERE run_id=? GROUP BY state", (run_id,)).fetchall())
        return {"pages_discovered": sum(counts.values()),
                "pages_skipped": counts.get("skipped", 0),
                "pages_pending": counts.get("pending", 0) + counts.get("processing", 0),
                "pages_failed": counts.get("failed", 0), "pages_fetched": counts.get("visited", 0),
                "pages_attempted": counts.get("visited", 0) + counts.get("failed", 0)}

    def get_run(self, run_id):
        run = self._load_run(run_id)
        defaults = {"mode": "limited", "trigger": "manual", "phase": run["status"],
                    "pages_skipped": 0,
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
        source.setdefault("full_interval_days", 0)
        runs = self.list_runs(source_id, 1)
        source["last_run"] = runs[0] if runs else None
        return source

    def list_sources(self):
        with self.lock:
            rows = self.db.execute("SELECT id FROM sources ORDER BY rowid").fetchall()
        return [self.get_source(row[0]) for row in rows]

    @staticmethod
    def is_api_source(source):
        from site_dabings_adapter import supports_source
        return supports_source(source)

    def _account_source(self, source_id, *, enabled=False):
        source = self.get_source(source_id)
        if not self.is_api_source(source):
            raise ResourceError("该资源站不支持账号登录", 400)
        if enabled and not source["enabled"]:
            raise ResourceError("资源站已停用，请启用后再试", 409)
        return source

    def _site_call(self, method, *args, **kwargs):
        from site_dabings_adapter import DabingsError
        try:
            return getattr(self.dabings, method)(*args, **kwargs)
        except DabingsError as exc:
            error = ResourceError(str(exc), getattr(exc, "status", 502))
            error.code = getattr(exc, "code", "")
            error.status_code = error.status if error.status in {401, 403, 429} else None
            raise error from None

    def source_auth_status(self, source_id, check=False):
        self._account_source(source_id)
        if not isinstance(check, bool):
            raise ResourceError("授权检查选项无效")
        return self._site_call("auth_status", source_id, check=check)

    def source_captcha(self, source_id):
        self._account_source(source_id)
        return self._site_call("captcha", source_id)

    def login_source(self, source_id, data):
        self._account_source(source_id)
        if (not isinstance(data, dict)
                or set(data) - {"username", "password", "captcha_id", "captcha"}):
            raise ResourceError("登录字段无效")
        return self._site_call("login", source_id, data.get("username"), data.get("password"),
                               data.get("captcha_id"), data.get("captcha"))

    def clear_source_auth(self, source_id):
        self._account_source(source_id)
        return self._site_call("clear_auth", source_id)

    def _live_api_source(self, source):
        current = self._account_source(source["id"], enabled=True)
        if current["host"] != source["host"] or current["seed_urls"] != source["seed_urls"]:
            raise ResourceError("资源站配置已变更，请重新操作", 409)
        return current

    def api_source_metadata(self, source):
        """Read only the public metadata list; this must never resolve links."""
        self._live_api_source(source)
        rows = self._site_call("list_games", source)
        if not isinstance(rows, list) or len(rows) > 50000:
            raise ResourceError("资源站目录响应过大或格式无效", 502)
        result = {}
        for value in rows:
            row = self._api_metadata(value, source)
            result[row["remote_id"]] = row
        self._live_api_source(source)
        return list(result.values())

    def _api_metadata(self, value, source):
        """An allowlist keeps sessions, unlock data and arbitrary API fields out of caches."""
        if not isinstance(value, dict):
            raise ResourceError("资源站目录条目无效", 502)
        identity = value.get("remote_id")
        if not isinstance(identity, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,2048}", identity):
            raise ResourceError("资源站游戏标识无效", 502)
        output = {"remote_id": identity,
                  "source_url": canonical_url(value.get("source_url", source["seed_urls"][0]), source["host"])}
        for key, maximum, default in (("title", 300, "未命名资源"), ("platform", 40, "PS5"),
                                      ("description", 1200, ""), ("title_id", 40, ""),
                                      ("option_label", 500, ""), ("format_hint", 40, "unknown"),
                                      ("variant_label", 1000, "")):
            text = value.get(key, default)
            if not isinstance(text, str) or len(text) > maximum:
                raise ResourceError("资源站目录文字字段无效", 502)
            output[key] = text
        if not output["variant_label"]:
            output["variant_label"] = output["option_label"]
        covers = value.get("cover_urls", [value["cover_url"]] if value.get("cover_url") else [])
        if not isinstance(covers, list) or len(covers) > 5:
            raise ResourceError("资源站封面字段无效", 502)
        output["cover_urls"] = list(dict.fromkeys(canonical_url(url) for url in covers))
        return output

    @staticmethod
    def _api_item_id(source_id, remote_id, link=""):
        key = source_id + "\0dabings\0" + remote_id + ("\0" + link if link else "")
        return "source-" + hashlib.sha256(key.encode()).hexdigest()[:24]

    def _cached_api_item(self, source_id, remote_id):
        with self.lock:
            row = self.db.execute("SELECT body FROM source_items WHERE id=?",
                                  (self._api_item_id(source_id, remote_id),)).fetchone()
        return json.loads(row[0]) if row else None

    def _save_api_metadata(self, source, value, run=None, resolved_links=None):
        # Metadata refresh and explicit resolution can overlap. Hold the same
        # lock so a slow cover fetch cannot restore an obsolete locked record.
        with self.resolution_lock:
            return self._save_api_metadata_locked(source, value, run, resolved_links)

    def _save_api_metadata_locked(self, source, value, run=None, resolved_links=None):
        source = self._live_api_source(source)
        row = self._api_metadata(value, source)
        old = self._cached_api_item(source["id"], row["remote_id"]) or {}
        if resolved_links is None:
            resolved_links = old.get("source_resolved_links", [])
        links = []
        for raw in resolved_links:
            link = resource_link(raw.get("share_url"), password=raw.get("share_pwd"),
                                 allow_direct=raw.get("provider") == "direct")
            if link and link["share_url"] not in {x["share_url"] for x in links}:
                links.append(link)
        cover = self.cache_cover(row, run) if row["cover_urls"] else ""
        if not cover:
            cover = old.get("cover", "")
        base = {key: value for key, value in row.items() if key not in {"remote_id", "cover_urls"}}
        base.update(source_id=source["id"], source_name=source["name"], source_kind="dabings",
                    source_resolve_kind="dabings", source_remote_id=row["remote_id"],
                    source_resolve_required=not bool(links), file_verification_required=True,
                    format_evidence_scope="variant", title_id_scope="variant",
                    variant_title_id=row["title_id"], collected_at=now(), cover=cover)
        output = []
        for index, link in enumerate(links or [{"provider": "source", "share_url": "", "share_pwd": ""}]):
            item = {**base, **link, "id": self._api_item_id(source["id"], row["remote_id"],
                                                         link["share_url"] if index else "")}
            if index == 0 and links:
                item["source_resolved_links"] = links
            self._live_api_source(source)
            self._write("INSERT OR REPLACE INTO source_items VALUES (?,?,?)",
                        (item["id"], source["id"], json.dumps(item, ensure_ascii=False)))
            if self.catalog_upsert:
                self.catalog_upsert(dict(item))
            output.append(item)
        return output

    def import_api_result(self, source_id, metadata):
        source = self._account_source(source_id, enabled=True)
        return self._save_api_metadata(source, metadata)

    def resolve_source_item(self, source_id, remote_id, allow_unlock=False):
        # Two tabs must not consume a site's download allowance twice.
        with self.resolution_lock:
            return self._resolve_source_item(source_id, remote_id, allow_unlock)

    def _resolve_source_item(self, source_id, remote_id, allow_unlock=False):
        source = self._account_source(source_id, enabled=True)
        if not isinstance(allow_unlock, bool):
            raise ResourceError("获取下载链接选项无效")
        if not isinstance(remote_id, str):
            raise ResourceError("资源站游戏标识无效")
        item = self._cached_api_item(source_id, remote_id)
        if not item:
            raise ResourceError("资源站资源不存在，请先同步或添加资源", 404)
        metadata = {**item, "remote_id": remote_id, "cover_urls": []}
        links = item.get("source_resolved_links")
        if not links:
            result = self._site_call("resolve", source_id, remote_id, allow_unlock=allow_unlock)
            links = result.get("links") if isinstance(result, dict) else result
            if not isinstance(links, list) or not 1 <= len(links) <= 30:
                raise ResourceError("资源站未返回支持的下载链接", 422)
            for link in links:
                if not isinstance(link, dict) or not resource_link(
                    link.get("share_url"), password=link.get("share_pwd"),
                    allow_direct=link.get("provider") == "direct",
                ):
                    raise ResourceError("资源站返回的下载链接无效", 422)
        return {"items": self._save_api_metadata(source, metadata, resolved_links=links)}

    def _configuration(self, data, previous=None):
        if not isinstance(data, dict) or set(data) - self.CONFIG_FIELDS:
            raise ResourceError("资源站配置字段无效")
        config = {"name": "", "seed_urls": [], "enabled": True, "max_pages": 3, "max_depth": 1, "qr_enabled": True,
                  "sync_mode": "limited", "sync_interval_hours": 24, "full_interval_days": 0}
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
        if config["host"] == "dabings.cn" and not self.is_api_source(config):
            raise ResourceError("大饼资源站目前支持 https://dabings.cn/download/ps5 入口")
        checked_int(config["max_pages"], "采集页数", 1, 5000)
        checked_int(config["max_depth"], "链接深度", 0, 100)
        if not isinstance(config["sync_mode"], str) or config["sync_mode"] not in {"limited", "full"}:
            raise ResourceError("采集模式必须为 limited 或 full")
        if type(config["sync_interval_hours"]) is not int or config["sync_interval_hours"] not in (0, 24):
            raise ResourceError("增量同步周期必须为 0 或 24 小时")
        if type(config["full_interval_days"]) is not int or config["full_interval_days"] not in (0, 7, 14, 30):
            raise ResourceError("全量同步周期必须为 0、7、14 或 30 天")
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
                      "initial_full_pending": True, "last_full_at": None, "last_incremental_at": None,
                      "next_sync_at": self._next_sync(config), "next_full_at": self._next_full(config)}
            self._write("INSERT INTO sources VALUES (?,?)", (source["id"], json.dumps(source, ensure_ascii=False)))
        self.scheduler_wake.set()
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
            changed_full = any(config[k] != old.get(k) for k in ("enabled", "full_interval_days"))
            old.pop("last_run", None)
            source = {**old, **config, "updated_at": now(),
                      "next_sync_at": self._next_sync(config) if changed_schedule else old.get("next_sync_at"),
                      "next_full_at": self._next_full(config) if changed_full else old.get("next_full_at")}
            new_entries = set(config["seed_urls"]) - set(old["seed_urls"])
            with self.db:
                if config["host"] != old["host"]:
                    # History and imported catalog entries survive replacing a site.
                    self.db.execute("DELETE FROM source_seen_pages WHERE source_id=?", (source_id,))
                    self.db.execute("DELETE FROM source_listing_hints WHERE source_id=?", (source_id,))
                    source.update(initial_full_pending=True, last_full_at=None, last_incremental_at=None)
                    if self.is_api_source(old):
                        self.dabings.clear_auth(source_id)
                elif new_entries:
                    source["last_full_at"] = None
                    if config["enabled"] and config["sync_interval_hours"]:
                        source["next_sync_at"] = now()
                self.db.execute("UPDATE sources SET body=? WHERE id=?", (json.dumps(source, ensure_ascii=False), source_id))
        self.scheduler_wake.set()
        return self.get_source(source_id)

    def delete_source(self, source_id):
        with self.lock:
            source = self.get_source(source_id)
            self._assert_idle(source_id)
            with self.db:
                self.db.execute("DELETE FROM sources WHERE id=?", (source_id,))
                self.db.execute("DELETE FROM source_seen_pages WHERE source_id=?", (source_id,))
                self.db.execute("DELETE FROM source_listing_hints WHERE source_id=?", (source_id,))
            if self.is_api_source(source):
                self.dabings.clear_auth(source_id)
        return {"id": source_id, "deleted": True, "cache_retained": True}

    @staticmethod
    def _next_sync(source):
        hours = source.get("sync_interval_hours", 0)
        return (datetime.now(timezone.utc) + timedelta(hours=hours)).isoformat(timespec="seconds") if hours and source["enabled"] else None

    @staticmethod
    def _next_full(source):
        days = source.get("full_interval_days", 0)
        return (datetime.now(timezone.utc) + timedelta(days=days)).isoformat(timespec="seconds") if days and source["enabled"] else None

    def _seed_frontier(self, run_id, source):
        for url in source["seed_urls"]:
            self.db.execute("INSERT OR IGNORE INTO source_frontier(run_id,url,depth,priority,state) VALUES (?,?,0,0,'pending')", (run_id, url))

    def _prepare(self, source_id, trigger="manual", mode=None):
        with self.lock:
            source = self.get_source(source_id)
            if not source["enabled"]:
                raise ResourceError("资源站已停用", 409)
            self._assert_idle(source_id)
            if mode is None:
                mode = "full" if source["initial_full_pending"] else "incremental"
            if mode not in ("full", "incremental", "limited"):
                raise ResourceError("同步类型必须为 full、incremental 或 limited")
            run = {"id": uuid.uuid4().hex, "source_id": source_id, "status": "queued", "pages_fetched": 0,
                   "pages_attempted": 0, "items_found": 0, "items_saved": 0, "errors": [], "warnings": [],
                   "created_at": now(), "started_at": None, "finished_at": None, "bytes_fetched": 0}
            run.update(phase="queued", mode=mode, trigger=trigger, updated_at=now(),
                       current_url="", elapsed_seconds=0, active_since=None, incomplete=False, stop_reason="",
                       control_revision=0,
                       source_snapshot={k: v for k, v in source.items() if k != "last_run"})
            if self.is_api_source(source):
                run.update(api_catalog=True, api_list_ready=False, items_examined=0, items_unchanged=0,
                           resources_total=0, pages_discovered=1, pages_pending=1, pages_failed=0,
                           pages_skipped=0)
            with self.db:
                self._seed_frontier(run["id"], source)
                self.db.execute("INSERT INTO source_runs VALUES (?,?,?,?)",
                                (run["id"], source_id, run["status"], json.dumps(run, ensure_ascii=False)))
                if mode == "full":
                    source["initial_full_pending"] = False
                    source["next_full_at"] = self._next_full(source)
                if mode in ("full", "incremental"):
                    source["next_sync_at"] = self._next_sync(source)
                source.pop("last_run", None)
                self.db.execute("UPDATE sources SET body=? WHERE id=?", (json.dumps(source, ensure_ascii=False), source_id))
            return source, run

    def enqueue_sync(self, source_id, mode=None):
        source, run = self._prepare(source_id, mode=mode)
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

    def collect_source(self, source_id, mode=None):
        if mode is None:
            mode = self.get_source(source_id)["sync_mode"]
        source, run = self._prepare(source_id, mode=mode)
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
            for row in self.db.execute("SELECT body FROM sources").fetchall():
                source = json.loads(row[0])
                if not source["enabled"]:
                    continue
                if source["initial_full_pending"]:
                    mode, trigger = "full", "initial"
                elif source["next_full_at"] and source["next_full_at"] <= now():
                    mode, trigger = "full", "scheduled"
                elif source["next_sync_at"] and source["next_sync_at"] <= now():
                    mode, trigger = "incremental", "scheduled"
                else:
                    continue
                try:
                    self._prepare(source["id"], trigger=trigger, mode=mode)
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
            raise ResourceError("每次请选择 1–30 个资源入口")
        prepared = []
        for value in items:
            if not isinstance(value, dict):
                raise ResourceError("导入资源字段无效")
            source_url = canonical_url(value.get("source_url", ""), source["host"])
            share = resource_link(value.get("share_url"), password=value.get("share_pwd"),
                                  allow_direct=value.get("provider") == "direct")
            if not share:
                raise ResourceError("资源链接或提取码无效")
            identity = hashlib.sha256((source_id + "\0" + source_url + "\0" + share["share_url"]).encode()).hexdigest()[:24]
            item = {"id": "source-" + identity, "source_id": source_id, "source_name": source["name"],
                    "source_url": source_url, **share, "collected_at": now()}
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

    def _qr_shares(self, page, url, source, run, hinted_only=False):
        host = source["host"]
        selected = []
        for image in page["images"]:
            if image.get("qr_literal"):
                continue
            src = image["url"]
            inline = src[:11].lower().startswith("data:image/")
            label = " ".join(str(image.get(k, "")) for k in ("alt", "class", "id")).lower()
            if not inline:
                label += " " + src.lower()
            if any(x in label for x in ("avatar", "logo", "emoji")):
                continue
            hint = image.get("qr_hint") or any(x in label for x in ("qr", "二维码", "百度", "baidu", "夸克", "网盘"))
            if hinted_only and not hint:
                continue
            if "svg_position" in image and not hint and len(src) < 1000:
                continue  # Small unlabeled inline icons are common in page navigation.
            try:
                candidate = src if inline else canonical_url(urljoin(url, src), host)
            except ResourceError:
                continue
            priority = (0 if hint else 2) + (0 if inline else 1)
            selected.append((priority, candidate, image))
        seen = set()
        shares = []
        known = {item["share_url"] for item in page["shares"]}
        for _, candidate, image in sorted(selected, key=lambda x: x[0]):
            if candidate in seen:
                continue
            seen.add(candidate)
            if len(seen) > 4:
                break
            try:
                if candidate[:5].lower() == "data:":
                    header, sep, content = candidate.partition(",")
                    if not sep or len(content) > 3 * 1024 * 1024:
                        continue
                    if re.fullmatch(r"data:image/svg\+xml(?:;charset=(?:utf-8|us-ascii)|;utf8)?", header, re.I):
                        data = unquote_to_bytes(content)
                    elif re.fullmatch(r"data:image/(?:svg\+xml|png|jpeg|webp|gif)(?:;charset=(?:utf-8|us-ascii))?;base64", header, re.I):
                        data = base64.b64decode(re.sub(r"\s", "", content), validate=True)
                    else:
                        continue
                else:
                    data = self._fetch(candidate, "qr", run, host).body
                position = image["position"]
                context = image.get("qr_context") or page["text"][max(0, position - 80):position + 200]
                for value in self.qr_decoder(data):
                    share = resource_link(value, context)
                    if share and share["share_url"] not in known:
                        known.add(share["share_url"])
                        share.update(image.get("qr_variant", {}))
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
                if self.is_api_source(source):
                    self._collect_api_serial(source, run)
                else:
                    self._collect_serial(source, run)
        finally:
            if self.stop.is_set() and not self.worker:
                self._close_db()

    def _collect_api_serial(self, source, run):
        """Checkpoint public API metadata; a scan never spends an unlock allowance."""
        run = self._load_run(run["id"])
        if run["status"] not in {"queued", "running"}:
            return
        source = run.get("source_snapshot") or source
        run.update(api_catalog=True, status="running", phase="fetching", active_since=time.time(),
                   started_at=run.get("started_at") or now(), current_url=source["seed_urls"][0])
        self._save_run(run)
        try:
            self._live_api_source(source)
            if not run.get("api_list_ready"):
                if self.stop.wait(self.request_delay):
                    raise _CrawlControl()
                rows = self.api_source_metadata(source)
                with self.lock, self.db:
                    # A crash before api_list_ready was committed may leave an
                    # unclaimed snapshot. Replace it as one unit on retry.
                    self.db.execute("DELETE FROM source_api_queue WHERE run_id=?", (run["id"],))
                    for row in rows:
                        self.db.execute("INSERT OR IGNORE INTO source_api_queue VALUES (?,?,?,'pending')",
                                        (run["id"], row["remote_id"], json.dumps(row, ensure_ascii=False)))
                    self.db.execute("UPDATE source_frontier SET state='visited',error=NULL WHERE run_id=?", (run["id"],))
                run.update(api_list_ready=True, pages_discovered=1, pages_attempted=1, pages_fetched=1,
                           pages_pending=0, pages_failed=0, pages_skipped=0,
                           resources_total=len(rows), resources_pending=len(rows), phase="processing")
                self._save_run(run)
            with self.lock:
                pending = self.db.execute("SELECT remote_id,body FROM source_api_queue WHERE run_id=? AND state='pending' ORDER BY remote_id LIMIT ?",
                                          (run["id"], self.BATCH_PAGES)).fetchall()
            for remote_id, body in pending:
                if self.stop.is_set() or self._load_run(run["id"])["status"] in {"paused", "cancelled"}:
                    raise _CrawlControl()
                row = json.loads(body)
                key = "dabings:" + remote_id
                fingerprint = hashlib.sha256(json.dumps(row, ensure_ascii=False, sort_keys=True,
                                                         separators=(",", ":")).encode()).hexdigest()
                with self.lock:
                    previous = self.db.execute("SELECT content_hash FROM source_seen_pages WHERE source_id=? AND url=?",
                                               (source["id"], key)).fetchone()
                unchanged = run["mode"] == "incremental" and previous and previous[0] == fingerprint
                run.update(phase="processing", current_title=row["title"])
                if unchanged:
                    run["items_unchanged"] = run.get("items_unchanged", 0) + 1
                else:
                    items = self._save_api_metadata(source, row, run)
                    with self.lock, self.db:
                        for item in items:
                            self.db.execute("INSERT OR IGNORE INTO source_run_items VALUES (?,?)", (run["id"], item["id"]))
                        self.db.execute("INSERT OR REPLACE INTO source_seen_pages VALUES (?,?,0,?)",
                                        (source["id"], key, fingerprint))
                with self.lock, self.db:
                    self.db.execute("UPDATE source_api_queue SET state=? WHERE run_id=? AND remote_id=?",
                                    ("unchanged" if unchanged else "saved", run["id"], remote_id))
                    run["items_found"] = run["items_saved"] = self.db.execute(
                        "SELECT COUNT(*) FROM source_run_items WHERE run_id=?", (run["id"],)).fetchone()[0]
                    run["items_examined"] = self.db.execute(
                        "SELECT COUNT(*) FROM source_api_queue WHERE run_id=? AND state!='pending'", (run["id"],)).fetchone()[0]
                run["resources_pending"] = max(0, run["resources_total"] - run["items_examined"])
                self._save_run(run)
            if run["status"] == "running":
                if run.get("resources_pending", 0):
                    run.update(status="queued", phase="queued")
                else:
                    run.update(status="completed", phase="finished", incomplete=False, stop_reason="", current_title="")
        except _CrawlControl:
            if run["status"] == "running":
                run.update(status="queued", phase="queued")
        except Exception as exc:
            run.update(status="paused", phase="paused", incomplete=True,
                       stop_reason="资源站目录读取或入库失败，已保留进度；可恢复重试")
            error = {"url": source["seed_urls"][0], "message": message(exc)}
            if getattr(exc, "status_code", None):
                error["status_code"] = exc.status_code
            run["errors"] = (run.get("errors", []) + [error])[-100:]
        finally:
            if run.get("active_since"):
                run["elapsed_seconds"] = run.get("elapsed_seconds", 0) + max(0, time.time() - run["active_since"])
            run["active_since"] = None
            if run["status"] in self.TERMINAL:
                run["finished_at"] = now()
            self._save_run(run)

    def _queue_links(self, source, run, current_url, depth, links):
        """Queue new or changed articles; dated lists stop at known content."""
        from source_discovery import PAGINATION
        incremental = run["mode"] == "incremental"
        parsed = urlsplit(current_url)
        listing = parsed.path.rstrip("/") or "/"
        pagination = PAGINATION.fullmatch(listing)
        listing = (pagination["root"] or "/") if pagination else listing
        page_number = int(pagination["number"]) if pagination else 1
        articles = {}
        for link in links:
            if link["kind"] != "article":
                continue
            url = link["url"]
            visited = self.db.execute("SELECT dirty FROM source_seen_pages WHERE source_id=? AND url=?",
                                      (source["id"], url)).fetchone()
            hint = link.get("hint", "")
            if hint:
                key = (source["id"], listing, url)
                old = self.db.execute("SELECT hint FROM source_listing_hints WHERE source_id=? AND listing=? AND url=?", key).fetchone()
                if old and old[0] != hint and visited:
                    self.db.execute("UPDATE source_seen_pages SET dirty=1 WHERE source_id=? AND url=?", (source["id"], url))
                    visited = (1,)
                if not old or old[0] != hint:
                    self.db.execute("INSERT OR REPLACE INTO source_listing_hints VALUES (?,?,?,?)", (*key, hint))
            articles[url] = not visited or bool(visited[0])
        for link in links:
            try:
                url = canonical_url(link["url"], source["host"])
            except ResourceError:
                continue
            state = "pending"
            if incremental:
                if link["kind"] == "article" and not articles[url]:
                    state = "skipped"
                elif link["kind"] == "pagination":
                    next_page = PAGINATION.fullmatch(urlsplit(url).path.rstrip("/"))
                    if (not next_page or (next_page["root"] or "/") != listing
                            or int(next_page["number"]) != page_number + 1):
                        continue
                    if articles and not any(articles.values()) and self.db.execute(
                            "SELECT 1 FROM source_seen_pages WHERE source_id=? AND url=?", (source["id"], url)).fetchone():
                        continue
            self.db.execute("""INSERT INTO source_frontier(run_id,url,depth,priority,state) VALUES (?,?,?,?,?)
                ON CONFLICT(run_id,url) DO UPDATE SET state='pending'
                WHERE source_frontier.state='skipped' AND excluded.state='pending'""",
                            (run["id"], url, depth + 1, link["priority"], state))

    def _record_completed_scan(self, run):
        if run["status"] != "completed" or run.get("mode") not in ("full", "incremental") or not run.get("finished_at"):
            return
        row = self.db.execute("SELECT body FROM sources WHERE id=?", (run["source_id"],)).fetchone()
        if not row:
            return
        source = json.loads(row[0])
        if run["mode"] == "full":
            source["last_full_at"] = run["finished_at"]
            source["next_full_at"] = self._next_full(source)
        else:
            source["last_incremental_at"] = run["finished_at"]
        source["next_sync_at"] = self._next_sync(source)
        self.db.execute("UPDATE sources SET body=? WHERE id=?", (json.dumps(source, ensure_ascii=False), source["id"]))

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
        run.setdefault("mode", source.get("sync_mode", "limited"))
        full = run["mode"] in ("full", "incremental")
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
                    content = hashlib.sha256(response.body)
                    content.update(json.dumps([response.url, source["qr_enabled"], full]).encode())
                    fingerprint = content.hexdigest()
                    unchanged = False
                    if run["mode"] == "incremental":
                        with self.lock:
                            previous = self.db.execute("SELECT content_hash FROM source_seen_pages WHERE source_id=? AND url=?",
                                                       (source["id"], url)).fetchone()
                        unchanged = previous and previous[0] == fingerprint
                    from source_discovery import is_resource_article
                    if unchanged or (full and not is_resource_article(document, response.url, source["host"])):
                        page = {"shares": [], "images": [], "cover_urls": [], "text": ""}
                    else:
                        page = parse_page(document, response.url)
                    run["pages_fetched"] += 1
                    run["phase"] = "processing"
                    shares = list(page["shares"])
                    if source["qr_enabled"]:
                        shares += self._qr_shares(page, response.url, source, run, hinted_only=bool(shares))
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
                        run["warnings"].append("单页最多导入 30 个资源入口，其余未处理")
                        run["incomplete"] = True
                    from source_discovery import discover_links
                    links = discover_links(document, response.url, source["host"], full=full, include_hints=True)
                    with self.lock, self.db:
                        if full or depth < source["max_depth"]:
                            self._queue_links(source, run, response.url, depth, links)
                        elif links:
                            run["incomplete"] = True
                            run["stop_reason"] = "已达到配置的链接深度"
                        self.db.execute("UPDATE source_frontier SET state='visited',error=NULL WHERE run_id=? AND url=?", (run["id"], url))
                        self.db.execute("INSERT OR REPLACE INTO source_seen_pages(source_id,url,dirty,content_hash) VALUES (?,?,0,?)",
                                        (source["id"], url, fingerprint))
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
            if run["mode"] != "incremental" and run["status"] in self.TERMINAL and not run["items_found"] and run["pages_fetched"]:
                run["warnings"].append("公开页面及二维码中未找到支持的资源链接")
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
