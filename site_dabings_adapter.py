"""Dabings' normal catalog/login/download workflow, with private per-source sessions.

Catalog synchronization is public and never unlocks downloads. Only an explicit
user action can call ``resolve(..., allow_unlock=True)`` and consume site quota.
Passwords and CAPTCHA answers are never persisted. Site sessions belong in the
application's private data volume, outside source configuration and run snapshots.
"""
import base64
from datetime import datetime, timezone
import http.client
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import ssl
import tempfile
import threading
import time
from urllib.parse import quote, urlencode, urljoin, urlsplit
import xml.etree.ElementTree as ET

from resource_links import resource_link


BASE_URL = "https://dabings.cn"
CATALOG_URL = BASE_URL + "/download/ps5"
_SOURCE_ID = re.compile(r"[a-zA-Z0-9_-]{1,80}\Z")
_NUB = re.compile(r"[a-zA-Z0-9_.-]{1,120}\Z")
_VARIANT_FIELDS = ("platform", "nub", "format", "version", "date")


class DabingsError(Exception):
    """Only fixed, safe messages; never include upstream bodies or token URLs."""
    def __init__(self, message, status=502, code="dabings_error"):
        super().__init__(message)
        self.status = status
        self.code = code


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def supports_source(source):
    if not isinstance(source, dict):
        return False
    seeds = source.get("seed_urls", [])
    if not isinstance(seeds, list) or not seeds:
        return False
    try:
        return all(isinstance(url, str) and (p := urlsplit(url)).scheme == "https"
                   and p.hostname == "dabings.cn" and p.port in (None, 443)
                   and p.username is None and p.password is None
                   and p.path.rstrip("/") == "/download/ps5" and not p.query and not p.fragment
                   for url in seeds)
    except ValueError:
        return False


def _text(value, limit=300):
    if not isinstance(value, (str, int, float)) or isinstance(value, bool):
        return ""
    return " ".join(str(value).split())[:limit]


def _variant(row):
    if not isinstance(row, dict):
        raise DabingsError("资源站资源标识无效", 400, "invalid_resource")
    data = {key: _text(row.get(key, ""), 200) for key in _VARIANT_FIELDS}
    data["platform"] = data["platform"].lower()
    if data["platform"] != "ps5" or not _NUB.fullmatch(data["nub"]):
        raise DabingsError("资源站资源标识无效", 400, "invalid_resource")
    return data


def _remote_id(row):
    data = json.dumps(_variant(row), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return base64.urlsafe_b64encode(data.encode()).decode().rstrip("=")


def _decode_remote_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,1800}", value):
        raise DabingsError("资源站资源标识无效", 400, "invalid_resource")
    try:
        data = json.loads(base64.urlsafe_b64decode(value + "=" * (-len(value) % 4)))
        result = _variant(data)
        if set(data) != set(_VARIANT_FIELDS) or _remote_id(result) != value:
            raise ValueError()
        return result
    except (ValueError, TypeError, UnicodeError):
        raise DabingsError("资源站资源标识无效", 400, "invalid_resource") from None


def _public_cover(row, cover_index=None):
    # Imported lazily because resource_sources imports this adapter.
    from resource_sources import canonical_url, ResourceError
    candidate = _text(row.get("cover"), 2000)
    if not candidate and isinstance(cover_index, dict):
        alternatives = row.get("altNubs", [])
        if isinstance(alternatives, str):
            alternatives = re.split(r"[,，\s]+", alternatives)
        alternatives = alternatives if isinstance(alternatives, list) else []
        for nub in [row["nub"], *alternatives[:30]]:
            path = cover_index.get(str(nub))
            if (isinstance(path, str) and len(path) <= 1000
                    and re.fullmatch(r"[A-Za-z0-9_./-]+\.(?:webp|png|jpe?g)", path, re.I)
                    and not path.startswith("/") and all(piece not in {".", "..", ""} for piece in path.split("/"))):
                candidate = "/images/PPSA/" + path
                break
    if not candidate:
        date = _text(row.get("date"))
        month = date[:7].replace("-", "/") + "/" if re.match(r"^\d{4}-\d{2}", date) else ""
        candidate = "/images/PPSA/" + month + quote(str(row["nub"]), safe="") + ".webp"
    try:
        return canonical_url(urljoin(BASE_URL, candidate))
    except ResourceError:
        return ""


def normalize_games(rows, cover_index=None):
    """Whitelist public metadata; never copy embedded download/session fields."""
    if not isinstance(rows, list) or len(rows) > 50000:
        raise DabingsError("资源站游戏列表响应格式无效", code="invalid_response")
    result, seen = [], set()
    for row in rows:
        if not isinstance(row, dict) or not _text(row.get("name")):
            continue
        try:
            variant = _variant(row)
        except DabingsError:
            continue
        identity = _remote_id(variant)
        if identity in seen:
            continue
        seen.add(identity)
        fmt = variant["format"].lower()
        format_hint = fmt if fmt in {"pkg", "fpkg"} else "unknown"
        nub = variant["nub"].upper()
        title_id = nub if re.fullmatch(r"PPSA\d{4,6}", nub) else ("PPSA" + nub if re.fullmatch(r"\d{4,6}", nub) else "")
        description = "；".join(value for value in (
            "格式：" + variant["format"] if variant["format"] else "",
            "版本：" + variant["version"] if variant["version"] else "",
            "更新：" + variant["date"] if variant["date"] else "",
            _text(row.get("language"), 80), _text(row.get("intro"), 600)) if value)
        cover = _public_cover(row, cover_index)
        result.append({"remote_id": identity, "title": _text(row["name"], 300), "platform": "PS5",
                       "title_id": title_id, "description": description, "source_url": CATALOG_URL,
                       "cover_url": cover, "cover_urls": [cover] if cover else [],
                       "format_hint": format_hint, "version": variant["version"], "date": variant["date"],
                       "option_label": " / ".join(x for x in (variant["format"], variant["version"], variant["date"]) if x),
                       "source_resolve_required": True, "source_resolve_kind": "dabings", "share_url": ""})
    return result


class DabingsClient:
    """Injected transport: callable(method, url, *, headers, body, timeout, max_bytes)

    Returns ``(http_status, headers_dict, response_bytes)``. Production transport
    pins validated public addresses, verifies TLS for dabings.cn, and never follows
    redirects. Request bodies/headers are intentionally never logged.
    """
    def __init__(self, private_dir, transport=None, resolver=None, timeout=15):
        self.private_dir = Path(private_dir)
        self.transport = transport or self._transport
        self.resolver = resolver
        self.timeout = timeout
        self.lock = threading.RLock()
        self._cover_index = {}
        self._cover_index_at = 0

    def _path(self, source_id):
        if not isinstance(source_id, str) or not _SOURCE_ID.fullmatch(source_id):
            raise DabingsError("资源站标识无效", 400, "invalid_source")
        if self.private_dir.is_symlink() or (hasattr(self.private_dir, "is_junction") and self.private_dir.is_junction()):
            raise DabingsError("资源站私有授权目录无效", 500, "session_storage_error")
        path = self.private_dir / (source_id + ".json")
        if path.is_symlink():
            raise DabingsError("资源站私有授权文件无效", 500, "session_storage_error")
        return path

    def _load(self, source_id):
        path = self._path(source_id)
        try:
            if not path.exists():
                return None
            if not path.is_file() or path.stat().st_size > 32768:
                raise ValueError()
            os.chmod(path, 0o600)
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or not self._valid_token(data.get("token")):
                raise ValueError()
            return data
        except (OSError, ValueError, TypeError):
            raise DabingsError("资源站私有授权文件不可读取，请重新登录", 500, "session_storage_error") from None

    def _save(self, source_id, session):
        path = self._path(source_id)
        temporary = None
        try:
            self.private_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            os.chmod(self.private_dir, 0o700)
            fd, temporary = tempfile.mkstemp(prefix=".session-", dir=self.private_dir)
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                os.chmod(temporary, 0o600)
                json.dump(session, stream, ensure_ascii=False)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
            os.chmod(path, 0o600)
        except OSError:
            raise DabingsError("资源站私有授权文件无法保存", 500, "session_storage_error") from None
        finally:
            if temporary and os.path.exists(temporary):
                os.unlink(temporary)

    @staticmethod
    def _valid_token(token):
        return isinstance(token, str) and 1 <= len(token) <= 16384 and bool(re.fullmatch(r"[A-Za-z0-9._~+/-]+=*", token))

    def _json(self, path, *, method="GET", token=None, payload=None, max_bytes=8 * 1024 * 1024):
        if ((not path.startswith("/api/") and path != "/images/PPSA/index.json")
                or "#" in path or "\\" in path or any(ord(c) < 32 for c in path)):
            raise DabingsError("资源站请求地址无效", 400)
        if path == "/images/PPSA/index.json" and (token or method != "GET" or payload is not None):
            raise DabingsError("资源站封面索引只允许匿名读取", 400)
        headers = {"Accept": "application/json", "Accept-Encoding": "identity",
                   "User-Agent": "PlayShelf/1.0", "Referer": CATALOG_URL, "Origin": BASE_URL,
                   "Connection": "close"}
        if token:
            if not self._valid_token(token):
                raise DabingsError("资源站登录已失效，请重新登录", 401, "authorization_required")
            headers["Authorization"] = "Bearer " + token
        body = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
        try:
            status, response_headers, data = self.transport(method, BASE_URL + path, headers=headers, body=body,
                                                          timeout=self.timeout, max_bytes=max_bytes)
        except DabingsError:
            raise
        except Exception:
            raise DabingsError("资源站连接失败，请稍后重试", 502, "connection_failed") from None
        if status in {301, 302, 303, 307, 308}:
            raise DabingsError("资源站接口发生重定向，已停止请求", 502, "redirect_refused")
        if status == 401:
            raise DabingsError("资源站登录已失效，请重新登录", 401, "authorization_required")
        if status == 403:
            raise DabingsError("资源站拒绝访问，请检查登录状态或站点限制", 403, "access_denied")
        if status == 429:
            raise DabingsError("资源站请求过于频繁，请稍后再试", 429, "rate_limited")
        if not 200 <= status < 300:
            raise DabingsError("资源站接口请求失败，请稍后重试", 502, "request_failed")
        if not isinstance(data, bytes) or len(data) > max_bytes:
            raise DabingsError("资源站响应超过大小限制", 502, "invalid_response")
        response_headers = {str(k).lower(): v for k, v in response_headers.items()}
        if response_headers.get("content-type", "").split(";", 1)[0].lower() != "application/json":
            raise DabingsError("资源站接口未返回 JSON", 502, "invalid_response")
        try:
            return json.loads(data)
        except (UnicodeError, ValueError):
            raise DabingsError("资源站接口响应格式无效", 502, "invalid_response") from None

    def captcha(self, source_id):
        self._path(source_id)
        data = self._json("/api/users/captcha", max_bytes=256 * 1024)
        if not isinstance(data, dict) or not re.fullmatch(r"[A-Za-z0-9_-]{1,200}", str(data.get("id", ""))):
            raise DabingsError("资源站验证码响应无效", code="invalid_response")
        svg = data.get("svg")
        if not isinstance(svg, str) or "<!" in svg:
            raise DabingsError("资源站验证码图片格式无效", code="invalid_response")
        try:
            root = ET.fromstring(svg)
            tags = {"svg", "g", "path", "rect", "circle", "ellipse", "line", "polyline", "polygon", "text", "tspan",
                    "defs", "linearGradient", "stop"}
            attrs = {"width", "height", "viewBox", "fill", "stroke", "stroke-width", "d", "x", "y", "x1", "x2",
                     "y1", "y2", "rx", "ry", "r", "cx", "cy", "points", "opacity", "fill-opacity", "stroke-opacity",
                     "transform", "font-size", "font-family", "font-weight", "text-anchor",
                     "id", "offset", "stop-color", "stop-opacity"}
            if root.tag.rsplit("}", 1)[-1] != "svg":
                raise ValueError()
            ids, local_references = set(), set()
            for element in root.iter():
                if element.tag.rsplit("}", 1)[-1] not in tags:
                    raise ValueError()
                for key, value in element.attrib.items():
                    if key not in attrs or re.search(r"[<>]", value):
                        raise ValueError()
                    if key == "id":
                        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.:-]{0,127}", value) or value in ids:
                            raise ValueError()
                        ids.add(value)
                    if re.search(r"url\s*\(", value, re.I):
                        reference = re.fullmatch(r"url\(\s*(['\"]?)#([A-Za-z_][A-Za-z0-9_.:-]{0,127})\1\s*\)", value)
                        if key not in {"fill", "stroke"} or not reference:
                            raise ValueError()
                        local_references.add(reference[2])
            if not local_references.issubset(ids):
                raise ValueError()
            safe_svg = ET.tostring(root, encoding="utf-8")
        except (ValueError, ET.ParseError):
            raise DabingsError("资源站验证码图片包含不支持的内容", code="invalid_response") from None
        # Rendering only: the answer is always supplied by the human user.
        return {"id": data["id"], "captcha_id": data["id"],
                "image_data_url": "data:image/svg+xml;base64," + base64.b64encode(safe_svg).decode()}

    def login(self, source_id, username, password, captcha_id, captcha):
        self._path(source_id)
        if (not isinstance(username, str) or not 1 <= len(username.strip()) <= 200
                or not isinstance(password, str) or not 1 <= len(password) <= 1024
                or not isinstance(captcha_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,200}", captcha_id)
                or not isinstance(captcha, str) or not re.fullmatch(r"[A-Za-z0-9]{4}", captcha.strip())):
            raise DabingsError("请填写账号、密码和人工识别的四位验证码", 400, "invalid_login")
        data = self._json("/api/users/login", method="POST", payload={"username": username.strip(), "password": password,
                        "captchaId": captcha_id, "captcha": captcha.strip()}, max_bytes=65536)
        if not isinstance(data, dict) or not self._valid_token(data.get("token")):
            raise DabingsError("资源站登录未成功，请检查账号和验证码", 401, "login_failed")
        account = self._account(data.get("user"), fallback=username.strip())
        with self.lock:
            self._save(source_id, {"token": data["token"], "account": account, "authorized_at": _now(),
                                   "checked_at": _now(), "status": "authorized"})
        return self.auth_status(source_id)

    @staticmethod
    def _account(data, fallback=""):
        data = data if isinstance(data, dict) else {}
        return {"username": _text(data.get("username"), 200) or fallback, "nickname": _text(data.get("nickname"), 200)}

    @staticmethod
    def _quota(data):
        if not isinstance(data, dict):
            return {}
        return {key: data[key] for key in ("used", "limit", "remaining", "dailyFreeLimit", "bonus", "exchangeRemaining")
                if type(data.get(key)) is int and 0 <= data[key] <= 1000000}

    def auth_status(self, source_id, check=False):
        with self.lock:
            session = self._load(source_id)
        if not session:
            return {"configured": False, "status": "not_authorized", "account": {}, "quota": {}, "checked_at": None}
        if check:
            try:
                user = self._json("/api/users/me", token=session["token"], max_bytes=65536)
                if not isinstance(user, dict) or not user.get("username"):
                    raise DabingsError("资源站账号响应格式无效", code="invalid_response")
                quota = self._json("/api/downloads/quota", token=session["token"], max_bytes=65536)
                session.update(account=self._account(user), status="authorized", checked_at=_now(),
                               quota=self._quota(quota.get("data") if isinstance(quota, dict) else None))
            except DabingsError as exc:
                if exc.code != "authorization_required":
                    raise
                session.update(status="expired", checked_at=_now(), quota={})
            with self.lock:
                current = self._load(source_id)
                if not current or current["token"] != session["token"]:
                    # A logout or account switch during the HTTP request wins.
                    return self.auth_status(source_id)
                self._save(source_id, session)
        return {"configured": True, "status": session.get("status", "authorized"),
                "account": self._account(session.get("account")), "quota": self._quota(session.get("quota")),
                "authorized_at": session.get("authorized_at"), "checked_at": session.get("checked_at")}

    def clear_auth(self, source_id):
        with self.lock:
            try:
                self._path(source_id).unlink(missing_ok=True)
            except OSError:
                raise DabingsError("资源站授权无法清除", 500, "session_storage_error") from None
        return self.auth_status(source_id)

    def _catalog_token(self):
        data = self._json("/api/gamelist/token?platform=ps5", max_bytes=65536)
        if (not isinstance(data, dict) or not self._valid_token(data.get("token"))
                or not isinstance(data.get("exp"), (int, str)) or not re.fullmatch(r"\d{1,20}", str(data["exp"]))):
            raise DabingsError("资源站目录令牌响应无效", code="invalid_response")
        return {"exp": str(data["exp"]), "token": data["token"]}

    def list_games(self, source):
        if not supports_source(source):
            raise DabingsError("仅支持大饼资源站的 HTTPS PS5 目录", 400, "invalid_source")
        token = self._catalog_token()
        rows = self._json("/api/gamelist/ps5?" + urlencode(token))
        # The site's own public index maps changed game dates to actual cover
        # paths. Cache this small metadata response, never an authenticated one.
        if not self._cover_index_at or time.monotonic() - self._cover_index_at >= 3600:
            index = self._json("/images/PPSA/index.json", max_bytes=4 * 1024 * 1024)
            if not isinstance(index, dict) or len(index) > 100000:
                raise DabingsError("资源站封面索引格式无效", code="invalid_response")
            self._cover_index = index
            self._cover_index_at = time.monotonic()
        return normalize_games(rows, self._cover_index)

    def resolve(self, source_id, remote_id, *, allow_unlock=False):
        variant = _decode_remote_id(remote_id)
        with self.lock:
            session = self._load(source_id)
        if not session or session.get("status") == "expired":
            raise DabingsError("请先登录资源站账号", 401, "authorization_required")
        if allow_unlock is not True:
            raise DabingsError("获取下载地址可能使用本站每日下载次数，请主动点击获取", 409, "unlock_confirmation_required")
        try:
            unlocked = self._json("/api/downloads/unlock", method="POST", token=session["token"],
                                  payload={"platform": variant["platform"].upper(), "nub": variant["nub"]}, max_bytes=65536)
        except DabingsError as exc:
            if exc.code == "authorization_required":
                with self.lock:
                    current = self._load(source_id)
                    # An in-flight rejection belongs only to the account/token
                    # used by this request, not a newer login or cleared session.
                    if current and current["token"] == session["token"]:
                        current.update(status="expired", checked_at=_now(), quota={})
                        self._save(source_id, current)
            raise
        result = unlocked.get("data") if isinstance(unlocked, dict) else None
        if not isinstance(result, dict) or result.get("ok") is not True:
            if isinstance(result, dict) and result.get("reason") == "LIMIT":
                raise DabingsError("资源站今日下载次数已用完，请明日再试", 429, "quota_exhausted")
            raise DabingsError("资源站未允许获取下载地址", 403, "unlock_failed")
        params = {key: variant[key] for key in ("format", "version", "date")}
        params.update(self._catalog_token())
        # As in the site's normal UI, the public listing signature is used here,
        # only AFTER authenticated unlock; the user's Bearer never goes to links.
        links = self._json("/api/gamelist/ps5/" + quote(variant["nub"], safe="") + "/links?" + urlencode(params), max_bytes=65536)
        if not isinstance(links, dict):
            raise DabingsError("资源站下载地址响应无效", code="invalid_response")
        output = []
        for provider in ("baidu", "quark"):
            link = resource_link(links.get(provider), password=links.get(provider + "Pwd") or None)
            if link and link["provider"] == provider:
                output.append(link)
        if not output:
            raise DabingsError("该资源尚无支持的网盘下载地址", 404, "links_unavailable")
        return output

    def _transport(self, method, url, *, headers, body, timeout, max_bytes):
        from resource_sources import resolve_public, public_ip
        parsed = urlsplit(url)
        if parsed.scheme != "https" or parsed.hostname != "dabings.cn" or parsed.port is not None or parsed.username is not None:
            raise DabingsError("资源站请求地址无效", 400)
        deadline = time.monotonic() + timeout
        try:
            addresses = (self.resolver("dabings.cn", 443) if self.resolver else resolve_public("dabings.cn", 443, timeout=min(timeout, 5)))
            if not addresses or len(addresses) > 256:
                raise ValueError()
            addresses = sorted(set(public_ip(x) for x in addresses), key=lambda x: ipaddress.ip_address(x).version)[:16]
        except Exception:
            raise DabingsError("资源站域名无法安全解析", 502, "dns_failed") from None
        for address in addresses:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            connection = http.client.HTTPSConnection("dabings.cn", 443, context=ssl.create_default_context(), timeout=remaining)
            sockets = []
            def pinned_connection(destination, timeout=remaining, source_address=None, **kwargs):
                sock = socket.create_connection((address, 443), timeout=timeout, source_address=source_address)
                sockets.append(sock)
                return sock
            connection._create_connection = pinned_connection
            def interrupt():
                for sock in sockets + ([connection.sock] if connection.sock else []):
                    try:
                        sock.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass
            timer = threading.Timer(remaining, interrupt)
            timer.daemon = True
            timer.start()
            sent = False
            try:
                connection.connect()
                # Never replay POST on another address after any request attempt.
                sent = True
                connection.request(method, parsed.path + ("?" + parsed.query if parsed.query else ""), body=body, headers=headers)
                response = connection.getresponse()
                response_headers = {k.lower(): v for k, v in response.getheaders()}
                if response_headers.get("content-encoding", "identity").lower() not in {"identity", ""}:
                    raise DabingsError("资源站未返回无压缩响应", code="invalid_response")
                if response.status != 200:
                    return response.status, response_headers, b""
                declared = response_headers.get("content-length")
                if declared is not None and (not declared.isdigit() or int(declared) > max_bytes):
                    raise DabingsError("资源站响应超过大小限制", code="invalid_response")
                data = bytearray()
                while len(data) <= max_bytes:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError()
                    if connection.sock:
                        connection.sock.settimeout(remaining)
                    block = response.read1(min(65536, max_bytes + 1 - len(data)))
                    if not block:
                        break
                    data.extend(block)
                if len(data) > max_bytes:
                    raise DabingsError("资源站响应超过大小限制", code="invalid_response")
                if declared is not None and int(declared) != len(data):
                    raise DabingsError("资源站响应传输不完整", code="invalid_response")
                return response.status, response_headers, bytes(data)
            except (OSError, http.client.HTTPException):
                if sent:
                    break
            finally:
                timer.cancel()
                connection.close()
                for sock in sockets:
                    sock.close()
        raise DabingsError("资源站连接失败，请稍后重试", 502, "connection_failed") from None
