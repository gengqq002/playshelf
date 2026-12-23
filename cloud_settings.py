"""Public cloud-provider preferences, separate from CLI-owned credentials.

This module performs no network calls and never opens credential files. The
caller serializes account changes against active jobs and pending authorization
sessions, and checks a channel's readiness before selecting it as the default.
"""
from copy import deepcopy
import os
from pathlib import Path
import re
import threading
from urllib.parse import urlsplit

from fnos_download import FnosConfig, FnosError, _identifier, _nas_path


class CloudSettingsError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


PROVIDERS = (
    {"id": "baidu", "name": "百度网盘", "channels": [
        {"id": "bdpan", "name": "百度官方 CLI", "supported": True,
         "note": "使用部署者授权的百度账号，由 NAS 下载。"},
        {"id": "fnos", "name": "飞牛百度客户端", "supported": True,
         "note": "用飞牛绑定的百度账号下载已有文件，或将分享保存到 /我的资源 后下载。"},
        {"id": "windows", "name": "Windows 客户端", "supported": False,
         "note": "待接入：尚无可用的客户端下载控制连接器。"}]},
    {"id": "quark", "name": "夸克网盘", "channels": [
        {"id": "quark_cli", "name": "夸克官方 CLI", "supported": False,
         "note": "待接入：官方 CLI 已发布，尚未完成本商店授权与下载适配。"},
        {"id": "fnos", "name": "飞牛客户端", "supported": False,
         "note": "待支持：当前飞牛 CLI 没有夸克网盘专用模块。"},
        {"id": "windows", "name": "Windows 客户端", "supported": False,
         "note": "待接入：尚无可用的客户端下载控制连接器。"}]},
    {"id": "115", "name": "115 网盘", "channels": [
        {"id": "115_api", "name": "115 官方开放平台", "supported": False,
         "note": "待接入：需通过开放平台应用审核并完成下载适配。"},
        {"id": "fnos", "name": "飞牛客户端", "supported": False,
         "note": "待支持：当前飞牛 CLI 没有 115 网盘专用模块。"},
        {"id": "windows", "name": "Windows 客户端", "supported": False,
         "note": "待接入：尚无可用的客户端下载控制连接器。"}]},
)

_FIELDS = {"address", "remote_root", "mapping_id", "expected_uk"}


def _string(value, label, maximum=1024):
    if (not isinstance(value, str) or len(value) > maximum or value != value.strip()
            or any(ord(char) < 32 or ord(char) == 127 for char in value)):
        raise CloudSettingsError(f"{label}无效")
    return value


def parse_address(value):
    """Return the canonical origin and explicit connection values, or empty."""
    value = _string(value, "飞牛地址")
    if not value:
        return "", None
    try:
        parsed = urlsplit(value)
        if (parsed.scheme not in {"http", "https"} or not parsed.hostname
                or parsed.username is not None or parsed.password is not None
                or parsed.path not in {"", "/"} or "?" in value or "#" in value
                or parsed.netloc.endswith(":")):
            raise ValueError()
        port = parsed.port if parsed.port is not None else (443 if parsed.scheme == "https" else 80)
        # Do not pass a configurable executable or credential path into Web
        # validation. Those remain deployment-only settings.
        config = FnosConfig(host=parsed.hostname, port=port, scheme=parsed.scheme,
                            allow_insecure_http=parsed.scheme == "http")
    except (ValueError, FnosError):
        raise CloudSettingsError("飞牛地址应为 http(s)://主机:端口，不能包含账号、路径或查询参数") from None
    host = f"[{config.host}]" if ":" in config.host else config.host
    return f"{config.scheme}://{host}:{config.port}", config


class CloudSettings:
    def __init__(self, db, root, data_dir, *, env=None):
        self.db = db
        self.root, self.data_dir = Path(root), Path(data_dir)
        self.env = dict(os.environ if env is None else env)
        self._lock = threading.RLock()

    def _initial(self):
        host = self.env.get("FNOS_HOST", "")
        address = ""
        if host:
            host = f"[{host}]" if ":" in host and not host.startswith("[") else host
            address, _ = parse_address(f"{self.env.get('FNOS_SCHEME', 'http')}://{host}:{self.env.get('FNOS_PORT', '5666')}")
        return self._validate({"address": address,
                               "remote_root": self.env.get("FNOS_REMOTE_ROOT", ""),
                               "mapping_id": self.env.get("FNOS_MAPPING_ID", ""),
                               "expected_uk": self.env.get("FNOS_BAIDU_UK", "")})

    @staticmethod
    def _validate(value):
        if not isinstance(value, dict) or set(value) - _FIELDS:
            raise CloudSettingsError("包含不支持的飞牛设置字段")
        result = {key: _string(value.get(key, ""), "飞牛设置") for key in _FIELDS}
        result["address"], _ = parse_address(result["address"])
        try:
            if result["remote_root"]:
                result["remote_root"] = str(_nas_path(result["remote_root"]))
            if result["expected_uk"]:
                result["expected_uk"] = _identifier(result["expected_uk"], "百度账号标识")
        except FnosError as exc:
            raise CloudSettingsError(str(exc)) from None
        if result["mapping_id"] and not re.fullmatch(r"[0-9a-f]{32}", result["mapping_id"]):
            raise CloudSettingsError("共享目录标识必须是 32 位小写十六进制字符")
        return result

    def _read(self):
        stored = self.db.setting("cloud_fnos")
        return self._initial() if stored is None else self._validate(stored)

    def config(self):
        with self._lock:
            providers = deepcopy(PROVIDERS)
            default = self.db.setting("download_backend", "bdpan")
            for provider in providers:
                provider["default_channel"] = (default if default in {"bdpan", "fnos"} else None) if provider["id"] == "baidu" else None
            return {"providers": list(providers), "fnos": self._read()}

    def fnos_env(self):
        """Internal-only environment; never send this dictionary to browsers."""
        with self._lock:
            value = self._read()
            _, connection = parse_address(value["address"])
            environment = dict(self.env)
            environment.update(FNOS_HOST=connection.host if connection else "",
                               FNOS_PORT=str(connection.port) if connection else "5666",
                               FNOS_SCHEME=connection.scheme if connection else "http",
                               FNOS_REMOTE_ROOT=value["remote_root"],
                               FNOS_MAPPING_ID=value["mapping_id"],
                               FNOS_BAIDU_UK=value["expected_uk"])
            # Existing deployment-only HTTP consent is preserved until the
            # administrator explicitly saves this origin through the Web form.
            if self.db.setting("cloud_fnos") is not None:
                environment["FNOS_ALLOW_HTTP"] = "1" if connection and connection.scheme == "http" else "0"
            return environment

    def prepare_fnos(self, data):
        """Validate a prospective connection without persisting any fields."""
        if not isinstance(data, dict) or set(data) - _FIELDS:
            raise CloudSettingsError("包含不支持的飞牛设置字段")
        with self._lock:
            old = self._read()
            value = self._validate({**old, **data})
            if value["expected_uk"] != old["expected_uk"]:
                raise CloudSettingsError("百度账号由连接检测后绑定，不能手动修改账号标识")
            if value["address"] != old["address"]:
                value["expected_uk"] = ""
            return deepcopy(value)

    def update_fnos(self, data):
        with self._lock:
            value = self.prepare_fnos(data)
            self.db.set_setting("cloud_fnos", value)
            return deepcopy(value)

    def set_account_uk(self, uk):
        """The caller must obtain uk from a successful live account check."""
        try:
            uk = _identifier(uk, "百度账号标识")
        except FnosError as exc:
            raise CloudSettingsError(str(exc)) from None
        with self._lock:
            value = self._read()
            if not value["address"]:
                raise CloudSettingsError("请先配置飞牛地址", 409)
            value["expected_uk"] = uk
            self.db.set_setting("cloud_fnos", value)
            return deepcopy(value)

    @staticmethod
    def validate_default(provider, channel):
        if not isinstance(provider, str) or provider not in {item["id"] for item in PROVIDERS}:
            raise CloudSettingsError("不支持的网盘类型")
        if provider != "baidu" or not isinstance(channel, str) or channel not in {"bdpan", "fnos"}:
            raise CloudSettingsError("此网盘下载方式尚未接入，不能设为默认", 409)
        return channel

    def set_default(self, provider, channel):
        channel = self.validate_default(provider, channel)
        with self._lock:
            self.db.set_setting("download_backend", channel)
            return self.config()
