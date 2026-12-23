"""Category-specific guards around the existing PS5Upload install protocol.

No install request is sent here. In particular, a base game's presence is not
proof that its update or DLC is installed. Full ContentID, source identity and
fresh console observations remain separate pieces of evidence.
"""
from __future__ import annotations

import base64
import hashlib
import re
import secrets
import struct


def package_role(package):
    category = str(package.get("category") or "").lower()
    package_type = str(package.get("package_type") or "").upper()
    for role, categories, types in (
        ("base", {"gd"}, {"PS4GD", "PS5GD"}),
        ("update", {"gp", "dp"}, {"PS4DP", "PS5DP"}),
        ("dlc", {"ac", "alc"}, {"PS4AC", "PS5AC"}),
    ):
        if category in categories and package_type in types:
            return role
    return "unknown"


def version_parts(value):
    """Compare numeric PS4 and PS5 versions without float or lexical ordering."""
    if not isinstance(value, str) or not re.fullmatch(r"\d{1,6}(?:\.\d{1,6}){1,3}", value.strip()):
        return None
    parts = tuple(int(part) for part in value.strip().split("."))
    return parts + (0,) * (4 - len(parts))


class ComponentInstaller:
    role = staticmethod(package_role)
    _ARTIFACT_KEYS = ("kind", "path", "size", "fingerprint", "content_id")

    def __init__(self, app, api):
        self.app, self.s = app, api

    def _fail(self, message):
        raise self.s.StoreError(message + "；本地文件保留", 409)

    @staticmethod
    def _path_matches(artifact, title_id, kind):
        path = artifact.get("path")
        if not isinstance(path, str) or any(part in {".", ".."} for part in path.split("/")):
            return False
        root = rf"/(?:mnt/ext[0-9]+/)?user/"
        title = re.escape(title_id)
        tail = {"base": rf"app/{title}/app\.pkg", "patch": rf"patch/{title}/patch\.pkg",
                "dlc": rf"addcont/{title}/[^/]+(?:/[^/]+)*\.pkg"}[kind]
        return bool(re.fullmatch(root + tail, path))

    def _artifact(self, artifact, package, kind, exact=False, size=None):
        if (not isinstance(artifact, dict) or artifact.get("kind") != kind
                or artifact.get("content_id") != package["content_id"]
                or type(artifact.get("size")) is not int or artifact["size"] <= 0
                or not re.fullmatch(r"[0-9a-fA-F]{64}", str(artifact.get("fingerprint", "")))
                or not self._path_matches(artifact, package["title_id"], kind)):
            return False
        return not exact or (artifact["fingerprint"] == package["fingerprint"] and artifact["size"] == size)

    def _preflight(self, address, package, size, role):
        preflight = self.app.engine.preflight(address, package, size)
        categories = {"gp", "dp"} if role == "update" else {"ac", "alc"}
        if (not isinstance(preflight, dict) or preflight.get("title_id") != package["title_id"]
                or preflight.get("category") not in categories
                or not isinstance(preflight.get("installed_artifacts"), list)
                or preflight.get("state") not in {"installed", "different_version_installed", "not_installed", "base_missing"}):
            self._fail("组件安装预检未返回一致的包身份或完整库存，无法安全安装")
        return preflight

    def _fresh_base(self, address, package, artifacts):
        apps = self.app.engine.apps(address)
        if (not isinstance(apps, dict) or apps.get("incomplete") is not False
                or apps.get("registered_unavailable") is not False or not isinstance(apps.get("titles"), list)
                or not any(isinstance(row, dict) and row.get("title_id") == package["title_id"] for row in apps["titles"])):
            self._fail("升级补丁需要同 Title ID 的游戏本体已在主机注册")
        if not any(isinstance(a, dict) and a.get("kind") == "base" and type(a.get("size")) is int
                   and a["size"] > 0 and self._path_matches(a, package["title_id"], "base") for a in artifacts):
            self._fail("未找到同 Title ID 的游戏本体安装包，不能安装升级补丁")

    def _evidence(self, job, package, artifact, role, method, version=None, note="", **extra):
        return {"method": method, "component_role": role, "checked_at": self.s.timestamp(),
                "source_fingerprint": package["fingerprint"], "source_content_id": package["content_id"],
                "source_size": job["file"]["size"], "engine_job": job.get("engine_job"),
                "installed_version": version, "version_verified": role == "update" and version is not None,
                "artifact": {key: artifact[key] for key in self._ARTIFACT_KEYS}, "note": note, **extra}

    @staticmethod
    def _license_only(package):
        return (package.get("package_type") == "PS4AC" and package.get("category") in {"ac", "alc"}
                and type(package.get("content_type")) is int and package["content_type"] == 0x1C
                and package.get("platform", "ps4") == "ps4")

    def _registration_directory(self, package):
        match = re.fullmatch(r"[A-Z]{2}\d{4}-([A-Z]{4}\d{5})_\d{2}-([A-Za-z0-9]{16})",
                             str(package.get("content_id") or ""))
        if not match or match[1] != package.get("title_id"):
            self._fail("仅解锁型 DLC 缺少可核验的完整 Content ID")
        return f"/user/appmeta/addcont/{match[1]}/{match[2]}"

    def _observe_path(self, address, path):
        """Complete lstat listings distinguish absence from unreadable parents."""
        parent = "/"
        parts = path[1:].split("/")
        for index, name in enumerate(parts):
            # ConsoleManager validates pagination, duplicate names and paths.
            entries = self.app.console._all_entries(address, parent)
            matches = [entry for entry in entries if entry.get("name") == name]
            child = parent.rstrip("/") + "/" + name
            if not matches:
                return None, {"parent_path": parent, "missing_path": child}
            if len(matches) != 1 or matches[0].get("kind") not in {"file", "dir"}:
                self._fail("DLC 登记路径含符号链接、特殊文件或不唯一条目")
            if index < len(parts) - 1 and matches[0]["kind"] != "dir":
                self._fail("DLC 登记路径中包含非目录项")
            parent = child
        return matches[0], None

    def _metadata_before(self, job, address, package, size):
        if job.get("install_attempted") or job.get("engine_job"):
            self._fail("仅解锁型 DLC 已提交过安装，不能补造安装前登记记录")
        path = self._registration_directory(package)
        entry, absent = self._observe_path(address, path)
        if entry is not None:
            self._fail("该 DLC 已有登记目录，无法证明与本次安装包一致，禁止覆盖")
        return {"method": "complete_lstat_parent_listing", "state": "absent", "path": path,
                "nonce": secrets.token_hex(16), "checked_at": self.s.timestamp(), **absent,
                "address": address, "content_id": package["content_id"],
                "source_fingerprint": package["fingerprint"], "source_size": size}

    def _sfo_fields(self, data):
        if len(data) < 20 or data[:4] != b"\x00PSF":
            self._fail("DLC 登记 SFO 格式无效")
        keys, values, count = struct.unpack_from("<III", data, 8)
        if not (0 < count <= 256 and 20 + count * 16 <= keys <= values <= len(data)):
            self._fail("DLC 登记 SFO 索引或范围无效")
        result = {}
        for index in range(count):
            key_offset, fmt, length, maximum, offset = struct.unpack_from("<HHIII", data, 20 + index * 16)
            key_start, value_start = keys + key_offset, values + offset
            key_end = data.find(b"\0", key_start, values)
            if key_start >= values or key_end < key_start or length > maximum or value_start + maximum > len(data):
                self._fail("DLC 登记 SFO 数据越界或不完整")
            try:
                key = data[key_start:key_end].decode("ascii")
                if not key or key in result:
                    raise ValueError()
                if fmt == 0x0204:
                    raw = data[value_start:value_start + length]
                    if not raw or raw[-1] != 0:
                        raise ValueError()
                    value = raw.rstrip(b"\0").decode("utf-8")
                    if "\0" in value:
                        raise ValueError()
                    result[key] = value
                else:
                    # Binary (0x0004) and integer (0x0404) fields need not be
                    # UTF-8. They can never satisfy a string identity field.
                    result[key] = None
            except (UnicodeError, ValueError):
                self._fail("DLC 登记 SFO 含重复字段或无效字符串")
        return result

    def _read_registration(self, address, path, package):
        before_entry, _ = self._observe_path(address, path)
        if before_entry is None:
            return None
        if before_entry.get("kind") != "file":
            self._fail("DLC 登记元数据不是普通文件")
        before = self.app.engine.request("/api/ps5/fs/stat", {"addr": address, "path": path})
        keys = ("kind", "size", "mtime", "mode", "dev")
        if (before.get("kind") != "file" or any(type(before.get(k)) is not int or before[k] < 0 for k in keys[1:])
                or not 20 <= before["size"] <= 256 * 1024 or before_entry.get("size") != before["size"]):
            self._fail("DLC 登记元数据的大小或文件属性无效")
        response = self.app.engine.request("/api/ps5/fs/read-preview",
            {"addr": address, "path": path, "max_bytes": before["size"], "offset": 0})
        try:
            data = base64.b64decode(response["base64"], validate=True)
        except (KeyError, TypeError, ValueError):
            self._fail("DLC 登记元数据读取响应无效")
        after = self.app.engine.request("/api/ps5/fs/stat", {"addr": address, "path": path})
        after_entry, _ = self._observe_path(address, path)
        if (type(response.get("size")) is not int or response["size"] != len(data) or len(data) != before["size"]
                or any(before.get(k) != after.get(k) for k in keys) or before_entry != after_entry):
            self._fail("DLC 登记元数据读取不完整或读取期间发生变化")
        fields = self._sfo_fields(data)
        if fields.get("CONTENT_ID") != package["content_id"]:
            self._fail("DLC 登记元数据的完整 Content ID 与本次安装包不一致")
        if (("TITLE_ID" in fields and fields["TITLE_ID"] != package["title_id"])
                or ("CATEGORY" in fields and fields["CATEGORY"] not in {"ac", "alc"})
                or ("APP_VER" in fields and fields["APP_VER"] != package.get("app_ver"))):
            self._fail("DLC 登记元数据的类型、Title ID 或版本与安装包不一致")
        return {"path": path, "metadata_sha256": hashlib.sha256(data).hexdigest(),
                "metadata_size": len(data), "stat": {k: before[k] for k in keys},
                "fields": {k: fields[k] for k in ("CONTENT_ID", "TITLE_ID", "CATEGORY", "APP_VER") if k in fields}}

    def _verify_registration(self, job, address, package, preflight, status_source):
        before = (job.get("component_preflight") or {}).get("metadata_before") or {}
        directory = self._registration_directory(package)
        required = {"method": "complete_lstat_parent_listing", "state": "absent", "path": directory,
                    "address": address, "content_id": package["content_id"],
                    "source_fingerprint": package["fingerprint"], "source_size": job["file"]["size"]}
        missing, parent = before.get("missing_path"), before.get("parent_path")
        if (any(before.get(k) != v for k, v in required.items())
                or not re.fullmatch(r"[0-9a-f]{32}", str(before.get("nonce", "")))
                or not before.get("checked_at") or not isinstance(missing, str) or not isinstance(parent, str)
                or not (directory == missing or directory.startswith(missing + "/"))
                or missing.rpartition("/")[0] != parent.rstrip("/")):
            self._fail("仅解锁型 DLC 缺少真实且绑定本次来源的安装前不存在记录")
        if preflight["state"] not in {"not_installed", "different_version_installed", "installed"}:
            self._fail("DLC 登记核验时主机库存未知")
        if any(isinstance(a, dict) and a.get("kind") == "dlc" and a.get("content_id") == package["content_id"]
               for a in preflight["installed_artifacts"]):
            self._fail("DLC 已有不同安装文件，不能用登记元数据替代文件核验")
        entry, _ = self._observe_path(address, directory)
        if entry is None or entry.get("kind") != "dir":
            self._fail("主机尚未生成此 DLC 的独立登记目录")
        records = [record for suffix in ("/param.sfo", "/sce_sys/param.sfo")
                   if (record := self._read_registration(address, directory + suffix, package)) is not None]
        if not records:
            self._fail("DLC 登记目录没有含完整 Content ID 的可核验 SFO，需在主机确认")
        primary = records[0]
        artifact = {"kind": "dlc_registration", "path": primary["path"], "content_id": package["content_id"],
                    "metadata_sha256": primary["metadata_sha256"]}
        evidence = {"method": "component_dlc_registration", "component_role": "dlc", "checked_at": self.s.timestamp(),
                    "engine_job": job["engine_job"], "engine_status_source": status_source,
                    "source_fingerprint": package["fingerprint"], "source_size": job["file"]["size"],
                    "source_content_id": package["content_id"], "installed_version": None, "version_verified": False,
                    "registration_path": primary["path"], "metadata_sha256": primary["metadata_sha256"],
                    "metadata_records": records, "before_nonce": before["nonce"],
                    "note": "DLC 登记元数据已核验；未验证游戏内解锁状态"}
        return artifact, evidence

    def check_before(self, job_id, address, package, size, present, match, artifacts):
        """Return an exact existing component plus evidence, or allow one submission.

        The caller's generic ``present``/``match`` are intentionally not used:
        registration is meaningful for updates, while DLC may use a different
        Title ID and must be compared by its entire ContentID.
        """
        role = self.role(package)
        if role not in {"update", "dlc"}:
            self._fail("组件安装器只接受身份一致的升级补丁或 DLC")
        if not isinstance(artifacts, list):
            self._fail("主机组件库存未知")
        preflight = self._preflight(address, package, size, role)
        kind = "patch" if role == "update" else "dlc"
        # Require agreement between both fresh inventory calls before reuse.
        exact = next((a for a in artifacts if self._artifact(a, package, kind, exact=True, size=size)
                      and any(isinstance(b, dict) and all(a.get(k) == b.get(k) for k in self._ARTIFACT_KEYS)
                              for b in preflight["installed_artifacts"])), None)
        job = self.app.db.get_job(job_id)
        if role == "update":
            self._fresh_base(address, package, preflight["installed_artifacts"])
            target, before = version_parts(package.get("app_ver")), version_parts(preflight.get("installed_version"))
            if target is None or before is None:
                self._fail("无法读取并比较本体与升级补丁版本，禁止盲目覆盖")
            if preflight["state"] == "base_missing":
                self._fail("升级补丁预检未确认游戏本体")
            if target == before and exact is not None and preflight["state"] == "installed":
                return exact, self._evidence(job, package, exact, role, "component_existing_exact",
                    preflight["installed_version"], "同一升级补丁文件已安装，已核对包指纹和主机版本")
            if target <= before:
                self._fail("主机已安装相同或更高版本，且无法确认是同一补丁文件，禁止覆盖或降级")
        else:
            if self._fih_dlc(package) and preflight["state"] == "installed":
                proof = self._fih_dlc_artifact(address, job, package, artifacts, preflight)
                if not proof:
                    self._fail("主机已有 DLC，但无法核对其安装文件，禁止覆盖")
                artifact, method, note = proof
                return artifact, self._evidence(job, package, artifact, role,
                    "component_existing_exact" if method == "component_dlc_exact" else "component_existing_dlc_prefix",
                    note=note)
            installed_dlcs = [a for a in artifacts + preflight["installed_artifacts"]
                              if isinstance(a, dict) and a.get("kind") == "dlc"]
            same_content = [a for a in installed_dlcs if a.get("content_id") == package["content_id"]]
            if any(not self._artifact(a, package, kind, exact=True, size=size) for a in same_content):
                self._fail("主机已有同 Content ID 但指纹或大小不同的 DLC，禁止覆盖")
            if exact is not None and preflight["state"] == "installed":
                return exact, self._evidence(job, package, exact, role, "component_existing_exact",
                    note="同一 DLC 文件已安装，已核对完整 Content ID、包指纹和安装目录")
            # Upstream considers *any* DLC for this Title ID a candidate, so
            # different_version_installed also describes a different add-on.
            # Such a row is safe only when its complete identity is readable.
            unknown_content = any(not re.fullmatch(r"[A-Z]{2}\d{4}-[A-Z]{4}\d{5}_\d{2}-[A-Za-z0-9_-]{16}",
                                                   str(a.get("content_id") or "")) for a in installed_dlcs)
            if preflight["state"] not in {"not_installed", "different_version_installed"} or same_content or unknown_content:
                self._fail("DLC 预检无法确认该内容尚未安装，禁止覆盖")
        metadata_before = self._metadata_before(job, address, package, size) if self._license_only(package) else None
        self.app.db.update(job_id, component_preflight={"role": role, "address": address,
            "title_id": package["title_id"], "content_id": package["content_id"],
            "package_type": package["package_type"], "source_fingerprint": package["fingerprint"],
            "source_size": size, "installed_version": preflight.get("installed_version"),
            "source_version": package.get("app_ver"), "checked_at": self.s.timestamp(),
            **({"metadata_before": metadata_before} if metadata_before else {})})
        return None, None

    @staticmethod
    def _fih_patch(package):
        kind = package.get("kind")
        return (package.get("package_type") == "PS5DP" and package.get("platform") == "ps5"
                and package.get("authenticity") == "fake_debug" and isinstance(kind, dict)
                and kind.get("kind") == "ps5_finalized" and type(kind.get("signed_byte")) is int
                and kind["signed_byte"] == 0 and type(kind.get("format_version")) is int
                and kind["format_version"] == 3 and type(package.get("content_type")) is int
                and package["content_type"] in {0x1A, 0x20}
                and type(package.get("content_flags")) is int and bool(package["content_flags"] & 0x40100000)
                and bool(re.fullmatch(r"PPSA\d{5}", package["title_id"])))

    def _fih_dlc(self, package):
        title = package["title_id"]
        kind = package.get("kind") or {}
        flags = package.get("content_flags")
        return (package.get("package_type") == "PS5AC" and package.get("category") == "ac"
                and package.get("platform") == "ps5" and package.get("authenticity") == "fake_debug"
                and isinstance(kind, dict) and kind.get("kind") == "ps5_finalized"
                and type(kind.get("signed_byte")) is int and kind["signed_byte"] == 0
                and type(kind.get("format_version")) is int and kind["format_version"] == 3
                and type(package.get("content_type")) is int and package["content_type"] == 0x21
                and type(flags) is int and 0 <= flags <= 0xffffffff and not flags & 0x40100000
                and re.fullmatch(r"PPSA[0-9]{5}", title) is not None
                and re.fullmatch(rf"[A-Z]{{2}}[0-9]{{4}}-{title}_[0-9]{{2}}-[A-Za-z0-9_-]{{16}}",
                                 package["content_id"]) is not None)

    def _installed_sample(self, address, path, offset, length):
        result = self.app.engine.request("/api/ps5/fs/read-preview",
            {"addr": address, "path": path, "offset": offset, "max_bytes": length})
        try:
            data = base64.b64decode(result["base64"], validate=True)
        except (KeyError, TypeError, ValueError):
            self._fail("DLC 安装文件的采样响应无效")
        if type(result.get("size")) is not int or result["size"] != length or len(data) != length:
            self._fail("DLC 安装文件读取不完整")
        return data

    def _fih_dlc_artifact(self, address, job, package, artifacts, preflight):
        # The engine accepts a PS5 add-on by Content ID. Prove the inner file
        # corresponds to this source as well. The console can omit the SI ZIP
        # that follows the aligned CNT extent in a finalized image.
        cid = package["content_id"]
        candidates = []
        for snapshot in (artifacts, preflight["installed_artifacts"]):
            rows = [a for a in snapshot if isinstance(a, dict) and a.get("kind") == "dlc"
                    and a.get("content_id") == cid]
            if len(rows) != 1 or not self._artifact(rows[0], package, "dlc"):
                return None
            if sum(isinstance(a, dict) and a.get("path") == rows[0]["path"] for a in snapshot) != 1:
                return None
            candidates.append({k: rows[0][k] for k in self._ARTIFACT_KEYS})
        first, second = candidates
        if first != second or preflight["state"] != "installed":
            return None
        if first["size"] == job["file"]["size"] and first["fingerprint"] == package["fingerprint"]:
            return first, "component_dlc_exact", "已核对 DLC 的完整 Content ID、包指纹和安装目录"
        label = cid.split("-", 2)[2]
        expected_path = f"/user/addcont/{package['title_id']}/{label}/ac.pkg"
        if (not re.fullmatch(r"(?:/mnt/ext[0-9]+)?" + re.escape(expected_path), first["path"])
                or not (0x560 <= first["size"] < job["file"]["size"])
                or first["fingerprint"] == package["fingerprint"]):
            return None
        _, final, _ = self.app.job_paths(job)
        signature = self.s.file_signature(final)
        if (str(final) != job.get("local_path") or self.s.file_identity(final) != job.get("file_identity")
                or signature[2] != job["file"]["size"]):
            self._fail("DLC 来源文件身份或大小已变化")
        with final.open("rb") as source:
            header = source.read(0x100)
            if len(header) < 0x100 or header[:4] != b"\x7fFIH" or header[5:8] != b"\0\x03\0":
                return None
            cnt, cnt_size = struct.unpack_from("<QQ", header, 0x58)
            prefix_size = cnt + cnt_size
            if (cnt < 0x100 or cnt_size < 0xa0 or prefix_size != first["size"]
                    or prefix_size + 4 > signature[2]):
                return None
            source.seek(cnt)
            manifest = source.read(0xa0)
            if manifest[:4] != b"\x7fCNT" or manifest[0x40:0x64] != cid.encode("ascii"):
                return None
            source.seek(prefix_size)
            if source.read(4) != b"PK\x03\x04":
                return None
            sample_size = min(64 * 1024, first["size"])
            for offset in sorted({0, first["size"] - sample_size}):
                source.seek(offset)
                actual = self._installed_sample(address, first["path"], offset, sample_size)
                if actual != source.read(sample_size):
                    return None
        if signature != self.s.file_signature(final):
            self._fail("DLC 来源文件在安装核验期间发生变化")
        return first, "component_dlc_fih_prefix", "已核对 DLC 的完整 Content ID、安装文件长度及对应源包的首尾采样"

    def verify_after(self, job_id, address, package, status, artifacts, status_source="live_status"):
        role = self.role(package)
        job = self.app.db.get_job(job_id)
        if role not in {"update", "dlc"} or status_source not in {"live_status", "saved_engine_status"}:
            self._fail("组件安装核验类型或状态来源无效")
        if not self.app._successful_install_receipt(job, address, package, status):
            self._fail("缺少与本次组件安装完全匹配的成功回执")
        original = job.get("package") or {}
        if any(original.get(k) != package.get(k) for k in
               ("title_id", "content_id", "category", "app_ver", "fingerprint", "package_type")):
            self._fail("组件包身份与原安装记录不符")
        if not isinstance(artifacts, list):
            self._fail("组件安装后库存未知")
        size = job["file"]["size"]
        before_record = job.get("component_preflight") or {}
        binding = {"role": role, "address": address, "title_id": package["title_id"],
                   "content_id": package["content_id"], "package_type": package["package_type"],
                   "source_fingerprint": package["fingerprint"], "source_size": size,
                   "source_version": package.get("app_ver")}
        if any(before_record.get(k) != v for k, v in binding.items()):
            self._fail("组件缺少与本次来源绑定的安装前记录")
        preflight = self._preflight(address, package, size, role)
        if role == "dlc" and self._fih_dlc(package):
            proof = self._fih_dlc_artifact(address, job, package, artifacts, preflight)
            if proof is None:
                self._fail("未找到与此 DLC 来源包匹配的唯一安装文件")
            artifact, method, note = proof
            return artifact, self._evidence(job, package, artifact, role, method,
                note=note, engine_status_source=status_source)
        kinds = {"dlc"} if role == "dlc" else {"patch"}
        allow_inner = role == "update" and self._fih_patch(package)
        if allow_inner:
            kinds.add("base")  # Some PS5 whole-app updates replace app.pkg.
        artifact = next((a for a in artifacts if isinstance(a, dict) and a.get("kind") in kinds
            and self._artifact(a, package, a["kind"], exact=not allow_inner, size=size)
            and any(isinstance(b, dict) and all(a.get(k) == b.get(k) for k in self._ARTIFACT_KEYS)
                    for b in preflight["installed_artifacts"])), None)
        if artifact is None and role == "dlc" and self._license_only(package):
            # Do not hide a conflicting file from either of the two snapshots.
            if any(isinstance(a, dict) and a.get("kind") == "dlc" and a.get("content_id") == package["content_id"]
                   for a in artifacts):
                self._fail("DLC 文件未通过核验，不能用登记元数据代替")
            return self._verify_registration(job, address, package, preflight, status_source)
        if preflight["state"] != "installed":
            self._fail("组件安装后的主机预检未确认已安装")
        if artifact is None:
            self._fail("未找到可核验的组件安装文件；仅解锁型 DLC 需在主机内确认")
        if role == "dlc":
            return artifact, self._evidence(job, package, artifact, role, "component_dlc_exact",
                note="已核对 DLC 的完整 Content ID、包指纹和安装目录", engine_status_source=status_source)
        self._fresh_base(address, package, preflight["installed_artifacts"])
        before = version_parts(before_record.get("installed_version"))
        target = version_parts(package.get("app_ver"))
        installed = version_parts(preflight.get("installed_version"))
        reported_before = version_parts(status.get("app_ver_before"))
        patch_verdict = status.get("patch_verdict")
        if (before is None or target is None or installed is None or reported_before != before
                or not before < target <= installed or patch_verdict not in {"applied", "inconclusive"}):
            self._fail("升级补丁未证明主机版本已从原版本提升至目标版本")
        if patch_verdict == "applied":
            after = version_parts(status.get("app_ver_after"))
            if after is None or not target <= after <= installed:
                self._fail("升级补丁成功回执中的版本与主机当前版本不一致")
        return artifact, self._evidence(job, package, artifact, role,
            "component_patch_inner_version" if allow_inner else "component_patch_exact_version",
            preflight["installed_version"], "已核对升级补丁文件，并确认主机版本已达到目标版本",
            engine_status_source=status_source, version_before=before_record["installed_version"],
            source_version=package.get("app_ver"), patch_verdict=patch_verdict)
