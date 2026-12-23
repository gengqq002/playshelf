"""LAN package store. Standard library only; external tools are supervised children.

The engine and bdpan adapters are injectable so tests never contact a console or
an account. A queued job is the only automatic entry point after a restart.
"""
from __future__ import annotations

import hashlib
import hmac
import ctypes
import errno
import ipaddress
import json
import mimetypes
import os
import posixpath
import re
import secrets
import signal
import shutil
import sqlite3
import stat
import subprocess
import sys
import threading
import time
import unicodedata
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, quote, unquote, urlencode, urlsplit
from urllib.request import Request, urlopen

from cache_manager import CacheManager, CacheError
from resource_sources import ResourceSources, ResourceError
from resource_search import ResourceSearch
from resource_links import resource_link
from torrent_files import MAX_TORRENT_BYTES, uploaded_torrent
from source_discovery import DiscoveryError
from console_manager import ConsoleManager, ConsoleError
from console_connection import ConsoleConnection, ConsoleConnectionError
from archive_jobs import ArchiveJobs
from install_plans import InstallPlans
from package_bundles import PackageBundles
from component_installer import ComponentInstaller, package_role
from archive_support import ArchiveError, ArchiveCancelled
from catalog_view import build_catalog_view
from cloud_accounts import CloudAccounts, inspect_whoami
from cloud_library import CloudLibrary, CloudLibraryError
from fnos_store import FnosStore
from fnos_download import FnosError, FnosCancelled
from cloud_control import CloudControl
from cloud_settings import CloudSettingsError
from cloud_authorization import CloudAuthorizationError


RUNNING = {"validating", "transferring_cloud", "downloading", "verifying", "waiting_console", "installing", "inspecting_archive", "extracting", "cancelling"}
TERMINAL = {"completed", "skipped", "failed", "cancelled", "interrupted", "ready_to_install"}
PUBLIC_JOB_FIELDS = (
    "id", "title", "filename", "phase", "percent", "download", "transfer",
    "installation", "error", "created_at", "updated_at", "mode", "retain_hours",
    "cleanup_at", "cleaned_at", "cleanup_error",
    "archive", "extraction", "retry", "verification", "verification_method", "download_backend", "cloud_filing", "source_kind",
    "download_skipped", "skipped_reason",
)


class StoreError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


class Cancelled(Exception):
    pass


class BaiduRetryExhausted(StoreError):
    """Must escape cloud polling instead of starting a new retry budget."""
    pass


def retryable_baidu_error(exc, kind="query"):
    """Classify only errors from explicitly read-only query/download operations.

    CLI business errors all use HTTP-like status 502 in our adapter, so that
    status alone is never sufficient. In particular transfers are not wrapped.
    """
    if not isinstance(exc, StoreError) or isinstance(exc, BaiduRetryExhausted):
        return False
    if exc.status in {400, 401, 403, 404, 409, 413, 415, 422}:
        return False
    message = str(exc).lower()
    if any(word in message for word in ("授权", "登录", "提取码", "密码", "验证码", "人机验证", "校验", "md5", "sha256", "空间不足", "quota", "unauthorized", "invalid token", "token expired", "permission denied", "access denied", "forbidden", "captcha", "password", "not found")):
        return False
    if re.search(r"(?:http(?:\s+(?:status|error|code))?|status(?:\s+code)?)\s*[:=（(]?\s*4(?:00|01|03|04)\b", message):
        return False
    errors = re.findall(r"\berrno\s*[:=]\s*(-?\d+)", message)
    if errors:
        return (set(errors) == {"20013"} and
                (kind == "query" or any(part in message for part in ("scene: list", "file list", "检测远端路径失败"))))
    return bool(re.search(r"(?:http(?:\s+(?:status|error|code))?|status(?:\s+code)?)\s*[:=（(]?\s*(?:429|5\d\d)\b", message)
                or any(part in message for part in ("context deadline exceeded", "i/o timeout", "timed out", "tls handshake timeout", "connection reset", "connection refused", "connection aborted", "connection closed", "network is unreachable", "unexpected eof", "temporary failure in name resolution", "temporary network", "too many requests", "百度工具执行超时")))


def timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def safe_error(value):
    text = str(value)
    text = re.sub(r"https?://\S+", "[链接已隐藏]", text, flags=re.I)
    text = re.sub(r"(?i)(access_token|refresh_token|authorization|cookie|x-store-token|auth_url|archive_password)\s*[:=]\s*\S+", r"\1=[已隐藏]", text)
    return " ".join(text.split())[:400]


def integer(value, name, minimum=0, maximum=None):
    if isinstance(value, bool) or not isinstance(value, int):
        raise StoreError(f"{name} 必须是整数")
    if value < minimum or (maximum is not None and value > maximum):
        raise StoreError(f"{name} 超出允许范围")
    return value


def valid_filename(name):
    if not isinstance(name, str) or not name or len(name.encode("utf-8")) > 220:
        raise StoreError("文件名无效")
    if name.startswith(".") or name.endswith((".", " ")) or any(c in name for c in '/\\<>:"|?*'):
        raise StoreError("文件名包含不安全字符")
    if any(unicodedata.category(c) in {"Cc", "Cf"} for c in name):
        raise StoreError("文件名包含控制字符")
    if name.split(".", 1)[0].upper() in {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}:
        raise StoreError("文件名为保留名称")
    return name


def supported_filename(name):
    try:
        return Path(valid_filename(name)).suffix.lower() in {".pkg", ".fpkg"}
    except StoreError:
        return False


def share_path(value):
    if value in (None, "", "/"):
        return ""
    if not isinstance(value, str) or len(value) > 4096 or "\\" in value or not value.startswith("/"):
        raise StoreError("分享目录路径无效")
    if any(unicodedata.category(c) in {"Cc", "Cf"} for c in value):
        raise StoreError("分享目录路径无效")
    parts = value.split("/")[1:]
    if any(p in {"", ".", ".."} for p in parts):
        raise StoreError("分享目录路径无效")
    return value


def normalize_share(url, password=""):
    if not isinstance(url, str) or len(url) > 2048:
        raise StoreError("请提供百度分享链接")
    try:
        parsed = urlsplit(url.strip())
        valid = (parsed.scheme == "https" and parsed.hostname == "pan.baidu.com"
                 and parsed.port in (None, 443) and not parsed.username and not parsed.password
                 and not parsed.fragment and re.fullmatch(r"/s/[A-Za-z0-9_-]{5,100}", parsed.path))
    except ValueError:
        valid = False
    if not valid:
        raise StoreError("仅支持 https://pan.baidu.com/s/ 开头的百度分享")
    query = parse_qs(parsed.query)
    if len(query.get("pwd", [])) > 1:
        raise StoreError("提取码重复")
    password = password or query.get("pwd", [""])[0]
    if not isinstance(password, str) or (password and not re.fullmatch(r"[A-Za-z0-9]{4}", password)):
        raise StoreError("提取码应为 4 位字母或数字")
    return "https://pan.baidu.com" + parsed.path, password


def valid_console_address(value):
    try:
        address = ipaddress.ip_address(value)
    except (ValueError, TypeError):
        raise StoreError("PS5 地址必须是局域网 IP")
    nets = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")
    if not any(address in ipaddress.ip_network(n) for n in nets if address.version == ipaddress.ip_network(n).version):
        raise StoreError("PS5 地址必须是局域网 IP")
    return str(address)


def download_subdir(value):
    if not isinstance(value, str) or len(value) > 160 or "\\" in value:
        raise StoreError("下载子目录无效")
    if value and any(not re.fullmatch(r"[\w\- ]{1,64}", p) or p.endswith(" ") for p in value.split("/")):
        raise StoreError("下载子目录只能包含文字、数字、空格、短横线及斜线")
    if value.count("/") > 3:
        raise StoreError("下载子目录层级过深")
    return value


def file_hashes(path, *, cancel=None, progress=None):
    """Read every byte once, with real progress and bounded cancellation checks."""
    def checkpoint():
        if callable(cancel):
            cancel()
        elif cancel is not None and cancel.is_set():
            raise Cancelled()

    def signature(info):
        return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)

    checkpoint()
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    with os.fdopen(os.open(path, flags), "rb") as f:
        info = os.fstat(f.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise StoreError("任务文件不是独立的普通文件", 409)
        md5 = hashlib.md5(usedforsecurity=False)
        sha256 = hashlib.sha256()
        amount = 0
        if progress:
            progress({"bytes": 0, "total_bytes": info.st_size, "percent": 0.0})
        while True:
            checkpoint()
            block = f.read(4 * 1024 * 1024)
            checkpoint()
            if not block:
                break
            md5.update(block)
            sha256.update(block)
            amount += len(block)
            # 100% is emitted only after the final identity/stat checks.
            if progress and amount < info.st_size:
                progress({"bytes": amount, "total_bytes": info.st_size, "percent": amount * 100.0 / info.st_size})
        after = os.fstat(f.fileno())
        current = os.stat(path, follow_symlinks=False)
        if (amount != info.st_size or signature(info) != signature(after) or signature(info) != signature(current)
                or not stat.S_ISREG(current.st_mode) or current.st_nlink != 1 or after.st_nlink != 1):
            raise StoreError("校验期间文件发生变化", 409)
        checkpoint()
        if progress:
            progress({"bytes": amount, "total_bytes": info.st_size, "percent": 100.0})
    return info.st_size, md5.hexdigest(), sha256.hexdigest()


def file_identity(path):
    info = os.stat(path, follow_symlinks=False)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise StoreError("任务文件不再是独立的普通文件", 409)
    return {"device": info.st_dev, "inode": info.st_ino}


def file_signature(path):
    """A transient content-change witness, separate from persisted ownership."""
    info = os.stat(path, follow_symlinks=False)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise StoreError("任务文件不再是独立的普通文件", 409)
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def publish_without_replace(source, target):
    """Atomic publication without POSIX rename's silent overwrite behavior."""
    if sys.platform.startswith("linux"):
        libc = ctypes.CDLL(None, use_errno=True)
        renameat2 = getattr(libc, "renameat2", None)
        if renameat2 is not None:
            renameat2.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
            renameat2.restype = ctypes.c_int
            if renameat2(-100, os.fsencode(source), -100, os.fsencode(target), 1) == 0:
                return
            error = ctypes.get_errno()
            if error not in {errno.ENOSYS, errno.EINVAL, errno.ENOTSUP}:
                raise OSError(error, "无法安全发布下载文件")
    elif os.name == "nt":
        os.rename(source, target)  # Windows rename fails if the destination exists.
        return
    # Same-directory hard link is also no-replace. Unsupported filesystems fail
    # closed instead of falling back to an overwriting rename.
    os.link(source, target, follow_symlinks=False)
    os.unlink(source)


def parse_cli_json(stdout, returncode=0):
    """Exit zero is not sufficient: bdpan 3.9.0 can return an error with it."""
    try:
        result = json.loads(stdout.strip())
    except (ValueError, TypeError):
        raise StoreError("百度工具未返回有效 JSON；任务结果未确认", 502)
    if not isinstance(result, (dict, list)):
        raise StoreError("百度工具响应格式无效", 502)
    for obj in (result, result.get("data") if isinstance(result, dict) else None):
        if not isinstance(obj, dict):
            continue
        if obj.get("error") or obj.get("success") is False or obj.get("ok") is False:
            raise StoreError("百度工具：" + safe_error(obj.get("error") or obj.get("message") or "操作失败"), 502)
        if "code" in obj and obj["code"] not in (0, "0", None):
            raise StoreError("百度工具：" + safe_error(obj.get("message") or f"业务错误 {obj['code']}"), 502)
        if obj.get("errno") not in (None, 0, "0"):
            raise StoreError("百度工具业务错误 errno=" + safe_error(obj["errno"]), 502)
        if obj.get("status") in {"confirmation_required", "authorization_required", "upgrade_required"}:
            raise StoreError("百度授权不可用，请在管理员终端完成官方授权或版本检查", 503)
        if obj.get("status") in {"failed", "error", "cancelled"}:
            raise StoreError("百度工具：" + safe_error(obj.get("message") or obj["status"]), 502)
    if returncode:
        raise StoreError("百度工具执行失败；任务结果未确认", 502)
    return result


def unwrap(value):
    return value.get("data", value) if isinstance(value, dict) else value


def list_items(value):
    value = unwrap(value)
    if isinstance(value, list):
        return value
    if isinstance(value, dict):
        for key in ("items", "list", "files", "entries"):
            if isinstance(value.get(key), list):
                return value[key]
    raise StoreError("百度文件列表响应格式无法识别", 502)


def normalize_baidu_md5(value):
    """Decode only Baidu's recognizable 32-character MD5 representation.

    The marker at position 9 is g..v; the other characters must be hex. This
    reverses the nibble XOR and eight-character block permutation used by the
    Baidu web representation (also documented by AList PR 7469 / DecryptMd5).
    Decoding is not verification: Baidu metadata can identify an upload rather
    than hash its byte stream (OpenList PR 1874). Preserve its source encoding
    separately; unknown encodings remain unavailable, not trusted.
    """
    if not isinstance(value, str):
        return ""
    if re.fullmatch(r"[0-9a-fA-F]{32}", value):
        return value.lower()
    if not re.fullmatch(r"[0-9a-fA-F]{9}[g-vG-V][0-9a-fA-F]{22}", value):
        return ""
    encoded = value.lower()
    nibbles = [int(character, 16) if index != 9 else ord(character) - ord("g")
               for index, character in enumerate(encoded)]
    restored = "".join(format(nibble ^ (index & 15), "x") for index, nibble in enumerate(nibbles))
    return restored[8:16] + restored[:8] + restored[24:32] + restored[16:24]


def baidu_md5_encoding(value):
    if isinstance(value, str):
        if re.fullmatch(r"[0-9a-fA-F]{32}", value):
            return "hex"
        if re.fullmatch(r"[0-9a-fA-F]{9}[g-vG-V][0-9a-fA-F]{22}", value):
            return "baidu_obfuscated"
    return "unavailable"


def stored_md5_kind(item):
    """Older 32-hex checksums stay strict unless the original encoded value proves otherwise."""
    md5 = item.get("md5") or ""
    if item.get("md5_encoding") == "baidu_obfuscated":
        raw = item.get("md5_raw")
        if baidu_md5_encoding(raw) == "baidu_obfuscated" and normalize_baidu_md5(raw) == md5:
            return "baidu_obfuscated"
        return "unavailable"
    return "hex" if isinstance(md5, str) and re.fullmatch(r"[0-9a-f]{32}", md5) else "unavailable"


def normalize_item(raw):
    name = raw.get("server_filename", raw.get("filename", raw.get("name", "")))
    path = raw.get("path", "")
    fsid = str(raw.get("fsid", raw.get("fs_id", "")))
    size = raw.get("size", 0)
    is_dir = raw.get("isdir", raw.get("is_dir", False)) in (True, 1, "1")
    safe = supported_filename(name)
    try:
        share_path(path)
        integer(size, "文件大小")
    except StoreError:
        safe = False
        size = 0 if not isinstance(size, int) else size
    md5 = raw.get("md5", "")
    return {"fs_id": fsid, "name": name, "path": path, "size": size,
            "is_dir": is_dir, "supported": safe and not is_dir and bool(re.fullmatch(r"[1-9]\d*", fsid)),
            "md5": normalize_baidu_md5(md5), "md5_encoding": baidu_md5_encoding(md5),
            "md5_raw": md5.lower() if baidu_md5_encoding(md5) != "unavailable" else ""}


def download_progress(line, total):
    match = re.search(r"(?:下载中\s*)?(\d+(?:\.\d+)?)%", line)
    if not match:
        return None
    percent = min(100.0, max(0.0, float(match[1])))
    speed_match = re.search(r"([\d.]+)\s*([kKmMgGtT]?i?[bB])/s", line)
    speed = None
    if speed_match:
        unit = speed_match[2].lower()
        power = {"b": 0, "kb": 1, "mb": 2, "gb": 3, "tb": 4,
                 "kib": 1, "mib": 2, "gib": 3, "tib": 4}.get(unit, 0)
        speed = float(speed_match[1]) * (1024 if "i" in unit else 1000) ** power
    # Percentage comes from the transfer log, never from the preallocated file.
    return {"bytes": round(total * percent / 100), "total_bytes": total,
            "percent": percent, "speed_bps": speed}


class CommandRunner:
    def run(self, argv, timeout=90, cancel=None, progress=None):
        try:
            proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    stdin=subprocess.DEVNULL, shell=False, bufsize=0)
        except OSError:
            raise StoreError("百度工具无法启动，请检查容器中的 bdpan", 503)
        stdout = bytearray()
        stderr_tail = bytearray()
        overflow = threading.Event()

        def read_output():
            while block := proc.stdout.read(8192):
                if len(stdout) + len(block) <= 4 * 1024 * 1024:
                    stdout.extend(block)
                else:
                    overflow.set()

        def read_error():
            pending = b""
            while block := proc.stderr.read(4096):
                stderr_tail.extend(block)
                del stderr_tail[:-16384]
                pending += block
                pieces = re.split(b"[\r\n]", pending)
                pending = pieces.pop()[-16384:]
                if progress:
                    for part in pieces:
                        if part.strip():
                            progress(part.decode("utf-8", "replace"))
            if progress and pending.strip():
                progress(pending.decode("utf-8", "replace"))

        readers = [threading.Thread(target=read_output, daemon=True), threading.Thread(target=read_error, daemon=True)]
        for thread in readers:
            thread.start()
        deadline = time.monotonic() + timeout
        try:
            while proc.poll() is None:
                if cancel and cancel.is_set():
                    raise Cancelled()
                if time.monotonic() >= deadline:
                    raise StoreError("百度工具执行超时；已有云端提交不会自动重提", 504)
                if overflow.is_set():
                    raise StoreError("百度工具响应过大", 502)
                time.sleep(0.1)
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)
            for thread in readers:
                thread.join(timeout=3)
            proc.stdout.close()
            proc.stderr.close()
        # SIGTERM can end a child between poll() and parsing its stdout. A
        # shutdown/cancel must win over a partial or empty JSON response.
        if cancel and cancel.is_set():
            raise Cancelled()
        return parse_cli_json(stdout.decode("utf-8", "replace"), proc.returncode)


class BaiduClient:
    def __init__(self, command="bdpan", runner=None):
        self.command = command
        self.runner = runner or CommandRunner()
        self.authenticated = None
        self.auth_checked_at = 0

    def call(self, args, **kwargs):
        try:
            result = self.runner.run([self.command, *args, "--json", "--no-check-update",
                                      "--auth-flow", "cli", "--skill-name", "baidu-drive",
                                      "--skill-version", "1.7.8"], **kwargs)
        except StoreError as exc:
            if "百度授权不可用" in str(exc):
                self.authenticated = False
                self.auth_checked_at = time.monotonic()
            elif args and args[0] == "whoami":
                self.authenticated = None
                self.auth_checked_at = time.monotonic()
            raise
        if args and args[0] == "whoami":
            try:
                self.authenticated = inspect_whoami(result)["authenticated"]
            except ValueError:
                self.authenticated = None
        else:
            self.authenticated = True
        self.auth_checked_at = time.monotonic()
        return result

    def auth_status(self):
        if self.authenticated is not None and time.monotonic() - self.auth_checked_at < 60:
            return self.authenticated
        try:
            self.call(["whoami"], timeout=12)
        except StoreError:
            self.authenticated = None
        return self.authenticated

    def browse(self, url, password="", path="", page=1):
        args = ["transfer", "list", url, "--page", str(page), "--page-size", "100"]
        if password:
            args += ["-p", password]
        if path:
            args += ["--source-dir", path]
        result = self.call(args)
        data = unwrap(result)
        items = [normalize_item(x) for x in list_items(result) if isinstance(x, dict)]
        return {"items": items, "path": path, "page": page,
                "has_more": bool(data.get("has_more", len(items) == 100)) if isinstance(data, dict) else len(items) == 100}

    def transfer(self, url, password, fsid, target, cancel):
        args = ["transfer", "select", url, "--fsid", fsid, "-d", target]
        if password:
            args += ["-p", password]
        return unwrap(self.call(args, timeout=300, cancel=cancel))

    def cloud_files(self, path, *, start=None, limit=None):
        args = ["ls", path]
        if start is not None:
            args.extend(["--start", str(integer(start, "网盘分页起始位置"))])
        if limit is not None:
            args.extend(["--limit", str(integer(limit, "网盘分页数量", 1, 1000))])
        return [normalize_item(x) for x in list_items(self.call(args)) if isinstance(x, dict)]

    def download(self, remote, local, cancel, progress):
        return self.call(["download", remote, str(local)], timeout=7 * 86400, cancel=cancel, progress=progress)


class EngineClient:
    def __init__(self, base_url="http://127.0.0.1:19113"):
        parsed = urlsplit(base_url)
        if parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "::1", "localhost"}:
            raise StoreError("安装引擎必须位于同容器回环地址")
        self.base_url = base_url.rstrip("/")

    def request(self, path, data=None, timeout=15):
        body = json.dumps(data).encode() if data is not None else None
        request = Request(self.base_url + path, data=body, headers={"Content-Type": "application/json"})
        try:
            with urlopen(request, timeout=timeout) as response:
                result = json.loads(response.read(8 * 1024 * 1024))
        except HTTPError as exc:
            raise StoreError(f"安装引擎请求失败（HTTP {exc.code}）", 502)
        except (URLError, TimeoutError, OSError, ValueError):
            raise StoreError("安装引擎暂时不可达或响应无效", 503)
        if not isinstance(result, dict) or result.get("ok") is False or result.get("error"):
            raise StoreError("安装引擎：" + safe_error(result.get("error", "操作失败") if isinstance(result, dict) else "响应无效"), 502)
        return result

    def version(self):
        return self.request("/api/version", timeout=4)

    def request_image(self, path, timeout=10):
        """Read a bounded icon from the same loopback engine, never JSON."""
        if urlsplit(path).path not in {"/api/ps5/app-icon", "/api/ps5/game-icon"}:
            raise StoreError("不支持的主机图标接口")
        try:
            with urlopen(Request(self.base_url + path), timeout=timeout) as response:
                content_type = response.headers.get_content_type()
                content = response.read(2 * 1024 * 1024 + 1)
                if content_type not in {"image/png", "image/jpeg"} or not content:
                    raise StoreError("主机图标响应无效", 502)
                if len(content) > 2 * 1024 * 1024:
                    raise StoreError("主机图标超过大小限制", 413)
                return content
        except HTTPError as exc:
            if exc.code == 404:
                return None
            raise StoreError(f"主机图标读取失败（HTTP {exc.code}）", 502) from None
        except (URLError, TimeoutError, OSError):
            raise StoreError("主机图标暂时不可读取", 503) from None

    def readiness(self, address):
        return self.request("/api/ps5/readiness?" + urlencode({"addr": address}), timeout=8)

    def volumes(self, address):
        return self.request("/api/ps5/volumes?" + urlencode({"addr": address}), timeout=8)

    def parse(self, path):
        return self.request("/api/pkg/parse-split", {"path": str(path)}, timeout=60)

    def apps(self, address):
        return self.request("/api/ps5/apps/installed?" + urlencode({"addr": address}))

    def installed(self, address, title_id):
        return self.request("/api/pkg/installed?" + urlencode({"addr": address, "title_id": title_id}))

    def preflight(self, address, package, size):
        return self.request("/api/pkg/install/preflight?" + urlencode({
            "addr": address, "content_id": package["content_id"], "package_type": package["package_type"],
            "expected_size": size, "package_fingerprint": package["fingerprint"]}))

    def install(self, address, path, package):
        return self.request("/api/pkg/install", {
            "ps5_addr": address, "source": {"host_file": str(path)},
            "content_id": package["content_id"], "title_id": package["title_id"],
            "category": {"update": "gp", "dlc": "ac"}.get(package_role(package), package["category"]),
            "package_app_ver": package.get("app_ver", ""),
            "options": {"delete_source_copy_after": False, "console_path_fallback": False,
                        "allow_destructive_reinstall": False}}, timeout=60)

    def job_status(self, job_id):
        return self.request("/api/pkg/install/status?" + urlencode({"job": job_id}))


@dataclass
class Config:
    data_dir: Path = Path("/state")
    download_root: Path = Path("/downloads")
    web_dir: Path = Path(__file__).resolve().parent / "web"
    ps5_addr: str = ""
    host: str = "0.0.0.0"
    port: int = 7080
    engine_url: str = "http://127.0.0.1:19113"
    bdpan_command: str = "bdpan"
    cloud_timeout: float = 1800
    console_timeout: float = 900
    install_timeout: float = 86400
    poll_interval: float = 3
    baidu_retry_delays: tuple = (15, 45, 120)

    @classmethod
    def from_env(cls):
        return cls(data_dir=Path(os.environ.get("STORE_DATA_DIR", "/state")),
                   download_root=Path(os.environ.get("STORE_DOWNLOAD_ROOT", "/downloads")),
                   web_dir=Path(os.environ.get("STORE_WEB_DIR", str(Path(__file__).resolve().parent / "web"))),
                   ps5_addr=os.environ.get("PS5_ADDR", ""),
                   host=os.environ.get("STORE_BIND", "0.0.0.0"), port=int(os.environ.get("STORE_PORT", "7080")),
                   engine_url=os.environ.get("STORE_ENGINE_URL", "http://127.0.0.1:19113"),
                   bdpan_command=os.environ.get("BDPAN_BIN", "bdpan"))


class Database:
    def __init__(self, path):
        self.lock = threading.RLock()
        self.conn = sqlite3.connect(path, check_same_thread=False, timeout=20)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript("""
            CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS catalog (id TEXT PRIMARY KEY, body TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS torrent_files (digest TEXT PRIMARY KEY, filename TEXT NOT NULL, content BLOB NOT NULL);
            CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, phase TEXT NOT NULL,
                created_at TEXT NOT NULL, body TEXT NOT NULL);
        """)
        self.conn.commit()

    def setting(self, key, default=None):
        with self.lock:
            row = self.conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def set_setting(self, key, value):
        with self.lock, self.conn:
            self.conn.execute("INSERT OR REPLACE INTO settings VALUES (?,?)", (key, json.dumps(value)))

    def items(self, table):
        if table not in {"jobs", "catalog"}:
            raise ValueError("invalid table")
        with self.lock:
            order = " ORDER BY created_at DESC, rowid DESC" if table == "jobs" else " ORDER BY rowid"
            return [json.loads(row[0]) for row in self.conn.execute("SELECT body FROM " + table + order)]

    def add_catalog(self, item, torrent=None):
        with self.lock, self.conn:
            if torrent is not None:
                self.conn.execute("INSERT OR IGNORE INTO torrent_files VALUES (?,?,?)", torrent)
            self.conn.execute("INSERT OR IGNORE INTO catalog VALUES (?,?)", (item["id"], json.dumps(item, ensure_ascii=False)))

    def get_job(self, job_id):
        with self.lock:
            row = self.conn.execute("SELECT body FROM jobs WHERE id=?", (job_id,)).fetchone()
        if not row:
            raise StoreError("任务不存在", 404)
        return json.loads(row[0])

    def save_job(self, job):
        with self.lock, self.conn:
            self.conn.execute("""INSERT INTO jobs VALUES (?,?,?,?) ON CONFLICT(id) DO UPDATE SET
                              phase=excluded.phase, created_at=excluded.created_at, body=excluded.body""",
                              (job["id"], job["phase"], job["created_at"], json.dumps(job, ensure_ascii=False)))

    def update(self, job_id, **changes):
        with self.lock:
            job = self.get_job(job_id)
            job.update(changes, updated_at=timestamp())
            self.save_job(job)
            return job


class StoreApp:
    def __init__(self, config=None, baidu=None, engine=None):
        self.config = config or Config.from_env()
        self.config.data_dir = Path(self.config.data_dir)
        self.config.download_root = Path(self.config.download_root)
        self.config.web_dir = Path(self.config.web_dir)
        self.config.data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.token = self._private_file(self.config.data_dir / "admin-token", secrets.token_urlsafe(36))
        self.db = Database(self.config.data_dir / "store.sqlite3")
        self.root = self.config.download_root.absolute()
        if self.root.is_symlink() or not self.root.is_dir():
            raise StoreError("下载根目录必须由部署预先挂载，服务不会创建替代目录", 503)
        self.root_resolved = self.root.resolve()
        self.storage_id = self.db.setting("storage_id")
        if not self.storage_id:
            self.storage_id = secrets.token_hex(24)
            marker = self.root / ".ps5-store-storage-id"
            if marker.exists() or marker.is_symlink():
                raise StoreError("下载目录已有其他实例标记，请核对持久化状态", 409)
            self._private_file(marker, self.storage_id)
            self.db.set_setting("storage_id", self.storage_id)
        self.check_storage()
        if self.db.setting("ps5_addr") is None:
            self.db.set_setting("ps5_addr", valid_console_address(self.config.ps5_addr) if self.config.ps5_addr else "")
        if self.db.setting("retain_hours") is None:
            self.db.set_setting("retain_hours", 24)
        self.baidu = baidu or BaiduClient(self.config.bdpan_command)
        self.cloud_accounts = CloudAccounts(self.baidu)
        self.fnos = FnosStore(self.root, self.config.data_dir)
        self.engine = engine or EngineClient(self.config.engine_url)
        self.control_lock = threading.RLock()
        # Share validation may take time. Serialize creation independently so
        # duplicate HTTP requests cannot validate/create twice or block cancel.
        self.job_creation_lock = threading.Lock()
        self.cloud = CloudControl(self)
        self.cloud.rebuild_fnos()
        self.cloud_library = CloudLibrary(self, sys.modules[__name__])
        self.active_jobs = set()
        # Never persist hash proofs or share them across worker attempts. On
        # Windows st_ctime is creation time, so keep the conservative full read.
        self._hash_cache_supported = os.name == "posix"
        self._hash_runs = threading.local()
        self.stop_event = threading.Event()
        self.wake = threading.Event()
        self.cancel_events = {}
        self.worker = None
        self.cleanup_worker = None
        self.cleanup_wake = threading.Event()
        self.cleanup_jobs = set()
        self.cleanup_interval = 30
        self._cleanup_run_lock = threading.Lock()
        self.status_cache = (0, None)
        self.status_lock = threading.Lock()
        self.connection = ConsoleConnection(self, valid_console_address, safe_error)
        self.cache = CacheManager(self)
        self.archives = ArchiveJobs(self, sys.modules[__name__])
        self.bundles = PackageBundles(self, sys.modules[__name__])
        self.plans = InstallPlans(self, sys.modules[__name__])
        self.components = ComponentInstaller(self, sys.modules[__name__])
        self.sources = ResourceSources(self.config.data_dir / "resources", catalog_upsert=self.upsert_resource)
        if not self.db.setting("default_sources_initialized", False):
            if not self.sources.list_sources():
                self.sources.create_source({"name": "奥德标计划", "seed_urls": ["https://2468c.com/"],
                                            "enabled": True, "max_pages": 1000, "max_depth": 10, "qr_enabled": True,
                                            "sync_mode": "full", "sync_interval_hours": 24})
            # A deleted default is a user choice, never recreated on restart.
            self.db.set_setting("default_sources_initialized", True)
        self.resource_search = ResourceSearch(self.config.data_dir / "resources", self.sources)
        self.console = ConsoleManager(self.engine, lambda: self.db.setting("ps5_addr"),
                                      cleanup_roots=self.db.setting("console_cleanup_roots", ["/data/ps5-store"]),
                                      cover_cache=self.sources.cover_cache)
        for job in self.db.items("jobs"):
            resumable_retry = (job["phase"] in {"validating", "transferring_cloud", "downloading", "interrupted"}
                               and any(r.get("state") in {"waiting", "running"} for r in (job.get("baidu_retry_state") or {}).values())
                               and not job.get("cancel_requested")
                               and not job.get("install_attempted") and not job.get("engine_job"))
            if resumable_retry:
                self.db.update(job["id"], phase="queued", error=None)
            elif job["phase"] in RUNNING:
                changes = {"phase": "interrupted", "error": "服务重启中断了任务。重试将先核验已有文件及远端状态。"}
                if (job.get("verification") or {}).get("state") == "hashing":
                    changes["verification"] = {**job["verification"], "state": "interrupted", "updated_at": timestamp()}
                self.db.update(job["id"], **changes)

    @staticmethod
    def _private_file(path, initial):
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            if path.is_symlink() or not path.is_file():
                raise StoreError("状态文件不是普通文件", 500)
        else:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(initial + "\n")
        if os.name != "nt":
            os.chmod(path, 0o600)
        value = path.read_text(encoding="utf-8").strip()
        if not value or len(value) > 1024:
            raise StoreError("状态文件内容无效", 500)
        return value

    def check_storage(self):
        marker = self.root / ".ps5-store-storage-id"
        try:
            valid = (self.root.is_dir() and not self.root.is_symlink() and self.root.resolve() == self.root_resolved
                     and marker.is_file() and not marker.is_symlink()
                     and marker.read_text(encoding="utf-8").strip() == self.storage_id)
        except OSError:
            valid = False
        if not valid:
            raise StoreError("下载存储未挂载或身份标记不匹配，已停止写入", 503)

    def job_paths(self, job, create=False):
        self.check_storage()
        if not re.fullmatch(r"[0-9a-f]{32}", job["id"]):
            raise StoreError("任务目录标识无效", 409)
        filename = valid_filename(job["filename"])
        parent = self.root
        subdir = download_subdir(job.get("download_subdir", ""))
        for component in subdir.split("/") if subdir else []:
            parent = parent / component
            if parent.is_symlink():
                raise StoreError("下载子目录不能是符号链接", 409)
            if create:
                parent.mkdir(exist_ok=True, mode=0o700)
            if not parent.is_dir() or not parent.resolve().is_relative_to(self.root_resolved):
                raise StoreError("下载子目录不可用", 409)
        directory = parent / job["id"]
        if create and not directory.exists() and not directory.is_symlink():
            directory.mkdir(mode=0o700)
            self._private_file(directory / ".owner", job["owner"])
        if directory.is_symlink() or not directory.is_dir() or directory.resolve().parent != parent.resolve():
            raise StoreError("任务目录不在应用管理范围内", 409)
        owner = directory / ".owner"
        if owner.is_symlink() or not owner.is_file() or owner.read_text(encoding="utf-8").strip() != job["owner"]:
            raise StoreError("任务目录所有权标记不匹配", 409)
        final = directory / filename
        temporary = directory / ("." + filename + ".part")
        for file in (final, temporary):
            if file.is_symlink() or file.resolve().parent != directory.resolve():
                raise StoreError("任务文件路径不安全", 409)
        return directory, final, temporary

    def settings(self):
        fnos = self.fnos.check()
        return {"ps5_addr": self.db.setting("ps5_addr"), "retain_hours": self.db.setting("retain_hours", 24),
                "download_root": str(self.root), "download_subdir": self.db.setting("download_subdir", ""),
                "auto_cleanup": self.db.setting("auto_cleanup", True),
                "download_backend": self.db.setting("download_backend", "bdpan"),
                "fnos_available": fnos["auth_state"] == "valid" and fnos["verified_mapping"],
                "console_cleanup_roots": self.db.setting("console_cleanup_roots", ["/data/ps5-store"])}

    def fnos_account(self, force=False):
        return {**self.fnos.check(force=force), "download_backend": self.db.setting("download_backend", "bdpan")}

    def change_settings(self, data):
        if set(data) - {"ps5_addr", "retain_hours", "download_subdir", "auto_cleanup", "console_cleanup_roots", "download_backend"}:
            raise StoreError("包含不支持的设置字段")
        backend = data.get("download_backend")
        if "download_backend" in data:
            if not isinstance(backend, str) or backend not in {"bdpan", "fnos"}:
                raise StoreError("下载引擎无效")
            if backend == "fnos":
                try:
                    self.fnos.require_available()
                except FnosError as exc:
                    raise StoreError(str(exc), exc.status) from None
        address = valid_console_address(data["ps5_addr"]) if "ps5_addr" in data else None
        retain = integer(data["retain_hours"], "保留小时数", -1, 87600) if "retain_hours" in data else None
        subdir = download_subdir(data["download_subdir"]) if "download_subdir" in data else None
        if "auto_cleanup" in data and not isinstance(data["auto_cleanup"], bool):
            raise StoreError("自动清理开关必须为布尔值")
        manager = None
        if "console_cleanup_roots" in data:
            roots = data["console_cleanup_roots"]
            if not isinstance(roots, list) or len(roots) > 16 or any(not isinstance(p, str) for p in roots):
                raise StoreError("PS5 清理目录必须是最多 16 个专用子目录")
            try:
                manager = ConsoleManager(self.engine, lambda: self.db.setting("ps5_addr"), cleanup_roots=roots,
                                         cover_cache=self.sources.cover_cache)
            except (ValueError, ConsoleError):
                raise StoreError("PS5 清理目录必须是存储卷下的专用子目录，不能包含系统、应用、存档或配置目录")
        with self.control_lock:
            if address and any(j["phase"] == "installing" for j in self.db.items("jobs")):
                raise StoreError("正在安装，暂不能更改主机地址", 409)
            if subdir is not None:
                parent = self.root
                self.check_storage()
                for component in subdir.split("/") if subdir else []:
                    parent = parent / component
                    if parent.is_symlink() or (parent.exists() and not parent.is_dir()):
                        raise StoreError("下载子目录不是安全目录", 409)
            if address:
                self.db.set_setting("ps5_addr", address)
            if backend is not None:
                self.db.set_setting("download_backend", backend)
            if retain is not None:
                self.db.set_setting("retain_hours", retain)
            if subdir is not None:
                self.db.set_setting("download_subdir", subdir)
            if "auto_cleanup" in data:
                self.db.set_setting("auto_cleanup", data["auto_cleanup"])
            if manager is not None:
                self.db.set_setting("console_cleanup_roots", list(manager.cleanup_roots))
                self.console = manager
        self.status_cache = (0, None)
        return self.settings()

    def add_catalog(self, data, local_torrent=False):
        title = data.get("title", "")
        if not isinstance(title, str) or not title.strip() or len(title) > 200:
            raise StoreError("请输入 1–200 字的名称")
        source = data.get("source_url", "")
        if source:
            if not isinstance(source, str) or len(source) > 2048:
                raise StoreError("来源网页无效")
            try:
                parsed = urlsplit(source)
            except ValueError as exc:
                raise StoreError("来源网页无效") from exc
            if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
                raise StoreError("来源网页必须是 HTTP/HTTPS 链接")
        torrent = None
        if local_torrent:
            filename = data.get("filename")
            try:
                content = uploaded_torrent(filename, data.get("content"))
            except ValueError as exc:
                raise StoreError(str(exc)) from exc
            digest = hashlib.sha256(content).hexdigest()
            torrent = (digest, filename, content)
            link = {"provider": "torrent", "share_url": "/api/catalog/torrents/" + digest,
                    "share_pwd": "", "torrent_filename": filename}
        else:
            link = resource_link(data.get("share_url"), password=data.get("share_pwd", ""), allow_direct=True)
            if not link:
                raise StoreError("资源链接或提取码无效，请检查分享地址、文件直链或磁力链接")
        item = {"id": uuid.uuid4().hex, "title": title.strip(), "platform": "待识别", "description": "手动添加",
                **link, "source_url": source, "cover": "", "title_id": ""}
        self.db.add_catalog(item, torrent)
        return item

    def upsert_resource(self, item):
        """Update one source record without discarding other sources' evidence."""
        if item.get("source_kind") == "dabings":
            return self._upsert_dabings_resource(item)
        link = resource_link(item.get("share_url"), password=item.get("share_pwd", ""), allow_direct=item.get("provider") == "direct")
        if not link:
            raise StoreError("资源站返回的资源入口无效")
        url = link["share_url"]
        item = {**item, **link}
        with self.db.lock, self.db.conn:
            records = self.db.items("catalog")
            identity = (item.get("source_id", ""), item.get("source_url", ""), url)
            if item.get("source_id"):
                # The old share-wide merge could keep an unrelated record's ID.
                # Match its actual provenance before trusting the requested ID.
                matches = [x for x in records if
                           (x.get("source_id", ""), x.get("source_url", ""), x.get("share_url")) == identity]
                existing = next((x for x in matches if x["id"] == item["id"]), matches[0] if matches else None)
            else:
                existing = next((x for x in records if x["id"] == item["id"] and not x.get("source_id")), None)
            if existing:
                item["id"] = existing["id"]
                if not item.get("cover"):
                    item["cover"] = existing.get("cover", "")
            else:
                # A legacy row for source B may occupy source A's stable ID.
                # Preserve B and choose a stable alternative for A. Subsequent
                # syncs match A by provenance, including this alternative ID.
                occupied = {x["id"] for x in records}
                suffix = 0
                while item["id"] in occupied:
                    payload = "catalog-record\0" + "\0".join(identity) + "\0" + str(suffix)
                    item["id"] = "source-" + hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]
                    suffix += 1
            manual = next((x for x in records if not x.get("source_id") and x.get("share_url") == url), None)
            if manual and item.get("source_id"):
                # User-chosen names remain useful, but never borrow a source's
                # package-format claims or title ID from another record.
                for key in ("title", "description"):
                    item[key] = manual.get(key) or item.get(key, "")
                platform = item.get("platform", "")
                explicit_platform = bool(platform) and all(
                    part.strip().upper() in {"PS4", "PS5", "PSVR"} for part in platform.split("/"))
                if manual.get("platform", "") in {"", "待识别"} and explicit_platform:
                    manual["platform"] = platform
                if not manual.get("cover") and item.get("cover"):
                    manual["cover"] = item["cover"]
                self.db.conn.execute("UPDATE catalog SET body=? WHERE id=?",
                                     (json.dumps(manual, ensure_ascii=False), manual["id"]))
            self.db.conn.execute("INSERT OR REPLACE INTO catalog VALUES (?,?)", (item["id"], json.dumps(item, ensure_ascii=False)))

    def _upsert_dabings_resource(self, item):
        """Keep one stable variant before and after its user-requested unlock."""
        if not (item.get("source_id") and item.get("source_remote_id") and item.get("id")):
            raise StoreError("资源站游戏标识无效")
        item = dict(item)
        unresolved = item.get("source_resolve_required") is True
        if unresolved:
            if item.get("share_url") or item.get("provider") != "source":
                raise StoreError("待获取的资源站入口无效")
        else:
            link = resource_link(item.get("share_url"), password=item.get("share_pwd", ""))
            if not link:
                raise StoreError("资源站返回的资源链接无效")
            item.update(link)
        with self.db.lock, self.db.conn:
            records = self.db.items("catalog")
            same = [x for x in records if x.get("source_id") == item["source_id"]
                    and x.get("source_remote_id") == item["source_remote_id"]]
            previous = next((x for x in same if x["id"] == item["id"]), None)
            if previous and unresolved and not previous.get("source_resolve_required"):
                # A metadata refresh must never invalidate an already unlocked link.
                for field in ("provider", "share_url", "share_pwd", "source_resolve_required"):
                    item[field] = previous.get(field)
            if previous and not item.get("cover"):
                item["cover"] = previous.get("cover", "")
            if not previous and any(x["id"] == item["id"] for x in records):
                raise StoreError("资源站条目标识与已有记录冲突", 409)
            self.db.conn.execute("INSERT OR REPLACE INTO catalog VALUES (?,?)",
                                 (item["id"], json.dumps(item, ensure_ascii=False)))

    def resolve_resource(self, item_id):
        item = next((x for x in self.db.items("catalog") if x["id"] == item_id), None)
        if not item or item.get("source_kind") != "dabings":
            raise StoreError("待获取的资源站资源不存在", 404)
        if not item.get("source_resolve_required"):
            return {"items": [item]}
        return self.sources.resolve_source_item(item["source_id"], item["source_remote_id"], allow_unlock=True)

    def console_mutation(self, operation, data):
        with self.control_lock:
            if any(j["phase"] in {"waiting_console", "installing"} or
                   (j.get("install_attempted") and not j.get("installation_verified"))
                   for j in self.db.items("jobs")):
                raise StoreError("存在进行中或结果未确认的安装，暂不能删除主机内容；请先核验安装任务", 409)
            if operation == "preview":
                return self.console.preview(data)
            result = self.console.execute(data.get("confirmation_token"))
            self.status_cache = (0, None)
            return result

    def browse(self, data):
        url, password = normalize_share(data.get("share_url"), data.get("share_pwd", ""))
        path = share_path(data.get("path", ""))
        page = integer(data.get("page", 1), "页码", 1, 10000)
        result = self.baidu.browse(url, password, path, page)
        groups = self.archives.browse(url, password, path, result)
        return {**result, "archives": groups, "items": [{k: v for k, v in x.items() if k != "md5"} for x in result["items"]]}

    def validate_selected(self, url, password, selected, job_id=None):
        if not isinstance(selected, dict):
            raise StoreError("请选择分享中的原始 PKG/FPKG 文件")
        name = valid_filename(selected.get("name"))
        if not supported_filename(name):
            raise StoreError("只支持原始 .pkg 或 .fpkg 文件")
        size = integer(selected.get("size"), "文件大小")
        path = share_path(selected.get("path"))
        fsid = str(selected.get("fs_id", ""))
        if not re.fullmatch(r"[1-9]\d*", fsid) or not path or posixpath.basename(path) != name:
            raise StoreError("文件标识或路径不匹配")
        parent = posixpath.dirname(path)
        parent = "" if parent == "/" else parent
        for page in range(1, 101):
            query = lambda: self.baidu.browse(url, password, parent, page)
            response = self._baidu_call(job_id, f"share:{page}", "读取分享目录", query) if job_id else query()
            for actual in response["items"]:
                if str(actual["fs_id"]) == fsid:
                    if not actual.get("supported") or any(actual.get(k) != v for k, v in (("name", name), ("path", path), ("size", size))):
                        raise StoreError("分享文件已变化或请求与服务器列表不符，请重新浏览", 409)
                    return actual
            if not response.get("has_more"):
                break
        raise StoreError("在分享目录中未找到所选文件，请重新浏览", 409)

    def public_job(self, job):
        value = {key: job.get(key) for key in PUBLIC_JOB_FIELDS}
        value.update(self.plans.public_job_fields(job))
        value.update(package_bundle=self.bundles.public(job), bundle_current=job.get("bundle_current"))
        value["cleanup_state"] = ("cleaned" if job.get("cleaned_at") else
            "checking" if job["id"] in self.cleanup_jobs else
            "pending" if job.get("phase") == "completed" and job.get("installation_verified") is True
                and job.get("download_verified") is True and job.get("cleanup_at") is not None else None)
        value["cleanup_detail"] = ("正在核验 NAS 缓存的所有权与完整性；核验完成后清理到期文件" if
                                   value["cleanup_state"] == "checking" else None)
        value["download_backend"] = job.get("download_backend", "bdpan")
        value["can_cancel"] = (job["phase"] not in TERMINAL and job["phase"] not in {"installing", "cancelling"}
                               and not job.get("engine_job") and not job.get("install_attempted"))
        value["can_recheck"] = (job["phase"] in {"failed", "interrupted"} and bool(job.get("engine_job"))
                                and job.get("install_attempted") is True and not job.get("cleaned_at"))
        value["can_use_installed_base"] = (bool(job.get("plan_id")) and job.get("component_role") == "base"
            and job.get("mode") == "download_install" and job["phase"] in {"queued", "cancelled", "failed", "interrupted", "ready_to_install"}
            and not job.get("engine_job") and not job.get("install_attempted")
            and job["id"] not in self.active_jobs and job["id"] not in self.cleanup_jobs)
        return value

    def create_job(self, data, *, library=False):
        with self.job_creation_lock:
            if library:
                if data.get("channel") not in ("bdpan", "fnos"):
                    raise StoreError("请选择已授权的网盘下载通道")
                if self.cloud.busy(data["channel"]):
                    raise StoreError("网盘正在授权，请稍后再创建任务", 409)
            else:
                self.cloud.job_guard()
            return self._create_job(data, library=library)

    def _create_job(self, data, *, library=False, persist=True):
        self.check_storage()
        channel = data["channel"] if library else self.db.setting("download_backend", "bdpan")
        url, password = ("", "") if library else normalize_share(data.get("share_url"), data.get("share_pwd", ""))
        mode = data.get("mode", "download_install")
        if mode not in {"download", "download_install"}:
            raise StoreError("任务模式无效")
        retain = integer(data.get("retain_hours", self.db.setting("retain_hours", 24)), "保留小时数", -1, 87600)
        is_archive = data.get("archive", False)
        if not isinstance(is_archive, bool):
            raise StoreError("压缩包选择标记无效")
        archive_password = self.archives.password(data.get("archive_password", "")) if is_archive or library else ""
        request_id = data.get("request_id")
        request_fingerprint = None
        if "request_id" in data:
            if not isinstance(request_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{16,128}", request_id):
                raise StoreError("request_id 须为 16 至 128 位字母、数字、连字符或下划线")
            file = data if library else data.get("file")
            if not isinstance(file, dict):
                raise StoreError("请选择安装包或完整压缩包")
            # Hash only effective client inputs. Config defaults are represented
            # by their omission so replay stays valid after settings change.
            # This fingerprint and all request secrets remain private job data.
            request = {"share_url": url, "share_pwd": password, "mode": mode, "archive": is_archive,
                       "archive_password": archive_password, "title": data.get("title") or None,
                       "retain_hours": data.get("retain_hours", "default"),
                       "file": {key: file.get(key) for key in ("name", "path", "size")}}
            request["file"]["fs_id"] = str(file.get("fs_id", ""))
            if library:
                request["library_channel"] = channel
            request_fingerprint = hashlib.sha256(json.dumps(request, ensure_ascii=False, sort_keys=True,
                                                          separators=(",", ":")).encode("utf-8")).hexdigest()
            for old in self.db.items("jobs"):
                if old.get("request_id") == request_id:
                    if not hmac.compare_digest(old.get("request_fingerprint", ""), request_fingerprint):
                        raise StoreError("这个 request_id 已用于不同的任务参数，请为新的选择创建新标识", 409)
                    return self.public_job(old)
        if library:
            selected, group = self.cloud_library.resolve(channel, data.get("path"), data.get("fs_id"))
            if group:
                self._check_filed_archive(channel, selected, group)
        else:
            group = self.archives.validate(url, password, data.get("file")) if is_archive else None
            selected = (next(m for m in group["members"] if m["name"] == group["entry_name"]) if group
                        else self.validate_selected(url, password, data.get("file")))
        title = data.get("title") or selected["name"]
        if not isinstance(title, str) or len(title) > 200:
            raise StoreError("任务名称过长")
        with self.control_lock:
            for old in self.db.items("jobs"):
                if (old["share_url"] == url and (not library or old.get("download_backend") == channel)
                        and old.get("archive_source", old["file"])["fs_id"] == selected["fs_id"] and old["phase"] not in TERMINAL):
                    raise StoreError("这个文件已有未结束的任务", 409)
            job_id = uuid.uuid4().hex
            job = {"id": job_id, "owner": secrets.token_hex(24), "title": title, "filename": selected["name"],
                   "download_backend": channel,
                   "cloud_revisions": self.cloud.revisions(),
                   "download_subdir": self.db.setting("download_subdir", ""),
                   "phase": "queued", "percent": None, "mode": mode, "retain_hours": retain,
                   "share_url": url, "share_pwd": password, "file": selected,
                   "download": {"bytes": 0, "total_bytes": selected["size"], "speed_bps": None, "percent": None},
                   "transfer": {"bytes": 0, "total_bytes": selected["size"], "percent": None},
                   "installation": {"state": "not_started", "verdict": None, "path": None},
                   "error": None, "created_at": timestamp(), "updated_at": timestamp(),
                   "cloud_dir": "/apps/bdpan" + self._game_cloud_dir(title, job_id), "cloud_attempted": False,
                   "cloud_verified": False, "download_verified": False,
                   "cleanup_at": None, "cleaned_at": None, "cleanup_error": None}
            if group:
                self.archives.initialize(job, group, archive_password)
            if library:
                job["source_kind"] = "cloud_library"
            else:
                job["cloud_layout"] = "game"
            if request_id is not None:
                job.update(request_id=request_id, request_fingerprint=request_fingerprint)
            if persist:
                self.db.save_job(job)
        if persist:
            self.wake.set()
            return self.public_job(job)
        return job

    @staticmethod
    def _game_cloud_dir(title, job_id):
        folder = re.sub(r'[<>:"/\\|?*\x00-\x1f\x7f]', "_", title).strip(" .")
        folder = "".join(c for c in folder if unicodedata.category(c) not in {"Cc", "Cf"})
        folder = folder.encode("utf-8")[:160].decode("utf-8", "ignore").strip(" .") or "游戏"
        return f"/PS5/{folder}-{job_id[:8]}"

    def _check_filed_archive(self, channel, selected, group):
        # Consecutive filenames alone cannot reveal missing trailing volumes.
        # For directories filled by this store the original manifest is known.
        folder = posixpath.dirname(selected["path"])
        for source in self.db.items("jobs"):
            if (source.get("source_kind") == "cloud_library" or not source.get("archive_files")
                    or source.get("download_backend", "bdpan") != channel):
                continue
            target = (self._game_cloud_dir(source["title"], source["id"]) if channel == "fnos"
                      else source.get("cloud_dir"))
            if folder == target and selected["name"] == source["archive_source"]["name"]:
                expected = {(v["name"], v["size"]) for v in source["archive_files"]}
                actual = {(v["name"], v["size"]) for v in group["members"]}
                if actual != expected:
                    raise StoreError(f"这个游戏目录已归集 {len(actual & expected)} / {len(expected)} 卷，请等分卷齐全后再下载", 409)

    def action(self, job_id, action, data=None):
        # Cancellation must not wait for a different request's slow share
        # validation. Only re-enqueue operations serialize with auth changes.
        if action in {"retry", "install", "recheck"}:
            with self.job_creation_lock:
                return self._action(job_id, action, data)
        return self._action(job_id, action, data)

    def _action(self, job_id, action, data=None):
        with self.control_lock:
            job = self.db.get_job(job_id)
            if job_id in self.cleanup_jobs:
                raise StoreError("任务缓存正在自动清理，请稍后刷新", 409)
            if action == "cancel":
                if job["phase"] == "cancelling":
                    raise StoreError("正在确认飞牛下载停止，请等待", 409)
                if job["phase"] == "installing" or job.get("engine_job") or job.get("install_attempted"):
                    raise StoreError("PS5 可能仍在安装，不能安全取消；请等待核验结果", 409)
                if job["phase"] in TERMINAL:
                    raise StoreError("当前任务已结束，不能取消", 409)
                result = ({"phase": "cancelling", "error": None}
                          if job.get("download_backend") == "fnos" and job_id in self.active_jobs
                          else self._cancel_result(job_id))
                # An unconfirmed pause may end as interrupted. Preserve the
                # user's stop intent so stale retry records cannot auto-resume.
                job = self.db.update(job_id, **result, cancel_requested=True)
                self.cancel_events.setdefault(job_id, threading.Event()).set()
            elif action in {"retry", "install", "recheck"}:
                self.cloud.job_guard(job)
                allowed = {"failed", "interrupted"} if action in {"retry", "recheck"} else {"ready_to_install"}
                if job["phase"] not in allowed:
                    raise StoreError("当前任务状态不支持此操作", 409)
                if action == "recheck" and not self.public_job(job)["can_recheck"]:
                    raise StoreError("只能复核已保存安装作业的任务，不会重新提交安装", 409)
                if job.get("cleaned_at"):
                    raise StoreError("本地文件已按保留策略清理，请创建新任务", 409)
                self.cancel_events[job_id] = threading.Event()
                changes = {"phase": "queued", "error": None, "cancel_requested": False}
                if action == "retry":
                    changes.update(retry=None, baidu_retry_state={})
                    if (job.get("verification") or {}).get("state") in {"failed", "interrupted", "cancelled"}:
                        changes["verification"] = None
                if data is not None and "archive_password" in data:
                    if not job.get("archive"):
                        raise StoreError("这个任务不是压缩包任务")
                    changes["archive_password"] = self.archives.password(data["archive_password"])
                if action == "install":
                    if job.get("plan_id") and job.get("component_role") == "unknown":
                        raise StoreError("请重新创建安装计划并确认本体、补丁或 DLC 类型", 409)
                    self.bundles.prepare_install(job_id)
                    changes["mode"] = "download_install"
                job = self.db.update(job_id, **changes)
                self.wake.set()
            else:
                raise StoreError("操作不存在", 404)
        return self.public_job(job)

    def status(self):
        with self.status_lock:
            return self._read_status()

    def _read_status(self):
        cache_time, cached = self.status_cache
        if cached is not None and time.monotonic() - cache_time < 15:
            return cached
        address = self.db.setting("ps5_addr")
        result = {"console": {"address": address, "ready": False, "detail": "尚未连接", "volumes": []},
                  "engine": {"version": None, "online": False}, "storage": {"path": str(self.root), "free_bytes": None},
                  "download": {"authenticated": None},
                  "capabilities": {"target_selection": False, "installation_percent": False}}
        try:
            self.check_storage()
            result["storage"]["free_bytes"] = shutil.disk_usage(self.root).free
        except (StoreError, OSError) as exc:
            result["storage"]["error"] = safe_error(exc)
        try:
            version = self.engine.version()
            result["engine"] = {"version": version.get("version"), "online": True}
            if address:
                ready = self.engine.readiness(address)
                result["console"]["ready"] = ready.get("ready") is True
                result["console"]["detail"] = safe_error(ready.get("detail") or ready.get("reason") or ("安装服务已就绪" if result["console"]["ready"] else "等待 PS5 安装服务"))
                volumes = self.engine.volumes(address)
                result["console"]["volumes"] = volumes.get("volumes", [])
            else:
                result["console"]["detail"] = "尚未配置主机，请到主机游戏页面连接 PS5"
        except StoreError as exc:
            result["console"]["detail"] = safe_error(exc)
        try:
            result["download"]["authenticated"] = self.baidu.auth_status()
        except StoreError:
            pass
        self.status_cache = (time.monotonic(), result)
        return result

    def start(self):
        self.sources.start()
        self.resource_search.start()
        if not self.cleanup_worker or not self.cleanup_worker.is_alive():
            self.cleanup_worker = threading.Thread(target=self._cleanup_worker, name="store-cleanup", daemon=True)
            self.cleanup_worker.start()
        if self.worker and self.worker.is_alive():
            return
        self.worker = threading.Thread(target=self._worker, name="store-worker", daemon=True)
        self.worker.start()

    def close(self):
        self.stop_event.set()
        self.cloud.close()
        with self.control_lock:
            for job in self.db.items("jobs"):
                if job["phase"] in RUNNING and job["phase"] != "installing":
                    self.cancel_events.setdefault(job["id"], threading.Event()).set()
        self.wake.set()
        self.cleanup_wake.set()
        self.resource_search.close()
        self.sources.close()
        if self.worker:
            self.worker.join(timeout=8)
        if self.cleanup_worker:
            self.cleanup_worker.join(timeout=8)

    def _checkpoint(self, job_id):
        if self.stop_event.is_set():
            raise StoreError("服务停止，任务待恢复核验", 503)
        if self.cancel_events.setdefault(job_id, threading.Event()).is_set():
            raise Cancelled()

    def _phase(self, job_id, phase, **extra):
        with self.control_lock:
            self._checkpoint(job_id)
            extra.setdefault("percent", None)
            return self.db.update(job_id, phase=phase, **extra)

    def _pause(self, job_id):
        self.stop_event.wait(self.config.poll_interval)
        self._checkpoint(job_id)

    def _retry_record(self, job_id, key, value):
        with self.control_lock:
            self._checkpoint(job_id)
            job = self.db.get_job(job_id)
            records = dict(job.get("baidu_retry_state") or {})
            records[key] = value
            self.db.update(job_id, baidu_retry_state=records, retry=value, error=None)

    def _wait_baidu_retry(self, job_id, until):
        while True:
            self._checkpoint(job_id)
            remaining = until - time.time()
            if remaining <= 0:
                return
            self.stop_event.wait(min(remaining, .25))

    def _restore_baidu_retry(self, job_id, key):
        # A download retry may first re-query cloud identity. Restore the outer
        # operation after a nested query updates the user-visible retry record.
        record = (self.db.get_job(job_id).get("baidu_retry_state") or {}).get(key)
        if record and record.get("state") == "running":
            self._retry_record(job_id, key, record)

    def _baidu_call(self, job_id, key, operation, callback, *, kind="query", retry_filter=None):
        """Retry one read operation, keeping a persisted per-operation budget."""
        delays = self.config.baidu_retry_delays
        saved = (self.db.get_job(job_id).get("baidu_retry_state") or {}).get(key) or {}
        record = dict(saved) if saved.get("state") in {"waiting", "running", "exhausted"} else None

        def schedule(previous, message):
            used = int((previous or {}).get("attempt", 0))
            value = {"state": "waiting", "attempt": used + 1, "max_attempts": len(delays),
                     "next_retry_at": None, "operation": operation, "message": safe_error(message)}
            if used >= len(delays):
                value.update(state="exhausted", attempt=used)
                self._retry_record(job_id, key, value)
                raise BaiduRetryExhausted(f"{operation}自动重试 {used} 次仍失败；已下载文件保留。{safe_error(message)}", 502)
            value["next_retry_at"] = time.time() + delays[used]
            self._retry_record(job_id, key, value)
            return value

        if record and record["state"] == "exhausted":
            raise BaiduRetryExhausted(f"{operation}已用尽自动重试次数；已下载文件保留，请检查后手动重试", 502)
        if record and record["state"] == "running":
            # The previous process already reserved that attempt. A restart
            # cannot repeat it indefinitely or reset this operation's budget.
            record = schedule(record, record.get("message") or "上次查询因服务重启中断")
        while True:
            self._checkpoint(job_id)
            if record:
                self._wait_baidu_retry(job_id, record["next_retry_at"])
                record = {**record, "state": "running", "next_retry_at": None}
                self._retry_record(job_id, key, record)
            try:
                result = callback()
            except StoreError as exc:
                retryable = retry_filter(exc) if retry_filter is not None else retryable_baidu_error(exc, kind)
                if not retryable:
                    if record:
                        self._retry_record(job_id, key, {**record, "state": "exhausted", "message": safe_error(exc), "next_retry_at": None})
                    raise
                record = schedule(record, exc)
            else:
                if record:
                    self._retry_record(job_id, key, {**record, "state": "recovered", "message": "百度请求已恢复，继续任务", "next_retry_at": None})
                return result

    def _worker(self):
        while not self.stop_event.is_set():
            queued = [j for j in self.db.items("jobs") if j["phase"] == "queued" and self.plans.eligibility(j)[0]]
            if queued:
                if self.stop_event.is_set():
                    break
                self.run_job(queued[-1]["id"])
            else:
                self.wake.wait(2)
                self.wake.clear()

    def _cleanup_worker(self):
        # Installation and downloads can occupy the job worker for hours.
        # Retention deadlines must not depend on that queue becoming idle.
        while not self.stop_event.is_set():
            self.cleanup_wake.clear()
            self.cleanup_once()
            self.cleanup_wake.wait(self.cleanup_interval)

    def run_job(self, job_id):
        with self.control_lock:
            if self.db.get_job(job_id)["phase"] == "skipped":
                return
            if (self.stop_event.is_set() or job_id in self.cleanup_jobs or job_id in self.active_jobs
                    or not self.plans.eligibility(self.db.get_job(job_id))[0]):
                return
            self.active_jobs.add(job_id)
        self._hash_runs.job_id, self._hash_runs.proofs = job_id, {}
        self._hash_runs.archive_manifest = None
        try:
            self._phase(job_id, "validating", error=None)
            job = self.db.get_job(job_id)
            self.cloud.job_guard(job)
            while True:
                job = self.db.get_job(job_id)
                if job.get("engine_job"):
                    self._recheck_install(job_id)
                else:
                    if job.get("archive"):
                        final = self.archives.run(job_id)
                        if final is None:
                            return
                    else:
                        if (not job.get("download_verified") and job.get("source_kind") != "cloud_library"
                                and job.get("download_backend") != "fnos"):
                            self.validate_selected(job["share_url"], job["share_pwd"], job["file"], job_id=job_id)
                        _, final, temporary = self.job_paths(job, create=True)
                        if not self._reuse_download(job, final, verify_content=job["mode"] == "download"):
                            self._download_file(job_id, final, temporary)
                    job = self.db.get_job(job_id)
                    self._checkpoint(job_id)
                    if job["mode"] == "download":
                        self.bundles.downloaded(job_id)
                    else:
                        self._install(job_id, final)
                if not self.bundles.advance(job_id):
                    if job["mode"] == "download":
                        self._phase(job_id, "ready_to_install", percent=100)
                    break
        except (Cancelled, ArchiveCancelled):
            self.db.update(job_id, **self._cancel_result(job_id))
        except Exception as exc:
            phase = "interrupted" if self.stop_event.is_set() else "failed"
            message = safe_error(exc) if isinstance(exc, (StoreError, ArchiveError, CloudSettingsError)) else "任务发生内部错误，未确认成功；请检查服务日志"
            if not self.stop_event.is_set() and self.cancel_events.get(job_id, threading.Event()).is_set():
                result = self._cancel_result(job_id)
                phase, message = result["phase"], result["error"]
            self.db.update(job_id, phase=phase, error=message)
            print(f"job {job_id}: {type(exc).__name__}: {safe_error(exc)}", flush=True)
        finally:
            self._hash_runs.job_id, self._hash_runs.proofs = None, {}
            self._hash_runs.archive_manifest = None
            with self.control_lock:
                self.active_jobs.discard(job_id)
            self.cleanup_wake.set()
            # A running cleanup worker owns retention without holding up the
            # download queue. Direct run_job callers still finish due cleanup.
            completed = self.db.get_job(job_id)
            if (completed.get("phase") == "completed" and completed.get("retain_hours") == 0
                    and (not self.cleanup_worker or not self.cleanup_worker.is_alive())):
                self.cleanup_once()

    def _cancel_result(self, job_id):
        job = self.db.get_job(job_id)
        states = (job.get("fnos_downloads") or {}).values()
        if job.get("download_backend") == "fnos" and any(
                s.get("submit_attempted") and s.get("pause_confirmed") is not True
                and s.get("phase") not in {"paused", "stopped", "failed", "handed_off"} for s in states):
            return {"phase": "interrupted", "error": "飞牛远端停止尚未确认，暂存文件保留；请检测飞牛任务后重试核验"}
        return {"phase": "interrupted" if self.stop_event.is_set() else "cancelled",
                "error": "服务停止，任务待恢复核验" if self.stop_event.is_set() else None}

    def _hash_proofs(self, job_id):
        if self._hash_cache_supported and getattr(self._hash_runs, "job_id", None) == job_id:
            return self._hash_runs.proofs
        return None

    @staticmethod
    def _hash_path(path):
        return os.path.normcase(os.path.abspath(path))

    def _remember_file_hash(self, job_id, path, result, signature):
        """Accept only a live reader/writer's proof, never one loaded from DB."""
        if signature is None:
            return  # Older/injected extractors must fall back to a full read.
        if (len(signature) != 5 or tuple(signature) != file_signature(path)
                or result[0] != signature[2] or not re.fullmatch(r"[0-9a-f]{32}", result[1])
                or not re.fullmatch(r"[0-9a-f]{64}", result[2])):
            raise StoreError("校验后文件发生变化，不能复用校验结果", 409)
        proofs = self._hash_proofs(job_id)
        if proofs is not None:
            proofs[self._hash_path(path)] = (tuple(signature), tuple(result))

    def _publish_hashed_file(self, job_id, source, target):
        """Carry a live proof through our no-replace publication only."""
        proofs = self._hash_proofs(job_id)
        proof = proofs.get(self._hash_path(source)) if proofs is not None else None
        before = file_signature(source)
        if proof and proof[0] != before:
            raise StoreError("发布前文件发生变化，已停止", 409)
        publish_without_replace(source, target)
        after = file_signature(target)
        # Rename/link publication may legitimately change ctime, but not inode,
        # device, size or mtime. Only this owned operation may refresh ctime.
        if after[:4] != before[:4]:
            raise StoreError("发布期间文件身份或内容发生变化，已停止", 409)
        if proofs is not None:
            proofs.pop(self._hash_path(source), None)
        if proof:
            self._remember_file_hash(job_id, target, proof[1], after)

    def _hash_file(self, job_id, path, operation="reuse_package", label="校验已下载安装包"):
        """Expose one NAS read pass without rewriting completed transfer stages."""
        self._checkpoint(job_id)
        before = file_signature(path)
        proofs = self._hash_proofs(job_id)
        proof = proofs.get(self._hash_path(path)) if proofs is not None else None
        if proof and proof[0] == before:
            with self.control_lock:
                self._checkpoint(job_id)
                self.db.update(job_id, verification={"state": "completed", "operation": operation,
                    "label": label + "（复用本次校验，文件未变化）", "file_name": Path(path).name,
                    "bytes": None, "total_bytes": before[2], "percent": None,
                    "reused": True, "method": "same_run_unchanged", "updated_at": timestamp()})
            if file_signature(path) == before:
                return proof[1]
        if proofs is not None:
            proofs.pop(self._hash_path(path), None)
        before = file_signature(path)
        started = timestamp()
        last_save = [None]
        snapshot = [{"state": "hashing", "operation": operation, "label": label, "file_name": Path(path).name,
                     "bytes": 0, "total_bytes": None, "percent": None, "started_at": started, "updated_at": started}]
        def progress(value):
            self._checkpoint(job_id)
            snapshot[0] = {**snapshot[0], **value, "updated_at": timestamp()}
            now = time.monotonic()
            if last_save[0] is not None and now - last_save[0] < .3 and value["percent"] != 100:
                return
            with self.control_lock:
                self._checkpoint(job_id)
                self.db.update(job_id, verification=snapshot[0])
            last_save[0] = now
        try:
            result = file_hashes(path, cancel=lambda: self._checkpoint(job_id), progress=progress)
            self._remember_file_hash(job_id, path, result, before)
            with self.control_lock:
                self._checkpoint(job_id)
                self.db.update(job_id, verification={**snapshot[0], "state": "completed", "updated_at": timestamp()})
            return result
        except BaseException as exc:
            with self.control_lock:
                state = "interrupted" if self.stop_event.is_set() else "cancelled" if isinstance(exc, Cancelled) else "failed"
                self.db.update(job_id, verification={**snapshot[0], "state": state, "updated_at": timestamp()})
            raise

    def _verification_failed(self, job_id):
        """A finished read is not a successful comparison with expected hashes."""
        with self.control_lock:
            current = self.db.get_job(job_id).get("verification")
            if not current:
                return
            state = "interrupted" if self.stop_event.is_set() else ("cancelled" if
                    self.cancel_events.get(job_id, threading.Event()).is_set() else "failed")
            self.db.update(job_id, verification={**current, "state": state, "updated_at": timestamp()})

    def _reuse_download(self, job, final, *, verify_content=True, operation="reuse_package", label="校验已下载安装包"):
        if not final.exists():
            if job.get("download_verified"):
                raise StoreError("已校验的本地文件不见了，不会覆盖或重新下载未知内容", 409)
            return False
        if not job.get("download_verified") or not job.get("sha256"):
            raise StoreError("目标已有未归属到校验记录的文件，不会覆盖", 409)
        if not job.get("file_identity") or file_identity(final) != job["file_identity"]:
            raise StoreError("本地文件身份已改变，不会覆盖或清理", 409)
        if final.stat().st_size != job["file"]["size"]:
            raise StoreError("本地文件与任务校验记录不符，不会覆盖", 409)
        if not verify_content:
            # _install checks either a live unchanged proof from this attempt
            # or performs a full read before any install submission.
            return True
        if job["id"] in self.active_jobs:
            size, md5, sha256 = self._hash_file(job["id"], final, operation, label)
        else:
            size, md5, sha256 = file_hashes(final, cancel=lambda: self._checkpoint(job["id"]))
        if (size != job["file"]["size"] or sha256 != job["sha256"] or md5 != job.get("local_md5")
                or file_identity(final) != job["file_identity"]):
            if job["id"] in self.active_jobs:
                self._verification_failed(job["id"])
            raise StoreError("本地文件与任务校验记录不符，不会覆盖", 409)
        return True

    @staticmethod
    def _uses_fnos_share(job, operation):
        if job.get("download_backend") != "fnos" or job.get("source_kind") == "cloud_library":
            return False
        state = (job.get("fnos_downloads") or {}).get(operation)
        return state is None or state.get("source_kind") == "share"

    def _obtain_cloud_file(self, job_id):
        job = self.db.get_job(job_id)
        if job.get("source_kind") == "cloud_library":
            return job["file"]
        if self._uses_fnos_share(job, "single"):
            return job["file"]
        if job.get("download_backend") == "fnos":
            if not job.get("cloud_file"):
                raise StoreError("旧飞牛任务缺少原云端文件记录，无法恢复", 409)
            return job["cloud_file"]
        job = self._phase(job_id, "transferring_cloud")
        cancel = self.cancel_events[job_id]
        if not job.get("cloud_attempted"):
            # Persist intent before submitting. A crash cannot cause a blind repeat.
            self.db.update(job_id, cloud_attempted=True)
            response = self.baidu.transfer(job["share_url"], job["share_pwd"], job["file"]["fs_id"], job["cloud_dir"], cancel)
            if not isinstance(response, dict):
                raise StoreError("转存响应无效，稍后重试将仅核验云端文件", 502)
            self.db.update(job_id, cloud_task_id=str(response.get("task_id", "")), cloud_status=response.get("status"))
        deadline = time.monotonic() + self.config.cloud_timeout
        while True:
            self._checkpoint(job_id)
            try:
                items = self._baidu_call(job_id, "cloud:file", "核对云端文件", lambda: self.baidu.cloud_files(job["cloud_dir"]))
                for item in items:
                    if item["name"] != job["filename"]:
                        continue
                    expected_path = job["cloud_dir"] + "/" + job["filename"]
                    if item["is_dir"] or item["size"] != job["file"]["size"] or item["path"] != expected_path:
                        raise StoreError("转存文件的路径或大小与原分享不符", 409)
                    md5 = item.get("md5", "")
                    if not re.fullmatch(r"[0-9a-f]{32}", md5):
                        raise StoreError("云端未提供可验证的 MD5，暂停下载", 409)
                    if job["file"].get("md5") and md5 != job["file"]["md5"]:
                        raise StoreError("转存文件 MD5 与分享不符", 409)
                    self.db.update(job_id, cloud_verified=True, cloud_file=item)
                    return item
            except StoreError:
                raise
            if time.monotonic() >= deadline:
                raise StoreError("转存已提交但未核验到目标文件；不会重复提交", 504)
            self._pause(job_id)

    def _download_file(self, job_id, final, temporary):
        job = self.db.get_job(job_id)
        source = self._obtain_cloud_file(job_id)
        self.job_paths(job)
        if final.exists():
            raise StoreError("目标文件已经存在，不会覆盖", 409)
        if temporary.exists() and job.get("download_backend", "bdpan") != "fnos":
            # Only this exact, previously claimed temporary path may be replaced.
            if not job.get("temporary_owned") or not temporary.is_file() or temporary.stat().st_nlink != 1:
                raise StoreError("存在未知临时文件，不会覆盖", 409)
            temporary.unlink()
        size_needed = job["file"]["size"]
        receipt = (job.get("fnos_downloads") or {}).get("single") or {}
        if (job.get("download_backend") == "fnos" and receipt.get("phase") == "handed_off"
                and receipt.get("temporary") == str(temporary) and temporary.exists()):
            keys = ("dev", "ino", "size", "mtime_ns", "ctime_ns")
            signature = file_signature(temporary)
            if (signature[2] == size_needed
                    and dict(zip(keys, signature)) == receipt.get("handoff_final_identity")):
                size_needed = 0
        if shutil.disk_usage(self.root).free < size_needed + 64 * 1024 * 1024:
            raise StoreError("下载空间不足", 409)
        self._phase(job_id, "downloading", temporary_owned=True)
        last_save = [0.0]

        def progress(line):
            value = line if isinstance(line, dict) else download_progress(line, job["file"]["size"])
            if value and (time.monotonic() - last_save[0] >= 0.3 or value["percent"] == 100):
                last_save[0] = time.monotonic()
                self.db.update(job_id, download=value, percent=value["percent"])

        download_started = [False]
        def download_once():
            nonlocal source
            if download_started[0]:
                source = self._obtain_cloud_file(job_id)
                self.job_paths(job)
                if temporary.exists() and job.get("download_backend", "bdpan") != "fnos":
                    current = self.db.get_job(job_id)
                    if not current.get("temporary_owned"):
                        raise StoreError("重试下载发现未知临时文件，不会覆盖", 409)
                    file_identity(temporary)
                    temporary.unlink()
                self._phase(job_id, "downloading", download={"bytes": 0, "total_bytes": job["file"]["size"], "percent": 0, "speed_bps": None})
                self._restore_baidu_retry(job_id, "download:file")
                last_save[0] = 0.0
            download_started[0] = True
            return self._download_transport(job_id, "single", source, temporary, progress)
        cloud = self._baidu_call(job_id, "download:file", "下载当前安装包", download_once, kind="download")
        self._phase(job_id, "verifying")
        self.job_paths(job)
        signature = file_signature(temporary)
        identity = {"device": signature[0], "inode": signature[1]}
        try:
            if signature[2] != job["file"]["size"] or signature[2] != cloud.get("size"):
                raise StoreError("下载文件的实际大小与云端记录不符，无法核验 MD5，已保留缓存", 409)
            from package_integrity import is_fih_v3
            strict, _ = self._download_checksum_values(job["file"], cloud)
            if not strict and is_fih_v3(temporary):
                proof = self._verify_package_integrity(job_id, temporary)
                if proof.get("scan_method") == "single_pass":
                    size, md5, sha256 = proof["file_size"], proof["md5"], proof["sha256"]
                    self._remember_file_hash(job_id, temporary, (size, md5, sha256), signature)
                else:
                    # Older helpers prove the full image but do not hash the
                    # whole file. Keep the full read for their hash manifest.
                    size, md5, sha256 = self._hash_file(job_id, temporary, "download_file", "记录安装包摘要")
                verification_method = "package_integrity"
            else:
                size, md5, sha256 = self._hash_file(job_id, temporary, "download_file", "校验下载文件")
                verification_method = self._verify_download_checksum(job_id, temporary, md5, job["file"], cloud)
            if file_signature(temporary) != signature:
                raise StoreError("校验期间安装包发生变化，已停止安装", 409)
        except Exception:
            self._verification_failed(job_id)
            raise
        # Recheck the destination before rename. Per-job directories are private.
        if final.exists() or final.is_symlink():
            raise StoreError("目标出现未知文件，不会覆盖", 409)
        self._publish_hashed_file(job_id, temporary, final)
        self.db.update(job_id, download_verified=True, cloud_verified=True, cloud_file=cloud,
                       local_md5=md5, sha256=sha256, local_path=str(final),
                       file_identity=identity, verification_method=verification_method,
                       download={"bytes": size, "total_bytes": size, "percent": 100, "speed_bps": 0})

    @staticmethod
    def _download_checksum_values(selected, cloud):
        sources = [cloud]
        if selected.get("md5") or selected.get("md5_raw"):
            sources.append(selected)
        kinds = [stored_md5_kind(item) for item in sources]
        if "unavailable" in kinds:
            raise StoreError("网盘文件校验值缺失或格式无效，已保留缓存", 409)
        strict = [item["md5"] for item, kind in zip(sources, kinds) if kind == "hex"]
        encoded = {item["md5"] for item in sources}
        if not strict and len(encoded) != 1:
            raise StoreError("所选资源与云端文件的编码校验值不一致，已保留缓存", 409)
        return strict, encoded

    def _verify_download_checksum(self, job_id, path, local_md5, selected, cloud):
        strict, encoded = self._download_checksum_values(selected, cloud)
        if strict:
            if any(value != local_md5 for value in strict):
                raise StoreError("下载文件与网盘提供的整文件 MD5 不符，已保留缓存", 409)
            return "cloud_md5"
        if local_md5 in encoded:
            return "decoded_md5_match"
        self._verify_package_integrity(job_id, path)
        return "package_integrity"

    def _verify_package_integrity(self, job_id, path):
        from package_integrity import PackageIntegrityError, verify_fih

        file_size = file_signature(path)[2]
        started = timestamp()
        value = {"operation": "package_integrity", "label": "校验安装包内部数据",
                 "file_name": Path(path).name, "state": "hashing", "bytes": 0, "total_bytes": None,
                 "percent": None, "started_at": started, "updated_at": started}
        self.db.update(job_id, verification=value)
        last_save = 0.0

        def report(done, total):
            nonlocal last_save
            self._checkpoint(job_id)
            now = time.monotonic()
            if total > 0 and (now - last_save >= .3 or done == total):
                value.update(bytes=done, total_bytes=total, percent=min(99.9, round(100 * done / total, 1)),
                             updated_at=timestamp())
                if total == file_size:
                    value["progress_scope"] = "whole_file"
                self.db.update(job_id, verification=value)
                last_save = now
        try:
            proof = verify_fih(path, progress=report, cancel=lambda: self._checkpoint(job_id))
        except PackageIntegrityError as exc:
            raise StoreError(str(exc), 409) from None
        self._checkpoint(job_id)
        if (proof.get("ok") is not True or proof.get("method") != "ps5_fih_full"
                or not proof.get("checks") or not proof.get("verified_bytes")):
            raise StoreError("安装包没有返回完整的数据校验结果，已保留缓存", 409)
        self.db.update(job_id, verification={**value, "state": "completed", "percent": 100.0, "updated_at": timestamp()},
                       package_integrity=proof)
        return proof

    def _download_transport(self, job_id, operation, cloud_file, temporary, progress):
        job = self.db.get_job(job_id)
        if job.get("download_backend", "bdpan") == "bdpan":
            if job.get("source_kind") == "cloud_library":
                self.cloud_library.verify_baidu_file(cloud_file)
            self.baidu.download(cloud_file["path"], temporary, self.cancel_events[job_id], progress)
            if job.get("source_kind") == "cloud_library":
                self.cloud_library.verify_baidu_file(cloud_file)
            return cloud_file
        from fnos_download import FnosDownloader
        try:
            mapping = self.fnos.require_available()
            downloader = FnosDownloader(self.fnos.client, mapping, download_root=self.root,
                                        expected_uk=self.fnos.expected_uk, verify_mapping=self.fnos.verify_mapping)
            def load_state():
                return (self.db.get_job(job_id).get("fnos_downloads") or {}).get(operation)
            def save_state(state):
                with self.control_lock:
                    states = dict(self.db.get_job(job_id).get("fnos_downloads") or {})
                    states[operation] = state
                    self.db.update(job_id, fnos_downloads=states)
            share = ({"url": job["share_url"], "password": job["share_pwd"], "fs_id": cloud_file["fs_id"],
                      "archive_dir": self._game_cloud_dir(job["title"], job_id)}
                     if self._uses_fnos_share(job, operation) else None)
            receipt = downloader.download(cloud_file, temporary, operation_key=job_id + "-" + operation,
                load_state=load_state, save_state=save_state,
                cancel=self.cancel_events[job_id], progress=progress, share=share)
            if share is None:
                metadata = receipt.get("source_metadata") or {}
                if metadata.get("md5"):
                    return normalize_item(metadata)
                return cloud_file
            filing = receipt.get("cloud_filing")
            if filing:
                self.db.update(job_id, cloud_filing=filing)
            metadata = receipt.get("source_metadata")
            if not isinstance(metadata, dict):
                raise StoreError("飞牛未返回下载文件的云端核验信息", 502)
            return normalize_item(metadata)
        except FnosCancelled:
            raise Cancelled() from None
        except FnosError as exc:
            raise StoreError(str(exc), exc.status) from None

    @staticmethod
    def _matching_artifact(package, size, artifacts):
        for artifact in artifacts:
            if (artifact.get("fingerprint") == package["fingerprint"] and artifact.get("size") == size
                    and artifact.get("content_id") == package["content_id"]
                    and isinstance(artifact.get("path"), str) and artifact["path"].startswith("/")):
                return artifact
        return None

    def _inventory(self, address, package, size):
        apps = self.engine.apps(address)
        if apps.get("incomplete") is not False or apps.get("registered_unavailable") is not False or not isinstance(apps.get("titles"), list):
            raise StoreError("主机库存不完整，无法安全判断安装冲突", 409)
        inventory = self.engine.installed(address, package["title_id"])
        if not isinstance(inventory.get("artifacts"), list):
            raise StoreError("主机包库存未知，禁止覆盖", 409)
        present = any(x.get("title_id") == package["title_id"] for x in apps["titles"])
        match = self._matching_artifact(package, size, inventory["artifacts"])
        return present, match, inventory["artifacts"]

    @staticmethod
    def _header_package_type(package):
        # PS5Upload v12.6.30 parse-split labels every non-patch FIH as PS5GD.
        # Its installer uses PS5AC when the header identifies additional content.
        reported = package.get("package_type")
        if reported != "PS5GD" or package.get("category") != "ac":
            return reported
        kind = package.get("kind")
        flags = package.get("content_flags")
        title = package.get("title_id")
        content = package.get("content_id")
        if (package.get("platform") == "ps5" and isinstance(kind, dict) and kind.get("kind") == "ps5_finalized"
                and type(kind.get("format_version")) is int and kind["format_version"] == 3
                and type(package.get("content_type")) is int and package["content_type"] == 0x21
                and type(flags) is int and 0 <= flags <= 0xffffffff and not flags & 0x40100000
                and isinstance(title, str) and re.fullmatch(r"PPSA[0-9]{5}", title)
                and isinstance(content, str) and re.fullmatch(rf"[A-Z]{{2}}[0-9]{{4}}-{title}_[0-9]{{2}}-[A-Za-z0-9_-]{{16}}", content)):
            return "PS5AC"
        return reported

    @staticmethod
    def _parsed_package(parsed, expected_size):
        head = parsed.get("head", {})
        package = {k: head.get(k) for k in ("title_id", "content_id", "category", "app_ver", "fingerprint", "package_type")}
        if (parsed.get("total_size") != expected_size or not re.fullmatch(r"[A-Z0-9]{9}", str(package["title_id"]))
                or not re.fullmatch(r"[0-9a-fA-F]{64}", str(package["fingerprint"]))
                or not all(isinstance(package[k], str) and package[k] for k in ("content_id", "category", "package_type"))):
            raise StoreError("包解析未给出可核验的身份或大小", 409)
        package.update({k: head[k] for k in ("kind", "authenticity", "platform", "content_type", "content_flags") if k in head})
        package["package_type"] = StoreApp._header_package_type(package)
        return package

    def _recheck_install(self, job_id):
        """Observe a saved install only; never download, extract or submit again."""
        job = self.db.get_job(job_id)
        if (not job.get("engine_job") or job.get("install_attempted") is not True
                or job.get("download_verified") is not True or not isinstance(job.get("package"), dict)):
            raise StoreError("安装复核缺少原作业或已校验来源记录，不会重新安装", 409)
        _, final, _ = self.job_paths(job)
        if (str(final) != job.get("local_path") or not final.is_file()
                or file_identity(final) != job.get("file_identity") or final.stat().st_size != job["file"]["size"]):
            raise StoreError("安装复核的来源文件身份或大小已变化，保留文件并停止", 409)
        # parse-split reads bounded header/identity samples. Full source hashing
        # already ran before submission; this read-only path does not resend it.
        package = self._parsed_package(self.engine.parse(final), job["file"]["size"])
        self.plans.validate_package(job, package)
        saved = job["package"]
        if (package["package_type"] != self._header_package_type(saved) or any(
                package.get(k) != saved.get(k) for k in ("title_id", "content_id", "category", "app_ver", "fingerprint"))):
            raise StoreError("安装复核的来源包与原安装身份不符，不会重新安装", 409)
        self.db.update(job_id, package=package)
        self._phase(job_id, "installing", installation={**job.get("installation", {}), "state": "verifying"})
        self._poll_install(job_id, job.get("console_address") or self.db.setting("ps5_addr"), package)

    def _install(self, job_id, final):
        job = self._phase(job_id, "verifying")
        self._reuse_download(job, final, operation="preinstall_package", label="安装前校验安装包")
        source_signature = file_signature(final)
        package = self._parsed_package(self.engine.parse(final), job["file"]["size"])
        self.plans.validate_package(job, package)
        if (job.get("verification_method") == "package_integrity" and
                (job.get("package_integrity") or {}).get("content_id") != package["content_id"]):
            raise StoreError("待安装内容的标识与包内完整性校验记录不符，已保留缓存", 409)
        address = job.get("console_address") or self.db.setting("ps5_addr")
        if not address:
            raise StoreError("请先在主机游戏页面连接并配对 PS5；已下载文件保留", 409)
        self.db.update(job_id, package=package, console_address=address)
        self._phase(job_id, "waiting_console")
        deadline = time.monotonic() + self.config.console_timeout
        while True:
            self._checkpoint(job_id)
            try:
                if self.engine.readiness(address).get("ready") is True:
                    break
            except StoreError:
                pass
            if time.monotonic() >= deadline:
                raise StoreError("等待 PS5 安装服务超时，文件保留，可稍后重试", 504)
            self._pause(job_id)
        present, match, artifacts = self._inventory(address, package, job["file"]["size"])
        job = self.db.get_job(job_id)
        if job.get("engine_job"):
            # Resume this exact job, including its verdict. Existing artifacts do
            # not turn a previous unverified/may_not_launch result into success.
            self._phase(job_id, "installing")
            self._poll_install(job_id, address, package)
            return
        elif job.get("install_attempted"):
            raise StoreError("上次安装提交结果未知；禁止自动重提，请核查主机", 409)
        if package_role(package) in {"update", "dlc"}:
            artifact, evidence = self.components.check_before(job_id, address, package, job["file"]["size"], present, match, artifacts)
            if artifact:
                self._complete(job_id, artifact, reused=True, verification=evidence)
                return
        else:
            if package_role(package) != "base":
                raise StoreError("无法确认安装包是游戏本体、升级补丁或 DLC，已保留文件", 409)
            if present and match:
                self._complete(job_id, match, reused=True)
                return
            if present or artifacts:
                raise StoreError("主机已有同 Title ID 的内容且指纹不匹配，禁止覆盖或重装", 409)
            preflight = self.engine.preflight(address, package, job["file"]["size"])
            if preflight.get("state") != "not_installed":
                raise StoreError("安装预检不是 not_installed，已阻止覆盖（" + safe_error(preflight.get("state", "unknown")) + "）", 409)
        if file_signature(final) != source_signature:
            raise StoreError("等待安装期间来源文件发生变化，未提交安装", 409)
        # Persist before the side effect; an uncertain POST never gets replayed.
        with self.control_lock:
            if self.connection.mutating:
                raise StoreError("正在与 PS5 配对，请完成配对后重试安装；本地文件保留", 409)
            self._phase(job_id, "installing", install_attempted=True,
                        installation={"state": "installing", "verdict": None, "path": None})
        submitted = self.engine.install(address, final, package)
        if submitted.get("ok") is not True or not submitted.get("job"):
            raise StoreError("安装提交结果未知，不会自动重提", 502)
        self.db.update(job_id, engine_job=str(submitted["job"]))
        self._poll_install(job_id, address, package)

    def _poll_install(self, job_id, address, package):
        job = self.db.get_job(job_id)
        deadline = time.monotonic() + self.config.install_timeout
        while True:
            self._checkpoint(job_id)
            status_source = "live_status"
            try:
                status = self.engine.job_status(job["engine_job"])
            except StoreError as exc:
                receipt = self.db.get_job(job_id).get("engine_receipt") or {}
                saved = receipt.get("status") or {}
                if (not re.search(r"HTTP\s+404\b", str(exc)) or receipt.get("source") != "live_status"
                        or receipt.get("package_fingerprint") != package["fingerprint"]
                        or receipt.get("source_size") != job["file"]["size"]
                        or not self._successful_install_receipt(job, address, package, saved)):
                    raise
                # Engine JobStore is in-memory. Its durable successful receipt
                # permits only a fresh read-only verification after status 404.
                status, status_source = saved, "saved_engine_status"
            if status_source == "live_status":
                self.db.update(job_id, engine_receipt={"captured_at": timestamp(), "source": "live_status",
                               "package_fingerprint": package["fingerprint"], "source_size": job["file"]["size"],
                               "status": status})
            metrics = status.get("metrics") or {}
            total = metrics.get("total_bytes", job["file"]["size"])
            served = metrics.get("served_bytes", 0)
            if not isinstance(total, (int, float)) or total < 0:
                total = job["file"]["size"]
            if not isinstance(served, (int, float)) or served < 0:
                served = 0
            percent = min(100.0, served * 100 / total) if total else None
            self.db.update(job_id, transfer={"bytes": served, "total_bytes": total, "percent": percent},
                           installation={"state": status.get("phase", "unknown"), "verdict": status.get("verdict"), "path": None})
            if status.get("phase") == "failed":
                details = " / ".join(str(x) for x in (status.get("reason"), status.get("hint"),
                                      "sony_rc=" + str(metrics["sony_rc"]) if metrics.get("sony_rc") is not None else None) if x)
                raise StoreError("安装失败，文件已保留：" + safe_error(details or status.get("verdict") or "unknown"), 409)
            if status.get("phase") == "done":
                if status.get("verdict") != "installed" or status.get("code") not in (0, None):
                    raise StoreError("安装未通过：" + safe_error(status.get("verdict") or status.get("reason") or "unknown"), 409)
                present, match, artifacts = self._inventory(address, package, job["file"]["size"])
                verification = None
                if package_role(package) in {"update", "dlc"}:
                    match, verification = self.components.verify_after(job_id, address, package, status, artifacts, status_source)
                else:
                    if present and not match:
                        match, verification = self._ps5_inner_image_match(job_id, address, package, status, artifacts, status_source)
                    if not present or not match:
                        raise StoreError("安装后主机库存或包指纹未通过核验，本地文件保留", 409)
                self._complete(job_id, match, verification=verification)
                return
            if time.monotonic() >= deadline:
                raise StoreError("安装结果等待超时，主机可能仍在处理；重试只会先核查现有作业", 504)
            self._pause(job_id)

    @staticmethod
    def _successful_install_receipt(job, address, package, status):
        if not isinstance(status, dict) or not isinstance(status.get("metrics"), dict):
            return False
        metrics = status["metrics"]
        size = job["file"]["size"]
        return (job.get("install_attempted") is True and bool(job.get("engine_job"))
                and status.get("job") == job["engine_job"] and status.get("ps5_addr") == address
                and status.get("title_id") == package["title_id"] and status.get("content_id") == package["content_id"]
                and status.get("package_type") == package["package_type"] and status.get("route") == "stream"
                and status.get("phase") == "done" and status.get("verdict") == "installed"
                and type(status.get("code")) is int and status["code"] == 0
                and type(metrics.get("sony_rc")) is int and metrics["sony_rc"] == 0
                and type(metrics.get("total_bytes")) is int and metrics["total_bytes"] == size
                and type(metrics.get("served_bytes")) is int and metrics["served_bytes"] == size)

    def _ps5_inner_image_match(self, job_id, address, package, status, artifacts, status_source="live_status"):
        """PS5 FIH outer bytes differ from Sony's installed inner app.pkg.

        v12.6.30 pkg_install.rs artifact_identity_matches / install_preflight
        deliberately expose the engine's category + ContentID check for this.
        Use it only after this exact stream job succeeds, never for pre-install
        reuse/overwrite decisions or PS4, patch and DLC packages.
        """
        job = self.db.get_job(job_id)
        kind = package.get("kind") or {}
        size = job["file"]["size"]
        if (package.get("package_type") != "PS5GD" or package.get("category") != "gd"
                or package.get("platform") != "ps5" or package.get("authenticity") != "fake_debug"
                or not isinstance(kind, dict) or kind.get("kind") != "ps5_finalized"
                or type(kind.get("signed_byte")) is not int or kind["signed_byte"] != 0
                or type(kind.get("format_version")) is not int or kind["format_version"] != 3
                or type(package.get("content_type")) is not int or package["content_type"] not in {0x1A, 0x20}
                or type(package.get("content_flags")) is not int or package["content_flags"] & 0x40100000
                or not re.fullmatch(r"PPSA\d{5}", package["title_id"])
                or not self._successful_install_receipt(job, address, package, status)):
            return None, None
        preflight = self.engine.preflight(address, package, size)
        if (preflight.get("state") != "installed" or preflight.get("title_id") != package["title_id"]
                or preflight.get("category") != "gd" or not isinstance(preflight.get("installed_artifacts"), list)):
            return None, None
        version = preflight.get("installed_version")
        if version is not None and (not isinstance(version, str) or not version.strip() or version.strip() != package.get("app_ver")):
            return None, None
        keys = ("kind", "path", "size", "fingerprint", "content_id")
        allowed_path = rf"/(?:mnt/ext[0-9]+/)?user/app/{re.escape(package['title_id'])}/app\.pkg"
        for artifact in artifacts:
            if (not isinstance(artifact, dict) or artifact.get("kind") != "base"
                    or artifact.get("content_id") != package["content_id"]
                    or not isinstance(artifact.get("size"), int) or isinstance(artifact["size"], bool) or artifact["size"] <= 0
                    or not re.fullmatch(r"[0-9a-fA-F]{64}", str(artifact.get("fingerprint", "")))
                    or not re.fullmatch(allowed_path, str(artifact.get("path", "")))):
                continue
            if not any(isinstance(other, dict) and all(other.get(k) == artifact.get(k) for k in keys)
                       for other in preflight["installed_artifacts"]):
                continue
            evidence = {"method": "ps5_fih_inner_image", "checked_at": timestamp(),
                        "engine_job": job["engine_job"], "source_size": size, "source_fingerprint": package["fingerprint"],
                        "artifact": {k: artifact[k] for k in keys}, "source_version": package.get("app_ver"),
                        "installed_version": version, "version_verified": version is not None,
                        "engine_status_source": status_source,
                        "preflight": {k: preflight.get(k) for k in ("state", "title_id", "category", "installed_version")}}
            return artifact, evidence
        return None, None

    def _complete(self, job_id, artifact, reused=False, verification=None):
        job = self.db.get_job(job_id)
        address = job.get("console_address") or self.db.setting("ps5_addr")
        if (verification or {}).get("component_role") != "dlc":
            rows, _, _ = self.console._appdb(address)
            if job.get("package", {}).get("title_id") not in rows:
                raise StoreError("包文件存在，但系统应用数据库未确认注册；本地文件保留，请先检查主机", 409)
        retain = job["retain_hours"]
        installation = {"state": "verified", "verdict": "reused" if reused else "installed", "reused": reused,
                        "path": artifact["path"], "medium": "M.2" if artifact["path"].startswith("/mnt/ext1/") else "主机存储"}
        if (verification or {}).get("method") == "component_dlc_registration":
            if verification.get("component_role") != "dlc" or artifact.get("kind") != "dlc_registration":
                raise StoreError("DLC 登记核验类型不一致；本地文件保留", 409)
            # Registration metadata proves this add-on was registered, not that
            # a separate PKG lives on the volume containing its SFO file.
            installation.update(path=None, medium="仅解锁内容，无独立数据包",
                                registration_path=verification["registration_path"],
                                metadata_sha256=verification["metadata_sha256"])
        if verification:
            installation.update(verification_method=verification["method"], installed_version=verification["installed_version"],
                                version_verified=verification["version_verified"],
                                verification_note=verification.get("note") or ("已按 PS5 内层包规则核验并确认系统登记" +
                                ("；安装版本一致" if verification["version_verified"] else "；主机未返回版本，未进行版本比对")))
        if not self.bundles.completed(job_id, installation, verification):
            self.db.update(job_id, installation=installation, installation_verified=True,
                           install_verification=verification, cleanup_at=None, percent=None)
            return
        self.db.update(job_id, phase="completed", percent=100, error=None, installation_verified=True,
                       installation=installation, install_verification=verification,
                       cleanup_file_proofs={path: {"signature": list(signature), "hashes": list(hashes)}
                           for path, (signature, hashes) in (self._hash_proofs(job_id) or {}).items()},
                       completed_at=timestamp(),
                       cleanup_at=None if retain == -1 else time.time() + retain * 3600)
        self.cleanup_wake.set()

    def _cleanup_due(self, job, now):
        deadline = job.get("cleanup_at")
        return (job.get("phase") == "completed" and job.get("installation_verified") is True
                and job.get("download_verified") is True and not job.get("cleaned_at")
                and all(x.get("state") == "completed" for x in job.get("package_bundle", []))
                and type(deadline) in (int, float) and 0 <= deadline <= now)

    def _cleanup_guard(self, job, now):
        if (self.stop_event.is_set() or not self.db.setting("auto_cleanup", True)
                or job["id"] in self.active_jobs or not self._cleanup_due(job, now)):
            return False
        # A final local file is not proof that a remote downloader stopped.
        # Never touch hidden fnOS staging or accept an unknown pause result.
        states = job.get("fnos_downloads") or {}
        if job.get("download_backend") == "fnos" and any(
                state.get("submit_attempted") and state.get("pause_confirmed") is not True
                and state.get("phase") != "handed_off" for state in states.values()):
            raise StoreError("飞牛远端下载尚未确认停写，自动清理已保留缓存", 409)
        paths = {job.get("local_path")}
        paths.update(x.get("local_path") for x in self.bundles.cleanup_records(job))
        paths.update(v.get("local_path") for v in job.get("archive_files", []) if isinstance(v, dict))
        paths.discard(None)
        for other in self.db.items("jobs"):
            if other["id"] == job["id"] or other.get("cleaned_at"):
                continue
            references = {other.get("local_path")}
            references.update(x.get("local_path") for x in self.bundles.cleanup_records(other))
            references.update(v.get("local_path") for v in other.get("archive_files", []) if isinstance(v, dict))
            if paths.intersection(references):
                raise StoreError("其他任务仍在使用本地文件，自动清理已保留缓存", 409)
        return True

    def _cleanup_file(self, path, verify, job=None, record=None):
        """Build a deletion item using an unchanged installed file's ownership proof.

        Only _complete saves these live hash proofs. They are used for deletion,
        never for installation or a retry. Older records and changed files take
        the existing content-verification path.
        """
        before = file_signature(path)
        proofs = (job or {}).get("cleanup_file_proofs")
        proof = proofs.get(self._hash_path(path)) if isinstance(proofs, dict) else None
        record = record or {}
        expected_hashes = [record.get("file", record).get("size"),
                           record.get("local_md5", record.get("md5_verified")), record.get("sha256")]
        unchanged = (self._hash_cache_supported and isinstance(proof, dict)
                     and proof.get("signature") == list(before) and proof.get("hashes") == expected_hashes
                     and record.get("file_identity") == {"device": before[0], "inode": before[1]}
                     and (record.get("download_verified") or record.get("verified") or record.get("download_complete")))
        if not unchanged:
            verify()
        if file_signature(path) != before:
            raise StoreError("清理校验期间文件发生变化，已停止", 409)
        return {"path": path.relative_to(self.root).as_posix(), "is_dir": False, "size": before[2],
                "identity": [*before[:4], stat.S_IFREG], "ctime_ns": before[4]}

    def _checked_cleanup_relative(self, job):
        if not re.fullmatch(r"[0-9a-f]{32}", job["id"]):
            raise StoreError("任务目录标识无效", 409)
        relative = posixpath.join(download_subdir(job.get("download_subdir", "")), job["id"])
        directory = self.cache._path(relative)
        if os.path.ismount(directory) or os.path.ismount(directory / "volumes"):
            raise StoreError("任务目录含独立挂载，已停止清理", 409)
        if sys.platform.startswith("linux"):
            # ismount alone misses bind mounts on the same filesystem, including
            # individual files. mountinfo's fifth field is the escaped mountpoint.
            mount_path = os.fsencode(directory.resolve()).replace(b"\\", b"\\134").replace(b" ", b"\\040")
            mount_path = mount_path.replace(b"\t", b"\\011").replace(b"\n", b"\\012")
            with open("/proc/self/mountinfo", "rb") as mounts:
                for line in mounts:
                    point = line.split(None, 5)[4]
                    if point == mount_path or point.startswith(mount_path + b"/"):
                        raise StoreError("任务目录含独立挂载，已停止清理", 409)
        return relative

    def _finish_expired_cache(self, job, relative):
        self.cache.finish_expired_directory(relative, job)
        self.db.update(job["id"], cleaned_at=timestamp(), cleanup_error=None, pending_directory_cleanup=None)

    def cleanup_once(self, now=None):
        if (self.stop_event.is_set() or not self.db.setting("auto_cleanup", True)
                or not self._cleanup_run_lock.acquire(blocking=False)):
            return
        try:
            now = time.time() if now is None else now
            for candidate in self.db.items("jobs"):
                if self.stop_event.is_set():
                    break
                if not self._cleanup_due(candidate, now):
                    continue
                job_id = candidate["id"]
                claimed = False
                try:
                    with self.control_lock:
                        job = self.db.get_job(job_id)
                        if not self._cleanup_guard(job, now):
                            continue
                        self.cleanup_jobs.add(job_id)
                        claimed = True
                        relative = self._checked_cleanup_relative(job)
                        if job.get("pending_directory_cleanup") is not None:
                            self._finish_expired_cache(job, relative)
                            continue
                    # Large archives must not block progress/cancel/config APIs
                    # while reading all bytes. Manual cache mutations reject
                    # the claimed job until this pass releases it.
                    if job.get("archive"):
                        manifest = self.archives.cleanup(job)
                    else:
                        _, final, _ = self.job_paths(job)
                        manifest = [self._cleanup_file(final, lambda: self._reuse_download(job, final), job, job)] if final.exists() else []
                    with self.control_lock:
                        current = self.db.get_job(job_id)
                        if current != job or not self._cleanup_guard(current, now):
                            continue
                        self._checked_cleanup_relative(current)
                        self.job_paths(current)
                        # Check ALL files again before the first deletion, then
                        # use the existing no-follow, dir-fd-relative remover.
                        for item in manifest:
                            path = self.root / item["path"]
                            if file_signature(path) != tuple(item["identity"][:4] + [item["ctime_ns"]]):
                                raise StoreError("清理前文件发生变化，已停止", 409)
                        for item in manifest:
                            self.cache._remove_item(item)
                        self._finish_expired_cache(current, relative)
                except (StoreError, CacheError, OSError) as exc:
                    if not self.stop_event.is_set():
                        self.db.update(job_id, cleanup_error=safe_error(exc))
                except Cancelled:
                    pass  # Shutdown/cancellation preserves remaining artifacts.
                except Exception:
                    self.db.update(job_id, cleanup_error="自动清理未完成；剩余文件保留，稍后将重新核验")
                finally:
                    if claimed:
                        with self.control_lock:
                            self.cleanup_jobs.discard(job_id)
        finally:
            self._cleanup_run_lock.release()


def create_app(config=None, baidu=None, engine=None):
    return StoreApp(config, baidu, engine)


def make_handler(app):
    class Handler(BaseHTTPRequestHandler):
        server_version = "PS5NASStore/1"

        def log_message(self, format, *args):
            # Do not log arbitrary URLs, headers, share passwords, or response bodies.
            pass

        def reply(self, status, data):
            body = json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def payload(self, limit=65536):
            if self.headers.get("Transfer-Encoding"):
                raise StoreError("不支持分块请求", 400)
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                raise StoreError("请求长度无效")
            if length < 0 or length > limit:
                raise StoreError("请求过大", 413)
            if not length:
                return {}
            try:
                data = json.loads(self.rfile.read(length))
            except (ValueError, UnicodeError):
                raise StoreError("请求 JSON 无效")
            if not isinstance(data, dict):
                raise StoreError("请求必须为 JSON 对象")
            return data

        def do_GET(self):
            self.dispatch("GET")

        def do_POST(self):
            self.dispatch("POST")

        def do_OPTIONS(self):
            self.reply(405, {"error": "不支持此方法"})

        def dispatch(self, method):
            try:
                path = urlsplit(self.path).path
                query = parse_qs(urlsplit(self.path).query)
                if method == "GET" and path == "/api/health":
                    self.reply(200, {"ok": True, "service": "ps5-nas-store"})
                    return
                if not path.startswith("/api/"):
                    if method != "GET":
                        raise StoreError("接口不存在", 404)
                    self.static(path)
                    return
                supplied = self.headers.get("X-Store-Token", "")
                if not hmac.compare_digest(supplied.encode(), app.token.encode()):
                    raise StoreError("需要有效的商店管理员令牌", 401)
                limit = 4 * ((MAX_TORRENT_BYTES + 2) // 3) + 65536 if path == "/api/catalog/torrents" else 65536
                data = self.payload(limit) if method == "POST" else {}
                result = None
                status = 200
                if path == "/api/login" and method == "POST":
                    result = {"ok": True}
                elif path == "/api/status" and method == "GET":
                    result = app.status()
                elif path == "/api/cloud/accounts" and method == "GET":
                    result = app.cloud_accounts.list_accounts()
                elif path == "/api/cloud/library" and method == "GET":
                    raw_page = query.get("page", ["1"])[0]
                    if not re.fullmatch(r"[0-9]{1,4}", raw_page):
                        raise StoreError("网盘目录页码无效")
                    result = app.cloud_library.list(query.get("channel", ["fnos"])[0], query.get("path", ["/"])[0],
                                                    int(raw_page))
                elif path == "/api/cloud/library/jobs" and method == "POST":
                    result = app.create_job(data, library=True)
                    status = 201
                elif path == "/api/cloud/baidu/check" and method == "POST":
                    result = app.cloud_accounts.check(force=True)
                elif path == "/api/cloud/fnos" and method == "GET":
                    result = app.fnos_account()
                elif path == "/api/cloud/fnos/check" and method == "POST":
                    result = app.fnos_account(force=True)
                elif path == "/api/cloud/config" and method in {"GET", "POST"}:
                    result = app.cloud.config() if method == "GET" else app.cloud.update(data)
                elif path == "/api/cloud/fnos/bind" and method == "POST":
                    result = app.cloud.bind()
                elif path == "/api/cloud/fnos/mapping" and method == "POST":
                    result = app.cloud.verify_mapping()
                elif path == "/api/cloud/auth/start" and method == "POST":
                    result = app.cloud.start_auth(data)
                elif (match := re.fullmatch(r"/api/cloud/auth/([a-zA-Z0-9_-]{16,128})(?:/(code|cancel|check))?", path)):
                    action = match[2] or "status"
                    if method != ("GET" if action == "status" else "POST"):
                        raise StoreError("接口不存在", 404)
                    result = app.cloud.auth_action(match[1], action, data)
                elif path == "/api/catalog":
                    result = build_catalog_view(app.db.items("catalog")) if method == "GET" else app.add_catalog(data)
                    status = 201 if method == "POST" else 200
                elif (match := re.fullmatch(r"/api/resources/([A-Za-z0-9_-]{1,100})/resolve", path)) and method == "POST":
                    result = app.resolve_resource(match[1])
                elif path == "/api/catalog/torrents" and method == "POST":
                    result = app.add_catalog(data, local_torrent=True)
                    status = 201
                elif (match := re.fullmatch(r"/api/catalog/torrents/([0-9a-f]{64})", path)) and method == "GET":
                    with app.db.lock:
                        row = app.db.conn.execute("SELECT filename,content FROM torrent_files WHERE digest=?", (match[1],)).fetchone()
                    if row is None:
                        raise StoreError("种子文件不存在", 404)
                    filename, content = row
                    self.send_response(200)
                    self.send_header("Content-Type", "application/x-bittorrent")
                    self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + quote(filename, safe=""))
                    self.send_header("Content-Length", str(len(content)))
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.end_headers()
                    self.wfile.write(content)
                    return
                elif path == "/api/share/browse" and method == "POST":
                    result = app.browse(data)
                elif path == "/api/jobs":
                    result = {"items": [app.public_job(x) for x in app.db.items("jobs")], "plans": app.plans.list()} if method == "GET" else app.create_job(data)
                    status = 201 if method == "POST" else 200
                elif path == "/api/install-plans" and method in {"GET", "POST"}:
                    result = {"items": app.plans.list()} if method == "GET" else app.plans.create(data)
                    status = 201 if method == "POST" else 200
                elif (match := re.fullmatch(r"/api/install-plans/([0-9a-f]{32})/use-installed-base", path)) and method == "POST":
                    result = app.plans.use_installed_base(match[1], data)
                elif (match := re.fullmatch(r"/api/install-plans/([0-9a-f]{32})", path)) and method == "GET":
                    result = app.plans.get(match[1])
                elif (match := re.fullmatch(r"/api/jobs/([0-9a-f]{32})/select-packages", path)) and method == "POST":
                    result = app.bundles.select(match[1], data)
                elif (match := re.fullmatch(r"/api/jobs/([0-9a-f]{32})/select-package", path)) and method == "POST":
                    result = app.archives.select(match[1], data)
                elif path == "/api/settings":
                    result = app.settings() if method == "GET" else app.change_settings(data)
                elif path == "/api/cache" and method == "GET":
                    result = app.cache.list(query.get("path", [""])[0])
                elif path == "/api/cache/preview" and method == "POST":
                    result = app.cache.preview(data)
                elif path == "/api/cache/clean" and method == "POST":
                    result = app.cache.clean(data)
                elif path == "/api/cache/retention/preview" and method == "POST":
                    result = app.cache.preview_retention()
                elif path == "/api/cache/retention/apply" and method == "POST":
                    result = app.cache.apply_retention(data)
                elif path == "/api/sources":
                    result = {"items": app.sources.list_sources(), "cache": app.sources.cache_stats()} if method == "GET" else app.sources.create_source(data)
                    status = 201 if method == "POST" else 200
                elif (match := re.fullmatch(r"/api/sources/([0-9a-f]{32})/(auth|captcha|login|logout)", path)):
                    action = match[2]
                    if method != ("GET" if action in {"auth", "captcha"} else "POST"):
                        raise StoreError("接口不存在", 404)
                    if action == "auth":
                        result = app.sources.source_auth_status(match[1], check=query.get("check", [""])[0] == "true")
                    elif action == "captcha":
                        result = app.sources.source_captcha(match[1])
                    elif action == "login":
                        result = app.sources.login_source(match[1], data)
                    else:
                        result = app.sources.clear_source_auth(match[1])
                elif (match := re.fullmatch(r"/api/sources/([0-9a-f]{32})/(update|delete|sync)", path)) and method == "POST":
                    if match[2] == "update":
                        result = app.sources.update_source(match[1], data)
                    elif match[2] == "delete":
                        result = app.sources.delete_source(match[1])
                    else:
                        result = app.sources.enqueue_sync(match[1], mode=data.get("mode"))
                        status = 202
                elif path == "/api/source-runs" and method == "GET":
                    result = {"items": app.sources.list_runs(query.get("source_id", [None])[0])}
                elif (match := re.fullmatch(r"/api/source-runs/([0-9a-f]{32})/(pause|resume|cancel)", path)) and method == "POST":
                    result = getattr(app.sources, match[2] + "_run")(match[1])
                elif (match := re.fullmatch(r"/api/source-runs/([0-9a-f]{32})", path)) and method == "GET":
                    result = app.sources.get_run(match[1])
                elif path == "/api/resource-searches" and method == "POST":
                    result = app.resource_search.enqueue(data)
                    status = 202
                elif (match := re.fullmatch(r"/api/resource-searches/([0-9a-f]{32})", path)) and method == "GET":
                    result = app.resource_search.get(match[1])
                elif (match := re.fullmatch(r"/api/resource-searches/([0-9a-f]{32})/results/([0-9a-f]{32})/import", path)) and method == "POST":
                    result = app.resource_search.import_result(match[1], match[2])
                    status = 202
                elif path == "/api/console/connection" and method == "GET":
                    result = app.connection.action("status")
                elif (match := re.fullmatch(r"/api/console/connection/(check|pair|confirm|cancel|save)", path)) and method == "POST":
                    result = app.connection.action(match[1], data)
                elif path == "/api/console/status" and method == "GET":
                    result = app.console.status()
                elif path == "/api/console/apps" and method == "GET":
                    result = app.console.apps()
                elif (match := re.fullmatch(r"/api/console/apps/([A-Z0-9]{9})/cover", path)) and method == "GET":
                    result = app.console.cover(match[1])
                elif (match := re.fullmatch(r"/api/console/apps/([A-Z0-9]{9})", path)) and method == "GET":
                    result = app.console.app(match[1])
                elif path == "/api/console/files" and method == "GET":
                    try:
                        offset, limit = int(query.get("offset", [0])[0]), int(query.get("limit", [128])[0])
                    except ValueError:
                        raise StoreError("分页参数无效")
                    result = app.console.files(query.get("path", ["/data"])[0], offset, limit)
                elif path in {"/api/console/preview", "/api/console/execute"} and method == "POST":
                    result = app.console_mutation(path.rsplit("/", 1)[1], data)
                else:
                    match = re.fullmatch(r"/api/jobs/([0-9a-f]{32})(?:/(cancel|install|retry|recheck))?", path)
                    if match and method == "GET" and not match[2]:
                        result = app.public_job(app.db.get_job(match[1]))
                    elif match and method == "POST" and match[2]:
                        result = app.action(match[1], match[2], data)
                    else:
                        raise StoreError("接口不存在", 404)
                self.reply(status, result)
            except (StoreError, CacheError, ResourceError, ConsoleError, ConsoleConnectionError, DiscoveryError, ArchiveError,
                    FnosError, CloudSettingsError, CloudLibraryError, CloudAuthorizationError) as exc:
                self.reply(exc.status, {"error": safe_error(exc)})
            except (BrokenPipeError, ConnectionResetError):
                pass
            except Exception:
                self.reply(500, {"error": "服务内部错误，请检查配置后重试"})

        def static(self, request_path):
            if request_path.startswith("/covers/"):
                file = app.sources.cover_path(request_path[len("/covers/"):])
                content = file.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Content-Length", str(len(content)))
                self.send_header("Cache-Control", "public, max-age=31536000, immutable")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(content)
                return
            decoded = unquote(request_path)
            if "\\" in decoded or "\0" in decoded or any(p in {".", ".."} or p.startswith(".") for p in decoded.split("/") if p):
                raise StoreError("文件不存在", 404)
            relative = decoded.lstrip("/") or "index.html"
            base = app.config.web_dir.resolve()
            file = (base / relative).resolve()
            if not file.is_relative_to(base) or not file.is_file():
                raise StoreError("文件不存在", 404)
            if file.stat().st_size > 10 * 1024 * 1024:
                raise StoreError("文件过大", 413)
            content = file.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", (mimetypes.guess_type(file.name)[0] or "application/octet-stream") + ("; charset=utf-8" if file.suffix in {".html", ".css", ".js"} else ""))
            self.send_header("Content-Length", str(len(content)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data: https:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'")
            self.end_headers()
            self.wfile.write(content)

    return Handler


def main():
    app = create_app()
    server = ThreadingHTTPServer((app.config.host, app.config.port), make_handler(app))
    server.daemon_threads = True
    app.start()
    if threading.current_thread() is threading.main_thread():
        def stop_server(signum, frame):
            # Stop queue consumption before waiting for the HTTP polling loop
            # to exit. Existing CLI failures now remain interrupted, not failed.
            app.stop_event.set()
            app.wake.set()
            threading.Thread(target=server.shutdown, daemon=True).start()
        signal.signal(signal.SIGTERM, stop_server)
    print(f"PS5 NAS Store listening on {app.config.host}:{app.config.port}; token file: {app.config.data_dir / 'admin-token'}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        app.close()


if __name__ == "__main__":
    main()
