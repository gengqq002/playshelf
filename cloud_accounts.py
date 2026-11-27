"""Read-only cloud account checks with a deliberately small public projection.

The CLI owns login and token refresh. This module never reads its credential
files, starts authorization, signs out, or returns the CLI's raw response.
"""
from copy import deepcopy
from datetime import datetime, timezone
import threading
import time
import unicodedata


NAS_NOTE = "当前下载通道未接入 NAS 会员专用 SDK，无法检测或确认该权益。"


def _data(value, *, require_code=False):
    if not isinstance(value, dict):
        raise ValueError("Invalid response")
    if require_code and (type(value.get("code")) is not int or value["code"] != 0):
        raise ValueError("Missing successful result")
    for obj in (value, value.get("data")):
        if not isinstance(obj, dict):
            continue
        if obj.get("error") or obj.get("ok") is False or obj.get("success") is False:
            raise ValueError("Unsuccessful response")
        if "code" in obj and (type(obj["code"]) is not int or obj["code"] != 0):
            raise ValueError("Unsuccessful result code")
        if obj.get("errno") not in (None, 0):
            raise ValueError("Unsuccessful business result")
    data = value.get("data", value)
    if not isinstance(data, dict):
        raise ValueError("Invalid data")
    return data


def _text(value, maximum=160):
    if not isinstance(value, str) or len(value) > maximum:
        return None
    value = value.strip()
    if not value or any(unicodedata.category(char).startswith("C") for char in value):
        return None
    return value


def _expiry(value):
    if value in (None, ""):
        return None
    if not isinstance(value, str) or len(value) > 80:
        raise ValueError("Invalid expiry")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise ValueError("Invalid expiry") from None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("Expiry requires a timezone")
    return parsed


def _remaining(expires, now):
    if expires is None:
        return None
    seconds = max(0, int((expires - now).total_seconds()))
    if seconds == 0:
        return "已到期"
    days, remainder = divmod(seconds, 86400)
    hours, remainder = divmod(remainder, 3600)
    if days:
        return f"{days} 天 {hours} 小时"
    if hours:
        return f"{hours} 小时 {remainder // 60} 分钟"
    return f"{max(1, remainder // 60)} 分钟"


def inspect_whoami(value, now=None):
    """Project only documented identity/auth fields; malformed means unknown."""
    now = now or datetime.now(timezone.utc)
    data = _data(value)
    authenticated, valid = data.get("authenticated"), data.get("has_valid_token")
    if type(authenticated) is not bool or type(valid) is not bool:
        raise ValueError("Authentication flags must be booleans")
    expires = _expiry(data.get("expires_at"))
    expired = expires is not None and expires <= now
    if authenticated and valid and not expired:
        state = "valid"
    elif not valid and expired:
        state = "expired"
    elif not valid:
        state = "not_authorized"
    else:
        state = "unknown"  # Contradictory flags or expiry, not proof of expiry.

    entitlement = "known" if data.get("entitlement_status") == "known" else "unknown"
    svip = data.get("is_svip") if type(data.get("is_svip")) is bool else None
    membership = {"label": "会员类型未知", "is_svip": None,
                  "entitlement_status": entitlement, "nas_supported": None, "nas_note": NAS_NOTE}
    v2_vip = data.get("vip_type") if data.get("vip_version") == "v2" else None
    contradictory_membership = (type(v2_vip) is int and v2_vip in (0, 1, 2)
                                and svip is not None and svip != (v2_vip == 2))
    if contradictory_membership:
        membership["entitlement_status"] = "unknown"
    elif entitlement == "known":
        membership["is_svip"] = svip
        if svip is True:
            membership["label"] = "超级会员（SVIP）"
        elif data.get("vip_version") == "v2" and type(data.get("vip_type")) is int:
            vip = data["vip_type"]
            if vip in (0, 1, 2) and not (vip == 2 and svip is False):
                membership["label"] = {0: "普通用户", 1: "会员（VIP）", 2: "超级会员（SVIP）"}[vip]
                membership["is_svip"] = vip == 2
    return {"username": _text(data.get("username")), "auth_state": state,
            "authenticated": True if state == "valid" else None if state == "unknown" else False,
            "expires_at": expires.isoformat(timespec="seconds") if expires else None,
            "token_expires_in": _remaining(expires, now), "membership": membership}


def inspect_quota(value):
    data = _data(value, require_code=True)
    result = {}
    for key in ("total_bytes", "used_bytes", "free_bytes"):
        size = data.get(key)
        if type(size) is not int or not 0 <= size <= 2**63 - 1:
            raise ValueError("Invalid quota")
        result[key] = size
    # A capacity entitlement can expire while existing stored data remains.
    # Over-quota usage is not evidence that authorization or the query failed.
    if result["free_bytes"] > result["total_bytes"]:
        raise ValueError("Inconsistent quota")
    return result


class CloudAccounts:
    """A separate single-flight lock never holds the job or device status locks."""
    def __init__(self, client, *, monotonic=time.monotonic, now=None, ttl=60, minimum_interval=5):
        self.client = client
        self.monotonic = monotonic
        self.now = now or (lambda: datetime.now(timezone.utc))
        self.ttl = ttl
        self.minimum_interval = minimum_interval
        self._lock = threading.Lock()
        self._checked = None
        self._report = None

    def list_accounts(self):
        return {"items": [self.check()]}

    def check(self, *, force=False):
        # Concurrent callers share the completed check. Only this account API
        # waits on the lock; transfer progress and other jobs remain independent.
        with self._lock:
            age = self.monotonic() - self._checked if self._checked is not None else None
            interval = self.minimum_interval if force else self.ttl
            if self._report is not None and age is not None and age < interval:
                return {**deepcopy(self._report), "cached": True}
            report = self._read()
            report["checked_at"] = self.now().isoformat(timespec="seconds")
            self._checked = self.monotonic()
            self._report = report
            return {**deepcopy(report), "cached": False}

    def _read(self):
        report = {"id": "baidu", "name": "百度网盘", "username": None,
                  "auth_state": "unknown", "authenticated": None, "checked_at": None,
                  "expires_at": None, "token_expires_in": None, "remote_state": "not_checked",
                  "membership": {"label": "会员类型未知", "is_svip": None,
                                 "entitlement_status": "unknown", "nas_supported": None, "nas_note": NAS_NOTE},
                  "quota": None, "error": None, "client": {"name": "bdpan", "expected_version": "3.9.0"}}
        try:
            report.update(inspect_whoami(self.client.call(["whoami"], timeout=12), self.now()))
        except Exception:
            # Do not echo exceptions: upstream messages may contain credentials,
            # URLs or unsupported private fields, even after generic redaction.
            report["error"] = "无法检测百度授权状态，请检查网络或官方 CLI 后重试；本次不能判断授权是否过期。"
            return report
        if report["auth_state"] == "unknown":
            report["error"] = "授权信息不一致，本次不能确认有效性；请稍后重新检测。"
        if report["auth_state"] != "valid":
            return report
        try:
            report["quota"] = inspect_quota(self.client.call(["quota"], timeout=12))
            report["remote_state"] = "ok"
        except Exception:
            report["remote_state"] = "failed"
            report["error"] = "CLI 凭据显示可用，但百度网盘服务端检测失败；请稍后重试，不能据此判断授权过期。"
        return report
