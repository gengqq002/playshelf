"""Bounded, CLI-owned Web authorization; never handles reusable credentials.

Contracts: bdpan 3.9.0 login help and the official authentication.md; fnos-cli
0.6.2 login help and reference/oauth.md. The HTTP owner must authenticate every
request, display the authorization notice before accepted=True, and serialize
authorization with job enqueue/configuration changes under its own lock.

Cancellation only closes this application's request. It does not revoke an
already issued browser URL, log out, erase a pending verifier, or undo tokens
the CLI may already have saved. A restart intentionally forgets Web sessions.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import threading
import time
import unicodedata
from urllib.parse import urlsplit
import uuid

from cloud_accounts import inspect_whoami
from fnos_download import FnosConfig


class CloudAuthorizationError(Exception):
    def __init__(self, message, status=400, code="invalid_request"):
        super().__init__(message)
        self.status, self.code = status, code


class _Cancelled(Exception):
    pass


@dataclass(repr=False)
class AuthorizationResult:
    returncode: int
    payload: object = None
    # Only this fixed diagnostic is retained, never raw stdout/stderr.
    missing_session: bool = False
    storage_confirmation: bool = False


class AuthorizationRunner:
    """No shell, terminal, raw diagnostics, credential logging, or implicit yes."""
    def __init__(self, max_output_bytes=256 * 1024):
        self.max_output_bytes = max_output_bytes

    def run(self, argv, *, environment, timeout=30, cancel=None):
        if cancel and cancel.is_set():
            raise _Cancelled()
        env = os.environ.copy()
        env.update(environment)
        try:
            process = subprocess.Popen(
                argv, shell=False, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
                start_new_session=os.name == "posix",
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0)
        except OSError:
            raise CloudAuthorizationError("授权工具无法启动", 503, "cli_unavailable") from None
        stdout, stderr = bytearray(), bytearray()
        overflow = threading.Event()

        def drain(stream, target):
            amount = 0
            while chunk := stream.read(8192):
                amount += len(chunk)
                if amount > self.max_output_bytes:
                    overflow.set()
                else:
                    target.extend(chunk)

        readers = [threading.Thread(target=drain, args=(process.stdout, stdout), daemon=True),
                   threading.Thread(target=drain, args=(process.stderr, stderr), daemon=True)]
        for reader in readers:
            reader.start()
        deadline = time.monotonic() + timeout
        try:
            # Descendants can hold pipes after the immediate CLI exits.
            while process.poll() is None or any(reader.is_alive() for reader in readers):
                if cancel and cancel.is_set():
                    raise _Cancelled()
                if time.monotonic() >= deadline:
                    raise CloudAuthorizationError("授权检查超时；未自动重试或重新申请授权", 504, "timeout")
                if overflow.is_set():
                    raise CloudAuthorizationError("授权工具响应过大", 502, "invalid_response")
                time.sleep(.02)
        finally:
            if process.poll() is None or any(reader.is_alive() for reader in readers):
                if os.name == "posix":
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                elif process.poll() is None:
                    process.kill()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
            for reader in readers:
                reader.join(timeout=.2)
            for stream, reader in zip((process.stdout, process.stderr), readers):
                if not reader.is_alive():
                    stream.close()
        if cancel and cancel.is_set():
            raise _Cancelled()
        if overflow.is_set():
            raise CloudAuthorizationError("授权工具响应过大", 502, "invalid_response")
        # This exact absent-session diagnostic was observed on CLI 0.6.2 with
        # an empty isolated config and a read-only system info command.
        missing = b"saved proxy session is required; run login first" in stderr
        prompt = b"Secure session storage failed. Store session in lower-trust session.json file instead?"
        storage = prompt in stderr or prompt in stdout
        try:
            payload = json.loads(stdout.decode("utf-8"))
        except (ValueError, UnicodeError):
            payload = None
        return AuthorizationResult(process.returncode, payload, missing, storage)


def _plain(value, maximum):
    return (isinstance(value, str) and 0 < len(value) <= maximum
            and value == value.strip()
            and not any(unicodedata.category(c).startswith("C") for c in value))


def _valid_url(value, channel, config=None):
    if not _plain(value, 8192) or "\\" in value or any(c.isspace() for c in value):
        raise CloudAuthorizationError("授权工具返回的链接格式不可信", 502, "unsafe_url")
    try:
        parsed = urlsplit(value)
        port = parsed.port if parsed.port is not None else (443 if parsed.scheme == "https" else 80)
        if not parsed.hostname or parsed.username is not None or parsed.password is not None:
            raise ValueError()
        if channel == "bdpan":
            valid = parsed.scheme == "https" and parsed.hostname.lower() == "pan.baidu.com" and port == 443
        else:
            valid = (parsed.scheme == config.scheme and parsed.hostname.lower() == config.host.lower()
                     and port == config.port)
        if not valid:
            raise ValueError()
    except (ValueError, AttributeError):
        raise CloudAuthorizationError("授权链接不属于官方百度域名或已配置的飞牛地址", 502, "unsafe_url") from None
    return value  # Do not rewrite PKCE/query/fragment parameters.


def _secure_directory(path):
    """Protect only the directory, never open, enumerate, or migrate credentials."""
    directory = Path(path)
    if not directory.is_absolute() or any(part in {".", ".."} for part in directory.parts):
        raise CloudAuthorizationError("授权目录必须是管理员配置的绝对路径")
    for parent in (directory, *directory.parents):
        if parent.is_symlink():
            raise CloudAuthorizationError("授权目录不能经过符号链接", 409, "unsafe_auth_directory")
    try:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = directory.stat()
        if not stat.S_ISDIR(info.st_mode):
            raise OSError()
        if os.name == "posix" and (info.st_mode & 0o077 or info.st_uid != os.geteuid()):
            raise CloudAuthorizationError("授权目录应由当前服务用户独占，权限为 0700", 409, "unsafe_auth_directory")
    except OSError:
        raise CloudAuthorizationError("授权目录不可用", 503, "unsafe_auth_directory") from None


def _object(result, *, require_code=False):
    value = result.payload
    if not isinstance(value, dict):
        raise CloudAuthorizationError("授权工具未返回可核验的结果", 502, "invalid_response")
    if require_code and (type(value.get("code")) is not int or value["code"] != 0):
        raise CloudAuthorizationError("授权工具返回失败，未自动重新授权", 502, "authorization_failed")
    for part in (value, value.get("data")):
        if not isinstance(part, dict):
            continue
        if part.get("result") == "fail" or part.get("error") or part.get("success") is False or part.get("ok") is False:
            raise CloudAuthorizationError("授权请求未成功，未自动重新授权", 502, "authorization_failed")
        for key in ("code", "errno"):
            if key in part and (type(part[key]) is not int or part[key] != 0):
                raise CloudAuthorizationError("授权请求未成功，未自动重新授权", 502, "authorization_failed")
    return value


def _baidu_login_data(result):
    """Decode login's control-flow response separately from command success.

    The bundled bdpan 3.9.0 emits process exit 1 / JSON code 2 for a browser
    authorization request. Its top-level string `error` contains the prompt,
    not a command failure. Never relax whoami/fnOS or accept arbitrary exits.
    """
    value = result.payload
    if not isinstance(value, dict) or not isinstance(value.get("data"), dict):
        raise CloudAuthorizationError("百度授权结果缺少状态", 502, "invalid_response")
    data = value["data"]
    state = data.get("status")
    interrupted = state in {"authorization_required", "confirmation_required", "upgrade_required"}
    control_response = (interrupted and type(value.get("code")) is int
                        and value["code"] == 2 and result.returncode == 1)
    if control_response:
        if value.get("error") is not None and not isinstance(value["error"], str):
            raise CloudAuthorizationError("百度授权响应格式无法核验", 502, "invalid_response")
        # Only the observed control-flow envelope is exempt. Nested failures,
        # errno and contradictory success flags still fail closed.
        normalized = {**value, "code": 0, "error": None}
        _object(AuthorizationResult(0, normalized), require_code=True)
    else:
        _object(result, require_code=True)
        if result.returncode:
            raise CloudAuthorizationError("百度授权请求未成功；未自动重试", 502, "authorization_failed")
    return data


@dataclass(repr=False)
class _Session:
    id: str
    channel: str
    config: FnosConfig | None
    deadline: float
    expires_at: str
    state: str = "starting"
    url: str | None = None
    message: str = "正在检查现有授权"
    inflight: bool = False
    code_used: bool = False
    notified: bool = False
    stop: threading.Event = field(default_factory=threading.Event)
    thread: threading.Thread | None = None


_TERMINAL = {"succeeded", "failed", "cancelled", "expired"}
_PUBLIC = ("id", "channel", "state", "url", "message", "expires_at")


class CloudAuthorization:
    def __init__(self, *, bdpan_command="bdpan", bdpan_auth_dir=None,
                 skill_version="1.7.8", fnos_config=None, runner=None,
                 on_success=None, timeout=300,
                 monotonic=time.monotonic, wall_time=time.time):
        if (not _plain(bdpan_command, 4096) or not re.fullmatch(r"[0-9]+(?:\.[0-9]+){1,3}", skill_version)
                or type(timeout) not in (int, float) or not math.isfinite(timeout) or not 0 < timeout <= 300):
            raise CloudAuthorizationError("授权工具配置无效")
        self.bdpan_command = bdpan_command
        self.bdpan_auth_dir = bdpan_auth_dir or os.environ.get("BDPAN_CONFIG_DIR", "/bdpan-config")
        self.skill_version, self.fnos_config = skill_version, fnos_config
        self.runner = runner or AuthorizationRunner()
        self.on_success = on_success
        self.timeout = timeout
        self.monotonic, self.wall_time = monotonic, wall_time
        self._lock = threading.RLock()
        self._sessions = {}
        self._closed = False

    def _expire(self, session):
        if session.state not in _TERMINAL and self.monotonic() >= session.deadline:
            session.stop.set()
            session.state, session.url = "expired", None
            session.message = "本次授权请求已过期；未注销已有账号"

    def _public(self, session):
        return {key: getattr(session, key) for key in _PUBLIC}

    def _get(self, identifier):
        if not isinstance(identifier, str) or identifier not in self._sessions:
            raise CloudAuthorizationError("授权请求不存在或服务已重启", 404, "session_not_found")
        session = self._sessions[identifier]
        self._expire(session)
        return session

    def busy(self, channel=None):
        with self._lock:
            for session in self._sessions.values():
                self._expire(session)
                if (channel is None or session.channel == channel) and (session.inflight or session.state not in _TERMINAL):
                    return True
            return False

    def start(self, channel, accepted, fnos_config=None):
        if channel not in {"bdpan", "fnos"} or accepted is not True:
            raise CloudAuthorizationError("请先阅读并确认本次授权说明", 400, "consent_required")
        config = (fnos_config or self.fnos_config) if channel == "fnos" else None
        if channel == "fnos" and not isinstance(config, FnosConfig):
            raise CloudAuthorizationError("请先配置飞牛地址和连接协议")
        with self._lock:
            if self._closed:
                raise CloudAuthorizationError("授权服务已关闭", 503, "closed")
            for existing in self._sessions.values():
                self._expire(existing)
                if existing.inflight or existing.state not in _TERMINAL:
                    if existing.channel == channel and existing.config == config and existing.state not in _TERMINAL:
                        return self._public(existing)
                    raise CloudAuthorizationError("另一个授权请求尚未结束", 409, "authorization_busy")
            # Bound memory without retaining codes, raw responses or credentials.
            while len(self._sessions) >= 32:
                self._sessions.pop(next(iter(self._sessions)))
            session = _Session(uuid.uuid4().hex, channel, config, self.monotonic() + self.timeout,
                               datetime.fromtimestamp(self.wall_time() + self.timeout, timezone.utc).isoformat(timespec="seconds"))
            self._sessions[session.id] = session
            self._launch(session, self._begin)
            return self._public(session)

    def status(self, identifier):
        with self._lock:
            session = self._get(identifier)
            return self._public(session)

    def check(self, identifier):
        """Claim once after the user confirms completion in Baidu's browser."""
        with self._lock:
            session = self._get(identifier)
            if session.channel != "bdpan" or session.state != "awaiting_browser" or session.inflight:
                raise CloudAuthorizationError("本次请求不能检查百度授权，请先检查状态", 409, "invalid_state")
            session.state, session.message = "checking", "正在检查百度授权"
            self._launch(session, self._check_baidu)
            return self._public(session)

    def submit(self, identifier, code):
        # Treat the code as opaque, never as a shell command, and never save it.
        if not _plain(code, 2048) or any(c.isspace() for c in code) or code.startswith("-"):
            raise CloudAuthorizationError("请输入网页提供的一次性授权码")
        with self._lock:
            session = self._get(identifier)
            if session.channel != "fnos" or session.state != "awaiting_code" or session.code_used or session.inflight:
                raise CloudAuthorizationError("本次请求不能再提交授权码，请检查状态", 409, "code_already_used")
            session.code_used = True  # Persist in this session BEFORE exchange.
            session.state, session.message = "checking", "正在兑换一次性授权码并检查连接"
            self._launch(session, self._exchange, code)
            return self._public(session)

    def cancel(self, identifier):
        with self._lock:
            session = self._get(identifier)
            if session.state not in _TERMINAL:
                session.stop.set()
                session.state, session.url = "cancelled", None
                session.message = "已取消本店授权请求；未注销账号，已发出的官方链接可能仍有效"
            return self._public(session)

    def close(self):
        with self._lock:
            self._closed = True
            sessions = list(self._sessions.values())
            for session in sessions:
                self.cancel(session.id)
        for session in sessions:
            if session.thread and session.thread is not threading.current_thread():
                session.thread.join(timeout=2)

    def _launch(self, session, action, *args):
        session.inflight = True
        def work():
            try:
                action(session, *args)
            except _Cancelled:
                pass
            except CloudAuthorizationError as exc:
                with self._lock:
                    if session.state not in _TERMINAL:
                        session.state, session.url, session.message = "failed", None, str(exc)
            except Exception:
                # Never return exception text: argv/results may contain codes.
                with self._lock:
                    if session.state not in _TERMINAL:
                        session.state, session.url = "failed", None
                        session.message = "无法确认授权结果，请先检查当前账号状态；未自动重试"
            finally:
                with self._lock:
                    session.inflight = False
                    self._expire(session)
        session.thread = threading.Thread(target=work, daemon=True, name="cloud-authorization")
        session.thread.start()

    def _call(self, session, arguments, *, baidu=False):
        with self._lock:
            self._expire(session)
            if session.stop.is_set():
                raise _Cancelled()
            remaining = session.deadline - self.monotonic()
        if baidu:
            argv = [self.bdpan_command, *arguments, "--json", "--no-check-update", "--auth-flow", "cli",
                    "--skill-name", "baidu-drive", "--skill-version", self.skill_version]
            environment = {"BDPAN_CONFIG_DIR": self.bdpan_auth_dir}
        else:
            argv = session.config.argv() + arguments
            environment = session.config.environment()
        result = self.runner.run(argv, environment=environment, timeout=min(30, remaining), cancel=session.stop)
        if not isinstance(result, AuthorizationResult):
            raise CloudAuthorizationError("授权工具响应契约无效", 502, "invalid_response")
        if result.storage_confirmation:
            raise CloudAuthorizationError("CLI 要求确认凭据存储方式，请在受信环境完成该确认；未自动接受", 409, "storage_confirmation")
        return result

    def _baidu_status(self, session):
        result = self._call(session, ["whoami"], baidu=True)
        if result.returncode:
            raise CloudAuthorizationError("暂时无法检查百度授权；未自动重新登录", 502, "status_unknown")
        try:
            result = inspect_whoami(_object(result))
        except ValueError:
            raise CloudAuthorizationError("百度授权状态无法确认；未自动重新登录", 502, "status_unknown") from None
        if result["authenticated"] is None:
            raise CloudAuthorizationError("百度授权状态存在矛盾；未自动重新登录", 502, "status_unknown")
        return result["authenticated"]

    def _fnos_status(self, session):
        result = self._call(session, ["system", "info"])
        if result.returncode and result.missing_session:
            return False
        if result.returncode:
            raise CloudAuthorizationError("暂时无法检查飞牛连接；未自动重新授权", 502, "status_unknown")
        value = _object(result)
        # Observed fnOS 1.2.1010 system-info contract, not any nonempty JSON.
        model, device_type = value.get("model"), value.get("type")
        if (not isinstance(model, list) or not model or any(type(item) is not int for item in model)
                or not _plain(device_type, 128)):
            raise CloudAuthorizationError("飞牛连接结果无法核验，未自动重新授权", 502, "status_unknown")
        return True

    def _begin(self, session):
        _secure_directory(self.bdpan_auth_dir if session.channel == "bdpan" else session.config.auth_dir)
        authorized = self._baidu_status(session) if session.channel == "bdpan" else self._fnos_status(session)
        if authorized:
            self._success(session, existing=True)
        elif session.channel == "bdpan":
            self._baidu_login(session, confirmed=True)
        else:
            result = self._call(session, ["login", "--authorize-only", "--agent-name", "codex"])
            value = _object(result)
            if result.returncode or value.get("authorization_pending") is not True:
                raise CloudAuthorizationError("飞牛未确认等待网页授权，未重新生成链接", 502, "authorization_failed")
            url = _valid_url(value.get("authorization_url"), "fnos", session.config)
            self._waiting(session, "awaiting_code", url, "请在飞牛网页完成授权，再粘贴页面给出的一次性授权码")

    def _waiting(self, session, state, url, message):
        with self._lock:
            self._expire(session)
            if session.stop.is_set():
                raise _Cancelled()
            session.state, session.url, session.message = state, url, message

    def _baidu_login(self, session, *, confirmed):
        result = self._call(session, ["login", *(["--auth-confirmed"] if confirmed else [])], baidu=True)
        data = _baidu_login_data(result)
        state = data.get("status")
        if state == "authenticated":
            if not self._baidu_status(session):
                raise CloudAuthorizationError("百度尚未确认已保存有效授权", 502, "authorization_failed")
            self._success(session)
        elif state == "authorization_required":
            url = _valid_url(data.get("auth_url"), "bdpan")
            if not confirmed and url != session.url:
                raise CloudAuthorizationError("百度授权入口已变化，请重新确认本次授权", 409, "new_consent_required")
            self._waiting(session, "awaiting_browser", url, "请在百度官方网页完成授权，再点击“检查一次”；无需粘贴授权码")
        elif state == "confirmation_required":
            raise CloudAuthorizationError("百度要求重新确认授权说明，请重新发起；未自动同意", 409, "new_consent_required")
        elif state == "upgrade_required":
            raise CloudAuthorizationError("官方授权流程要求升级 CLI，请由管理员确认升级", 409, "upgrade_required")
        else:
            raise CloudAuthorizationError("百度授权状态无法确认；未自动重新申请链接", 502, "status_unknown")

    def _check_baidu(self, session):
        if self._baidu_status(session):
            self._success(session)
        else:
            # whoami is read-only and does NOT claim a pending authorization.
            # This one bounded request claims the existing key; without a new
            # auth-confirmed flag it cannot silently accept renewed consent.
            self._baidu_login(session, confirmed=False)

    def _exchange(self, session, code):
        try:
            result = self._call(session, ["login", "--code", code])
        finally:
            code = None
        value = _object(result)
        if (result.returncode or value.get("token_persisted") is not True
                or value.get("refresh_token_persisted") is not True):
            raise CloudAuthorizationError("未确认一次性授权码兑换并保存成功；请先检查账号状态，不要重复提交此码", 502, "exchange_unconfirmed")
        if not self._fnos_status(session):
            raise CloudAuthorizationError("授权可能已保存，但飞牛连接尚未核验；请检查账号状态", 502, "status_unknown")
        self._success(session)

    def _success(self, session, existing=False):
        with self._lock:
            self._expire(session)
            if session.stop.is_set():
                raise _Cancelled()
            session.state, session.url = "succeeded", None
            session.message = "已有有效授权，无需重复登录" if existing else "授权已保存并通过连接检查"
            notify = not session.notified
            session.notified = True
        # Do not hold the manager lock while the caller invalidates its cache.
        if notify and self.on_success:
            self.on_success(session.channel)
