"""Previewed cleanup restricted to the application's mounted download storage."""
from __future__ import annotations

import os
import posixpath
from datetime import datetime, timezone
from pathlib import Path
import secrets
import shutil
import stat
import time


class CacheError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


class CacheManager:
    def __init__(self, app):
        self.app = app
        self.previews = {}

    def _path(self, value, allow_root=False):
        if not isinstance(value, str) or len(value) > 2000 or "\\" in value:
            raise CacheError("缓存路径无效")
        parts = value.split("/") if value else []
        if (not parts and not allow_root) or any(p in {"", ".", ".."} or p.startswith(".") for p in parts):
            raise CacheError("不能操作存储根目录、隐藏目录或相对跳转")
        self.app.check_storage()
        current = self.app.root
        for part in parts:
            current = current / part
            if current.is_symlink():
                raise CacheError("不支持符号链接缓存", 409)
        if not current.resolve().is_relative_to(self.app.root_resolved):
            raise CacheError("缓存路径超出挂载目录", 409)
        return current

    def _jobs(self, relative):
        target = self.app.root / relative
        matches = []
        for job in self.app.db.items("jobs"):
            directory = self.app.root / job.get("download_subdir", "") / job["id"]
            if target == directory or target in directory.parents or directory in target.parents:
                matches.append(job)
        return matches

    def _guard(self, relative):
        jobs = self._jobs(relative)
        for job in jobs:
            if job.get("download_backend") == "fnos" and any(
                    s.get("submit_attempted") and s.get("pause_confirmed") is not True
                    and s.get("phase") not in {"paused", "stopped", "failed", "handed_off"}
                    for s in (job.get("fnos_downloads") or {}).values()):
                raise CacheError("飞牛远端任务尚未确认停写，不能清理关联任务", 409)
            if job["id"] in self.app.active_jobs or job["phase"] not in {"completed", "failed", "cancelled", "interrupted", "ready_to_install", "awaiting_package"}:
                raise CacheError("包含正在使用或排队中的任务，不能清理", 409)
            if job.get("install_attempted") and not job.get("installation_verified"):
                raise CacheError("主机安装结果未确认，缓存需保留以便核验", 409)
        return jobs

    @staticmethod
    def _critical_paths(job, directory):
        """Objects whose removal invalidates a task's download/extraction state.

        Archive volumes remain essential even after selecting an extracted PKG.
        Paths from the persisted task are considered only within its own private
        directory; unrelated notes remain independently removable.
        """
        critical = {directory, directory / job["filename"], directory / ".owner",
                    directory / ("." + job["filename"] + ".part")}
        values = [job.get("local_path"), job.get("extraction_temp")]
        volumes = job.get("archive_files", [])
        if isinstance(volumes, list):
            for volume in volumes:
                if isinstance(volume, dict):
                    values.extend((volume.get("local_path"), volume.get("temporary_path")))
        for value in values:
            if not isinstance(value, str) or not value or len(value) > 8192:
                continue
            try:
                candidate = Path(value)
                if (candidate.is_absolute() and candidate.is_relative_to(directory)
                        and not any(part in {".", ".."} for part in candidate.parts)):
                    critical.add(candidate)
            except (ValueError, OSError):
                continue
        return critical

    @staticmethod
    def _identity(path):
        s = path.lstat()
        if stat.S_ISLNK(s.st_mode) or (not stat.S_ISREG(s.st_mode) and not stat.S_ISDIR(s.st_mode)):
            raise CacheError("清理范围含链接或特殊文件", 409)
        if stat.S_ISREG(s.st_mode) and s.st_nlink != 1:
            raise CacheError("清理范围含硬链接，已停止", 409)
        return [s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, stat.S_IFMT(s.st_mode)]

    def _manifest(self, relative):
        root = self._path(relative)
        if not root.exists():
            raise CacheError("缓存对象已不存在", 404)
        result = []
        stack = [(root, 0)]
        while stack:
            path, depth = stack.pop()
            if depth > 20 or len(result) >= 5000:
                raise CacheError("清理范围过大，请选择更小的子目录", 409)
            identity = self._identity(path)
            rel = path.relative_to(self.app.root).as_posix()
            if path.name in {".engine-staging", ".ps5-store-storage-id"}:
                raise CacheError("包含引擎或存储状态，不能清理", 409)
            directory = stat.S_ISDIR(identity[-1])
            result.append({"path": rel, "identity": identity, "is_dir": directory,
                           "size": 0 if directory else identity[2]})
            if directory:
                stack.extend((child, depth + 1) for child in sorted(path.iterdir(), reverse=True))
        return sorted(result, key=lambda x: x["path"])

    def list(self, relative=""):
        with self.app.control_lock:
            directory = self._path(relative, allow_root=True)
            if not directory.is_dir():
                raise CacheError("缓存目录不存在", 404)
            entries = []
            for path in sorted(directory.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
                if path.name.startswith("."):
                    continue
                rel = path.relative_to(self.app.root).as_posix()
                blocked, total, count = "", 0, 0
                jobs = self._jobs(rel)
                try:
                    self._guard(rel)
                    manifest = self._manifest(rel)
                    total = sum(x["size"] for x in manifest)
                    count = sum(not x["is_dir"] for x in manifest)
                except (CacheError, OSError) as exc:
                    blocked = str(exc) if isinstance(exc, CacheError) else "无法安全读取目录"
                s = path.lstat()
                entries.append({"path": rel, "name": path.name, "is_dir": path.is_dir() and not path.is_symlink(),
                                "size": total, "file_count": count, "modified_at": s.st_mtime,
                                "managed": bool(jobs), "job_id": jobs[0]["id"] if len(jobs) == 1 else None,
                                "phase": jobs[0]["phase"] if len(jobs) == 1 else None,
                                "can_delete": not bool(blocked), "blocked_reason": blocked})
                if len(entries) >= 1000:
                    break
            usage = shutil.disk_usage(self.app.root)
            # This read holds the job control lock. Full settings may contact
            # fnOS; use only local values so an outage cannot block job cancel.
            settings = {key: self.app.db.setting(key, default) for key, default in
                        (("download_subdir", ""), ("auto_cleanup", True), ("retain_hours", 24))}
            return {"root": str(self.app.root), "path": relative,
                    "parent": posixpath.dirname(relative) if relative else None,
                    "entries": entries, "usage": {"total_bytes": usage.total, "free_bytes": usage.free},
                    "settings": {k: settings[k] for k in ("download_subdir", "auto_cleanup", "retain_hours")},
                    "notice": "仅管理 NAS 下载挂载目录；清理不影响 PS5 游戏或百度云端副本。"}

    def preview(self, data):
        paths = data.get("paths")
        if not isinstance(paths, list) or not 1 <= len(paths) <= 100 or any(not isinstance(x, str) for x in paths):
            raise CacheError("请选择 1–100 个缓存对象")
        paths = sorted(set(paths))
        if any(b.startswith(a + "/") for a in paths for b in paths if a != b):
            raise CacheError("不能同时选择目录和它的子项")
        with self.app.control_lock:
            manifests, entries, jobs = {}, [], {}
            for path in paths:
                self._path(path)
                matched = self._guard(path)
                for job in matched:
                    jobs[job["id"]] = job
                manifest = self._manifest(path)
                manifests[path] = manifest
                entries.append({"path": path, "is_dir": manifest[0]["is_dir"],
                                "size": sum(x["size"] for x in manifest),
                                "file_count": sum(not x["is_dir"] for x in manifest)})
            now = time.time()
            self.previews = {k: v for k, v in self.previews.items() if v["expires_at"] > now}
            if len(self.previews) >= 100:
                raise CacheError("待确认操作过多，请稍后重试", 429)
            token = secrets.token_urlsafe(32)
            value = {"confirmation_token": token, "expires_at": now + 300, "entries": entries,
                     "total_bytes": sum(x["size"] for x in entries),
                     "file_count": sum(x["file_count"] for x in entries),
                     "warnings": ["这会删除选中的 NAS 本地文件，不能撤销。"]}
            if any(j["phase"] != "completed" for j in jobs.values()):
                value["warnings"].append("包含尚未安装成功的任务，清理后需要新建下载任务。")
            self.previews[token] = {**value, "manifests": manifests, "jobs": {k: v["updated_at"] for k, v in jobs.items()}}
            return value

    def clean(self, data):
        token = data.get("confirmation_token")
        if not isinstance(token, str):
            raise CacheError("缺少清理确认")
        with self.app.control_lock:
            preview = self.previews.pop(token, None)
            if not preview or preview["expires_at"] < time.time():
                raise CacheError("清理确认已过期或使用，请重新预览", 409)
            self.app.check_storage()
            for jobid, updated in preview["jobs"].items():
                if self.app.db.get_job(jobid)["updated_at"] != updated:
                    raise CacheError("任务状态已变化，请重新预览", 409)
            for relative, manifest in preview["manifests"].items():
                self._guard(relative)
                if self._manifest(relative) != manifest:
                    raise CacheError("预览后文件已变化，未执行清理", 409)
            removed_files = removed_bytes = removed_directories = 0
            touched_jobs = set()
            jobs = {jobid: self.app.db.get_job(jobid) for jobid in preview["jobs"]}
            # Individual removals only: no recursive shell commands or implicit traversal.
            items = [i for manifest in preview["manifests"].values() for i in manifest]
            for item in sorted(items, key=lambda i: (-i["path"].count("/"), Path(i["path"]).name == ".owner")):
                try:
                    self._remove_item(item)
                except (CacheError, OSError) as exc:
                    # A consumed token cannot be retried. Counts describe only successful
                    # removals; earlier task invalidations were committed immediately.
                    partial = bool(removed_files or removed_directories)
                    return {"ok": False, "status": "partial" if partial else "failed",
                            "removed_files": removed_files, "removed_bytes": removed_bytes,
                            "removed_directories": removed_directories,
                            "failed_path": item["path"], "requires_refresh": True,
                            "error": str(exc) if isinstance(exc, CacheError) else "文件删除失败，清理已停止",
                            "message": "请刷新剩余缓存并重新预览；已经删除的内容无法撤销。"}
                if item["is_dir"]:
                    removed_directories += 1
                else:
                    removed_files += 1
                    removed_bytes += item["size"]
                # Invalidate a task immediately after removing one of its essential
                # objects, not after the entire multi-selection operation completes.
                # Do not mark a job merely because its package was already absent.
                deleted = self.app.root / item["path"]
                for jobid, job in jobs.items():
                    if jobid in touched_jobs:
                        continue
                    directory = self.app.root / job.get("download_subdir", "") / jobid
                    critical = self._critical_paths(job, directory)
                    if deleted in critical:
                        self.app.db.update(jobid,
                            cleaned_at=job.get("cleaned_at") or datetime.now(timezone.utc).isoformat(),
                            cleanup_error="部分清理已发生；任务不能重试，请刷新并预览剩余缓存。")
                        touched_jobs.add(jobid)
            for jobid in touched_jobs:
                self.app.db.update(jobid, cleanup_error=None)
            return {"ok": True, "status": "cleaned", "removed_files": removed_files, "removed_bytes": removed_bytes,
                    "removed_directories": removed_directories}

    def _remove_item(self, item):
        """Remove one revalidated manifest item; never recursively follow paths."""
        path = self.app.root / item["path"]
        # Parent paths are checked each time; on Linux open each directory
        # O_NOFOLLOW and unlink relative to its fd to prevent link swapping.
        parts = Path(item["path"]).parts
        if os.name == "posix":
            fd = os.open(self.app.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                for part in parts[:-1]:
                    newfd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                    os.close(fd)
                    fd = newfd
                current = os.stat(parts[-1], dir_fd=fd, follow_symlinks=False)
                expected = item["identity"]
                if (current.st_dev, current.st_ino, stat.S_IFMT(current.st_mode)) != (expected[0], expected[1], expected[4]):
                    raise CacheError("文件在清理期间变化，已停止", 409)
                if item["is_dir"]:
                    os.rmdir(parts[-1], dir_fd=fd)
                else:
                    if [current.st_size, current.st_mtime_ns] != expected[2:4] or current.st_nlink != 1:
                        raise CacheError("文件在清理期间变化，已停止", 409)
                    os.unlink(parts[-1], dir_fd=fd)
            finally:
                os.close(fd)
        else:
            self._path(str(Path(item["path"]).parent).replace("\\", "/"), allow_root=True) if len(parts) > 1 else self.app.check_storage()
            current = self._identity(path)
            if current[:2] != item["identity"][:2] or (not item["is_dir"] and current != item["identity"]):
                raise CacheError("文件在清理期间变化，已停止", 409)
            path.rmdir() if item["is_dir"] else path.unlink()
