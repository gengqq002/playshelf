"""Recognize resource addresses without fetching them or resolving DNS."""
import ipaddress
import re
import unicodedata
from urllib.parse import parse_qs, unquote, urlsplit, urlunsplit


TEXT_URL = re.compile(r"""(?:https?://|magnet:\?)[^\s"'<>\\，。；【】（）]+""", re.I)
PASSWORD_RE = re.compile(r"(?:提取码|访问码|接收码|(?<!解压)(?<!压缩)密码)\s*[:：=]?\s*([A-Za-z0-9]{4})(?![A-Za-z0-9])", re.I)
_CLOUD = {"pan.baidu.com": "baidu", "pan.quark.cn": "quark",
          "115.com": "115", "115cdn.com": "115", "anxia.com": "115"}
_FILE = re.compile(r"\.(?:pkg|fpkg|zip|rar|7z|r\d{2}|z\d{2}|(?:7z|zip)\.\d{3,})$", re.I)
_INFOHASH = re.compile(r"urn:(?:btih:(?:[0-9a-f]{40}|[a-z2-7]{32})|btmh:1220[0-9a-f]{64})", re.I)


def text_urls(text):
    """Yield literal URL text and its span for pairing the neighboring extraction code."""
    for match in TEXT_URL.finditer(text):
        value = match[0].rstrip(".,;)]}")
        if value:
            yield value, match.start(), match.start() + len(value)


def _public_host(host):
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        labels = host.split(".")
        # Numeric DNS forms can be interpreted as IPv4 addresses by browsers.
        return (len(labels) > 1 and len(host) <= 253 and not re.fullmatch(r"(?:\d+|0x[0-9a-f]*)", labels[-1])
                and not host.endswith((".local", ".localhost", ".internal", ".lan", ".home", ".invalid"))
                and all(re.fullmatch(r"[a-z0-9](?:[-a-z0-9]{0,61}[a-z0-9])?", label) for label in labels))
    return address.is_global and not address.is_multicast and not address.is_reserved


def linked_filename(url):
    parsed = urlsplit(url)
    name = unquote(parsed.path.rsplit("/", 1)[-1])
    if _FILE.search(name) or name.lower().endswith(".torrent"):
        return name
    params = parse_qs(parsed.query, max_num_fields=128)
    for key in ("filename", "file", "name"):
        names = params.get(key, [])
        if len(names) == 1 and "/" not in names[0] and "\\" not in names[0]:
            if _FILE.search(names[0]) or names[0].lower().endswith(".torrent"):
                return names[0]
    return ""


def download_anchor(text, attrs):
    """Only explicit download controls can mark a URL with no recognizable filename."""
    return ("download" in attrs or bool(re.search(r"立即下载|点击下载|下载(?:资源|文件|游戏)|直链下载|下载直链", text))
            or text.strip().lower() in {"下载", "直链", "download", "download file"})


def resource_link(value, context="", *, password=None, allow_direct=False):
    """Return the catalog fields for a supported link. Preserve signed URLs and magnet trackers."""
    if not isinstance(value, str) or not 1 <= len(value) <= 8192:
        return None
    value = value.strip()
    if (not value or "\\" in value or any(unicodedata.category(c) in {"Cc", "Cf"} for c in value)
            or (password is not None and (not isinstance(password, str)
                or (password and not re.fullmatch(r"[A-Za-z0-9]{4}", password))))):
        return None
    try:
        parsed = urlsplit(value)
        if parsed.scheme == "magnet":
            if parsed.netloc or parsed.path or parsed.fragment or password or any(c.isspace() for c in value):
                return None
            hashes = parse_qs(parsed.query, keep_blank_values=True, max_num_fields=128).get("xt", [])
            if not hashes or not all(_INFOHASH.fullmatch(x) for x in hashes):
                return None
            return {"share_url": "magnet:?" + parsed.query, "share_pwd": "", "provider": "magnet"}
        host = (parsed.hostname or "").encode("idna").decode("ascii").lower()
        if (parsed.scheme not in {"http", "https"} or parsed.username is not None or parsed.password is not None
                or parsed.port not in (None, 443 if parsed.scheme == "https" else 80)
                or not _public_host(host)):
            return None
        if host in _CLOUD:
            if not re.fullmatch(r"/s/[A-Za-z0-9_-]{5,100}/?", parsed.path):
                return None
            params = parse_qs(parsed.query, max_num_fields=40)
            codes = [code for key in ("pwd", "password", "passcode") for code in params.get(key, [])]
            if len(codes) > 1 or (codes and not re.fullmatch(r"[A-Za-z0-9]{4}", codes[0])):
                return None
            code = password or (codes[0] if codes else "")
            if not code and context:
                candidates = set(PASSWORD_RE.findall(context))
                code = next(iter(candidates)) if len(candidates) == 1 else ""
            return {"share_url": "https://" + host + parsed.path.rstrip("/"), "share_pwd": code, "provider": _CLOUD[host]}
        name = linked_filename(value)
        final_segment = unquote(parsed.path.rstrip("/").rsplit("/", 1)[-1])
        opaque = (allow_direct and bool(final_segment or parsed.query)
                  and ("." not in final_segment or re.search(r"\.(?:php|aspx?|cgi|jsp|ashx|do)$", final_segment, re.I)))
        if (not name and not opaque) or password:
            return None
        provider = "torrent" if name.lower().endswith(".torrent") else "direct"
        netloc = "[" + host + "]" if ":" in host else host
        if parsed.port is not None:
            netloc += ":" + str(parsed.port)
        return {"share_url": urlunsplit((parsed.scheme, netloc, parsed.path, parsed.query, parsed.fragment)),
                "share_pwd": "", "provider": provider}
    except (ValueError, UnicodeError):
        return None
