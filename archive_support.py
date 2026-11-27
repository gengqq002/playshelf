"""Archive grouping and bounded, stdout-only extraction of one PKG/FPKG.

The caller owns network/download state and supplies a complete sibling listing.
7-Zip never receives an output directory: only a selected regular archive member
is streamed into an exclusively-created, caller-selected file. No archive path
is ever joined to a filesystem destination. Passwords are sent through stdin.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path, PurePosixPath
import queue
import re
import shutil
import signal
import stat
import subprocess
import threading
import time
import unicodedata


class ArchiveError(Exception):
    def __init__(self, message, status=400, code=None):
        super().__init__(message)
        self.status = status
        self.code = code


class ArchiveCancelled(Exception):
    pass


MAX_PARTS = 1024
MAX_ENTRIES = 10000
MAX_PACKAGE_BYTES = 2 * 1024**4
MAX_LIST_BYTES = 16 * 1024**2


class _ArchiveTestProgress:
    """Read native 7-Zip progress records, including split console updates."""
    pattern = re.compile(rb"(?:^|[\r\n\b]) *([0-9]{1,3})%(?=[ \t\r\n\b]|$)")

    def __init__(self, callback):
        self.callback = callback
        self.pending = b""
        self.last = -1

    def feed(self, data):
        combined = self.pending + data
        for match in self.pattern.finditer(combined):
            percent = int(match.group(1))
            if self.last < percent <= 100:
                self.last = percent
                if self.callback:
                    self.callback({"percent": percent, "bytes": None, "total_bytes": None})
        # Keep partial updates bounded; a truncated filename must not become
        # a new record merely because it happens to start with digits.
        self.pending = combined if len(combined) <= 512 else b"x" + combined[-512:]


def _filename(name):
    if (not isinstance(name, str) or not name or len(name.encode("utf-8")) > 220
            or name.startswith(".") or name.endswith((".", " "))
            or any(c in name for c in '/\\<>:"|?*')
            or any(unicodedata.category(c) in {"Cc", "Cf"} for c in name)):
        raise ArchiveError("压缩文件名称无效", code="unsafe_name")
    if re.fullmatch(r"(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])", name.split(".", 1)[0], re.I):
        raise ArchiveError("压缩文件名称为保留名称", code="unsafe_name")
    return name


def archive_kind(name):
    """Return the recognized naming family, or None for an unrelated file."""
    try:
        _filename(name)
    except ArchiveError:
        return None
    if match := re.fullmatch(r"(.+)\.part(\d{1,6})\.rar", name, re.I):
        return {"family": "rar-parts", "base": match[1], "part": int(match[2]), "format": "rar"}
    if match := re.fullmatch(r"(.+)\.(7z|zip)\.(\d{3,6})", name, re.I):
        return {"family": match[2].lower() + "-parts", "base": match[1], "part": int(match[3]), "format": match[2].lower()}
    if match := re.fullmatch(r"(.+)\.r(\d{2})", name, re.I):
        return {"family": "rar-old", "base": match[1], "part": int(match[2]) + 1, "format": "rar"}
    if match := re.fullmatch(r"(.+)\.z(\d{2})", name, re.I):
        return {"family": "zip-spanned", "base": match[1], "part": int(match[2]), "format": "zip"}
    if match := re.fullmatch(r"(.+)\.(rar|zip|7z)", name, re.I):
        return {"family": "single", "base": match[1], "part": 0, "format": match[2].lower()}
    return None


def archive_groups(items):
    """Group all files of a directory, without claiming the final volume exists.

    complete means no *observable naming gaps*. Actual archive structure and
    CRC must still pass inspect/extract; missing last volumes are not inferable
    from filenames. Ambiguous numbering/case and excessive groups fail closed.
    """
    if not isinstance(items, list) or len(items) > 100000:
        raise ArchiveError("网盘文件列表超出允许范围")
    recognized = []
    for item in items:
        if not isinstance(item, dict) or item.get("is_dir"):
            continue
        info = archive_kind(item.get("name"))
        if not info:
            continue
        path = item.get("path", "")
        if (not isinstance(path, str) or not path.startswith("/") or "\\" in path
                or any(p in {".", "..", ""} for p in path.split("/")[1:])
                or PurePosixPath(path).name != item["name"]):
            continue
        directory = str(PurePosixPath(path).parent)
        recognized.append((directory, info, dict(item)))
    families = {(d, i["base"].casefold(), i["family"]) for d, i, _ in recognized}
    grouped = {}
    for directory, info, item in recognized:
        family = info["family"]
        if family == "single":
            other = "rar-old" if info["format"] == "rar" else "zip-spanned" if info["format"] == "zip" else None
            if other and (directory, info["base"].casefold(), other) in families:
                family = other
        key = (directory, family, info["base"].casefold(), info["format"])
        grouped.setdefault(key, []).append((info["part"], item))
    output = []
    for key, parts in grouped.items():
        directory, family, base, fmt = key
        parts.sort(key=lambda value: (value[0], value[1]["name"]))
        numbers = [n for n, _ in parts]
        names = [item["name"] for _, item in parts]
        ambiguous = len(numbers) != len(set(numbers)) or len({n.casefold() for n in names}) != len(names)
        # Mixed case prefixes and part number widths can make the native next-
        # volume resolver pick a different file on case-sensitive filesystems.
        if family != "single":
            bases = [archive_kind(name)["base"] for name in names]
            ambiguous |= len(set(bases)) != 1
            digits = [re.search(r"(\d+)(?:\.rar)?$", name, re.I)[1] for name in names
                      if re.search(r"(\d+)(?:\.rar)?$", name, re.I)]
            if family in {"rar-parts", "7z-parts", "zip-parts"}:
                width = min(map(len, digits))
                ambiguous |= any(value != str(int(value)).zfill(width) for value in digits)
        too_many = len(parts) > MAX_PARTS or max(numbers) > MAX_PARTS
        first = 1 if family in {"rar-parts", "7z-parts", "zip-parts", "zip-spanned"} else 0
        observed = set(numbers)
        expected = set(range(first, max(numbers) + 1)) if not too_many else set()
        if family == "zip-spanned":
            expected.add(0)  # final .zip carries the central directory
        missing = sorted(expected - observed)
        invalid_number = first == 1 and 0 in observed and family != "zip-spanned"
        entry_number = 0 if family in {"single", "rar-old", "zip-spanned"} else 1
        entry = next((item for n, item in parts if n == entry_number), None)
        valid_sizes = all(isinstance(item.get("size"), int) and not isinstance(item["size"], bool)
                          and 0 < item["size"] <= MAX_PACKAGE_BYTES for _, item in parts)
        warnings = []
        if ambiguous:
            warnings.append("分卷名称存在重复编号、大小写或补零歧义，请整理后重试")
        if too_many:
            warnings.append("分卷数量或编号超过安全上限")
        if missing or not entry or invalid_number:
            warnings.append("缺少首卷或中间分卷，请等待分享文件上传完整")
        if not valid_sizes:
            warnings.append("部分分卷大小无效")
        complete = bool(entry and not (ambiguous or too_many or missing or invalid_number) and valid_sizes)
        if family != "single":
            warnings.append("末卷是否齐全将在读取压缩包和解压校验时确认")
        identity = hashlib.sha256("\0".join(key).encode()).hexdigest()[:32]
        output.append({"id": identity, "name": entry["name"] if entry else names[0],
                       "format": fmt, "family": family, "entry_name": entry["name"] if entry else "",
                       "members": [item for _, item in parts], "part_count": len(parts),
                       "total_bytes": sum(item["size"] for _, item in parts) if valid_sizes else 0,
                       "missing_parts": missing, "complete": complete, "warnings": warnings})
    return sorted(output, key=lambda group: group["name"].casefold())


def _member_path(value):
    if not isinstance(value, str) or len(value.encode("utf-8")) > 4096:
        raise ArchiveError("压缩包内路径过长", code="unsafe_entry")
    normalized = value.replace("\\", "/")
    if not normalized or normalized.startswith(("/", "@")) or normalized.endswith("/"):
        raise ArchiveError("压缩包内含无效路径", code="unsafe_entry")
    parts = normalized.split("/")
    if len(parts) > 32:
        raise ArchiveError("压缩包内目录层级过深", code="unsafe_entry")
    for part in parts:
        if part in {".", ".."}:
            raise ArchiveError("压缩包内含路径跳转", code="unsafe_entry")
        # Harmless hidden metadata files may be present; their paths never
        # become output destinations. Apply the remaining filename checks.
        _filename(part.lstrip(".") if part.startswith(".") else part)
    return normalized


def _cancelled(cancel):
    return bool(cancel and (cancel.is_set() if hasattr(cancel, "is_set") else cancel()))


class ArchiveExtractor:
    def __init__(self, command=None, *, max_package_bytes=MAX_PACKAGE_BYTES, max_entries=MAX_ENTRIES,
                 inspect_timeout=180, extract_timeout=24 * 3600, reserve_bytes=256 * 1024**2):
        self.command = command or os.environ.get("STORE_7ZIP_BIN") or shutil.which("7zz") or shutil.which("7z")
        if not self.command and os.name == "nt" and Path(r"C:\Program Files\7-Zip\7z.exe").is_file():
            self.command = r"C:\Program Files\7-Zip\7z.exe"
        self.max_package_bytes = max_package_bytes
        self.max_entries = max_entries
        self.inspect_timeout = inspect_timeout
        self.extract_timeout = extract_timeout
        self.reserve_bytes = reserve_bytes

    def _arguments(self, command, entry_path, options):
        if not self.command:
            raise ArchiveError("NAS 未安装 7-Zip 解压工具", 503, "unavailable")
        entry = Path(entry_path)
        if entry.is_symlink() or not entry.is_file() or entry.stat().st_nlink != 1:
            raise ArchiveError("压缩包不是独立普通文件", 409, "unsafe_file")
        info = archive_kind(entry.name)
        if not info or info["family"] == "rar-old" or (info["family"] == "zip-spanned"):
            raise ArchiveError("请选择压缩包首卷", code="invalid_entry")
        if info["family"].endswith("-parts") and info["part"] != 1:
            raise ArchiveError("请选择压缩包首卷", code="invalid_entry")
        # Native multi-volume handlers discover siblings themselves. Validate
        # every named volume before handing them any filesystem path.
        siblings = []
        for sibling in entry.parent.iterdir():
            if len(siblings) > 10000:
                raise ArchiveError("压缩包目录文件过多", 413, "too_many_entries")
            if archive_kind(sibling.name):
                details = sibling.lstat()
                siblings.append({"name": sibling.name, "path": "/" + sibling.name,
                                 "size": details.st_size, "is_dir": stat.S_ISDIR(details.st_mode)})
        group = next((g for g in archive_groups(siblings) if any(m["name"] == entry.name for m in g["members"])), None)
        if not group or not group["complete"] or group["entry_name"] != entry.name:
            raise ArchiveError("压缩包分卷缺失或命名不一致", 422, "missing_volume")
        for member in group["members"]:
            details = (entry.parent / member["name"]).lstat()
            if not stat.S_ISREG(details.st_mode) or details.st_nlink != 1:
                raise ArchiveError("压缩分卷不是独立普通文件", 409, "unsafe_file")
        kind = info["format"]
        if kind == "rar":
            with entry.open("rb") as source:
                if source.read(8) == b"Rar!\x1a\x07\x01\x00":
                    kind = "rar5"
        if info["family"] in {"7z-parts", "zip-parts"}:
            kind += ".split"
        # Forced formats prevent a renamed disk image from invoking unrelated
        # archive handlers. -spd disables wildcard expansion of selected names.
        return [str(self.command), command, "-bd", "-bb0", "-sccUTF-8", "-scsUTF-8", "-spd", "-t" + kind,
                *options, "--", str(entry.resolve())]

    @staticmethod
    def _password(password):
        if (not isinstance(password, str) or len(password.encode("utf-8")) > 512
                or any(unicodedata.category(c) in {"Cc", "Cf"} for c in password)):
            raise ArchiveError("解压密码无效", code="invalid_password")
        return (password + "\n").encode("utf-8")

    @staticmethod
    def _kill(process):
        if process.poll() is not None:
            return
        try:
            if os.name == "posix":
                os.killpg(process.pid, signal.SIGKILL)
            else:
                process.kill()
        except ProcessLookupError:
            pass

    def _run(self, args, password, cancel, timeout, consume):
        secret = self._password(password)
        if _cancelled(cancel):
            raise ArchiveCancelled()
        try:
            process = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                       start_new_session=os.name == "posix", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0)
        except OSError:
            raise ArchiveError("无法启动 NAS 解压工具", 503, "unavailable") from None
        chunks = queue.Queue(maxsize=8)
        stopping = threading.Event()
        def pump(stream, channel):
            try:
                while not stopping.is_set():
                    # BufferedReader.read(size) can wait for a full buffer,
                    # hiding small progress records until the child exits.
                    data = getattr(stream, "read1", stream.read)(65536)
                    if not data:
                        break
                    while not stopping.is_set():
                        try:
                            chunks.put((channel, data), timeout=.1)
                            break
                        except queue.Full:
                            pass
            finally:
                while not stopping.is_set():
                    try:
                        chunks.put((channel, None), timeout=.1)
                        break
                    except queue.Full:
                        pass
        readers = [threading.Thread(target=pump, args=(process.stdout, "out"), daemon=True),
                   threading.Thread(target=pump, args=(process.stderr, "err"), daemon=True)]
        for thread in readers:
            thread.start()
        diagnostic = bytearray()
        deadline = time.monotonic() + timeout
        closed = set()
        try:
            try:
                process.stdin.write(secret)
                process.stdin.close()
            except (BrokenPipeError, OSError):
                pass
            while len(closed) < 2:
                if _cancelled(cancel):
                    raise ArchiveCancelled()
                if time.monotonic() > deadline:
                    raise ArchiveError("解压工具超时，文件已保留供重试", 504, "timeout")
                try:
                    channel, data = chunks.get(timeout=.1)
                except queue.Empty:
                    continue
                if data is None:
                    closed.add(channel)
                elif channel == "out":
                    consume(data)
                elif len(diagnostic) < 65536:
                    diagnostic.extend(data[:65536 - len(diagnostic)])
            while process.poll() is None:
                if _cancelled(cancel):
                    raise ArchiveCancelled()
                if time.monotonic() > deadline:
                    raise ArchiveError("解压工具超时，文件已保留供重试", 504, "timeout")
                time.sleep(.05)
            code = process.returncode
            if code:
                lowered = diagnostic.decode("utf-8", errors="replace").lower()
                if "password" in lowered or "encrypted" in lowered:
                    raise ArchiveError("解压密码缺失或错误，请填写正确密码后重试", 422, "password")
                if any(x in lowered for x in ("missing volume", "unexpected end", "cannot find", "no such file")):
                    raise ArchiveError("压缩包分卷缺失或文件未下载完整", 422, "missing_volume")
                raise ArchiveError("压缩包校验失败、内容损坏或格式不受支持；未生成可安装文件", 422, "invalid_archive")
        finally:
            stopping.set()
            self._kill(process)
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
            for thread in readers:
                thread.join(timeout=2)
            for stream in (process.stdin, process.stdout, process.stderr):
                if stream:
                    stream.close()

    def inspect(self, entry_path, password="", cancel=None):
        collected = bytearray()
        def consume(data):
            if len(collected) + len(data) > MAX_LIST_BYTES:
                raise ArchiveError("压缩包目录过大，已停止读取", 413, "too_many_entries")
            collected.extend(data)
        self._run(self._arguments("l", entry_path, ["-slt", "-ba"]), password, cancel, self.inspect_timeout, consume)
        try:
            text = collected.decode("utf-8", errors="strict").replace("\r\n", "\n")
        except UnicodeError:
            raise ArchiveError("压缩包目录编码无效", 422, "invalid_archive") from None
        # 7-Zip prompts on stdout for header-encrypted listing. The password
        # itself is never echoed; only this exact fixed prompt may precede data.
        text = text.lstrip("\n")
        for prompt in ("Enter password (will not be echoed):\n", "Enter password:\n"):
            if text.startswith(prompt):
                text = text[len(prompt):].lstrip("\n")
                break
        blocks, current = [], {}
        for line in text.splitlines() + [""]:
            if not line:
                if current:
                    blocks.append(current)
                    current = {}
                    if len(blocks) > self.max_entries:
                        raise ArchiveError("压缩包内文件过多", 413, "too_many_entries")
                continue
            key, separator, value = line.partition(" = ")
            if not separator or not re.fullmatch(r"[A-Za-z][A-Za-z0-9 /_-]{0,60}", key) or key in current:
                raise ArchiveError("压缩包目录结构无法安全解析", 422, "invalid_archive")
            current[key] = value
        seen, entries, total = set(), [], 0
        for block in blocks:
            path = block.get("Path", "")
            normalized = _member_path(path)
            identity = normalized.casefold()
            if identity in seen:
                raise ArchiveError("压缩包含重复或大小写冲突的文件路径", 422, "duplicate_entry")
            seen.add(identity)
            attrs = block.get("Attributes", "")
            mode = re.search(r"(?:^|\s)([dlcbps-])[rwxStTs-]{9}(?:\s|$)", attrs)
            # RAR5 lists empty link targets and "Alternate Stream = -" even
            # for ordinary files. Target strings (including "-") are links;
            # only explicit negative/empty flags mean no alternate stream.
            if (any(block.get(key, "") != "" for key in ("Symbolic Link", "Hard Link", "Copy Link", "Reparse Data"))
                    or any(block.get(key, "") not in {"", "-"} for key in ("Alternate Stream", "Reparse"))
                    or block.get("Anti") == "+" or (mode and mode[1] not in {"-", "d"})):
                raise ArchiveError("压缩包含链接、设备或特殊文件，已停止", 422, "unsafe_entry")
            directory = block.get("Folder") == "+" or (mode and mode[1] == "d") or attrs.startswith("D")
            size = block.get("Size", "")
            if not re.fullmatch(r"\d{1,16}", size):
                raise ArchiveError("压缩包内文件大小无效", 422, "invalid_size")
            size = int(size)
            if size > self.max_package_bytes:
                raise ArchiveError("压缩包内文件超过解压大小上限", 413, "size_limit")
            total += size
            if total > self.max_package_bytes:
                raise ArchiveError("压缩包展开总大小超过上限", 413, "size_limit")
            name = PurePosixPath(normalized).name
            if not directory and name.lower().endswith((".pkg", ".fpkg")):
                if size <= 0:
                    raise ArchiveError("压缩包内安装包为空", 422, "invalid_size")
                token = hashlib.sha256((path + "\0" + str(size)).encode()).hexdigest()[:32]
                entries.append({"id": token, "path": path, "name": name, "size": size,
                                "encrypted": block.get("Encrypted") == "+"})
        return {"entries": entries, "total_bytes": total, "entry_count": len(blocks)}

    def verify_archive(self, entry_path, password="", cancel=None, progress=None):
        """Validate every member without writing any archive path to disk.

        The listing checks still apply to non-package entries. A successful
        native test checks archive CRC/authentication, not a cloud content hash.
        """
        manifest = self.inspect(entry_path, password=password, cancel=cancel)
        parser = _ArchiveTestProgress(progress)
        output_bytes = 0
        def consume(data):
            nonlocal output_bytes
            output_bytes += len(data)
            if output_bytes > MAX_LIST_BYTES:
                raise ArchiveError("压缩包校验输出过大，已停止", 413, "too_many_entries")
            parser.feed(data)
            if _cancelled(cancel):
                raise ArchiveCancelled()
        # Only the native test opts in to progress. Listing remains machine
        # readable and extraction stdout remains exclusively package bytes.
        args = self._arguments("t", entry_path, ["-bsp1", "-bso0"])
        if "-bd" in args:
            args.remove("-bd")
        self._run(args, password, cancel, self.extract_timeout, consume)
        if _cancelled(cancel):
            raise ArchiveCancelled()
        return manifest

    def extract(self, entry_path, candidate, target_path, password="", cancel=None, progress=None):
        # Reinspect before extraction so an API-provided candidate cannot select
        # a different member or claim a smaller trusted size.
        inspected = self.inspect(entry_path, password=password, cancel=cancel)
        if not isinstance(candidate, dict):
            raise ArchiveError("请选择压缩包中的安装包")
        actual = next((item for item in inspected["entries"] if item["id"] == candidate.get("id")), None)
        if not actual or any(candidate.get(key) != actual[key] for key in ("path", "name", "size")):
            raise ArchiveError("压缩包内容已变化，请重新选择安装包", 409, "changed")
        target = Path(target_path)
        parent = target.parent
        if not parent.is_dir() or parent.is_symlink() or parent.resolve() != parent.absolute():
            raise ArchiveError("解压目标目录无效", 409, "unsafe_target")
        if target.name in {"", ".", ".."} or target.is_symlink():
            raise ArchiveError("解压目标文件无效", 409, "unsafe_target")
        if shutil.disk_usage(parent).free < actual["size"] + self.reserve_bytes:
            raise ArchiveError("NAS 空间不足，需同时容纳压缩分卷和解压后的安装包", 409, "space")
        size = 0
        sha256, md5 = hashlib.sha256(), hashlib.md5(usedforsecurity=False)
        created = False
        owned_identity = None
        descriptor = None
        try:
            descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0), 0o600)
            created = True
            owned = os.fstat(descriptor)
            owned_identity = (owned.st_dev, owned.st_ino)
            with os.fdopen(descriptor, "wb") as output:
                descriptor = None
                def consume(data):
                    nonlocal size
                    if size + len(data) > actual["size"] or size + len(data) > self.max_package_bytes:
                        raise ArchiveError("实际解压数据超过声明大小，已停止并移除不完整文件", 413, "size_limit")
                    output.write(data)
                    size += len(data)
                    sha256.update(data)
                    md5.update(data)
                    if progress:
                        progress({"bytes": size, "total_bytes": actual["size"], "percent": round(size * 100 / actual["size"], 1)})
                args = self._arguments("x", entry_path, ["-so"])
                args.append(actual["path"])
                self._run(args, password, cancel, self.extract_timeout, consume)
                if size != actual["size"]:
                    raise ArchiveError("解压后文件大小不符，未生成可安装文件", 422, "size_mismatch")
                output.flush()
                os.fsync(output.fileno())
                after = os.fstat(output.fileno())
                signature = (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns)
                if (not stat.S_ISREG(after.st_mode) or after.st_nlink != 1
                        or (after.st_dev, after.st_ino) != owned_identity or after.st_size != size):
                    raise ArchiveError("解压输出文件身份或大小发生变化", 409, "changed")
            current = target.lstat()
            if (not stat.S_ISREG(current.st_mode) or current.st_nlink != 1
                    or signature != (current.st_dev, current.st_ino, current.st_size, current.st_mtime_ns, current.st_ctime_ns)):
                raise ArchiveError("解压输出文件在关闭期间发生变化", 409, "changed")
            return {"size": size, "sha256": sha256.hexdigest(), "md5": md5.hexdigest(), "file_signature": signature}
        except FileExistsError:
            raise ArchiveError("解压目标已存在，禁止覆盖", 409, "exists") from None
        except BaseException:
            if descriptor is not None:
                os.close(descriptor)
            if created:
                try:
                    remaining = target.lstat()
                    if (remaining.st_dev, remaining.st_ino) == owned_identity and stat.S_ISREG(remaining.st_mode):
                        target.unlink()
                except FileNotFoundError:
                    pass
            raise
