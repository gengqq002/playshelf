"""Conservative console management for the pinned PS5Upload v12.6.30 engine.

Only ``engine.request(path, data=None, timeout=...)`` is required. The caller
owns HTTP authentication/CSRF and must serialize mutations against installations.
No constructor or read method updates the helper, repairs a title, or starts it.

Wire references: phantomptr/ps5upload tag v12.6.30, engine/crates/
ps5upload-engine/src/lib.rs (apps, list-dir, app/unregister, fs/delete),
ps5upload-core/src/{fs_ops,diagnostics,mgmt_proxy}.rs. In particular list-dir
uses lstat, whereas fs/stat follows links. APP_DB_QUERY is read-only method 56.
"""
from __future__ import annotations

import base64
import hashlib
import ipaddress
import json
import posixpath
import re
import secrets
import threading
import time
import unicodedata
from urllib.parse import urlencode


class ConsoleError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


READ_ROOTS = ("/data", "/user/app", "/mnt/ext0", "/mnt/ext1",
              *(f"/mnt/usb{i}" for i in range(8)))
DEFAULT_CLEANUP_ROOTS = ("/data/ps5-store",)
PROTECTED_COMPONENTS = frozenset({
    "user", "system", "system_ex", "system_data", "system_tmp", "preinst",
    "update", "sce_sys", "ps5upload", "savedata", "savedata_meta", "sandbox",
    "app", "appmeta", "db", "license", "keystone", "ava", "ssh",
})
REGISTRATION_NOTE = "库存来源和系统注册分开核验；有包文件不等于已注册，已注册不等于已启动验证。"


def _within(path, root):
    return path == root or path.startswith(root + "/")


def _path(value):
    if (not isinstance(value, str) or not value.startswith("/") or
            len(value.encode("utf-8")) >= 1024 or "\\" in value or "%" in value or
            any(unicodedata.category(c) in {"Cc", "Cf"} for c in value)):
        raise ConsoleError("PS5 路径无效")
    if value != "/" and any(p in {"", ".", ".."} for p in value[1:].split("/")):
        raise ConsoleError("PS5 路径必须为无跳转的绝对路径")
    return value


def _title(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Z0-9]{4,16}", value):
        raise ConsoleError("游戏 Title ID 无效")
    return value


def _number(value, name, maximum):
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= maximum:
        raise ConsoleError(f"{name} 超出允许范围")
    return value


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":")).encode()).hexdigest()


def _storage(path):
    if _within(path, "/mnt/ext1"):
        return "m2"
    if _within(path, "/mnt/ext0"):
        return "extended"
    if _within(path, "/user") or _within(path, "/data"):
        return "internal"
    if re.match(r"^/mnt/usb[0-7](?:/|$)", path):
        return "usb"
    return "unknown"


class ConsoleManager:
    def __init__(self, engine, address_getter, *, cleanup_roots=DEFAULT_CLEANUP_ROOTS,
                 token_ttl=120, clock=time.monotonic, cover_cache=None):
        self.engine = engine
        self.address_getter = address_getter
        self.clock = clock
        if not 1 <= token_ttl <= 300:
            raise ValueError("token_ttl must be between 1 and 300 seconds")
        self.token_ttl = token_ttl
        self.cleanup_roots = tuple(_path(p) for p in cleanup_roots)
        for root in self.cleanup_roots:
            if (not any(_within(root, r) and root != r for r in READ_ROOTS if r != "/user/app")
                    or any(p.startswith(".") or p.lower() in PROTECTED_COMPONENTS
                           for p in root.split("/")[1:])):
                raise ValueError("cleanup root must be a dedicated user folder")
        self._tokens = {}
        self._lock = threading.RLock()
        self.cover_cache = cover_cache
        self._covers = {}
        self._cover_slots = threading.BoundedSemaphore(3)

    def _address(self):
        value = self.address_getter() if callable(self.address_getter) else self.address_getter
        try:
            addr = ipaddress.ip_address(value)
        except (ValueError, TypeError):
            raise ConsoleError("PS5 地址必须是局域网 IP") from None
        nets = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")
        if not any(addr.version == n.version and addr in n for n in map(ipaddress.ip_network, nets)):
            raise ConsoleError("PS5 地址必须是局域网 IP")
        return str(addr)

    def _request(self, path, data=None, timeout=15):
        try:
            result = self.engine.request(path, data, timeout=timeout)
        except ConsoleError:
            raise
        except Exception as exc:
            raise ConsoleError(str(exc)[:400], getattr(exc, "status", 502)) from exc
        if not isinstance(result, dict) or result.get("ok") is False or result.get("error"):
            raise ConsoleError("PS5Upload 返回失败或无效响应", 502)
        return result

    def _get(self, route, addr, **query):
        return self._request(route + "?" + urlencode({"addr": addr, **query}))

    def status(self):
        addr = self._address()
        result = {"address": addr, "ready": False, "readiness": None,
                  "volumes": [], "errors": [], "roots": list(READ_ROOTS),
                  "cleanup_roots": list(self.cleanup_roots)}
        for key, route in (("readiness", "/api/ps5/readiness"), ("volumes", "/api/ps5/volumes")):
            try:
                value = self._get(route, addr)
                if key == "readiness":
                    result[key] = value
                    result["ready"] = value.get("ready") is True
                else:
                    result[key] = [{**v, "storage": _storage(v.get("path", ""))}
                                   for v in value.get("volumes", []) if isinstance(v, dict)]
            except ConsoleError as exc:
                result["errors"].append({"operation": key, "error": str(exc)})
        return result

    def _appdb(self, addr):
        """Join the same bounded pages as official diagnostics::appdb_query."""
        rows, offset, first_total, source = {}, 0, None, None
        for page_index in range(32):
            body = base64.b64encode(json.dumps({"offset": offset}, separators=(",", ":")).encode()).decode()
            response = self._request("/api/mgmt/call", {
                "op": "call", "addr": addr, "method": 56, "label": "APP_DB_QUERY",
                "body_b64": body, "timeout_ms": 15000}, timeout=20)
            try:
                wire = response["result"]
                if wire["kind"] != "bytes":
                    raise ValueError("not bytes")
                page = json.loads(base64.b64decode(wire["body_b64"], validate=True))
                if not isinstance(page, dict) or not isinstance(page.get("apps"), list):
                    raise ValueError("bad app.db page")
                entries = page["apps"]
                for row in entries:
                    if not isinstance(row, dict):
                        raise ValueError("bad app.db row")
                    rows[_title(row.get("title_id"))] = {
                        "title_id": row["title_id"], "app_id": row.get("app_id"),
                        "name": row.get("name", "")}
                source = page.get("source", source)
                total = page.get("total")
                if page_index == 0:
                    first_total = total
                paged = "more" in page or "next" in page
                if (page.get("err") or page.get("truncated") or
                        (first_total is not None and total != first_total) or
                        (not paged and len(entries) >= 256)):
                    return rows, False, source
                if not page.get("more"):
                    return rows, True, source
                next_offset = page.get("next", offset + len(entries))
                if isinstance(next_offset, bool) or not isinstance(next_offset, int) or next_offset <= offset:
                    return rows, False, source
                offset = next_offset
            except (KeyError, ValueError, TypeError, ConsoleError) as exc:
                raise ConsoleError("系统数据库响应无法核验", 502) from exc
        return rows, False, source

    @staticmethod
    def _protection(title):
        if title.get("system") is not False or title["title_id"].startswith("NPXS"):
            return "系统应用受保护"
        if title.get("image_backed") or title.get("origin") != "pkg":
            return "挂载或目录注册的游戏请使用对应管理工具卸载"
        if title.get("registration_verified") is not True:
            return "系统注册尚未核验，不能卸载"
        return None

    def _apps(self, addr):
        raw = self._get("/api/ps5/apps/installed", addr)
        if not isinstance(raw.get("titles"), list):
            raise ConsoleError("游戏库存响应无效", 502)
        db_error = None
        try:
            rows, complete, source = self._appdb(addr)
        except ConsoleError as exc:
            rows, complete, source, db_error = {}, False, None, str(exc)
        titles = []
        for raw_title in raw["titles"]:
            if not isinstance(raw_title, dict):
                raise ConsoleError("游戏库存条目无效", 502)
            title_id = _title(raw_title.get("title_id"))
            title = {k: raw_title.get(k) for k in
                     ("title_id", "title_name", "origin", "image_backed", "source", "system")}
            title["registration_verified"] = True if title_id in rows else (False if complete else None)
            title["app_id"] = rows.get(title_id, {}).get("app_id")
            reason = self._protection(title)
            if raw.get("incomplete") is not False or raw.get("registered_unavailable") is not False:
                reason = "游戏库存不完整，不能卸载"
            title.update(can_uninstall=reason is None, protection_reason=reason)
            titles.append(title)
        return {"source": "console", "address": addr, "titles": titles,
                "incomplete": raw.get("incomplete") is not False,
                "registered_unavailable": raw.get("registered_unavailable") is not False,
                "registration_complete": complete, "registration_source": source,
                "registration_error": db_error, "registration_note": REGISTRATION_NOTE}

    def apps(self):
        return self._apps(self._address())

    def cover(self, title_id):
        """Lazy icon loading: inventory and registration never wait for images.

        app-icon handles registered PS4/PS5 and directory-backed applications.
        Pinned v12.6.30 omits M.2 from its fallback paths, so also try that fixed
        application directory. No caller-supplied filesystem path is accepted.
        """
        title_id, addr = _title(title_id), self._address()
        if self.cover_cache is None:
            raise ConsoleError("主机图标缓存不可用", 503)
        key = (addr, title_id)
        with self._cover_slots:
            with self._lock:
                cached = self._covers.get(key)
            if cached and cached[0] > self.clock():
                result = cached[1]
                if not result["cover"]:
                    return dict(result)
                try:
                    self.cover_cache.path(result["cover"].rsplit("/", 1)[1])
                    return dict(result)
                except Exception:
                    pass  # Cache was cleaned; repopulate from the console.
            routes = [
                "/api/ps5/app-icon?" + urlencode({"addr": addr, "title_id": title_id, "size": 256}),
                "/api/ps5/game-icon?" + urlencode({"addr": addr, "path": f"/mnt/ext1/user/app/{title_id}", "size": 256}),
            ]
            result = {"title_id": title_id, "address": addr, "cover": ""}
            for route in routes:
                content = self.engine.request_image(route, timeout=10)
                if content is not None:
                    result["cover"] = self.cover_cache.save(content)
                    break
            with self._lock:
                if len(self._covers) >= 512:
                    self._covers.pop(next(iter(self._covers)))
                self._covers[key] = (self.clock() + (180 if result["cover"] else 30), result)
            return dict(result)

    def _app(self, addr, title_id):
        title_id = _title(title_id)
        inventory = self._apps(addr)
        matches = [t for t in inventory["titles"] if t["title_id"] == title_id]
        if len(matches) != 1:
            raise ConsoleError("未找到唯一的游戏库存记录", 404)
        result = dict(matches[0])
        package = self._get("/api/pkg/installed", addr, title_id=title_id)
        if package.get("title_id") != title_id or not isinstance(package.get("artifacts"), list):
            raise ConsoleError("游戏包核验响应无效", 502)
        artifacts = []
        for item in package["artifacts"]:
            if not isinstance(item, dict) or not isinstance(item.get("path"), str):
                raise ConsoleError("游戏包位置响应无效", 502)
            artifact = {k: item.get(k) for k in ("kind", "path", "size", "fingerprint", "content_id")}
            _number(artifact["size"], "包大小", 1 << 63)
            artifact["storage"] = _storage(artifact["path"])
            artifacts.append(artifact)
        result["artifacts"] = artifacts
        result["package_bytes"] = sum(a["size"] for a in artifacts)
        locations = sorted({a["storage"] for a in artifacts})
        result["storage"] = locations[0] if len(locations) == 1 else ("mixed" if locations else "unknown")
        result["registration_note"] = REGISTRATION_NOTE
        return result

    def app(self, title_id):
        return self._app(self._address(), title_id)

    def _listing(self, addr, path, offset=0, limit=256):
        result = self._get("/api/ps5/list-dir", addr, path=path, offset=offset, limit=limit)
        if result.get("path") != path or not isinstance(result.get("entries"), list):
            raise ConsoleError("目录响应与请求不一致", 502)
        for entry in result["entries"]:
            if not isinstance(entry, dict) or not isinstance(entry.get("name"), str):
                raise ConsoleError("目录条目无效", 502)
            name = entry["name"]
            if not name or "/" in name or "\\" in name or name in {".", ".."}:
                raise ConsoleError("目录返回不安全的文件名", 502)
            _path(posixpath.join(path, name))
        if not isinstance(result.get("truncated"), bool):
            raise ConsoleError("目录分页状态缺失", 502)
        _number(result.get("total_scanned", 0), "目录数量", 1 << 31)
        return result

    def _all_entries(self, addr, path):
        entries, seen, offset = [], set(), 0
        for _ in range(32):
            page = self._listing(addr, path, offset)
            batch = page["entries"]
            if any(e["name"] in seen for e in batch):
                raise ConsoleError("目录在读取期间发生变化，请刷新", 409)
            seen.update(e["name"] for e in batch)
            entries.extend(batch)
            offset += len(batch)
            total = page.get("total_scanned", 0)
            complete = offset >= total if total else len(batch) < 256
            if not page.get("truncated") and complete:
                return entries
            if not batch:
                break
        raise ConsoleError("目录未完整读取，不能安全操作", 409)

    def _no_links(self, addr, path):
        """lstat each component through parent listings; fs/stat follows symlinks."""
        parent = "/"
        final = None
        parts = path[1:].split("/")
        for index, name in enumerate(parts):
            matches = [e for e in self._all_entries(addr, parent) if e["name"] == name]
            if len(matches) != 1:
                raise ConsoleError("路径不存在或目录记录发生变化", 404)
            final = matches[0]
            if final.get("kind") not in {"file", "dir"}:
                raise ConsoleError("不允许访问符号链接或特殊文件", 403)
            if index < len(parts) - 1 and final["kind"] != "dir":
                raise ConsoleError("路径中包含非目录项", 409)
            parent = posixpath.join(parent, name)
        return final

    def _read_path(self, path):
        path = _path(path)
        if not any(_within(path, root) for root in READ_ROOTS):
            raise ConsoleError("只允许浏览用户存储目录", 403)
        return path

    def _delete_scope(self, path):
        self._read_path(path)
        if not any(_within(path, root) and path != root for root in self.cleanup_roots):
            raise ConsoleError("只能清理已配置目录中的文件或空目录，不能删除根目录", 403)
        if any(part.startswith(".") or part.lower() in PROTECTED_COMPONENTS
               for part in path.split("/")[1:]):
            raise ConsoleError("系统、游戏安装、工具配置和存档目录受保护", 403)

    def files(self, path="/data", offset=0, limit=128):
        addr, path = self._address(), self._read_path(path)
        _number(offset, "offset", 1000000)
        _number(limit, "limit", 256)
        if not limit:
            raise ConsoleError("limit 必须大于 0")
        if self._no_links(addr, path)["kind"] != "dir":
            raise ConsoleError("请选择一个目录")
        page = self._listing(addr, path, offset, limit)
        entries = []
        for item in page["entries"]:
            full = posixpath.join(path, item["name"])
            try:
                self._delete_scope(full)
                can_delete = item.get("kind") in {"file", "dir"}
            except ConsoleError:
                can_delete = False
            entries.append({**item, "path": full, "can_delete": can_delete})
        count = len(entries)
        total = page.get("total_scanned", 0)
        more = bool(page.get("truncated") or (total and offset + count < total) or
                    (not total and count == limit))
        return {**page, "entries": entries, "returned": count,
                "next_offset": offset + count if more and count else None,
                "roots": list(READ_ROOTS), "cleanup_roots": list(self.cleanup_roots),
                "cleanup_note": "仅清理普通文件和空目录；不递归删除，不跟随符号链接。"}

    def _delete_snapshot(self, addr, path):
        self._delete_scope(path)
        item = self._no_links(addr, path)
        # The official delete RPC is recursive. Never submit a non-empty tree.
        if item["kind"] == "dir" and self._all_entries(addr, path):
            raise ConsoleError("目录不是空目录；请逐项预览并清理文件", 409)
        info = self._request("/api/ps5/fs/stat", {"addr": addr, "path": path})
        for field in ("size", "mtime", "mode", "dev"):
            _number(info.get(field), f"文件 {field}", 1 << 63)
        if info.get("kind") != item["kind"] or (item["kind"] == "file" and info.get("size") != item.get("size")):
            raise ConsoleError("文件在核验期间发生变化，请刷新", 409)
        return {"path": path, "kind": item["kind"], "size": info.get("size"),
                "mtime": info.get("mtime"), "mode": info.get("mode"), "dev": info.get("dev"),
                "listing_mtime": item.get("mtime")}

    @staticmethod
    def _uninstall_snapshot(title):
        return {k: title.get(k) for k in ("title_id", "title_name", "origin", "system",
                "image_backed", "source", "registration_verified", "app_id", "artifacts")}

    def preview(self, payload):
        if not isinstance(payload, dict):
            raise ConsoleError("预览请求无效")
        with self._lock:
            addr = self._address()
            action = payload.get("action")
            if action == "uninstall":
                title = self._app(addr, _title(payload.get("title_id")))
                if not title["can_uninstall"]:
                    raise ConsoleError(title["protection_reason"], 403)
                target = title["title_id"]
                snapshot = self._uninstall_snapshot(title)
                items = [{"title_id": target, "title_name": title["title_name"],
                          "artifacts": title["artifacts"], "package_bytes": title["package_bytes"]}]
                warnings = ["将通过 Sony 官方卸载调用移除该游戏；无法撤销。",
                            "不另行删除存档、NAS 下载源包或云端副本。"]
            elif action == "delete":
                target = _path(payload.get("path"))
                snapshot = self._delete_snapshot(addr, target)
                items = [snapshot]
                warnings = ["将永久删除此文件或空目录；无法撤销。",
                            "确认前会复核目录和文件状态；请勿同时从其他工具修改此路径。"]
            else:
                raise ConsoleError("未知的主机操作")
            now = self.clock()
            self._tokens = {k: v for k, v in self._tokens.items() if v["expires"] > now}
            if len(self._tokens) >= 128:
                raise ConsoleError("待确认操作过多，请稍后重试", 429)
            token = secrets.token_urlsafe(32)
            self._tokens[token] = {"address": addr, "action": action, "target": target,
                                   "digest": _digest(snapshot), "expires": now + self.token_ttl}
            return {"confirmation_token": token, "expires_in": self.token_ttl,
                    "action": action, "target": target, "items": items, "warnings": warnings}

    def execute(self, confirmation_token):
        if not isinstance(confirmation_token, str) or len(confirmation_token) > 128:
            raise ConsoleError("确认令牌无效", 410)
        with self._lock:
            # Consume before network I/O. Unknown outcomes must never be replayed.
            record = self._tokens.pop(confirmation_token, None)
            if record is None or record["expires"] <= self.clock():
                raise ConsoleError("确认已过期或已使用，请重新预览", 410)
            addr = self._address()
            if record["address"] != addr:
                raise ConsoleError("PS5 地址已变化，请重新预览", 409)
            action, target = record["action"], record["target"]
            if action == "uninstall":
                title = self._app(addr, target)
                if not title["can_uninstall"]:
                    raise ConsoleError(title["protection_reason"], 403)
                current = self._uninstall_snapshot(title)
            else:
                current = self._delete_snapshot(addr, target)
            if _digest(current) != record["digest"]:
                raise ConsoleError("预览后目标已变化，请重新预览", 409)
            try:
                if action == "uninstall":
                    reply = self._request("/api/ps5/app/unregister", {
                        "addr": addr, "title_id": target, "registration_only": False}, timeout=90)
                    return self._uninstall_result(addr, target, reply)
                reply = self._request("/api/ps5/fs/delete", {"addr": addr, "path": target}, timeout=90)
                remaining = self._all_entries(addr, posixpath.dirname(target))
                present = any(x["name"] == posixpath.basename(target) for x in remaining)
                return {"ok": not present, "status": "still_present" if present else "deleted",
                        "action": action, "target": target, "detail": reply}
            except ConsoleError as exc:
                return {"ok": False, "status": "unverified", "action": action, "target": target,
                        "detail": {"error": str(exc), "message": "调用结果未核验；请刷新状态，勿直接重试。"}}

    def _uninstall_result(self, addr, title_id, reply):
        if reply.get("sony_uninstall_refused") is True:
            status = "refused"
        elif reply.get("unverified") is True:
            status = "unverified"
        elif reply.get("still_present") is True:
            status = "still_present"
        elif reply.get("still_present") is not False or reply.get("managed_by"):
            status = "unverified"
        else:
            inventory = self._apps(addr)
            package = self._get("/api/pkg/installed", addr, title_id=title_id)
            rows, complete, _ = self._appdb(addr)
            if (inventory["incomplete"] or inventory["registered_unavailable"] or not complete or
                    package.get("title_id") != title_id or not isinstance(package.get("artifacts"), list)):
                status = "unverified"
            elif (any(t["title_id"] == title_id for t in inventory["titles"]) or
                  package["artifacts"] or title_id in rows):
                status = "still_present"
            else:
                status = "uninstalled"
        return {"ok": status == "uninstalled", "status": status, "action": "uninstall",
                "target": title_id, "detail": reply}
