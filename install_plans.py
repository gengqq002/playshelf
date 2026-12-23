"""Durable, idempotent installation plans over the existing per-file jobs.

Selection labels describe user intent; only parsed package metadata establishes
the real package role. A plan never treats a finished download as an installed
dependency and never automatically resubmits an uncertain console operation.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import uuid

from component_installer import ComponentInstaller, package_role


ROLES = ("base", "update", "dlc", "unknown")
ROLE_LABELS = {"base": "游戏本体", "update": "升级补丁", "dlc": "DLC", "unknown": "待确认类型"}
ROLE_ORDER = {role: order for order, role in enumerate(ROLES)}


class InstallPlans:
    def __init__(self, app, api):
        self.app, self.api = app, api
        with self.app.db.lock, self.app.db.conn:
            self.app.db.conn.execute("""CREATE TABLE IF NOT EXISTS install_plans (
                id TEXT PRIMARY KEY, request_id TEXT NOT NULL UNIQUE,
                fingerprint TEXT NOT NULL, created_at TEXT NOT NULL, body TEXT NOT NULL)""")

    def _error(self, message, status=400):
        return self.api.StoreError(message, status)

    def _record(self, plan_id):
        with self.app.db.lock:
            row = self.app.db.conn.execute("SELECT body FROM install_plans WHERE id=?", (plan_id,)).fetchone()
        if row is None:
            raise self._error("安装计划不存在", 404)
        return json.loads(row[0])

    def _normalise(self, data):
        allowed = {"request_id", "title", "share_url", "share_pwd", "mode", "components", "retain_hours"}
        if not isinstance(data, dict) or set(data) - allowed:
            raise self._error("安装计划字段无效")
        request_id = data.get("request_id")
        if not isinstance(request_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{16,128}", request_id):
            raise self._error("安装计划 request_id 须为 16 至 128 位字母、数字、连字符或下划线")
        title = data.get("title")
        if not isinstance(title, str) or not title.strip() or len(title) > 200:
            raise self._error("请填写 1 至 200 字的游戏名称")
        mode = data.get("mode", "download_install")
        if mode not in {"download", "download_install"}:
            raise self._error("安装计划模式无效")
        url, password = self.api.normalize_share(data.get("share_url"), data.get("share_pwd", ""))
        values = data.get("components")
        if not isinstance(values, list) or not 1 <= len(values) <= 102:
            raise self._error("请选择 1 至 102 个游戏组件")
        components, identities, counts = [], set(), {role: 0 for role in ROLES}
        for value in values:
            if not isinstance(value, dict) or set(value) - {"file", "archive", "archive_password", "role", "label"}:
                raise self._error("游戏组件字段无效")
            role = value.get("role", "unknown")
            if not isinstance(role, str) or role not in ROLES:
                raise self._error("组件类型必须为游戏本体、升级补丁、DLC 或待确认")
            counts[role] += 1
            if mode == "download_install" and role == "unknown":
                raise self._error("请先确认每一项是游戏本体、升级补丁还是 DLC，再提交安装")
            label = value.get("label") or ROLE_LABELS[role]
            if not isinstance(label, str) or not label.strip() or len(label) > 160:
                raise self._error("组件名称应为 1 至 160 字")
            file = value.get("file")
            if not isinstance(file, dict):
                raise self._error("请选择网盘安装包或完整压缩包")
            selected = {"name": self.api.valid_filename(file.get("name")),
                        "path": self.api.share_path(file.get("path")),
                        "size": self.api.integer(file.get("size"), "文件大小")}
            selected["fs_id"] = str(file.get("fs_id", ""))
            if not re.fullmatch(r"[1-9][0-9]*", selected["fs_id"]):
                raise self._error("游戏组件文件标识无效")
            if selected["fs_id"] in identities:
                raise self._error("同一个文件或压缩包不能在计划中重复选择", 409)
            identities.add(selected["fs_id"])
            archive = value.get("archive", False)
            if not isinstance(archive, bool):
                raise self._error("压缩包选择标记无效")
            archive_password = self.app.archives.password(value.get("archive_password", "")) if archive else ""
            components.append({"role": role, "label": label.strip(), "file": selected,
                               "archive": archive, "archive_password": archive_password})
        if counts["base"] > 1 or counts["update"] > 1 or counts["dlc"] > 100:
            raise self._error("同一计划最多选择一个本体、一个升级补丁和 100 个 DLC；其他版本请另建计划")
        # Downloads keep the same visible order, which also becomes the safe
        # installation order if the user later installs their cached packages.
        components.sort(key=lambda component: ROLE_ORDER[component["role"]])
        normalised = {"title": title.strip(), "share_url": url, "share_pwd": password,
                      "mode": mode, "components": components}
        if "retain_hours" in data:
            normalised["retain_hours"] = self.api.integer(data["retain_hours"], "保留小时数", -1, 87600)
        fingerprint = hashlib.sha256(json.dumps(normalised, ensure_ascii=False, sort_keys=True,
                                                separators=(",", ":")).encode()).hexdigest()
        return request_id, normalised, fingerprint

    def _replay(self, request_id, fingerprint):
        with self.app.db.lock:
            row = self.app.db.conn.execute("SELECT id,fingerprint FROM install_plans WHERE request_id=?", (request_id,)).fetchone()
        if row is None:
            return None
        if not hmac.compare_digest(row[1], fingerprint):
            raise self._error("这个安装计划标识已用于不同的选择，请重新确认后创建新计划", 409)
        return self.get(row[0])

    @staticmethod
    def _source_key(job):
        source = job.get("archive_source") or job["file"]
        return (job.get("share_url", ""),
                job.get("download_backend") if job.get("source_kind") == "cloud_library" else None,
                str(source.get("fs_id", "")))

    def create(self, data):
        request_id, normalised, fingerprint = self._normalise(data)
        with self.app.job_creation_lock:
            repeated = self._replay(request_id, fingerprint)
            if repeated is not None:
                return repeated
            self.app.cloud.job_guard()
            with self.app.control_lock:
                settings = {"download_backend": self.app.db.setting("download_backend", "bdpan"),
                            "download_subdir": self.app.db.setting("download_subdir", ""),
                            "retain_hours": normalised.get("retain_hours", self.app.db.setting("retain_hours", 24))}
            plan_id, created_at = uuid.uuid4().hex, self.api.timestamp()
            pending = []
            for order, component in enumerate(normalised["components"]):
                body = {key: normalised[key] for key in ("share_url", "share_pwd", "title", "mode")}
                body.update({key: component[key] for key in ("file", "archive", "archive_password")})
                if "retain_hours" in normalised:
                    body["retain_hours"] = normalised["retain_hours"]
                job = self.app._create_job(body, persist=False)
                job.update(plan_id=plan_id, component_role=component["role"], component_order=order,
                           component_label=component["label"])
                pending.append(job)
            plan = {"id": plan_id, "title": normalised["title"], "mode": normalised["mode"],
                    "created_at": created_at, "updated_at": created_at,
                    "job_ids": [job["id"] for job in pending], "bound_title_id": None}
            # No network calls while the database transaction is held. Direct
            # SQL is deliberate: Database.save_job has its own commit boundary.
            with self.app.control_lock, self.app.db.lock, self.app.db.conn:
                active = {self._source_key(job) for job in self.app.db.items("jobs")
                          if job["phase"] not in self.api.TERMINAL}
                for job in pending:
                    self.app.cloud.job_guard(job)
                    if any(job.get(key) != value for key, value in settings.items()):
                        raise self._error("确认计划期间下载方式或存储设置已更改，请重新确认后提交", 409)
                    key = self._source_key(job)
                    if key in active:
                        raise self._error("计划中的文件已有未结束任务，请先查看现有任务", 409)
                    active.add(key)
                self.app.db.conn.execute("INSERT INTO install_plans VALUES (?,?,?,?,?)",
                                         (plan_id, request_id, fingerprint, created_at, json.dumps(plan, ensure_ascii=False)))
                for job in pending:
                    self.app.db.conn.execute("INSERT INTO jobs VALUES (?,?,?,?)",
                                             (job["id"], job["phase"], job["created_at"], json.dumps(job, ensure_ascii=False)))
            self.app.wake.set()
            return self.get(plan_id)

    def _dependencies(self, job, plan):
        role = job.get("component_role")
        needed = {"base"} if role == "update" else {"base", "update"} if role == "dlc" else set()
        jobs = [self.app.db.get_job(identity) for identity in plan["job_ids"] if identity != job["id"]]
        return [candidate for candidate in jobs if candidate.get("component_role") in needed]

    def _skipped_base_verified(self, job, plan, address=None):
        evidence = plan.get("existing_base") or {}
        return (job.get("component_role") == "base" and job.get("phase") == "skipped"
                and job.get("download_skipped") is True and job.get("installation_verified") is True
                and evidence.get("base_job_id") == job["id"]
                and evidence.get("method") == "existing_console_base"
                and evidence.get("title_id") == plan.get("bound_title_id")
                and evidence.get("address") == (address or job.get("console_address") or self.app.db.setting("ps5_addr"))
                and bool(evidence.get("title_id")))

    def _base_to_replace(self, plan):
        jobs = [self.app.db.get_job(identity) for identity in plan["job_ids"]]
        bases = [candidate for candidate in jobs if candidate.get("component_role") == "base"]
        if len(bases) != 1:
            raise self._error("此计划没有唯一的游戏本体任务，无法切换为已有本体", 409)
        job = bases[0]
        if (job["id"] in self.app.active_jobs or job["id"] in self.app.cleanup_jobs
                or job.get("phase") not in {"queued", "cancelled", "failed", "interrupted", "ready_to_install", "skipped"}
                or job.get("install_attempted") or job.get("engine_job")):
            raise self._error("请先停止本体任务并等待停止完成；已提交安装的本体不能改为跳过", 409)
        states = job.get("fnos_downloads") or {}
        if not isinstance(states, dict) or any(not isinstance(state, dict) or (
                state.get("submit_attempted") and state.get("pause_confirmed") is not True
                and state.get("phase") != "handed_off") for state in states.values()):
            raise self._error("飞牛下载尚未确认停止写入，请先停止远端任务并完成核验", 409)
        return job

    def _bindable_jobs(self, plan, address):
        jobs = [self.app.db.get_job(identity) for identity in plan["job_ids"]]
        if any((job.get("console_address") and job["console_address"] != address)
               or ((job.get("install_attempted") or job.get("engine_job")) and job.get("console_address") != address)
               for job in jobs):
            raise self._error("计划已有组件绑定其他主机或安装地址未明确，不能混用已有本体", 409)
        return jobs

    def _registered_base(self, address, title_id):
        inventory = self.app.console._apps(address)
        if (not isinstance(inventory, dict) or inventory.get("incomplete") is not False
                or inventory.get("registered_unavailable") is not False
                or inventory.get("registration_complete") is not True
                or not isinstance(inventory.get("titles"), list)):
            raise self._error("主机库存或系统登记不完整，不能确认已有本体", 409)
        matches = [row for row in inventory["titles"] if isinstance(row, dict) and row.get("title_id") == title_id]
        if (len(matches) != 1 or matches[0].get("registration_verified") is not True
                or matches[0].get("origin") != "pkg" or matches[0].get("image_backed") is not False
                or matches[0].get("system") is not False):
            raise self._error("未找到唯一且已在系统登记的 PKG 本体；挂载、目录或系统条目不能替代", 409)
        return {key: matches[0].get(key) for key in ("title_id", "app_id", "origin", "image_backed", "system")}

    def use_installed_base(self, plan_id, data):
        """Bind a confirmed console base without downloading or comparing source bytes."""
        if not isinstance(data, dict) or set(data) != {"title_id"}:
            raise self._error("请只提交要使用的已安装游戏 Title ID")
        title_id = data["title_id"]
        if not isinstance(title_id, str) or not re.fullmatch(r"[A-Z]{4}[0-9]{5}", title_id):
            raise self._error("已安装游戏的 Title ID 无效")
        # Reserve the control operation so the queue cannot start this base
        # while console evidence is read. No database lock spans network calls.
        with self.app.job_creation_lock, self.app.control_lock:
            plan = self._record(plan_id)
            if plan.get("bound_title_id") and plan["bound_title_id"] != title_id:
                raise self._error("已有本体与计划绑定的游戏标识不同，不能混用", 409)
            previous = plan.get("existing_base") or {}
            if previous.get("title_id") == title_id and previous.get("base_job_id") in plan["job_ids"]:
                previous_job = self.app.db.get_job(previous["base_job_id"])
                if (previous_job.get("phase") == "skipped" and previous_job.get("component_role") == "base"
                        and previous_job.get("download_skipped") is True and previous_job.get("installation_verified") is True):
                    return self.get(plan_id)  # Later patches may legitimately change the installed version.
            job = self._base_to_replace(plan)
            address = self.app.db.setting("ps5_addr")
            if not address or self.app.connection.mutating:
                raise self._error("请先完成 PS5 连接与配对，再选择已有本体", 409)
            self._bindable_jobs(plan, address)
            registered = self._registered_base(address, title_id)
            inventory = self.app.engine.installed(address, title_id)
            if (not isinstance(inventory, dict) or inventory.get("title_id") != title_id
                    or not isinstance(inventory.get("artifacts"), list)):
                raise self._error("主机未返回完整且一致的本体安装文件记录", 409)
            content = re.compile(r"[A-Z]{2}[0-9]{4}-" + re.escape(title_id) + r"_[0-9]{2}-[A-Za-z0-9_-]{16}")
            artifacts = [item for item in inventory["artifacts"] if isinstance(item, dict)
                         and item.get("kind") == "base"]
            if (len(artifacts) != 1 or type(artifacts[0].get("size")) is not int or artifacts[0]["size"] <= 0
                    or not re.fullmatch(r"[0-9a-fA-F]{64}", str(artifacts[0].get("fingerprint", "")))
                    or not content.fullmatch(str(artifacts[0].get("content_id", "")))
                    or not ComponentInstaller._path_matches(artifacts[0], title_id, "base")):
                raise self._error("没有可核验的唯一游戏本体文件，不能跳过本体下载", 409)
            artifact = {key: artifacts[0][key] for key in ComponentInstaller._ARTIFACT_KEYS}
            package = {"title_id": title_id, "content_id": artifact["content_id"],
                       "fingerprint": artifact["fingerprint"], "category": "gd",
                       "package_type": "PS5GD" if title_id.startswith("PPSA") else "PS4GD"}
            preflight = self.app.engine.preflight(address, package, artifact["size"])
            if (not isinstance(preflight, dict) or preflight.get("state") != "installed"
                    or preflight.get("title_id") != title_id or preflight.get("category") != "gd"
                    or not isinstance(preflight.get("installed_artifacts"), list)
                    or not any(isinstance(other, dict) and all(other.get(key) == value for key, value in artifact.items())
                               for other in preflight["installed_artifacts"])
                    or self._registered_base(address, title_id) != registered):
                raise self._error("两次主机本体核验结果不一致，请刷新主机状态后重试", 409)
            current = self._base_to_replace(self._record(plan_id))
            if current != job or self.app.db.setting("ps5_addr") != address:
                raise self._error("核验期间任务或主机配置发生变化，请重试", 409)
            checked_at = self.api.timestamp()
            evidence = {"method": "existing_console_base", "title_id": title_id, "address": address,
                        "base_job_id": job["id"], "checked_at": checked_at, "registration": registered,
                        "artifact": artifact, "source_package_compared": False,
                        "note": "已核验主机现有本体；未下载或比较此次分享的本体安装包"}
            plan.update(existing_base=evidence, bound_title_id=title_id, updated_at=checked_at)
            job.update(phase="skipped", download_skipped=True, download_verified=False,
                       installation_verified=True, completed_at=checked_at, updated_at=checked_at,
                       console_address=address,
                       skipped_reason=evidence["note"], cleanup_at=None, error=None, percent=None,
                       installation={"state": "existing_verified", "reused": True, "verdict": "reused",
                                     "path": artifact["path"], "medium": "M.2" if artifact["path"].startswith("/mnt/ext1/") else "主机存储"})
            with self.app.db.lock, self.app.db.conn:
                bound_jobs = self._bindable_jobs(plan, address)
                self.app.db.conn.execute("UPDATE install_plans SET body=? WHERE id=?", (json.dumps(plan, ensure_ascii=False), plan_id))
                self.app.db.conn.execute("UPDATE jobs SET phase=?,body=? WHERE id=?", ("skipped", json.dumps(job, ensure_ascii=False), job["id"]))
                for child in bound_jobs:
                    if child["id"] != job["id"] and not (child.get("phase") == "completed" and child.get("installation_verified") is True):
                        child.update(console_address=address, updated_at=checked_at)
                        self.app.db.conn.execute("UPDATE jobs SET body=? WHERE id=?", (json.dumps(child, ensure_ascii=False), child["id"]))
        self.app.wake.set()
        return self.get(plan_id)

    def eligibility(self, job):
        if not job.get("plan_id") or job.get("mode") == "download":
            return True, None
        try:
            plan = self._record(job["plan_id"])
            if job["id"] not in plan["job_ids"]:
                return False, "任务不属于该安装计划，请核对任务记录"
            if job.get("component_role") not in {"base", "update", "dlc"}:
                return False, "需要先确认组件类型，才能继续安装"
            for dependency in self._dependencies(job, plan):
                if dependency.get("phase") == "completed" and dependency.get("installation_verified") is True:
                    continue
                if self._skipped_base_verified(dependency, plan, job.get("console_address") or self.app.db.setting("ps5_addr")):
                    continue
                label = dependency.get("component_label") or ROLE_LABELS.get(dependency.get("component_role"), "前置组件")
                if dependency.get("phase") in {"failed", "interrupted", "cancelled"}:
                    return False, f"等待修复前置组件：{label}；它尚未完成安装核验"
                if dependency.get("phase") == "awaiting_package":
                    return False, f"等待为前置组件选择安装包：{label}"
                return False, f"等待前置组件安装并核验完成：{label}"
        except self.api.StoreError:
            return False, "安装计划或前置组件记录缺失，请先核对任务"
        return True, None

    def public_job_fields(self, job):
        if not job.get("plan_id"):
            return {}
        ready, reason = self.eligibility(job)
        if job.get("phase") == "completed" and job.get("installation_verified") is True:
            ready, reason = True, None
        elif job.get("phase") == "skipped":
            try:
                if self._skipped_base_verified(job, self._record(job["plan_id"])):
                    ready, reason = True, None
            except self.api.StoreError:
                pass
        return {"plan_id": job["plan_id"], "component_role": job.get("component_role", "unknown"),
                "component_order": job.get("component_order", 0), "component_label": job.get("component_label", ""),
                "download_skipped": job.get("download_skipped") is True, "skipped_reason": job.get("skipped_reason"),
                "dependency_state": "ready" if ready else "blocked", "blocked_reason": reason}

    def _public(self, plan):
        jobs = [self.app.db.get_job(identity) for identity in plan["job_ids"]]
        components = [{**self.app.public_job(job), **self.public_job_fields(job)} for job in jobs]
        satisfied = [self._skipped_base_verified(job, plan) or
                     (job.get("phase") == "completed" and job.get("installation_verified") is True) for job in jobs]
        all_installed = bool(jobs) and all(satisfied)
        all_downloaded = bool(jobs) and all(self._skipped_base_verified(job, plan) or
            (job.get("phase") in {"ready_to_install", "completed"} and job.get("download_verified") is True) for job in jobs)
        if all_installed:
            status = "completed"
        elif all_downloaded:
            status = "ready_to_install"
        elif any(job.get("phase") in self.api.RUNNING for job in jobs):
            status = "running"
        elif any(job.get("phase") in {"failed", "cancelled", "interrupted", "awaiting_package"} for job in jobs):
            status = "blocked"
        elif any(item["dependency_state"] == "blocked" for item in components) and not any(
                job.get("phase") == "queued" and item["dependency_state"] == "ready"
                for job, item in zip(jobs, components)):
            status = "blocked"
        else:
            status = "queued"
        return {"id": plan["id"], "title": plan["title"], "mode": plan["mode"],
                "created_at": plan["created_at"], "updated_at": max([plan["updated_at"]] + [job["updated_at"] for job in jobs]),
                "status": status, "component_count": len(components), "components": components,
                "installed_count": sum(satisfied),
                "blocked_count": sum(item["dependency_state"] == "blocked" for item in components),
                "existing_base": {key: plan["existing_base"].get(key) for key in
                                  ("title_id", "checked_at", "method", "artifact", "source_package_compared", "note")}
                                  if plan.get("existing_base") else None,
                "title_id": plan.get("bound_title_id")}

    def get(self, plan_id):
        return self._public(self._record(plan_id))

    def list(self):
        with self.app.db.lock:
            identities = [row[0] for row in self.app.db.conn.execute("SELECT id FROM install_plans ORDER BY created_at DESC,rowid DESC")]
        return [self.get(identity) for identity in identities]

    def validate_package(self, job, package):
        if not job.get("plan_id"):
            return
        if not isinstance(package, dict):
            raise self._error("安装包元数据无效，已停止", 409)
        role = job.get("component_role")
        actual = package_role(package)
        if role not in {"base", "update", "dlc"} or actual != role:
            raise self._error("实际安装包类型与所选组件不符，已停止；请核对本体、升级补丁和 DLC", 409)
        title_id = package.get("title_id")
        if not isinstance(title_id, str) or not re.fullmatch(r"[A-Z0-9]{9}", title_id):
            raise self._error("安装包未提供有效的游戏标识，已停止", 409)
        with self.app.control_lock, self.app.db.lock, self.app.db.conn:
            plan = self._record(job["plan_id"])
            if job["id"] not in plan["job_ids"]:
                raise self._error("组件与安装计划记录不一致，已停止", 409)
            if role in {"base", "update"}:
                bound = plan.get("bound_title_id")
                if bound and bound != title_id:
                    raise self._error("本体与升级补丁的游戏标识不同，不能混合安装", 409)
                if not bound:
                    plan.update(bound_title_id=title_id, updated_at=self.api.timestamp())
                    self.app.db.conn.execute("UPDATE install_plans SET body=? WHERE id=?",
                                             (json.dumps(plan, ensure_ascii=False), plan["id"]))
            # A DLC can have its own Title ID. Its category establishes its role,
            # not its parent game. Current package metadata has no parent ID;
            # the selected group must not be represented as verified parentage.
