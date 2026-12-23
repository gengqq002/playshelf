"""Verify a standalone PS5 FIH image against its embedded block digests."""
import json
import os
from pathlib import Path
import queue
import re
import stat
import struct
import subprocess
import sys
import threading
import time
import zipfile


VERIFIER = "/usr/local/bin/playshelf-verify-fih"
VERIFY_TIMEOUT = 12 * 60 * 60
MAX_EVENT_BYTES = 4096


def _failed_checks(event):
    # These are the pinned verifier's check labels. Do not copy file names,
    # arbitrary tool messages, or package-controlled detail fields into a job.
    allowed = {
        "fih debug image", "fih format version 3",
        "cnt package digest", "cnt digest-table digest", "cnt header rollup digest",
        "cnt second rollup digest", "cnt body digest", "cnt finalized-image digest",
        "cnt descriptor pairs", "cnt image-key digest", "cnt imagedigs digest",
        "param.json digest in GeneralDigests", "outer imagedigs table",
        "outer superblock is where the header says", "outer superblock ICV",
        "outer inode table digest", "outer blocks match their imagedigs entry",
        "outer blocks decrypt to their imagedigs entry", "outer uroot holds pfs_image.dat and naps_pkg_layout.dat",
        "outer flat-path table hashes the uroot names", "si playgo-chunk.crc", "si zip present",
    }
    entries = event.get("failed_checks")
    if not isinstance(entries, list):
        return ""
    names = []
    verdicts = {"missing": "缺失", "mismatch": "不匹配", "failed": "未通过"}
    for item in entries[:12]:
        if not isinstance(item, dict):
            continue
        name, verdict = item.get("name"), item.get("verdict")
        if not isinstance(name, str) or not isinstance(verdict, str) or verdict not in verdicts:
            continue
        if name in allowed or re.fullmatch(
                r"cnt entry 0x[0-9a-f]{4,8} digest|outer inode [0-9]{1,12} block signatures|"
                r"cnt general digest (content|game|header|system|playgo|param|target)", name):
            names.append(f"{name} {verdicts[verdict]}")
    return "（" + "、".join(names) + "）" if names else ""


class PackageIntegrityError(RuntimeError):
    pass


def _signature(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _image_range(source):
    header = source.read(256)
    if (len(header) != 256 or header[:4] != b"\x7fFIH" or header[5] != 0
            or header[6:8] != b"\x03\x00"):
        raise PackageIntegrityError("安装包不支持 PS5 FIH v3 完整性校验")
    offset, size = struct.unpack_from("<QQ", header, 0x10)
    if size <= 0 or offset + size > os.fstat(source.fileno()).st_size:
        raise PackageIntegrityError("包头声明的镜像范围无效，已保留缓存")
    return offset, size


def is_fih_v3(path):
    """Select the supported fused verifier with a bounded header read."""
    with Path(path).open("rb") as source:
        header = source.read(8)
    return len(header) == 8 and header[:4] == b"\x7fFIH" and header[5:8] == b"\x00\x03\x00"


def _read_events(stream, messages):
    try:
        for line in iter(lambda: stream.readline(MAX_EVENT_BYTES + 1), b""):
            if len(line) > MAX_EVENT_BYTES or not line.endswith(b"\n"):
                messages.put(False)
                return
            messages.put(line)
    except OSError:
        messages.put(False)
    finally:
        messages.put(None)


def _checkpoint(cancel, deadline):
    if cancel and cancel():
        raise PackageIntegrityError("安装包完整性校验已取消")
    if time.monotonic() >= deadline:
        raise PackageIntegrityError("安装包完整性校验超时，已保留缓存")


def _stop_verifier(process):
    if process.poll() is None:
        process.kill()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        # A stalled network filesystem read can delay even SIGKILL on Linux.
        # Reap after the kernel returns without holding the store worker open.
        def reap():
            process.wait()
            process.stdout.close()
        threading.Thread(target=reap, daemon=True).start()
    else:
        process.stdout.close()


def _verify_si_members(source, image_end, cancel, deadline):
    # The upstream full verifier compares a CRC-32C table covering the entire
    # prefix before the SI ZIP. That table cannot include the ZIP containing it.
    # Check the ZIP's own per-file CRCs for all its members as well.
    try:
        with zipfile.ZipFile(source) as archive:
            members = archive.infolist()
            if not members:
                raise PackageIntegrityError("安装包缺少 SI 元数据文件")
            for member in members:
                if (member.header_offset < image_end or member.compress_type != zipfile.ZIP_STORED
                        or member.flag_bits & 1 or member.file_size != member.compress_size):
                    raise PackageIntegrityError("安装包 SI 元数据范围或格式无效")
                with archive.open(member) as contents:
                    while True:
                        _checkpoint(cancel, deadline)
                        if not contents.read(256 * 1024):
                            break
            return len(members)
    except (zipfile.BadZipFile, EOFError, NotImplementedError):
        raise PackageIntegrityError("安装包尾部 SI 文件未通过 ZIP 完整性校验，已保留缓存") from None


def _check_output(process, image_size, file_size, progress, cancel, deadline):
    messages = queue.Queue()
    reader = threading.Thread(target=_read_events, args=(process.stdout, messages), daemon=True)
    reader.start()
    last = 0
    scope = None
    result = None
    while True:
        _checkpoint(cancel, deadline)
        try:
            line = messages.get(timeout=0.5)
        except queue.Empty:
            continue
        if line is None:
            break
        try:
            event = json.loads(line) if line else None
        except (ValueError, UnicodeError):
            event = None
        if result is not None or not isinstance(event, dict):
            raise PackageIntegrityError("安装包校验工具返回了无效结果")
        if "ok" in event:
            result = event
            continue
        done, total = event.get("done"), event.get("total")
        event_scope = event.get("scope", "image")
        expected_total = file_size if event_scope == "whole_file" else image_size
        if (event_scope not in ("image", "whole_file") or scope not in (None, event_scope)
                or type(done) is not int or type(total) is not int
                or total != expected_total or not last <= done <= total):
            raise PackageIntegrityError("安装包校验工具返回了无效的读取范围")
        scope = event_scope
        last = done
        if progress:
            # The final report and SI ZIP members must also pass before 100%.
            progress(min(done, total - 1), total)
    while process.poll() is None:
        _checkpoint(cancel, deadline)
        time.sleep(0.1)
    if result and result.get("ok") is False:
        reasons = {"block_digest": "安装包内数据块的摘要不匹配",
                   "package_structure": "安装包内结构或元数据未通过校验",
                   "invalid_image": "校验工具无法完整解析该安装镜像"}
        reason = result.get("reason")
        message = reasons.get(reason, "安装包未通过完整镜像校验") if isinstance(reason, str) else "安装包未通过完整镜像校验"
        raise PackageIntegrityError(message + _failed_checks(result) + "，已保留缓存")
    if (process.returncode != 0 or not result or result.get("ok") is not True
            or result.get("method") != "ps5_fih_full" or type(result.get("checks")) is not int
            or result["checks"] < 1 or type(result.get("verified_bytes")) is not int
            or result["verified_bytes"] != image_size
            or not isinstance(result.get("content_id"), str)
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", result["content_id"])):
        raise PackageIntegrityError("安装包未通过完整镜像校验，已保留缓存")
    proof = {key: result[key] for key in ("method", "ok", "checks", "verified_bytes", "content_id")}
    fused_fields = ("scan_method", "file_size", "hashed_bytes", "md5", "sha256")
    if scope == "whole_file" or any(key in result for key in fused_fields):
        if (scope != "whole_file" or result.get("scan_method") != "single_pass" or last != file_size
                or type(result.get("file_size")) is not int or result["file_size"] != file_size
                or type(result.get("hashed_bytes")) is not int or result["hashed_bytes"] != file_size
                or not isinstance(result.get("md5"), str) or not re.fullmatch(r"[0-9a-f]{32}", result["md5"])
                or not isinstance(result.get("sha256"), str) or not re.fullmatch(r"[0-9a-f]{64}", result["sha256"])):
            raise PackageIntegrityError("安装包校验工具未返回完整文件的摘要，已保留缓存")
        proof.update({key: result[key] for key in fused_fields})
    elif scope != "image" or last != image_size:
        raise PackageIntegrityError("安装包校验工具未读完镜像，已保留缓存")
    return proof


def verify_fih(path, *, progress=None, cancel=None):
    """Verify all image data. New helpers report whole-file progress and hashes."""
    path = Path(path).absolute()
    deadline = time.monotonic() + VERIFY_TIMEOUT
    _checkpoint(cancel, deadline)
    try:
        before = path.lstat()
        if not stat.S_ISREG(before.st_mode):
            raise PackageIntegrityError("待校验的安装包必须是普通文件")
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        with os.fdopen(os.open(path, flags), "rb") as source:
            signature = _signature(os.fstat(source.fileno()))
            if signature != _signature(before):
                raise PackageIntegrityError("校验开始前安装包发生变化")
            image_offset, size = _image_range(source)
            # The Linux worker and its child both read the pinned inode even if the
            # name is replaced during the check. No extra link or full-size copy.
            proc_fd = sys.platform.startswith("linux")
            input_path = f"/proc/self/fd/{source.fileno()}" if proc_fd else str(path)
            child_options = {"pass_fds": (source.fileno(),)} if proc_fd else {}
            try:
                process = subprocess.Popen([VERIFIER, input_path], stdin=subprocess.DEVNULL,
                                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **child_options)
            except OSError:
                raise PackageIntegrityError("无法启动完整镜像校验工具，请检查商店镜像版本") from None
            try:
                proof = _check_output(process, size, signature[2], progress, cancel, deadline)
            finally:
                _stop_verifier(process)
            proof["si_members"] = _verify_si_members(source, image_offset + size, cancel, deadline)
            if progress:
                total = signature[2] if proof.get("scan_method") == "single_pass" else size
                progress(total, total)
            if signature != _signature(os.fstat(source.fileno())) or signature != _signature(path.lstat()):
                raise PackageIntegrityError("校验期间安装包发生变化，已保留缓存")
            return proof
    except InterruptedError:
        raise
    except OSError:
        raise PackageIntegrityError("无法读取待校验的安装包，已保留缓存") from None
