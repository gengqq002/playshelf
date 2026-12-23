"""Owner-configured download channels, isolated from live job progress locks."""
import os
from pathlib import Path
import secrets
import threading

from cloud_accounts import CloudAccounts
from cloud_settings import CloudSettings, CloudSettingsError
from fnos_download import FnosError, _authorized_account
from fnos_store import FnosStore


class CloudControl:
    def __init__(self, app):
        self.app = app
        self.settings = CloudSettings(app.db, app.root, app.config.data_dir)
        self.lock = threading.RLock()
        self.auth = None  # Construct lazily: ordinary startup never starts login.
        self.auth_id = None

    def rebuild_fnos(self):
        self.app.fnos = FnosStore(self.app.root, self.app.config.data_dir,
                                  env=self.settings.fnos_env())

    def _busy_jobs(self, channel):
        terminal = {"completed", "skipped", "failed", "cancelled", "interrupted", "ready_to_install"}
        for job in self.app.db.items("jobs"):
            affected = job.get("download_backend", "bdpan") == channel
            if not affected:
                continue
            # An unconfirmed remote stop remains unsafe even if locally terminal.
            # Skipping a base is a local installation-plan decision, not a
            # downloader result: require the same explicit stop/handoff evidence
            # as use_installed_base, even if a receipt is labelled "paused".
            settled = {"handed_off"} if job.get("phase") == "skipped" else {"paused", "stopped", "failed", "handed_off"}
            unresolved = any(r.get("submit_attempted") and r.get("pause_confirmed") is not True
                and r.get("phase") not in settled
                for r in (job.get("fnos_downloads") or {}).values())
            if unresolved or (job.get("phase") not in terminal and not job.get("download_verified")):
                return True
        return False

    def busy(self, channel=None):
        return bool(self.auth and self.auth.busy(channel))

    def _guard(self, channel):
        if self._busy_jobs(channel):
            raise CloudSettingsError("还有排队或下载中的任务使用此账号；请等下载结束后修改连接或授权", 409)
        if self.busy():
            raise CloudSettingsError("请先完成或取消当前授权，再修改网盘配置", 409)

    def revisions(self):
        return {channel: self.app.db.setting("cloud_revision_" + channel, 0)
                for channel in ("bdpan", "fnos")}

    def _bump(self, channel):
        self.app.db.set_setting("cloud_revision_" + channel, self.revisions()[channel] + 1)

    def job_guard(self, job=None):
        if job and (job.get("download_verified") or job.get("engine_job")):
            return  # Local installation/reconciliation needs no cloud account.
        channel = job.get("download_backend", "bdpan") if job else None
        if self.busy(channel):
            raise CloudSettingsError("账号授权正在进行，请完成或取消后再创建或恢复下载", 409)
        if job and not job.get("download_verified") and not job.get("engine_job"):
            current = self.revisions()
            # Pre-Web-configuration jobs belong to the original account set.
            # Do not rewrite completed/history rows merely to migrate metadata.
            old = job.get("cloud_revisions", {"bdpan": 0, "fnos": 0})
            if old.get(channel) != current[channel]:
                raise CloudSettingsError("任务创建后网盘账号或连接已修改，不能混用旧下载记录；文件已保留，请重新选择资源创建任务", 409)

    def config(self):
        result = self.settings.config()
        result["busy"] = self.busy()
        result["active_auth"] = self.auth.status(self.auth_id) if self.auth_id and result["busy"] else None
        result["locked_channels"] = [c for c in ("bdpan", "fnos") if self._busy_jobs(c)]
        result["fnos"]["local_root"] = str(self.app.root / ".fnos-staging")
        return result

    def update(self, data):
        if not isinstance(data, dict):
            raise CloudSettingsError("网盘配置应为对象")
        with self.lock, self.app.job_creation_lock:
            if set(data) == {"fnos"}:
                self._guard("fnos")
                previous = self.settings.config()["fnos"]
                candidate = self.settings.prepare_fnos(data["fnos"])
                if candidate != previous:
                    # Durable barrier precedes any credential/config mutation.
                    self._bump("fnos")
                self.settings.update_fnos(data["fnos"])
                if self.settings.config()["fnos"] != previous:
                    self.rebuild_fnos()
            elif set(data) == {"provider", "default_channel"}:
                channel = data["default_channel"]
                self.settings.validate_default(data["provider"], channel)
                if self.busy():
                    raise CloudSettingsError("请先结束当前授权再选择下载方式", 409)
                if channel == "fnos":
                    self.app.fnos.require_available()
                self.settings.set_default(data["provider"], channel)
            else:
                raise CloudSettingsError("包含不支持的网盘配置字段")
        return self.config()

    def bind(self):
        with self.lock, self.app.job_creation_lock:
            self._guard("fnos")
            if not self.app.fnos.client:
                raise CloudSettingsError("请先保存飞牛地址并授权", 409)
            uk = _authorized_account(self.app.fnos.client, None)
            if self.settings.config()["fnos"].get("expected_uk") != uk:
                self._bump("fnos")
                self.settings.set_account_uk(uk)
                self.rebuild_fnos()
        return self.config()

    def verify_mapping(self):
        with self.lock, self.app.job_creation_lock:
            self._guard("fnos")
            self.app.check_storage()
            fnos = self.app.fnos
            if not fnos.client or not fnos.remote_root:
                raise CloudSettingsError("请先保存飞牛地址和下载目录", 409)
            # A deployment must provide this directory. Never create a fallback
            # when the intended mount is missing, nor chmod an existing share.
            root = self.app.root / ".fnos-staging"
            if (not root.is_dir() or root.is_symlink()
                    or root.resolve().parent != self.app.root.resolve()):
                raise CloudSettingsError("请先在 NAS 下载根目录准备 .fnos-staging 共享目录，再验证映射", 409)
            marker = fnos.marker or secrets.token_hex(16)
            path = root / (".playshelf-map-" + marker)
            created = False
            if not path.exists() and not path.is_symlink():
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
                with os.fdopen(fd, "wb") as stream:
                    stream.write(marker.encode("ascii"))
                    stream.flush()
                    os.fsync(stream.fileno())
                created = True
            original = fnos.marker
            fnos.marker = marker
            try:
                fnos.verify_mapping()
            except Exception:
                fnos.marker = original
                # Remove only the marker created by this attempt, and only if
                # it remains the same ordinary file with the same contents.
                if created and not path.is_symlink() and path.is_file() and path.read_bytes() == marker.encode("ascii"):
                    path.unlink()
                raise
            if marker != original:
                self._bump("fnos")
            self.settings.update_fnos({"mapping_id": marker})
            self.rebuild_fnos()
        return self.config()

    def invalidate_accounts(self):
        self.app.cloud_accounts = CloudAccounts(self.app.baidu)
        self.app.baidu.authenticated = None
        self.app.baidu.auth_checked_at = 0
        self.rebuild_fnos()

    def start_auth(self, data):
        from cloud_authorization import CloudAuthorization
        if not isinstance(data, dict) or set(data) != {"channel", "accepted"}:
            raise CloudSettingsError("请选择下载通道并确认官方授权须知")
        channel = data["channel"]
        if not isinstance(channel, str) or channel not in {"bdpan", "fnos"}:
            raise CloudSettingsError("此下载通道尚未接入账号授权", 409)
        if data["accepted"] is not True:
            raise CloudSettingsError("请先阅读并确认官方授权须知")
        with self.lock, self.app.job_creation_lock:
            self._guard(channel)
            config = getattr(self.app.fnos.client, "config", None) if self.app.fnos.client else None
            if channel == "fnos" and not config:
                raise CloudSettingsError("请先保存飞牛连接地址", 409)
            if self.auth is None:
                self.auth = CloudAuthorization(bdpan_command=self.app.config.bdpan_command,
                    bdpan_auth_dir=os.environ.get("BDPAN_CONFIG_DIR", str(self.app.config.data_dir / "bdpan")),
                    on_success=lambda channel: self.invalidate_accounts())
            self._bump(channel)
            session = self.auth.start(channel, accepted=True, fnos_config=config)
            self.auth_id = session["id"]
            return session

    def auth_action(self, identity, action="status", data=None):
        if not self.auth:
            raise CloudSettingsError("授权会话不存在或服务已重启，请重新发起授权", 404)
        if action == "status":
            return self.auth.status(identity)
        if action == "check" and isinstance(data, dict) and not data:
            return self.auth.check(identity)
        if action == "cancel":
            if data:
                raise CloudSettingsError("取消授权不接受额外参数")
            return self.auth.cancel(identity)
        if action == "code" and isinstance(data, dict) and set(data) == {"code"}:
            return self.auth.submit(identity, data["code"])
        raise CloudSettingsError("授权操作参数无效")

    def close(self):
        if self.auth:
            self.auth.close()
