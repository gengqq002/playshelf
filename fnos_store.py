"""Optional fnOS connection, account projection and verified shared staging."""
from datetime import datetime, timezone
from pathlib import Path
import os
import re
import stat
import threading
import time

from fnos_download import FnosClient, FnosConfig, FnosError, FnosMapping


class FnosStore:
    def __init__(self, root, data_dir, *, env=None, client=None):
        env = os.environ if env is None else env
        self.root = Path(root) / ".fnos-staging"
        self.remote_root = env.get("FNOS_REMOTE_ROOT", "")
        self.marker = env.get("FNOS_MAPPING_ID", "")
        self.expected_uk = env.get("FNOS_BAIDU_UK", "")
        self.host = env.get("FNOS_HOST", "")
        self.configured = bool(self.host)
        self.client = client
        self.error = None
        if self.host and self.client is None:
            try:
                config = FnosConfig(host=self.host, port=int(env.get("FNOS_PORT", "5666")),
                    scheme=env.get("FNOS_SCHEME", "http"),
                    allow_insecure_http=env.get("FNOS_ALLOW_HTTP", "0") == "1",
                    profile=env.get("FNOS_PROFILE", ""),
                    command=env.get("FNOS_BIN", "/opt/fnos-cli/fnos-cli"),
                    auth_dir=env.get("FNOS_CONFIG_DIR", str(Path(data_dir) / "fnos-auth")))
                self.client = FnosClient(config)
            except (ValueError, FnosError):
                self.host = None
                self.error = "飞牛连接配置无效，请检查 NAS 环境变量"
        self._lock = threading.Lock()
        self._cached, self._at = None, 0

    def mapping(self):
        if not self.client or not self.remote_root or not re.fullmatch(r"[0-9a-f]{32}", self.marker):
            raise FnosError("飞牛共享目录尚未完成映射验证", 409, "mapping_unverified")
        mapping = FnosMapping(self.root, self.remote_root, allowed_remote_root=self.remote_root)
        marker = self.root / (".playshelf-map-" + self.marker)
        try:
            info = marker.lstat()
        except OSError:
            raise FnosError("共享目录标记不存在", 409, "mapping_unverified") from None
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size != 32
                or marker.read_bytes() != self.marker.encode()):
            raise FnosError("共享目录标记不存在或已变化", 409, "mapping_unverified")
        return mapping

    def verify_mapping(self):
        mapping = self.mapping()
        entries = self.client.file_ls(str(mapping.remote_root))
        if not isinstance(entries, list) or not any(
                isinstance(item, dict) and item.get("name") == ".playshelf-map-" + self.marker
                and type(item.get("dir", 0)) is int and item.get("dir", 0) == 0
                and type(item.get("size")) is int and item["size"] == 32 for item in entries):
            raise FnosError("飞牛共享挂载不可用，已阻止下载到本地磁盘", 409, "mapping_unverified")
        return mapping

    def require_available(self):
        status = self.check(force=True)
        if status["auth_state"] != "valid" or not status["verified_mapping"]:
            raise FnosError(status.get("error") or "飞牛连接或共享映射尚未就绪", 409, "unavailable")
        return self.mapping()

    def check(self, force=False):
        with self._lock:
            if self._cached is not None and not force and time.monotonic() - self._at < 60:
                return dict(self._cached)
            out = {"id": "fnos", "configured": self.configured, "auth_state": "not_checked",
                   "username": None, "nas_member": None, "membership_label": None,
                   "checked_at": None, "error": self.error, "host": self.host or None,
                   "remote_root": self.remote_root or None, "verified_mapping": False}
            if self.client:
                try:
                    status = self.client.status()
                    if not isinstance(status, dict) or type(status.get("authorized")) is not bool:
                        raise FnosError("飞牛授权响应无效", 502, "invalid_response")
                    out["auth_state"] = "valid" if status["authorized"] else "not_authorized"
                    # Unauthorized replies can still carry cached user/member
                    # fields; they do not establish current account rights.
                    user = (status.get("baiduUser") or {}) if status["authorized"] else {}
                    app = (status.get("appUser") or {}) if status["authorized"] else {}
                    if not isinstance(user, dict) or not isinstance(app, dict):
                        out["auth_state"] = "unknown"
                        raise FnosError("飞牛账号响应无效", 502, "invalid_response")
                    for account in (app, user):
                        for key in ("errno", "code"):
                            if key not in account:
                                continue
                            error_code = account[key]
                            if type(error_code) is not int or error_code != 0:
                                out["auth_state"] = "unknown"
                                raise FnosError("飞牛百度授权检测未通过，请检查应用授权", 502,
                                                "authorization" if type(error_code) is int and error_code in {-6, 401, 2000} else "invalid_response")
                    name = user.get("netdisk_name") or user.get("baidu_name")
                    if isinstance(name, str):
                        out["username"] = name[:160]
                    member = (status.get("iot") or {}).get("is_iot_svip") if status["authorized"] else None
                    if type(member) is int and member in (0, 1):
                        out["nas_member"] = member == 1
                    out["membership_label"] = ("NAS 会员已开通" if out["nas_member"] is True else
                                                "NAS 会员未开通" if out["nas_member"] is False else "NAS 会员状态未知")
                    if status["authorized"]:
                        if (not self.expected_uk or str(app.get("uk")) != self.expected_uk
                                or str(user.get("uk")) != self.expected_uk or user.get("errno", 0) != 0):
                            raise FnosError("飞牛百度账号与已绑定账号不一致，请重新确认账号", 409, "account_mismatch")
                        self.verify_mapping()
                        out["verified_mapping"] = True
                except FnosError as exc:
                    out["error"] = str(exc)
                    if exc.code == "authorization":
                        out["auth_state"] = "not_authorized"
                    elif out["auth_state"] == "not_checked":
                        out["auth_state"] = "unknown"
                except (OSError, ValueError, TypeError, AttributeError):
                    out["auth_state"] = "unknown"
                    out["error"] = "飞牛连接检测未完成，请稍后重试"
                out["checked_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            self._cached, self._at = out, time.monotonic()
            return dict(out)
