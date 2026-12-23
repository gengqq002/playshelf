"""Archive orchestration. The unchanged installer receives one verified package.

Cloud volume records and their original share identity are kept separately from
the extracted package record. All disk writes stay in the owned job directory.
"""
from __future__ import annotations

import hashlib
import os
import posixpath
import re
import shutil
import threading
import time
import unicodedata
from pathlib import Path

from archive_support import archive_groups, ArchiveExtractor


class ArchiveJobs:
    # Verified against the deployed bdpan 3.9.0 ELF. ExecuteSelected returns
    # from EnsureDir's error branch before calling TransferFromShare. Keep this
    # exception tied to those exact bytes; generic transfer errors are unknown.
    TRANSFER_PRECHECK_BINARIES = frozenset({
        "657392621152ba79a4caf6942eaf3b26ec56b25b03d39456ae227fc680434742",
    })
    TRANSFER_PRECHECK_ERROR = (
        "百度工具：选择性转存失败: 创建转存目录失败: "
        "scene: mkdir check: file list: baidupan: API error errno=20013"
    )

    def __init__(self, app, api):
        self.app, self.s = app, api
        self.extractor = ArchiveExtractor()
        self._transfer_binary_cache = None

    def password(self, value):
        if (not isinstance(value, str) or len(value) > 256 or len(value.encode("utf-8")) > 512
                or any(unicodedata.category(c) in {"Cc", "Cf"} for c in value)):
            raise self.s.StoreError("解压密码须为最多 256 个字符，不能包含换行或控制字符")
        return value

    def directory(self, url, password, path, first=None, job_id=None):
        items, ids, names = [], set(), set()
        for number in range(1, 101):
            if number == 1 and first is not None:
                response = first
            else:
                query = lambda: self.app.baidu.browse(url, password, path, number)
                response = self.app._baidu_call(job_id, f"archive:share:{number}", "读取分卷分享目录", query) if job_id else query()
            for item in response["items"]:
                if item.get("is_dir"):
                    continue
                if item.get("fs_id") in ids or item.get("name") in names:
                    raise self.s.StoreError("网盘目录存在重复条目，请刷新后重试", 409)
                ids.add(item.get("fs_id"))
                names.add(item.get("name"))
                items.append(item)
            if not response.get("has_more"):
                return items
        raise self.s.StoreError("目录超过 10000 项，无法确认全部分卷；请将分卷放在独立目录", 413)

    @staticmethod
    def public_group(group):
        members = group["members"]
        return {"id": group["id"], "name": group["name"], "kind": group["format"],
                "files_count": len(members), "total_bytes": group["total_bytes"],
                "complete": group["complete"], "error": "；".join(group.get("warnings", [])),
                "first_file": next((m for m in members if m["name"] == group["entry_name"]), members[0]),
                "members": [{"name": m["name"], "fs_id": m["fs_id"]} for m in members]}

    def browse(self, url, password, path, response):
        # A group must never be assembled from a single truncated listing page.
        if not archive_groups(response["items"]):
            return []
        items = self.directory(url, password, path, response if response.get("page", 1) == 1 else None)
        return [self.public_group(g) for g in archive_groups(items)]

    def validate(self, url, password, selected, expected=None, job_id=None):
        if not isinstance(selected, dict):
            raise self.s.StoreError("请选择整组压缩包")
        name = self.s.valid_filename(selected.get("name"))
        path = self.s.share_path(selected.get("path"))
        size = self.s.integer(selected.get("size"), "压缩包大小", 1)
        fsid = str(selected.get("fs_id", ""))
        if not re.fullmatch(r"[1-9]\d*", fsid) or posixpath.basename(path) != name:
            raise self.s.StoreError("压缩包文件标识或路径不匹配")
        parent = posixpath.dirname(path)
        parent = "" if parent == "/" else parent
        groups = archive_groups(self.directory(url, password, parent, job_id=job_id))
        group = next((g for g in groups if any(str(m["fs_id"]) == fsid for m in g["members"])), None)
        if not group or not group["complete"]:
            raise self.s.StoreError("分卷不连续或缺少首卷，请重新浏览完整目录", 409)
        for member in group["members"]:
            self.s.valid_filename(member["name"])
            self.s.share_path(member["path"])
            self.s.integer(member["size"], "分卷大小", 1)
            if not re.fullmatch(r"[1-9]\d*", str(member["fs_id"])) or member["path"] != (parent + "/" + member["name"]):
                raise self.s.StoreError("分卷目录或标识不一致", 409)
        original = next(m for m in group["members"] if str(m["fs_id"]) == fsid)
        if (original["name"], original["path"], original["size"]) != (name, path, size):
            raise self.s.StoreError("分享文件已变化，请重新浏览", 409)
        if expected is not None:
            signature = lambda values: [(str(m["fs_id"]), m["name"], m["path"], m["size"]) for m in values]
            if signature(group["members"]) != signature(expected):
                raise self.s.StoreError("分享分卷组已变化，不会混用新旧文件；请创建新任务", 409)
        return group

    def initialize(self, job, group, password):
        first = next(m for m in group["members"] if m["name"] == group["entry_name"])
        job.update(file=dict(first), filename=first["name"], archive_source=dict(first),
                   archive_password=self.password(password), archive_group_id=group["id"],
                   archive_files=[dict(m, verified=False, cloud_attempted=False) for m in group["members"]],
                   archive={"kind": group["format"], "volumes_count": len(group["members"]), "downloaded_volumes": 0,
                            "bytes": 0, "total_bytes": group["total_bytes"], "current_volume": ""},
                   extraction={"state": "not_started", "percent": None, "bytes": 0, "total_bytes": None, "packages": []},
                   download={"bytes": 0, "total_bytes": group["total_bytes"], "speed_bps": None, "percent": 0},
                   transfer={"bytes": 0, "total_bytes": None, "percent": None})
        return first

    def _paths(self, job, volume):
        directory, _, _ = self.app.job_paths(job, create=True)
        volumes = directory / "volumes"
        if volumes.is_symlink():
            raise self.s.StoreError("分卷目录不能为链接", 409)
        volumes.mkdir(mode=0o700, exist_ok=True)
        if not volumes.is_dir() or volumes.resolve().parent != directory.resolve():
            raise self.s.StoreError("分卷目录不属于任务", 409)
        name = self.s.valid_filename(volume["name"])
        final, temporary = volumes / name, volumes / ("." + name + ".part")
        for target in (final, temporary):
            if target.is_symlink() or target.resolve().parent != volumes.resolve():
                raise self.s.StoreError("分卷路径不安全", 409)
        return final, temporary

    def _save_volume(self, job_id, index, **updates):
        with self.app.db.lock:
            job = self.app.db.get_job(job_id)
            volumes = job["archive_files"]
            volumes[index].update(updates)
            return self.app.db.update(job_id, archive_files=volumes)

    def _progress(self, job_id, current=None, current_bytes=0, speed=None):
        job = self.app.db.get_job(job_id)
        volumes = job["archive_files"]
        total = sum(v["size"] for v in volumes)
        done = sum(v["size"] for v in volumes if v.get("download_complete") or v.get("verified"))
        amount = min(total, done + current_bytes)
        percent = amount * 100 / total if total else None
        return self.app.db.update(job_id, archive={**job["archive"], "downloaded_volumes": sum(bool(v.get("download_complete") or v.get("verified")) for v in volumes),
                                                  "bytes": amount, "current_volume": current or ""},
                                  download={"bytes": amount, "total_bytes": total, "percent": percent, "speed_bps": speed},
                                  percent=percent)

    def _reuse_volume(self, volume, final, *, job_id=None, label="复核已下载分卷", operation="archive_volume", cancel=None):
        if not final.exists():
            if volume.get("verified") or volume.get("download_complete"):
                raise self.s.StoreError("已校验分卷不见了，不会替换为其他文件", 409)
            return False
        if not (volume.get("verified") or volume.get("download_complete")) or self.s.file_identity(final) != volume.get("file_identity"):
            raise self.s.StoreError("分卷文件未归属到校验记录或身份已变化", 409)
        identity = self.s.file_identity(final)
        size, md5, sha = (self.app._hash_file(job_id, final, operation, label) if job_id
                         else self.s.file_hashes(final, cancel=cancel) if cancel is not None else self.s.file_hashes(final))
        if (size, md5, sha) != (volume["size"], volume.get("local_md5", volume.get("md5_verified")), volume.get("sha256")) or self.s.file_identity(final) != identity:
            if job_id:
                self.app._verification_failed(job_id)
            raise self.s.StoreError("分卷校验失败，不会解压或安装", 409)
        return True

    def _md5_kind(self, item):
        return self.s.stored_md5_kind(item)

    def _transfer_binary_identity(self):
        """Return the verified executable hash without reading CLI credentials."""
        command = getattr(self.app.baidu, "command", None)
        if not isinstance(command, str) or not command:
            return None
        executable = shutil.which(command)
        if not executable:
            return None
        try:
            binary = Path(executable).resolve(strict=True)
            before = binary.stat()
            identity = (str(binary), before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns)
            if self._transfer_binary_cache and self._transfer_binary_cache[0] == identity:
                return self._transfer_binary_cache[1]
            digest = hashlib.sha256()
            with binary.open("rb") as stream:
                while block := stream.read(1024 * 1024):
                    digest.update(block)
            after = binary.stat()
            if identity != (str(binary), after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns):
                return None
            value = digest.hexdigest()
            verified = value if value in self.TRANSFER_PRECHECK_BINARIES else None
            self._transfer_binary_cache = (identity, verified)
            return verified
        except OSError:
            return None

    def _is_transfer_precheck_error(self, exc, identity):
        return (identity in self.TRANSFER_PRECHECK_BINARIES
                and isinstance(exc, self.s.StoreError) and exc.status == 502
                and " ".join(str(exc).split()) == self.TRANSFER_PRECHECK_ERROR)

    def _transfer_precheck_retryable(self, exc):
        identity = getattr(exc, "_verified_transfer_precheck_binary", None)
        return (self._is_transfer_precheck_error(exc, identity)
                and self._transfer_binary_identity() == identity)

    def _submit_cloud_volume(self, job_id, index, destination):
        def submit_once():
            self.app._checkpoint(job_id)
            job = self.app.db.get_job(job_id)
            volume = job["archive_files"][index]
            identity = self._transfer_binary_identity()
            if volume.get("cloud_attempted"):
                # Only a persisted, proven pre-submit failure can authorize a
                # new write. Empty/missing directories never establish that.
                if (volume.get("cloud_submission_state") != "precheck_failed"
                        or volume.get("cloud_task_id") or volume.get("cloud_status") == "submitted" or volume.get("cloud_verified")
                        or not identity
                        or volume.get("cloud_submission_binary_sha256") != identity):
                    raise self.s.StoreError("上次转存提交状态或工具身份无法确认，不会重新提交；请核对云端任务", 409)
            self._save_volume(job_id, index, cloud_attempted=True, cloud_dir=destination,
                              cloud_submission_state="unknown", cloud_submission_binary_sha256=identity,
                              cloud_submission_error=None)
            try:
                response = self.app.baidu.transfer(job["share_url"], job["share_pwd"], str(volume["fs_id"]), destination,
                                                  self.app.cancel_events[job_id])
            except self.s.StoreError as exc:
                if self._is_transfer_precheck_error(exc, identity) and self._transfer_binary_identity() == identity:
                    self._save_volume(job_id, index, cloud_submission_state="precheck_failed",
                                      cloud_submission_error=self.s.safe_error(exc))
                    exc._verified_transfer_precheck_binary = identity
                raise
            if not isinstance(response, dict):
                raise self.s.StoreError("分卷转存响应无效；重试只核验现有提交", 502)
            task_id = response.get("task_id")
            task_id = str(task_id) if isinstance(task_id, (str, int)) and not isinstance(task_id, bool) and task_id else None
            status = response.get("status")
            self._save_volume(job_id, index, cloud_task_id=task_id, cloud_status=status,
                              cloud_submission_state="submitted" if task_id or status == "submitted" else "unknown")
            return response

        self.app._baidu_call(job_id, f"archive:transfer:{index}", f"转存第 {index + 1} 卷前置检查", submit_once,
                             retry_filter=self._transfer_precheck_retryable)

    def _cloud(self, job_id, index):
        job = self.app.db.get_job(job_id)
        volume = job["archive_files"][index]
        if job.get("source_kind") == "cloud_library":
            return volume
        if self.app._uses_fnos_share(job, "archive_" + str(index)):
            return volume
        if job.get("download_backend") == "fnos":
            if not volume.get("cloud_file"):
                raise self.s.StoreError("旧飞牛分卷任务缺少原云端文件记录，无法恢复", 409)
            return volume["cloud_file"]
        self.app._phase(job_id, "transferring_cloud")
        destination = job["cloud_dir"] if job.get("cloud_layout") == "game" else job["cloud_dir"] + "/vol-" + str(index + 1)
        if not volume.get("cloud_attempted") or volume.get("cloud_submission_state") == "precheck_failed":
            self._submit_cloud_volume(job_id, index, destination)
        deadline = time.monotonic() + self.app.config.cloud_timeout
        while True:
            self.app._checkpoint(job_id)
            try:
                items = self.app._baidu_call(job_id, f"archive:cloud:{index}", f"核对第 {index + 1} 卷云端文件",
                                             lambda: self.app.baidu.cloud_files(destination))
                for item in items:
                    if item["name"] != volume["name"]:
                        continue
                    if item["is_dir"] or item["size"] != volume["size"] or item["path"] != destination + "/" + volume["name"]:
                        raise self.s.StoreError("云端分卷路径或大小不匹配", 409)
                    kind = self._md5_kind(item)
                    if kind == "unavailable":
                        raise self.s.StoreError("云端分卷未提供可识别的 MD5，暂停下载", 409)
                    if self._md5_kind(volume) == kind and volume.get("md5") and volume["md5"] != item["md5"]:
                        raise self.s.StoreError("云端分卷 MD5 与分享不符，不会混用文件", 409)
                    self._save_volume(job_id, index, cloud_verified=True, cloud_file=item)
                    # A restart after the write intent/receipt may skip select
                    # and recover by listing. Close its stale retry reservation
                    # only after the existing cloud file passes identity checks.
                    key = f"archive:transfer:{index}"
                    record = (self.app.db.get_job(job_id).get("baidu_retry_state") or {}).get(key)
                    if record and record.get("state") in {"waiting", "running"}:
                        self.app._retry_record(job_id, key, {**record, "state": "recovered", "next_retry_at": None,
                                                           "message": "已核验云端分卷，继续任务"})
                    return item
            except self.s.StoreError:
                # Exhausted retries and permanent errors must leave this poll.
                raise
            if time.monotonic() >= deadline:
                raise self.s.StoreError("分卷转存已提交但尚未核验到云端文件；不会重复提交", 504)
            self.app._pause(job_id)

    def _download(self, job_id, index):
        job = self.app.db.get_job(job_id)
        volume = job["archive_files"][index]
        final, temporary = self._paths(job, volume)
        self._save_volume(job_id, index, local_path=str(final), temporary_path=str(temporary))
        if self._reuse_volume(volume, final, job_id=job_id, label=f"复核第 {index + 1} / {len(job['archive_files'])} 卷"):
            self._progress(job_id)
            return
        cloud = self._cloud(job_id, index)
        self.app._checkpoint(job_id)
        if temporary.exists() and job.get("download_backend", "bdpan") != "fnos":
            if not volume.get("temporary_owned"):
                raise self.s.StoreError("分卷存在未知临时文件，不会覆盖", 409)
            self.s.file_identity(temporary)
            temporary.unlink()
        if shutil.disk_usage(self.app.root).free < volume["size"] + 64 * 1024 * 1024:
            raise self.s.StoreError("NAS 空间不足以下载下一分卷", 409)
        self._save_volume(job_id, index, temporary_owned=True)
        self.app._phase(job_id, "downloading")
        self._progress(job_id, volume["name"])
        last = [0.0]
        def progress(line):
            value = line if isinstance(line, dict) else self.s.download_progress(line, volume["size"])
            if value and (time.monotonic() - last[0] > .3 or value["percent"] == 100):
                last[0] = time.monotonic()
                self._progress(job_id, volume["name"], value["bytes"], value["speed_bps"])
        download_started = [False]
        retry_key = f"archive:download:{index}"
        def download_once():
            nonlocal cloud
            if download_started[0]:
                cloud = self._cloud(job_id, index)
                self._paths(job, volume)
                if temporary.exists() and job.get("download_backend", "bdpan") != "fnos":
                    current = self.app.db.get_job(job_id)["archive_files"][index]
                    if not current.get("temporary_owned"):
                        raise self.s.StoreError("重试分卷发现未知临时文件，不会覆盖", 409)
                    self.s.file_identity(temporary)
                    temporary.unlink()
                self.app._phase(job_id, "downloading")
                self.app._restore_baidu_retry(job_id, retry_key)
                self._progress(job_id, volume["name"])
                last[0] = 0.0
            download_started[0] = True
            return self.app._download_transport(job_id, "archive_" + str(index), cloud, temporary, progress)
        cloud = self.app._baidu_call(job_id, retry_key, f"下载第 {index + 1} 卷", download_once, kind="download")
        self.app._phase(job_id, "verifying")
        self._paths(job, volume)
        identity = self.s.file_identity(temporary)
        size, md5, sha = self.app._hash_file(job_id, temporary, "archive_volume",
                                            f"校验下载的第 {index + 1} / {len(job['archive_files'])} 卷")
        expected = [item["md5"] for item in (volume, cloud) if self._md5_kind(item) == "hex"]
        needs_crc = not expected and self._md5_kind(cloud) == "baidu_obfuscated"
        if (size != volume["size"] or any(md5 != digest for digest in expected)
                or (not expected and not needs_crc) or self.s.file_identity(temporary) != identity):
            self.app._verification_failed(job_id)
            raise self.s.StoreError("下载分卷的大小或 MD5 校验失败，不会解压", 409)
        if final.exists() or final.is_symlink():
            raise self.s.StoreError("分卷目标出现未知文件，不会覆盖", 409)
        self.app._publish_hashed_file(job_id, temporary, final)
        self._save_volume(job_id, index, download_complete=True, cloud_file=cloud, cloud_verified=True,
                          verified=not needs_crc, file_identity=identity,
                          local_md5=md5, md5_verified=md5 if not needs_crc else None, sha256=sha,
                          verification_method="pending_archive_crc" if needs_crc else "md5_sha256")
        self._progress(job_id)

    def _manifest(self, job_id):
        job = self.app.db.get_job(job_id)
        cache = getattr(self.app._hash_runs, "archive_manifest", None)
        if self.app._hash_cache_supported and cache and cache["job_id"] == job_id:
            signatures = [(v["name"], self.s.file_signature(self._paths(job, v)[0])) for v in job["archive_files"]]
            if signatures != cache["signatures"]:
                raise self.s.StoreError("解压多包期间归档分卷发生变化，已保留文件", 409)
            return cache["source"], cache["manifest"]
        if job.get("source_kind") != "cloud_library" and job.get("download_backend") != "fnos" and not all(
                v.get("download_complete") or v.get("verified") for v in job["archive_files"]):
            fresh = self.validate(job["share_url"], job["share_pwd"], job["archive_source"], job["archive_files"], job_id=job_id)
            # Older records discarded the encoding before persistence. Refresh
            # that provenance only from the same revalidated share identity;
            # a decoded legacy value alone cannot authorize CRC fallback.
            for index, member in enumerate(fresh["members"]):
                previous = job["archive_files"][index]
                if "md5_encoding" not in previous and "md5_encoding" in member:
                    self._save_volume(job_id, index, **{k: member[k] for k in ("md5", "md5_encoding", "md5_raw")})
        reusable = sum(bool(v.get("download_complete") or v.get("verified")) for v in job["archive_files"])
        checked = 0
        for index in range(len(job["archive_files"])):
            self.app._checkpoint(job_id)
            volume = job["archive_files"][index]
            reusing = bool(volume.get("download_complete") or volume.get("verified"))
            if reusing:
                self.app._phase(job_id, "inspecting_archive", extraction={**job["extraction"],
                    "state": "verifying_volumes", "percent": None, "bytes": None, "total_bytes": None,
                    "checked_volumes": checked, "total_volumes": reusable})
            self._download(job_id, index)
            if reusing:
                checked += 1
                current = self.app.db.get_job(job_id)
                self.app.db.update(job_id, extraction={**current["extraction"], "checked_volumes": checked})
        job = self.app.db.get_job(job_id)
        entry = next(v for v in job["archive_files"] if v["name"] == job["archive_source"]["name"])
        source, _ = self._paths(job, entry)
        self.app._phase(job_id, "inspecting_archive", extraction={**job["extraction"], "state": "inspecting", "percent": None})
        manifest = self.extractor.inspect(source, password=job.get("archive_password", ""), cancel=self.app.cancel_events[job_id])
        if any(v.get("verification_method") in {"pending_archive_crc", "archive_crc_sha256"} for v in job["archive_files"]):
            self.app._phase(job_id, "inspecting_archive", extraction={**job["extraction"], "state": "verifying_crc", "percent": None})
            last_crc = [0.0, None]
            def crc_progress(value):
                self.app._checkpoint(job_id)
                percent = value.get("percent")
                if percent == last_crc[1]:
                    return
                if time.monotonic() - last_crc[0] < .3 and percent != 100:
                    return
                with self.app.db.lock:
                    current = self.app.db.get_job(job_id)
                    self.app.db.update(job_id, extraction={**current["extraction"], "state": "verifying_crc",
                                                          "percent": percent, "bytes": None, "total_bytes": None})
                last_crc[:] = [time.monotonic(), percent]
            tested = self.extractor.verify_archive(source, password=job.get("archive_password", ""),
                                                   cancel=self.app.cancel_events[job_id], progress=crc_progress)
            if tested != manifest:
                raise self.s.StoreError("归档校验期间内容发生变化，不会解压或安装", 409)
            # Compare every volume after the complete archive test. A live hash
            # from this attempt is reusable only while all stat fields remain
            # unchanged; changed/unknown files still require a full read.
            volume_check = {**job["extraction"], "state": "verifying_volumes", "percent": None,
                            "bytes": None, "total_bytes": None, "checked_volumes": 0,
                            "total_volumes": len(job["archive_files"])}
            self.app._phase(job_id, "inspecting_archive", extraction=volume_check)
            for index, volume in enumerate(job["archive_files"]):
                self.app._checkpoint(job_id)
                path, _ = self._paths(job, volume)
                self._reuse_volume(volume, path, job_id=job_id,
                                   label=f"CRC 后复核第 {index + 1} / {len(job['archive_files'])} 卷")
                self.app.db.update(job_id, extraction={**volume_check, "checked_volumes": index + 1})
            self.app._checkpoint(job_id)
            with self.app.db.lock:
                current = self.app.db.get_job(job_id)
                for volume in current["archive_files"]:
                    if volume.get("verification_method") == "pending_archive_crc":
                        volume.update(verified=True, verification_method="archive_crc_sha256")
                job = self.app.db.update(job_id, archive_files=current["archive_files"],
                    archive={**current["archive"], "verification_method": "archive_crc_sha256",
                             "verification_note": "已通过完整归档测试与本地 SHA-256 校验；百度编码值未作为文件 MD5"})
        signatures = [(v["name"], self.s.file_signature(self._paths(job, v)[0])) for v in job["archive_files"]]
        if self.app._hash_cache_supported and getattr(self.app._hash_runs, "job_id", None) == job_id:
            self.app._hash_runs.archive_manifest = {"job_id": job_id, "source": source,
                                                   "manifest": manifest, "signatures": signatures}
        return source, manifest

    def run(self, job_id):
        job = self.app.db.get_job(job_id)
        directory, final, _ = self.app.job_paths(job, create=True)
        if job.get("download_verified"):
            self.app._reuse_download(job, final, verify_content=(job["mode"] == "download"))
            return final
        source, manifest = self._manifest(job_id)
        job = self.app.db.get_job(job_id)
        candidates = manifest["entries"]
        if not candidates:
            raise self.s.StoreError("压缩包内没有原始 PKG/FPKG；不处理嵌套压缩包、镜像或其他格式", 422)
        public = [{k: item[k] for k in ("id", "name", "size")} for item in candidates]
        extraction = {**job["extraction"], "packages": public, "state": "awaiting_package", "percent": None}
        self.app.db.update(job_id, archive_candidates=candidates, extraction=extraction)
        selected = job.get("archive_selected")
        if not selected and len(candidates) == 1:
            selected = candidates[0]["id"]
            self.app.db.update(job_id, archive_selected=selected)
        if not selected:
            self.app._phase(job_id, "awaiting_package", percent=None)
            return None
        candidate = next((c for c in candidates if c["id"] == selected), None)
        if candidate is None:
            raise self.s.StoreError("解压内容已变化，无法继续先前选择", 409)
        self.app._checkpoint(job_id)
        if shutil.disk_usage(self.app.root).free < candidate["size"] + 64 * 1024 * 1024:
            raise self.s.StoreError("NAS 空间不足以保留分卷并解压所选安装包", 409)
        identity = hashlib.sha256(str(selected).encode()).hexdigest()[:24]
        suffix = ".fpkg" if candidate["name"].lower().endswith(".fpkg") else ".pkg"
        filename = "package-" + identity + suffix
        target, temporary = directory / filename, directory / ("." + filename + ".part")
        if target.exists() or target.is_symlink():
            raise self.s.StoreError("解压目标已有未校验文件，不会覆盖", 409)
        if temporary.exists() or temporary.is_symlink():
            if job.get("extraction_temp") != str(temporary) or not job.get("extraction_temp_owned") or temporary.is_symlink():
                raise self.s.StoreError("解压临时文件未归属到任务", 409)
            self.s.file_identity(temporary)
            temporary.unlink()
        extraction.update(state="extracting", percent=0, bytes=0, total_bytes=candidate["size"], selected_name=candidate["name"])
        self.app._phase(job_id, "extracting", extraction=extraction, extraction_temp=str(temporary), extraction_temp_owned=True)
        last = [0.0]
        def progress(value):
            self.app._checkpoint(job_id)
            if time.monotonic() - last[0] > .3 or value.get("percent") == 100:
                last[0] = time.monotonic()
                self.app.db.update(job_id, extraction={**extraction, **value})
        result = self.extractor.extract(source, candidate, temporary, password=job.get("archive_password", ""),
                                        cancel=self.app.cancel_events[job_id], progress=progress)
        self.app._checkpoint(job_id)
        self.app.job_paths(job)
        file_identity = self.s.file_identity(temporary)
        if temporary.stat().st_size != candidate["size"] or result["size"] != candidate["size"]:
            raise self.s.StoreError("解压后的安装包大小不匹配", 409)
        self.app._remember_file_hash(job_id, temporary, (result["size"], result["md5"], result["sha256"]),
                                    result.get("file_signature"))
        self.app._publish_hashed_file(job_id, temporary, target)
        self.app.db.update(job_id, filename=filename, file={"name": filename, "size": candidate["size"], "fs_id": job["archive_source"]["fs_id"]},
                           local_path=str(target), sha256=result["sha256"], local_md5=result["md5"], file_identity=file_identity,
                           download_verified=True, archive_password=job.get("archive_password", "") if job.get("package_bundle") else "", extraction_temp=None,
                           extraction={**extraction, "state": "completed", "bytes": candidate["size"], "percent": 100},
                           transfer={"bytes": 0, "total_bytes": candidate["size"], "percent": None})
        return target

    def select(self, job_id, data):
        with self.app.control_lock:
            job = self.app.db.get_job(job_id)
            if job["phase"] != "awaiting_package" or job_id in self.app.active_jobs or job.get("install_attempted") or job.get("cleaned_at"):
                raise self.s.StoreError("当前任务不能选择安装包", 409)
            value = data.get("package_id")
            if not isinstance(value, str) or value not in {c["id"] for c in job.get("archive_candidates", [])}:
                raise self.s.StoreError("请选择服务器列出的安装包")
            self.app.cancel_events[job_id] = threading.Event()
            job = self.app.db.update(job_id, archive_selected=value, phase="queued", error=None)
            self.app.wake.set()
            return self.app.public_job(job)

    def cleanup(self, job):
        """Return a fully verified manifest; StoreApp commits deletion later.

        Do not create missing directories or remove anything during hashing.
        The caller holds an exclusive task claim, not the global control lock.
        """
        directory, package, _ = self.app.job_paths(job)
        files = []
        if package.exists():
            files.append(self.app._cleanup_file(package, lambda: self.app._reuse_download(job, package), job, job))
        for record in self.app.bundles.cleanup_records(job):
            _, member, _ = self.app.job_paths(record)
            if member != package and member.exists():
                files.append(self.app._cleanup_file(member, lambda record=record, member=member:
                    self.app._reuse_download(record, member), job, record))
        volumes = directory / "volumes"
        if volumes.is_symlink() or (volumes.exists() and not volumes.is_dir()):
            raise self.s.StoreError("分卷目录不安全，自动清理已停止", 409)
        for volume in job["archive_files"]:
            final = volumes / self.s.valid_filename(volume["name"])
            if final.is_symlink():
                raise self.s.StoreError("分卷文件路径不安全，自动清理已停止", 409)
            if final.exists():
                files.append(self.app._cleanup_file(final, lambda volume=volume, final=final:
                    self._reuse_volume(volume, final, cancel=self.app.stop_event), job, volume))
        return files
