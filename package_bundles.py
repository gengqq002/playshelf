"""Several selected packages share one owned archive task and its volumes."""
from __future__ import annotations

import copy
import threading


class PackageBundles:
    SNAPSHOT = (
        "filename", "file", "local_path", "sha256", "local_md5", "file_identity", "download_verified",
        "verification_method", "package_integrity", "package", "console_address", "engine_job",
        "engine_receipt", "install_attempted", "installation", "installation_verified", "transfer",
        "extraction", "install_verification", "component_preflight", "completed_at",
    )

    def __init__(self, app, api):
        self.app, self.s = app, api

    def public(self, job):
        current = job.get("bundle_current")
        result = []
        for item in job.get("package_bundle", []):
            row = {key: item.get(key) for key in ("id", "name", "size", "state")}
            snapshot = job if item["id"] == current else item.get("snapshot", {})
            for key in ("package", "installation", "transfer", "extraction"):
                if snapshot.get(key) is not None:
                    row[key] = copy.deepcopy(snapshot[key])
            if item["id"] == current and item["state"] not in {"completed", "ready"}:
                row["phase"] = job["phase"]
                row["error"] = job.get("error")
            result.append(row)
        return result

    def select(self, job_id, data):
        with self.app.control_lock, self.app.db.lock:
            job = self.app.db.get_job(job_id)
            if (job["phase"] != "awaiting_package" or job_id in self.app.active_jobs
                    or job.get("install_attempted") or job.get("cleaned_at") or job.get("package_bundle")):
                raise self.s.StoreError("当前任务不能选择安装包", 409)
            ids = data.get("package_ids")
            candidates = {x["id"]: x for x in job.get("archive_candidates", [])}
            if (not isinstance(ids, list) or not 1 <= len(ids) <= 100
                    or any(not isinstance(x, str) or x not in candidates for x in ids)
                    or len(ids) != len(set(ids))):
                raise self.s.StoreError("请选择服务器列出的安装包，最多 100 项")
            if job.get("component_role") in {"base", "update"} and len(ids) > 1:
                raise self.s.StoreError("本体或升级补丁请选择一个对应版本；DLC 可以多选")
            items = [{**{key: candidates[value][key] for key in ("id", "name", "size")}, "state": "pending"}
                     for value in ids]
            self.app.cancel_events[job_id] = threading.Event()
            job = self.app.db.update(job_id, archive_selected=ids[0], package_bundle=items,
                                     bundle_current=ids[0], phase="queued", error=None)
        self.app.wake.set()
        return self.app.public_job(job)

    def _capture(self, job_id, state, changes=None):
        with self.app.db.lock:
            job = self.app.db.get_job(job_id)
            if not job.get("package_bundle"):
                return True
            snapshot = {key: copy.deepcopy(job.get(key)) for key in self.SNAPSHOT}
            snapshot.update(copy.deepcopy(changes or {}))
            items = job["package_bundle"]
            current = next((x for x in items if x["id"] == job.get("bundle_current")), None)
            if current is None:
                raise self.s.StoreError("压缩包安装清单与当前文件不一致", 409)
            current.update(state=state, snapshot=snapshot)
            self.app.db.update(job_id, package_bundle=items)
            return all(x["state"] == state for x in items)

    def completed(self, job_id, installation, verification):
        return self._capture(job_id, "completed", {"installation": installation,
            "install_verification": verification, "installation_verified": True})

    def downloaded(self, job_id):
        return self._capture(job_id, "ready")

    def _bound_address(self, job):
        """A console belongs to the whole bundle, not the current member.

        Old download snapshots can lack an address. An old completed snapshot
        can also recover a binding cleared by an earlier member transition.
        Never consult the mutable global default or rebind an existing receipt.
        """
        addresses = {job["console_address"]} if job.get("console_address") else set()
        addresses.update(item["snapshot"]["console_address"] for item in job.get("package_bundle", [])
                         if item.get("snapshot", {}).get("console_address"))
        if len(addresses) > 1:
            raise self.s.StoreError("压缩包成员绑定了不同主机，不能切换安装；原任务记录保留", 409)
        return next(iter(addresses), None)

    def advance(self, job_id):
        """Select the next member; never forget a completed install receipt."""
        with self.app.db.lock:
            job = self.app.db.get_job(job_id)
            items = job.get("package_bundle") or []
            if not items:
                return False
            done = {"ready", "completed"} if job["mode"] == "download" else {"completed"}
            next_item = next((x for x in items if x["state"] not in done), None)
            if next_item is None:
                if job.get("archive_password"):
                    self.app.db.update(job_id, archive_password="")
                return False
            if next_item["id"] == job.get("bundle_current"):
                return False
            address = self._bound_address(job)
            # A downloaded member can later be installed without extraction.
            values = copy.deepcopy(next_item.get("snapshot") or {})
            if not values:
                values = {key: None for key in self.SNAPSHOT}
                values.update(filename=job["archive_source"]["name"], file=dict(job["archive_source"]),
                              download_verified=False, install_attempted=False, installation_verified=False,
                              transfer={"bytes": 0, "total_bytes": next_item["size"], "percent": None},
                              installation={"state": "not_started", "verdict": None, "path": None},
                              extraction={**job["extraction"], "state": "not_started", "bytes": 0,
                                          "total_bytes": next_item["size"], "percent": None,
                                          "selected_name": next_item["name"]})
            values.update(archive_selected=next_item["id"], bundle_current=next_item["id"], console_address=address,
                          phase="validating", error=None, percent=None, verification=None,
                          cleanup_at=None, completed_at=None)
            self.app.db.update(job_id, **values)
            return True

    def prepare_install(self, job_id):
        """A downloaded bundle starts at its first still-uninstalled member."""
        with self.app.db.lock:
            job = self.app.db.get_job(job_id)
            if not job.get("package_bundle"):
                return
            items = job["package_bundle"]
            member = next((x for x in items if x["state"] != "completed"), None)
            if member is None:
                return
            values = copy.deepcopy(member.get("snapshot") or {})
            if not values:
                raise self.s.StoreError("所选安装包尚未解压完成", 409)
            address = self._bound_address(job)
            values.update(archive_selected=member["id"], bundle_current=member["id"], console_address=address,
                          mode="download_install", phase="queued", error=None, percent=None,
                          cleanup_at=None, verification=None)
            self.app.db.update(job_id, **values)

    def cleanup_records(self, job):
        """All selected package paths are owned by this one task directory."""
        return [{**job, **item["snapshot"]} for item in job.get("package_bundle", [])
                if item.get("snapshot", {}).get("download_verified")]
