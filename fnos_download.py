"""Official fnOS CLI bridge with durable cloud-download reconciliation.

The official 0.6.2 CLI owns OAuth credentials; this module never reads them.
Command contracts were observed with CLI 0.6.2, fnOS 1.2.1010 and Baidu 0.3.5.
The caller retains its normal hashing, extraction and installation checks.
"""
from __future__ import annotations

from dataclasses import dataclass
import copy
import hashlib
import ipaddress
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import signal
import stat
import subprocess
import threading
import time
import unicodedata
import uuid


class FnosError(Exception):
    def __init__(self, message, status=400, code="invalid_request"):
        super().__init__(message)
        self.status, self.code = status, code


class FnosCancelled(Exception):
    pass


def _text(value, label):
    if (not isinstance(value, str) or not value or value != value.strip()
            or any(unicodedata.category(c) in {"Cc", "Cf"} for c in value)):
        raise FnosError(f"{label}无效")
    return value


def _positive(value, label, maximum=None):
    if isinstance(value, bool) or not isinstance(value, int) or value < 1 or (maximum and value > maximum):
        raise FnosError(f"{label}无效")
    return value


def _cloud_path(value):
    value = _text(value, "百度网盘路径")
    if (not value.startswith("/") or "\\" in value or "//" in value
            or (value != "/" and value.endswith("/"))
            or any(part in {".", ".."} for part in value.split("/"))):
        raise FnosError("百度网盘路径必须是无相对路径段的绝对路径")
    return value


def _nas_path(value):
    value = _cloud_path(value)
    parts = PurePosixPath(value).parts
    if len(parts) < 3 or not re.fullmatch(r"vol[0-9]+", parts[1]) or int(parts[1][3:]) < 1:
        raise FnosError("飞牛目录必须是具体的 /volN/... 路径")
    return PurePosixPath(value)


def _identifier(value, label):
    if isinstance(value, bool):
        raise FnosError(f"{label}无效")
    value = str(value)
    if not re.fullmatch(r"[1-9][0-9]{0,30}", value):
        raise FnosError(f"{label}必须是正整数")
    return value


def _share_credentials(url, password):
    # The store's share browser supplies a canonical URL and a separate code.
    if not isinstance(url, str) or not re.fullmatch(r"https://(?:pan|yun)\.baidu\.com/s/[A-Za-z0-9_-]{5,100}", url):
        raise FnosError("飞牛百度分享地址无效")
    if not isinstance(password, str) or (password and not re.fullmatch(r"[A-Za-z0-9]{4}", password)):
        raise FnosError("百度分享提取码无效")
    return url, password


@dataclass(frozen=True)
class FnosConfig:
    host: str
    port: int = 5666
    scheme: str = "http"
    allow_insecure_http: bool = False
    profile: str = ""
    command: str = "/opt/fnos-cli/fnos-cli"
    auth_dir: str = "/state/fnos-auth"

    def __post_init__(self):
        host = _text(self.host, "飞牛地址")
        try:
            ipaddress.ip_address(host)
        except ValueError:
            if (len(host) > 253 or not all(re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", part)
                                         for part in host.split("."))):
                raise FnosError("飞牛地址应填写主机名或 IP，不应包含协议、路径或端口") from None
        _positive(self.port, "飞牛端口", 65535)
        if not isinstance(self.scheme, str) or self.scheme not in {"http", "https"} or not isinstance(self.allow_insecure_http, bool):
            raise FnosError("飞牛连接协议无效")
        if self.scheme == "http" and not self.allow_insecure_http:
            raise FnosError("HTTP 连接须明确配置 allow_insecure_http")
        if not isinstance(self.profile, str) or (self.profile and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", self.profile)):
            raise FnosError("飞牛授权 profile 无效")
        _text(self.command, "飞牛 CLI 路径")
        auth = _text(self.auth_dir, "飞牛授权目录")
        if not auth.startswith("/") or "\\" in auth or any(p in {".", ".."} for p in auth.split("/")):
            raise FnosError("飞牛授权目录必须是容器内绝对路径")

    def argv(self):
        args = [self.command]
        if self.profile:
            args.extend(["--profile", self.profile])
        args.extend(["--host", self.host, "--port", str(self.port), "--scheme", self.scheme])
        if self.scheme == "http":
            args.append("--allow-insecure-http")
        return args

    def environment(self):
        return {"FNOS_CLI_CONFIG_DIR": self.auth_dir, "FNOS_CLI_SESSION_STORAGE": "ask-file"}


class FnosMapping:
    """A path translation, not proof the remote mount accepts downloads.

    The application supplies the local root and administrator-approved remote
    boundary. Neither can be taken from a download request's arbitrary path.
    No directory or credential file is created by this validation class.
    """
    def __init__(self, local_root, remote_root, *, allowed_remote_root):
        local = Path(local_root)
        if not local.is_absolute() or local.is_symlink() or not local.is_dir() or local.resolve() != local:
            raise FnosError("本地共享目录必须是已存在的直接挂载目录")
        remote, allowed = _nas_path(remote_root), _nas_path(allowed_remote_root)
        if not remote.is_relative_to(allowed):
            raise FnosError("飞牛目录不在管理员确认的共享范围内", 403, "outside_mapping")
        self.local_root, self.remote_root = local, remote

    def to_remote(self, local_path):
        local = Path(local_path)
        if not local.is_absolute() or any(part in {".", ".."} for part in local.parts):
            raise FnosError("下载路径必须是共享范围内的绝对路径")
        try:
            relative = local.relative_to(self.local_root)
        except ValueError:
            raise FnosError("下载路径越过共享范围", 403, "outside_mapping") from None
        current = self.local_root
        for part in relative.parts:
            _text(part, "下载目录名称")
            if "\\" in part or ":" in part:
                raise FnosError("下载目录名称无效")
            current /= part
            if current.is_symlink():
                raise FnosError("下载目录不能经过链接", 409, "unsafe_path")
        if local.resolve() != local:
            raise FnosError("下载路径不是受控目录的直接路径", 409, "unsafe_path")
        return str(self.remote_root.joinpath(*relative.parts))


def _cancelled(cancel):
    return bool(cancel and cancel.is_set())


def _check_failure(payload):
    # Inspect only documented envelope positions, never arbitrary task/file
    # fields. Keep raw output out of errors: it can contain auth information.
    if not isinstance(payload, dict):
        return
    pending = [(payload, 0)]
    while pending:
        current, depth = pending.pop()
        for key in ("code", "errno"):
            value = current.get(key)
            if isinstance(value, int) and not isinstance(value, bool) and value != 0:
                if value in {401, 2000, -6}:
                    raise FnosError("飞牛或百度授权不可用，请检查现有授权", 401, "authorization")
                if value == 2105:
                    raise FnosError("飞牛百度网盘应用不接受该本地路径", 409, "invalid_local_path")
                raise FnosError(f"飞牛服务返回错误（{key}={value}）", 502, "backend_error")
        if current.get("result") == "fail":
            raise FnosError("飞牛请求失败，未确认操作成功", 502, "backend_error")
        if depth < 3:
            for key in ("data", "body"):
                if isinstance(current.get(key), dict):
                    pending.append((current[key], depth + 1))


class FnosCommandRunner:
    def __init__(self, max_output_bytes=4 * 1024 * 1024):
        self.max_output_bytes = max_output_bytes

    def run(self, argv, *, environment=None, timeout=45, cancel=None, output_format="json"):
        if output_format not in {"json", "nullable_json", "text"}:
            raise FnosError("未知 CLI 输出模式")
        if _cancelled(cancel):
            raise FnosCancelled()
        env = os.environ.copy()
        env.update(environment or {})
        try:
            process = subprocess.Popen(argv, shell=False, stdin=subprocess.DEVNULL,
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
                                       start_new_session=os.name == "posix",
                                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0)
        except OSError:
            raise FnosError("飞牛 CLI 无法启动", 503, "unavailable") from None
        output = bytearray()
        errors = bytearray()
        overflow = threading.Event()
        def drain(stream, buffer):
            amount = 0
            while block := stream.read(8192):
                amount += len(block)
                if amount > self.max_output_bytes:
                    overflow.set()
                else:
                    buffer.extend(block)
        readers = [threading.Thread(target=drain, args=(process.stdout, output), daemon=True),
                   threading.Thread(target=drain, args=(process.stderr, errors), daemon=True)]
        for thread in readers:
            thread.start()
        deadline = time.monotonic() + timeout
        try:
            while process.poll() is None or any(thread.is_alive() for thread in readers):
                if _cancelled(cancel):
                    raise FnosCancelled()
                if time.monotonic() >= deadline:
                    raise FnosError("飞牛 CLI 请求超时，不能据此判断远端任务结果", 504, "timeout")
                if overflow.is_set():
                    raise FnosError("飞牛 CLI 响应过大", 502, "response_too_large")
                time.sleep(.05)
        finally:
            if process.poll() is None or any(thread.is_alive() for thread in readers):
                if os.name == "posix":
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                elif process.poll() is None:
                    process.kill()
            process.wait(timeout=5)
            for thread in readers:
                thread.join(timeout=5)
            for stream, thread in zip((process.stdout, process.stderr), readers):
                if not thread.is_alive():
                    stream.close()
        if _cancelled(cancel):
            raise FnosCancelled()
        if overflow.is_set():
            raise FnosError("飞牛 CLI 响应过大", 502, "response_too_large")
        if process.returncode and "share-save" in argv:
            # CLI stderr can contain a private share URL or ID. Expose only
            # diagnostic categories and short numeric backend codes.
            diagnostic = bytes(errors).lower()
            code = re.search(rb"\b(?:errno|code|status)\s*[:= ]\s*(-?\d{1,6})\b", diagnostic)
            if code:
                message = "飞牛分享保存返回错误码 " + code[1].decode("ascii")
            elif b"fsid" in diagnostic or b"fs_id" in diagnostic:
                message = "飞牛分享保存未能处理所选分享文件 ID"
            elif b"password" in diagnostic or b"verify" in diagnostic:
                message = "飞牛未能验证百度分享或提取码"
            else:
                message = "飞牛分享保存命令未确认成功"
            raise FnosError(message, 502, "share_save_error")
        try:
            decoded = output.decode("utf-8")
            payload = decoded if output_format == "text" else json.loads(decoded)
        except (UnicodeError, ValueError):
            raise FnosError("飞牛 CLI 未返回有效 JSON", 502, "invalid_response") from None
        if output_format == "text":
            if process.returncode:
                raise FnosError("飞牛 CLI 请求失败，未确认操作成功", 502, "cli_error")
            return payload
        if payload is None and output_format == "nullable_json" and process.returncode == 0:
            return None
        if not isinstance(payload, (dict, list)):
            raise FnosError("飞牛 CLI 响应类型无效", 502, "invalid_response")
        _check_failure(payload)
        if process.returncode:
            raise FnosError("飞牛 CLI 请求失败，未确认操作成功", 502, "cli_error")
        return payload


class FnosClient:
    """Official CLI commands with observed JSON/null/mkdir output contracts."""
    def __init__(self, config: FnosConfig, runner=None):
        self.config, self.runner = config, runner or FnosCommandRunner()

    def _call(self, arguments, *, cancel=None, module="baidu-netdisk", output_format="json", timeout=45):
        payload = self.runner.run(self.config.argv() + [module, *arguments],
                                  environment=self.config.environment(), cancel=cancel, output_format=output_format, timeout=timeout)
        _check_failure(payload)
        return payload

    def status(self, *, cancel=None):
        return self._call(["status"], cancel=cancel)

    def file_ls(self, path, *, cancel=None):
        return self._call(["ls", str(_nas_path(path))], module="file", cancel=cancel)

    def file_mkdir(self, path, *, cancel=None):
        path = str(_nas_path(path))
        output = self._call(["mkdir", path, "--yes"], module="file", cancel=cancel, output_format="text")
        if not isinstance(output, str) or output.strip() != "Created " + path:
            raise FnosError("飞牛目录创建结果未确认", 502, "mkdir_unconfirmed")
        return {"created": True}

    def submit_download(self, target_path, fsid, *, cancel=None):
        return self._call(["download", str(_nas_path(target_path)), _identifier(fsid, "百度文件 ID"),
                           "--conflict", "fail", "--yes"], cancel=cancel, output_format="nullable_json")

    def share_save(self, url, target_path, fsid, *, password="", cancel=None):
        url, password = _share_credentials(url, password)
        args = ["share-save", url, str(_nas_path(target_path))]
        if password:
            args.extend(["--password", password])
        args.extend(["--fsid", _identifier(fsid, "百度分享文件 ID"), "--yes"])
        # The official CLI can wait thirty minutes for Baidu before submitting the NAS task.
        return self._call(args, cancel=cancel, output_format="nullable_json", timeout=31 * 60)

    def cloud_mkdir(self, path, *, cancel=None):
        return self._call(["mkdir", _cloud_path(path), "--yes"], cancel=cancel, output_format="nullable_json")

    def cloud_move(self, source, directory, *, cancel=None):
        result = self._call(["move", _cloud_path(source), _cloud_path(directory), "--ondup", "fail", "--yes"],
                            cancel=cancel, output_format="nullable_json")
        if isinstance(result, dict):
            for item in result.get("info") or []:
                if not isinstance(item, dict) or type(item.get("errno", 0)) is not int or item.get("errno", 0) != 0:
                    raise FnosError("飞牛返回文件移动失败，请核对原文件和归档位置", 409, "cloud_move")
        return result

    def pause(self, task_id):
        return self._call(["task", "pause", _identifier(task_id, "飞牛任务 ID"), "--yes"], output_format="nullable_json")

    def resume(self, task_id):
        return self._call(["task", "resume", _identifier(task_id, "飞牛任务 ID"), "--yes"], output_format="nullable_json")

    def info(self, fsids, *, cancel=None):
        if not isinstance(fsids, (list, tuple)) or not fsids or len(fsids) > 1000:
            raise FnosError("请选择待核验的网盘文件")
        return self._call(["info", *[_identifier(value, "百度文件 ID") for value in fsids]], cancel=cancel)

    def ls(self, path, *, page=1, limit=100, cancel=None):
        return self._call(["ls", _cloud_path(path), "--page", str(_positive(page, "页码")),
                           "--limit", str(_positive(limit, "每页数量", 1000))], cancel=cancel)

    def task_list(self, *, state="running", page=1, page_size=100, cancel=None):
        if state not in {"running", "completed"}:
            raise FnosError("飞牛任务分组无效")
        return self._call(["task", "list", "--transfer", "download", "--state", state,
                           "--page", str(_positive(page, "页码")),
                           "--page-size", str(_positive(page_size, "每页数量", 1000))], cancel=cancel)

    def task_info(self, task_id, *, state="running", page=1, page_size=100, cancel=None):
        if state not in {"running", "completed"}:
            raise FnosError("飞牛任务分组无效")
        return self._call(["task", "info", _identifier(task_id, "飞牛任务 ID"), "--state", state,
                           "--page", str(_positive(page, "页码")),
                           "--page-size", str(_positive(page_size, "每页数量", 1000))], cancel=cancel)


_OPERATION_LOCKS = {}
_OPERATION_LOCK = threading.Lock()


def _filename(value):
    value = _text(value, "下载文件名")
    if value in {".", ".."} or any(c in value for c in "/\\:") or value.endswith((".", " ")):
        raise FnosError("下载文件名无效")
    return value


def _file_identity(info, *, allow_two_links=False):
    if not stat.S_ISREG(info.st_mode) or info.st_nlink not in ({1, 2} if allow_two_links else {1}):
        raise FnosError("飞牛下载结果不是独立普通文件", 409, "unsafe_file")
    return {"dev": info.st_dev, "ino": info.st_ino, "size": info.st_size, "mtime_ns": info.st_mtime_ns}


def _final_handoff_identity(source, temporary, expected):
    # A shared mount may still report the link just removed by this handoff.
    # Only the recorded inode is eligible, and ownership requires one link.
    for delay in (0, 0.1, 0.25, 0.5, 1):
        if delay:
            time.sleep(delay)
        info = temporary.lstat()
        actual = _file_identity(info, allow_two_links=True)
        if actual != expected:
            raise FnosError("交接后文件身份不一致", 409, "handoff_changed")
        if info.st_nlink == 1:
            return {**actual, "ctime_ns": info.st_ctime_ns}
        if os.path.lexists(source):
            break
    raise FnosError("飞牛交接文件仍有多个硬链接，已保留文件，重试时将复核原任务", 409, "unsafe_file")


def _authorized_account(client, expected_uk, cancel=None):
    if _cancelled(cancel):
        raise FnosCancelled()
    status = client.status(cancel=cancel)
    if not isinstance(status, dict) or status.get("authorized") is not True:
        raise FnosError("飞牛百度账号未授权", 401, "authorization")
    for key in ("appUser", "baiduUser"):
        account = status.get(key)
        if not isinstance(account, dict):
            raise FnosError("飞牛账号授权响应不完整", 401, "authorization")
        for error_key in ("errno", "code"):
            if error_key in account and (type(account[error_key]) is not int or account[error_key] != 0):
                raise FnosError("飞牛或百度账号授权检查失败", 401, "authorization")
    uk = _identifier(status["appUser"].get("uk"), "百度账号标识")
    if str(status["baiduUser"].get("uk")) != uk or (expected_uk and uk != str(expected_uk)):
        raise FnosError("飞牛百度账号与配置不一致", 409, "account_mismatch")
    return uk


class FnosDownloader:
    """One durable operation per already-transferred cloud file.

    load_state() returns None or this operation's record. save_state(record)
    must commit synchronously before returning. The application keeps its
    existing single worker/job lock; an in-process operation lock also prevents
    duplicate calls through different adapter instances. No remote task or
    source file is deleted here, including on cancellation.
    """
    def __init__(self, client, mapping, *, download_root, expected_uk=None, verify_mapping=None,
                 poll_interval=2, discovery_timeout=60, pause_timeout=30, timeout=7 * 86400,
                 page_size=100, max_pages=1000):
        self.client, self.mapping = client, mapping
        self.download_root = Path(download_root)
        if (not self.download_root.is_absolute() or not self.download_root.is_dir()
                or self.download_root.resolve() != self.download_root or self.download_root.is_symlink()
                or not mapping.local_root.is_relative_to(self.download_root)):
            raise FnosError("飞牛暂存目录与下载目录的映射无效")
        self.expected_uk = _identifier(expected_uk, "百度账号标识") if expected_uk is not None else None
        self.verify_mapping = verify_mapping
        self.poll_interval, self.discovery_timeout, self.pause_timeout, self.timeout = poll_interval, discovery_timeout, pause_timeout, timeout
        self.page_size, self.max_pages = page_size, max_pages

    def _destination(self, value):
        path = Path(value)
        if not path.is_absolute() or not path.is_relative_to(self.download_root) or path == self.download_root:
            raise FnosError("临时文件不在商店下载目录内", 403, "unsafe_destination")
        if path.resolve() != path or not path.parent.is_dir() or path.is_symlink():
            raise FnosError("临时文件路径无效", 409, "unsafe_destination")
        current = self.download_root
        for part in path.relative_to(self.download_root).parts:
            current /= part
            if current.is_symlink():
                raise FnosError("临时文件路径不能经过链接", 409, "unsafe_destination")
        return path

    def _verify_owned_file(self, cloud, cancel):
        response = self.client.info([cloud["fs_id"]], cancel=cancel)
        items = response.get("list") if isinstance(response, dict) else None
        if items == []:
            raise FnosError("飞牛当前百度账号中未找到该文件，请检查网盘账号及文件位置", 409, "source_missing")
        if not isinstance(items, list) or len(items) != 1 or not isinstance(items[0], dict):
            raise FnosError("飞牛云端文件核验响应不完整", 502, "invalid_response")
        item = items[0]
        if (str(item.get("fs_id")) != cloud["fs_id"] or item.get("path") != cloud["path"]
                or item.get("filename", item.get("server_filename")) != cloud["name"]
                or item.get("size") != cloud["size"] or item.get("isdir") not in (0, False)):
            raise FnosError("飞牛云端文件与已转存文件不一致", 409, "source_mismatch")
        return item

    @staticmethod
    def _share_folder(folder):
        clean = PurePosixPath(_cloud_path(folder))
        if not clean.is_relative_to(PurePosixPath("/我的资源")):
            raise FnosError("飞牛分享任务的云端来源目录异常", 409, "task_mismatch")
        return str(clean)

    def _cloud_item(self, path, cancel):
        """Find one exact path within its parent; an exhausted listing proves absence."""
        folder = str(PurePosixPath(path).parent)
        seen_ids = set()
        for page in range(1, self.max_pages + 1):
            data = self.client.ls(folder, page=page, limit=self.page_size, cancel=cancel)
            items = data.get("list") if isinstance(data, dict) else None
            if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
                raise FnosError("飞牛百度目录响应不完整，无法核对分享文件", 502, "invalid_response")
            ids = [_identifier(item.get("fs_id"), "百度文件 ID") for item in items]
            if seen_ids.intersection(ids) or len(set(ids)) != len(ids):
                raise FnosError("飞牛百度目录分页含重复文件，无法核对分享文件", 502, "pagination")
            seen_ids.update(ids)
            matches = [item for item in items if item.get("path") == path]
            if matches:
                if len(matches) != 1:
                    raise FnosError("飞牛分享文件存在多个匹配项", 409, "source_mismatch")
                return matches[0]
            if len(items) < self.page_size:
                return None
        raise FnosError("飞牛百度目录超过分页上限，尚未核对分享文件", 502, "pagination")

    def _share_metadata(self, state, child, cancel):
        """Fetch the checksum of the exact file reported by the selected account's task."""
        path = child["cloudPath"]
        self._share_folder(str(PurePosixPath(path).parent))
        item = self._cloud_item(path, cancel)
        if item is None:
            raise FnosError("飞牛当前百度账号的目录中未找到任务对应的分享文件", 409, "source_missing")
        fsid = _identifier(item["fs_id"], "百度文件 ID")
        def checked(raw):
            if (not isinstance(raw, dict) or str(raw.get("fs_id")) != fsid or raw.get("path") != path
                    or raw.get("server_filename", raw.get("filename")) != state["cloud"]["name"]
                    or type(raw.get("size")) is not int or raw["size"] != state["cloud"]["size"]
                    or raw.get("isdir") not in (0, False)):
                raise FnosError("飞牛分享文件的路径、类型或大小与任务不符", 409, "source_mismatch")
            return raw.get("md5")
        digest = checked(item)
        if not digest:
            info = self.client.info([fsid], cancel=cancel)
            entries = info.get("list") if isinstance(info, dict) else None
            if not isinstance(entries, list) or len(entries) != 1:
                raise FnosError("飞牛未返回所选分享文件的校验信息", 502, "invalid_response")
            digest = checked(entries[0])
        if not isinstance(digest, str) or not re.fullmatch(r"[a-fA-F0-9]{9}[a-vA-V0-9][a-fA-F0-9]{22}", digest):
            raise FnosError("飞牛分享文件缺少可识别的百度 MD5 校验信息", 409, "missing_checksum")
        return {"fs_id": fsid, "server_filename": state["cloud"]["name"], "path": path,
                "size": state["cloud"]["size"], "isdir": 0, "md5": digest}

    @staticmethod
    def _archive_dir(path):
        directory = PurePosixPath(_cloud_path(path))
        if len(directory.parts) != 3 or directory.parent != PurePosixPath("/PS5"):
            raise FnosError("飞牛云端归档目录须为 /PS5 下的专用游戏目录")
        _filename(directory.name)
        return str(directory)

    def _share_name_available(self, name, cancel):
        root = self._cloud_item("/我的资源", cancel)
        return root is None or (root.get("isdir") in (1, True)
                                and self._cloud_item("/我的资源/" + name, cancel) is None)

    def _ensure_cloud_folder(self, path, cancel):
        item = self._cloud_item(path, cancel)
        if item is None:
            try:
                self.client.cloud_mkdir(path, cancel=cancel)
            except FnosError:
                # Another operation may have created the same directory.
                if self._cloud_item(path, cancel) is None:
                    raise
            item = self._cloud_item(path, cancel)
        if not item or item.get("isdir") not in (1, True):
            raise FnosError("百度网盘归档路径未就绪或同名文件占用该路径", 409, "cloud_folder")

    def _finish_filing(self, state, save, receipt, cancel):
        directory = state.get("archive_dir")
        if not directory:
            return receipt
        directory = self._archive_dir(directory)
        previous = state.get("cloud_filing") or {}
        if previous.get("status") in ("filed", "not_moved"):
            return {**receipt, "cloud_filing": copy.deepcopy(previous)}
        metadata = state["source_metadata"]
        name = _filename(metadata["server_filename"])
        source, target = "/我的资源/" + name, directory + "/" + name
        def finish(status, message):
            result = {"status": status, "message": message}
            if status == "filed":
                result["path"] = target
            save(cloud_filing=result)
            return {**receipt, "cloud_filing": result}
        if metadata["path"] != source or state.get("filing_source_absent") is not True:
            return finish("not_moved", "无法确认默认目录中的文件由本次任务新建，已保留原文件")
        _authorized_account(self.client, state["account_uk"], cancel)
        def same_file(item, path):
            return (isinstance(item, dict) and str(item.get("fs_id")) == metadata["fs_id"]
                    and item.get("path") == path and item.get("isdir") in (0, False)
                    and item.get("server_filename", item.get("filename")) == name and item.get("size") == metadata["size"]
                    and (not item.get("md5") or str(item["md5"]).lower() == metadata["md5"].lower()))
        def moved():
            return (same_file(self._cloud_item(target, cancel), target)
                    and not same_file(self._cloud_item(source, cancel), source))
        if previous.get("status") == "move_intent":
            if moved():
                return finish("filed", "已核验百度网盘归档文件")
            raise FnosError("百度网盘移动已提交，目标文件尚未核实；重试只复核本次移动", 409, "cloud_move_unknown")
        if not same_file(self._cloud_item(source, cancel), source):
            return finish("not_moved", "默认目录中的文件已变化，已保留现有文件")
        self._ensure_cloud_folder("/PS5", cancel)
        self._ensure_cloud_folder(directory, cancel)
        if self._cloud_item(target, cancel) is not None:
            return finish("not_moved", "百度网盘归档目录已有同名条目，已保留两个位置的文件")
        if not same_file(self._cloud_item(source, cancel), source):
            return finish("not_moved", "移动前文件身份已变化，已保留原文件")
        save(cloud_filing={"status": "move_intent"})
        try:
            self.client.cloud_move(source, directory, cancel=cancel)
        except FnosError:
            pass  # Reconcile by original file ID, including a lost CLI response.
        if moved():
            return finish("filed", "已核验百度网盘归档文件")
        raise FnosError("百度网盘移动结果尚未核实，已保留本地下载；重试只复核本次移动", 409, "cloud_move_unknown")

    def _tasks(self):
        found = {}
        for group in ("running", "completed"):
            previous_pages = set()
            for page in range(1, self.max_pages + 1):
                response = self.client.task_list(state=group, page=page, page_size=self.page_size)
                items = response.get("list") if isinstance(response, dict) else None
                if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
                    raise FnosError("飞牛任务列表格式无效", 502, "invalid_response")
                signature = tuple(_identifier(item.get("id"), "飞牛任务 ID") for item in items)
                if signature and signature in previous_pages:
                    raise FnosError("飞牛任务分页重复，无法安全确认任务归属", 502, "pagination")
                previous_pages.add(signature)
                for item in items:
                    found[str(item["id"])] = (item, group)
                # fnOS 0.3.5 can return total=0 with a nonempty list.
                if len(items) < self.page_size:
                    break
            else:
                raise FnosError("飞牛任务列表超过安全分页上限", 502, "pagination")
        return list(found.values())

    def _locate(self, state):
        tasks = self._tasks()
        if any(str(item["id"]) == state.get("task_id") and item.get("targetPath") != state["remote_dir"]
               for item, _ in tasks):
            raise FnosError("飞牛原任务的保存目录已变化", 409, "task_mismatch")
        matches = [(item, group) for item, group in tasks if item.get("targetPath") == state["remote_dir"]]
        if len(matches) > 1:
            raise FnosError("同一飞牛暂存目录匹配多个任务，禁止继续", 409, "ambiguous_task")
        if not matches:
            return None
        parent, group = matches[0]
        task_id, cloud = str(parent["id"]), state["cloud"]
        if (state.get("task_id") not in (None, task_id) or parent.get("name") != cloud["name"]
                or parent.get("size") != cloud["size"] or parent.get("count") != 1 or parent.get("isDir") is not False):
            raise FnosError("飞牛任务与原始下载记录不一致", 409, "task_mismatch")
        detail = self.client.task_info(task_id, state=group, page_size=self.page_size)
        children = detail.get("list") if isinstance(detail, dict) else None
        cloud_path = state.get("actual_cloud_path") if state.get("source_kind") == "share" else cloud["path"]
        folder = str(PurePosixPath(cloud_path).parent) if cloud_path else None
        if children == []:
            # The parent can migrate between list() and info(). The old group's
            # detail may still identify this operation but contain no child.
            # Only a fresh scan with a matching child may authorize handoff.
            if type(parent.get("status")) is not int or parent["status"] not in {0, 1, 3, 4, 5, 6}:
                raise FnosError("飞牛返回未知任务状态", 502, "unknown_status")
            identity = {"fileTaskId": task_id, "targetPath": state["remote_dir"], "name": cloud["name"]}
            if folder is not None:
                identity["startFolderPath"] = folder
            elif "startFolderPath" in detail:
                self._share_folder(detail["startFolderPath"])
            for key, expected in identity.items():
                actual = str(detail[key]) if key == "fileTaskId" and key in detail else detail.get(key)
                if key in detail and actual != expected:
                    raise FnosError("飞牛任务详情与原任务不一致", 409, "task_mismatch")
            if group == "completed" and parent["status"] == 5:
                return None
            if group == "running" and {"fileTaskId", "targetPath", "name", "startFolderPath"} <= detail.keys():
                return None
            raise FnosError("飞牛任务详情未能核验来源与目录", 409, "task_mismatch")
        if cloud_path is None and isinstance(detail, dict):
            folder = self._share_folder(detail.get("startFolderPath"))
            cloud_path = folder + "/" + cloud["name"]
        if (not isinstance(children, list) or len(children) != 1 or not isinstance(children[0], dict)
                or str(detail.get("fileTaskId")) != task_id or detail.get("targetPath") != state["remote_dir"]
                or detail.get("name") != cloud["name"] or detail.get("startFolderPath") != folder):
            raise FnosError("飞牛任务详情未能核验来源与目录", 409, "task_mismatch")
        child = children[0]
        if (str(child.get("fileTaskId")) != task_id or child.get("cloudPath") != cloud_path
                or child.get("savePath") != state["remote_dir"] + "/" + cloud["name"]
                or child.get("name") != cloud["name"] or child.get("size") != cloud["size"] or child.get("isDir") is not False):
            raise FnosError("飞牛子任务来源或保存文件不一致", 409, "task_mismatch")
        child_id = _identifier(child.get("taskId"), "飞牛子任务 ID")
        if state.get("child_task_id") not in (None, child_id):
            raise FnosError("飞牛子任务标识已变化", 409, "task_mismatch")
        for item in (parent, child):
            if type(item.get("status")) is not int or item["status"] not in {0, 1, 3, 4, 5, 6}:
                raise FnosError("飞牛返回未知任务状态", 502, "unknown_status")
        return parent, child, task_id, child_id

    @staticmethod
    def _progress(cloud, parent, child):
        current = child.get("currentSize", parent.get("currentSize", 0))
        speed = child.get("speed", parent.get("speed"))
        if isinstance(current, bool) or not isinstance(current, int) or current < 0 or current > cloud["size"]:
            raise FnosError("飞牛下载字节计数无效", 502, "invalid_progress")
        if isinstance(speed, bool) or not isinstance(speed, (int, float)) or not math.isfinite(speed) or speed < 0:
            speed = None
        return {"bytes": current, "total_bytes": cloud["size"], "percent": current * 100 / cloud["size"], "speed_bps": speed}

    def download(self, cloud_file, temporary, operation_key, load_state, save_state, cancel=None, progress=None,
                 *, share=None):
        if not isinstance(operation_key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", operation_key):
            raise FnosError("飞牛下载操作标识无效")
        with _OPERATION_LOCK:
            lock = _OPERATION_LOCKS.setdefault(operation_key, threading.Lock())
        with lock:
            return self._download(cloud_file, temporary, operation_key, load_state, save_state, cancel, progress, share)

    def _download(self, cloud_file, temporary, operation_key, load_state, save_state, cancel, progress, share):
        if _cancelled(cancel):
            raise FnosCancelled()
        if not isinstance(cloud_file, dict):
            raise FnosError("已转存文件信息无效")
        cloud = {"fs_id": _identifier(cloud_file.get("fs_id"), "百度文件 ID"),
                 "path": _cloud_path(cloud_file.get("path")), "name": _filename(cloud_file.get("name")),
                 "size": _positive(cloud_file.get("size"), "文件大小")}
        if PurePosixPath(cloud["path"]).name != cloud["name"]:
            raise FnosError("已转存文件路径与名称不一致")
        share_id = None
        archive_dir = None
        if share is not None:
            if not isinstance(share, dict) or _identifier(share.get("fs_id"), "百度分享文件 ID") != cloud["fs_id"]:
                raise FnosError("飞牛分享文件标识与选定条目不一致", 409, "source_mismatch")
            url, password = _share_credentials(share.get("url"), share.get("password", ""))
            share_id = hashlib.sha256(url.encode("utf-8")).hexdigest()
            if share.get("archive_dir") is not None:
                archive_dir = self._archive_dir(share["archive_dir"])
        temporary = self._destination(temporary)
        if self.verify_mapping:
            self.verify_mapping()
        uk = _authorized_account(self.client, self.expected_uk, cancel)
        state = copy.deepcopy(load_state())
        def save(**updates):
            state.update(updates)
            save_state(copy.deepcopy(state))
        if state is None:
            if temporary.exists():
                raise FnosError("交接临时文件已存在，禁止覆盖", 409, "destination_exists")
            stage_dir = self.mapping.local_root / ("op-" + uuid.uuid4().hex)
            state = {"version": 1, "operation_key": operation_key, "cloud": cloud, "account_uk": uk,
                     "stage_dir": str(stage_dir), "remote_dir": self.mapping.to_remote(stage_dir),
                     "temporary": str(temporary), "phase": "directory_intent", "submit_attempted": False}
            if share is not None:
                state.update(source_kind="share", share_identity=share_id)
            save()
        if (not isinstance(state, dict) or state.get("version") != 1 or state.get("operation_key") != operation_key
                or state.get("source_kind") != ("share" if share is not None else None)
                or state.get("share_identity") != share_id
                or state.get("cloud") != cloud or state.get("account_uk") != uk or state.get("temporary") != str(temporary)):
            raise FnosError("飞牛持久化下载记录与当前任务不一致", 409, "state_mismatch")
        if archive_dir and state.get("archive_dir") not in (None, archive_dir):
            raise FnosError("飞牛下载任务的云端归档位置已变化", 409, "state_mismatch")
        if archive_dir and not state.get("archive_dir"):
            save(archive_dir=archive_dir)
        stage_dir = Path(state.get("stage_dir", ""))
        if (stage_dir.parent != self.mapping.local_root or not re.fullmatch(r"op-[0-9a-f]{32}", stage_dir.name)
                or self.mapping.to_remote(stage_dir) != state.get("remote_dir")):
            raise FnosError("飞牛暂存记录不属于当前映射", 409, "state_mismatch")
        source = stage_dir / cloud["name"]
        completed_handoff = (state.get("phase") == "handed_off"
                             and state.get("handoff_identity") is not None
                             and isinstance(state.get("handoff_final_identity"), dict))
        # A completed handoff is an owned local download even if its cloud file
        # was moved later. _handoff checks the recorded final inode and timestamps;
        # the caller still verifies the downloaded bytes before installation.
        owned_metadata = (self._verify_owned_file(cloud, cancel)
                          if share is None and not completed_handoff else None)
        if state.get("handoff_identity") is not None:
            receipt = self._handoff(state, source, temporary, save)
            if owned_metadata is not None:
                receipt["source_metadata"] = owned_metadata
            if progress:
                progress(copy.deepcopy(state["progress"]))
            return self._finish_filing(state, save, receipt, cancel)
        if not state.get("submit_attempted"):
            if not stage_dir.exists():
                self.client.file_mkdir(state["remote_dir"], cancel=cancel)
            if (stage_dir.is_symlink() or not stage_dir.is_dir() or stage_dir.resolve() != stage_dir
                    or any(stage_dir.iterdir())):
                raise FnosError("飞牛暂存目录未就绪或包含未知文件", 409, "staging_not_ready")
            if _cancelled(cancel):
                raise FnosCancelled()
            # This commit is before the only task-creating request. A timeout,
            # null response or restart cannot result in another submission.
            filing = {}
            if state.get("archive_dir"):
                filing["filing_source_absent"] = self._share_name_available(cloud["name"], cancel)
            save(phase="submit_intent", submit_attempted=True, **filing)
            try:
                if share is not None:
                    self.client.share_save(url, state["remote_dir"], cloud["fs_id"], password=password, cancel=cancel)
                else:
                    self.client.submit_download(state["remote_dir"], cloud["fs_id"], cancel=cancel)
                save(phase="submitted")
            except (FnosError, FnosCancelled) as exc:
                save(phase="submission_unknown",
                     submit_error=str(exc) if isinstance(exc, FnosError) and exc.code == "share_save_error" else None)
        try:
            receipt = self._track(state, source, temporary, save, cancel, progress)
            if owned_metadata is not None:
                receipt["source_metadata"] = owned_metadata
            return self._finish_filing(state, save, receipt, cancel)
        except BaseException:
            if state.get("task_id") and state.get("phase") not in {"paused", "stopped", "failed", "handed_off", "pause_unknown"}:
                try:
                    self._pause(state, save)
                except Exception:
                    save(phase="pause_unknown", pause_confirmed=False)
            raise

    def _track(self, state, source, temporary, save, cancel, progress):
        cloud = state["cloud"]
        deadline = time.monotonic() + self.timeout
        missing_since = None
        resumed = False
        while True:
            located = self._locate(state)
            if located is None:
                now = time.monotonic()
                if _cancelled(cancel):
                    raise FnosCancelled()
                if now >= deadline:
                    raise FnosError("等待原飞牛任务详情超时，已保留暂存文件", 504, "timeout")
                if missing_since is None:
                    missing_since = now
                if now - missing_since >= self.discovery_timeout:
                    save(phase="submission_unknown")
                    hint = state.get("submit_error")
                    raise FnosError((hint + "。" if hint else "") + "飞牛提交结果尚未核实；重试只核对原任务，不会重复下载", 409, "submission_unknown")
                wait = min(self.poll_interval, deadline - now, self.discovery_timeout - (now - missing_since))
                if cancel is not None:
                    if cancel.wait(wait):
                        raise FnosCancelled()
                else:
                    time.sleep(wait)
                continue
            missing_since = None
            parent, child, task_id, child_id = located
            save(task_id=task_id, child_task_id=child_id)
            if state.get("source_kind") == "share" and not state.get("source_metadata") and not _cancelled(cancel):
                metadata = self._share_metadata(state, child, cancel)
                save(actual_cloud_path=child["cloudPath"], source_metadata=metadata)
            if _cancelled(cancel):
                self._pause(state, save)
                raise FnosCancelled()
            if time.monotonic() >= deadline:
                self._pause(state, save)
                raise FnosError("飞牛下载等待超时，已暂停原任务并保留文件", 504, "timeout")
            value = self._progress(cloud, parent, child)
            save(phase="tracking", progress=value, pause_confirmed=False)
            if progress:
                progress(value)
            if _cancelled(cancel):
                continue
            if parent["status"] == 6 or child["status"] == 6:
                fail_code = child.get("failCode", parent.get("failCode", 0))
                save(phase="failed", fail_code=fail_code if isinstance(fail_code, int) else None)
                raise FnosError("飞牛下载任务失败，请检查飞牛百度网盘任务", 502, "download_failed")
            if parent["status"] == 5 and child["status"] == 5:
                # App 0.3.5 can omit its final 64 KiB from currentSize even
                # after both task states are completed. The final filename's
                # safe, exact-size file is required below; hashing remains the
                # caller's mandatory next stage. Preallocation is insufficient.
                save(phase="downloaded", reported_progress=value)
                receipt = self._handoff(state, source, temporary, save)
                if progress:
                    progress(copy.deepcopy(state["progress"]))
                return receipt
            if child["status"] == 4 or parent["status"] == 4:
                if not resumed:
                    save(phase="resume_intent")
                    self.client.resume(task_id)
                    resumed = True
            else:
                resumed = False
            time.sleep(self.poll_interval)

    def _pause(self, state, save):
        located = self._locate(state)
        if located is None:
            save(phase="pause_unknown")
            raise FnosError("未能确认飞牛原任务已停写，保留暂存文件", 409, "pause_unknown")
        parent, child, task_id, _ = located
        if child["status"] in {4, 5, 6} and parent["status"] in {4, 5, 6}:
            save(phase="paused" if child["status"] == 4 else "stopped", pause_confirmed=True)
            return
        save(phase="pause_intent", pause_confirmed=False)
        try:
            self.client.pause(task_id)
        except FnosError:
            pass  # The mutation may have arrived; reconcile before reporting.
        deadline = time.monotonic() + self.pause_timeout
        while True:
            located = self._locate(state)
            if located:
                parent, child, _, _ = located
                if child["status"] in {4, 5, 6} and parent["status"] in {4, 5, 6}:
                    save(phase="paused" if child["status"] == 4 else "stopped", pause_confirmed=True)
                    return
            if time.monotonic() >= deadline:
                save(phase="pause_unknown")
                raise FnosError("飞牛暂停尚未确认，保留暂存文件且不声明已停止", 409, "pause_unknown")
            time.sleep(self.poll_interval)

    def _handoff(self, state, source, temporary, save):
        self._destination(temporary)
        self.mapping.to_remote(source)
        if state.get("handoff_final_identity") is not None:
            info = temporary.lstat()
            actual = {**_file_identity(info), "ctime_ns": info.st_ctime_ns}
            if actual != state["handoff_final_identity"]:
                raise FnosError("交接后的临时文件已变化，禁止复用", 409, "handoff_changed")
        expected = state.get("handoff_identity")
        if expected is None:
            if temporary.exists() or temporary.is_symlink():
                raise FnosError("交接目标已存在，禁止覆盖", 409, "destination_exists")
            expected = _file_identity(source.lstat())
            if expected["size"] != state["cloud"]["size"]:
                raise FnosError("飞牛完成文件大小不匹配", 409, "incomplete_download")
            save(phase="handoff_intent", handoff_identity=expected)
        if temporary.exists():
            if _file_identity(temporary.lstat(), allow_two_links=True) != expected:
                raise FnosError("交接文件身份已改变，禁止复用或覆盖", 409, "handoff_changed")
        else:
            if _file_identity(source.lstat()) != expected:
                raise FnosError("飞牛完成文件在交接前发生变化", 409, "handoff_changed")
            try:
                # link is atomic and refuses an existing target. Both paths
                # must be on the same shared filesystem; never os.replace().
                os.link(source, temporary)
            except FileExistsError:
                raise FnosError("交接目标出现冲突，禁止覆盖", 409, "destination_exists") from None
            except OSError as error:
                raise FnosError("共享文件系统不支持安全交接，请检查映射", 409, "handoff_filesystem") from error
        if source.exists():
            if (_file_identity(source.lstat(), allow_two_links=True) != expected
                    or not os.path.samefile(source, temporary)):
                raise FnosError("交接源身份已变化，保留所有文件", 409, "handoff_changed")
            source.unlink()
        final_identity = _final_handoff_identity(source, temporary, expected)
        reported = state.get("reported_progress", state.get("progress", {}))
        complete_progress = {"bytes": state["cloud"]["size"], "total_bytes": state["cloud"]["size"],
                             "percent": 100, "speed_bps": 0, "reported_bytes": reported.get("bytes"),
                             "completion_basis": "fnos_completed_and_local_size"}
        save(phase="handed_off", handoff_identity=expected, progress=complete_progress,
             reported_progress=reported,
             handoff_final_identity=final_identity)
        receipt = {"backend": "fnos", "task_id": state.get("task_id"), "path": str(temporary),
                   "size": state["cloud"]["size"], "download_complete": True, "verification_pending": True}
        if state.get("source_kind") == "share":
            receipt["source_metadata"] = copy.deepcopy(state["source_metadata"])
        return receipt
