"""Installation plans: atomic admission, durable replay and verified dependencies."""
from concurrent.futures import ThreadPoolExecutor
import copy
import json
import posixpath
import sqlite3
import threading
import unittest
from unittest.mock import patch

import server
import test_server as fixtures
from install_plans import InstallPlans
from test_archive_pipeline import ArchiveBaidu


REQUEST = "synthetic-install-plan-0001"


class InstallPlanTests(unittest.TestCase):
    def setUp(self):
        fixtures.StoreCase.setUp(self)
        self.plans = InstallPlans(self.app, server)
        self.files = [dict(fixtures.FILE, fs_id=str(1000 + index), name=name,
                           path="/" + role + "/" + name)
                      for index, (role, name) in enumerate((("base", "base.pkg"), ("update", "update.pkg"),
                                                          ("dlc", "expansion.pkg"), ("dlc", "bonus.pkg")))]
        self.browse_count = 0
        self.browse_hook = None
        def browse(url, password, path, page):
            self.browse_count += 1
            if self.browse_hook:
                self.browse_hook()
            return {"items": [dict(file) for file in self.files if posixpath.dirname(file["path"]) == path],
                    "page": page, "path": path, "has_more": False}
        self.app.baidu.browse = browse

    tearDown = fixtures.StoreCase.tearDown

    def body(self, roles=("base", "update", "dlc"), **changes):
        data = {"request_id": REQUEST, "title": "Synthetic game", "share_url": fixtures.SHARE,
                "share_pwd": "Z9qX", "mode": "download_install", "components": [
                    {"file": dict(self.files[index]), "role": role, "label": role + " component"}
                    for index, role in enumerate(roles)]}
        data.update(changes)
        return data

    def jobs(self, plan):
        return [self.app.db.get_job(component["id"]) for component in plan["components"]]

    def finish(self, job, **changes):
        return self.app.db.update(job["id"], phase="completed", installation_verified=True, download_verified=True, **changes)

    def package(self, role="base", title_id="CUSA00001"):
        category, package_type = {"base": ("gd", "PS4GD"), "update": ("gp", "PS4DP"), "dlc": ("ac", "PS4AC")}[role]
        return {"title_id": title_id, "content_id": "SYNTHETIC-CONTENT-ID", "category": category,
                "package_type": package_type, "app_ver": "01.00"}

    def stage_downloaded_package(self, job):
        _, final, _ = self.app.job_paths(job, create=True)
        final.write_bytes(fixtures.PAYLOAD)
        _, md5, sha = server.file_hashes(final)
        self.app.db.update(job["id"], download_verified=True, local_path=str(final),
                           local_md5=md5, sha256=sha, file_identity=server.file_identity(final))
        return final

    def installed_base_console(self):
        """Serve real ConsoleManager app.db/inventory reads with a synthetic base."""
        self.engine.present = True
        self.engine.artifacts = [{**self.engine.artifact(), "kind": "base"}]
        old_request = self.engine.request
        def request(path, data=None, timeout=15):
            if path.startswith("/api/ps5/apps/installed?"):
                return {**self.engine.apps(self.config.ps5_addr), "titles": [
                    {"title_id": "CDRR00001", "origin": "pkg", "image_backed": False, "system": False}]}
            return old_request(path, data, timeout)
        self.engine.request = request
        def preflight(address, package, size):
            self.engine.preflight_calls += 1
            return {"state": "installed", "title_id": "CDRR00001", "category": "gd",
                    "installed_artifacts": copy.deepcopy(self.engine.artifacts)}
        self.engine.preflight = preflight

    def test_use_installed_base_skips_download_and_releases_verified_dependencies(self):
        plan = self.plans.create(self.body())
        base, update, dlc = self.jobs(plan)
        self.installed_base_console()
        result = self.plans.use_installed_base(plan["id"], {"title_id": "CDRR00001"})
        saved = self.app.db.get_job(base["id"])
        self.assertEqual(saved["phase"], "skipped")
        self.assertTrue(saved["download_skipped"])
        self.assertTrue(saved["installation_verified"])
        self.assertFalse(saved["download_verified"])
        self.assertIsNone(saved["cleanup_at"])
        self.assertNotIn("package", saved)
        self.assertEqual(saved["installation"]["state"], "existing_verified")
        self.assertEqual(saved["installation"]["medium"], "M.2")
        self.assertFalse(result["existing_base"]["source_package_compared"])
        self.assertNotIn("address", result["existing_base"])
        self.assertEqual(result["title_id"], "CDRR00001")
        self.assertEqual(result["installed_count"], 1)
        self.assertEqual(self.plans.eligibility(update), (True, None))
        self.assertFalse(self.plans.eligibility(dlc)[0])
        self.finish(update)
        self.finish(dlc)
        self.assertEqual(self.plans.get(plan["id"])["status"], "completed")
        self.assertEqual(self.baidu.download_calls, [])
        self.assertEqual(self.engine.install_calls, [])

    def test_use_installed_base_replay_survives_later_patch_and_binds_game_identity(self):
        plan = self.plans.create(self.body())
        self.installed_base_console()
        first = self.plans.use_installed_base(plan["id"], {"title_id": "CDRR00001"})
        self.assertTrue(all(job.get("console_address") == self.config.ps5_addr for job in self.jobs(plan)))
        with patch.object(self.app.console, "_apps", side_effect=AssertionError("replay must not recheck old base")):
            self.assertEqual(self.plans.use_installed_base(plan["id"], {"title_id": "CDRR00001"}), first)
            with self.assertRaisesRegex(server.StoreError, "游戏标识不同"):
                self.plans.use_installed_base(plan["id"], {"title_id": "CDRR00002"})
        _, update, _ = self.jobs(plan)
        with self.assertRaisesRegex(server.StoreError, "游戏标识不同"):
            self.plans.validate_package(update, self.package("update", "CDRR00002"))
        self.plans.validate_package(update, self.package("update", "CDRR00001"))

    def test_use_installed_base_requires_stopped_task_and_no_uncertain_install(self):
        plan = self.plans.create(self.body())
        base = self.jobs(plan)[0]
        for change in ({"phase": "cancelling"}, {"phase": "downloading"},
                       {"phase": "failed", "install_attempted": True}, {"phase": "failed", "engine_job": "uncertain"}):
            self.app.db.save_job({**base, **change})
            with self.subTest(change=change), self.assertRaisesRegex(server.StoreError, "先停止"):
                self.plans.use_installed_base(plan["id"], {"title_id": "CDRR00001"})
        self.app.db.save_job(base)
        for held in (self.app.active_jobs, self.app.cleanup_jobs):
            held.add(base["id"])
            with self.assertRaises(server.StoreError):
                self.plans.use_installed_base(plan["id"], {"title_id": "CDRR00001"})
            held.remove(base["id"])
        self.assertEqual(self.plans.get(plan["id"])["title_id"], None)

    def test_use_installed_base_requires_fnos_confirmed_stop(self):
        plan = self.plans.create(self.body())
        base = self.jobs(plan)[0]
        self.installed_base_console()
        self.app.db.update(base["id"], phase="cancelled", download_backend="fnos", fnos_downloads={
            "volume": {"submit_attempted": True, "phase": "paused", "pause_confirmed": False}})
        with self.assertRaisesRegex(server.StoreError, "停止写入"):
            self.plans.use_installed_base(plan["id"], {"title_id": "CDRR00001"})
        self.app.db.update(base["id"], fnos_downloads={
            "volume1": {"submit_attempted": True, "phase": "handed_off"},
            "volume2": {"submit_attempted": True, "phase": "paused", "pause_confirmed": True}})
        result = self.plans.use_installed_base(plan["id"], {"title_id": "CDRR00001"})
        self.assertEqual(result["components"][0]["phase"], "skipped")

    def test_use_installed_base_rejects_missing_registration_or_incomplete_inventory(self):
        plan = self.plans.create(self.body())
        self.installed_base_console()
        for registered, complete in ((False, True), (True, False)):
            self.engine.registered, self.engine.complete_inventory = registered, complete
            with self.subTest(registered=registered, complete=complete), self.assertRaises(server.StoreError):
                self.plans.use_installed_base(plan["id"], {"title_id": "CDRR00001"})
        self.assertEqual(self.plans.get(plan["id"])["title_id"], None)

    def test_use_installed_base_rejects_bad_or_disagreeing_artifact(self):
        plan = self.plans.create(self.body())
        self.installed_base_console()
        original = dict(self.engine.artifacts[0])
        for changes in ({"kind": "patch"}, {"size": 0}, {"fingerprint": ""},
                        {"path": "/data/elsewhere.pkg"}, {"content_id": "invalid"}):
            self.engine.artifacts = [{**original, **changes}]
            with self.subTest(changes=changes), self.assertRaises(server.StoreError):
                self.plans.use_installed_base(plan["id"], {"title_id": "CDRR00001"})
        self.engine.artifacts = [original]
        self.engine.preflight = lambda *args: {"state": "installed", "title_id": "CDRR00001", "category": "gd",
            "installed_artifacts": [{**original, "fingerprint": "0" * 64}]}
        with self.assertRaisesRegex(server.StoreError, "两次"):
            self.plans.use_installed_base(plan["id"], {"title_id": "CDRR00001"})
        self.assertEqual(self.plans.get(plan["id"])["title_id"], None)

    def test_use_installed_base_atomic_save_and_only_base_can_satisfy_skip(self):
        plan = self.plans.create(self.body())
        base, update, dlc = self.jobs(plan)
        self.installed_base_console()
        self.app.db.conn.executescript("""CREATE TRIGGER reject_base_skip BEFORE UPDATE ON jobs
            WHEN NEW.phase='skipped' BEGIN SELECT RAISE(ABORT,'synthetic skip write failure'); END;""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.plans.use_installed_base(plan["id"], {"title_id": "CDRR00001"})
        self.assertEqual(self.plans.get(plan["id"])["title_id"], None)
        self.assertEqual(self.app.db.get_job(base["id"])["phase"], "queued")
        self.app.db.conn.execute("DROP TRIGGER reject_base_skip")
        self.plans.use_installed_base(plan["id"], {"title_id": "CDRR00001"})
        self.app.db.update(update["id"], phase="skipped", download_skipped=True, installation_verified=True)
        self.assertFalse(self.plans.eligibility(dlc)[0])
        self.assertNotEqual(self.plans.get(plan["id"])["status"], "completed")

    def test_existing_base_binding_keeps_children_on_original_console_after_default_changes(self):
        plan = self.plans.create(self.body())
        self.installed_base_console()
        self.plans.use_installed_base(plan["id"], {"title_id": "CDRR00001"})
        self.app.db.set_setting("ps5_addr", "192.0.2.10")
        update = self.jobs(plan)[1]
        self.assertEqual(update["console_address"], self.config.ps5_addr)
        self.assertTrue(self.plans.eligibility(update)[0])
        self.assertFalse(self.plans.eligibility({**update, "console_address": "192.0.2.10"})[0])
        with patch.object(self.app.console, "_apps", side_effect=AssertionError("replay must stay bound")):
            self.plans.use_installed_base(plan["id"], {"title_id": "CDRR00001"})
        self.assertEqual(self.jobs(plan)[1]["console_address"], self.config.ps5_addr)

    def test_use_installed_base_rejects_conflicting_or_uncertain_child_console(self):
        plan = self.plans.create(self.body())
        update = self.jobs(plan)[1]
        for changes in ({"console_address": "192.0.2.10"}, {"install_attempted": True, "console_address": None}):
            self.app.db.save_job({**update, **changes})
            with self.subTest(changes=changes), self.assertRaisesRegex(server.StoreError, "其他主机|地址未明确"):
                self.plans.use_installed_base(plan["id"], {"title_id": "CDRR00001"})
        self.assertIsNone(self.plans.get(plan["id"])["existing_base"])

    def test_all_choices_validate_before_any_job_is_committed_and_sort_by_role(self):
        self.browse_hook = lambda: self.assertEqual(self.app.db.items("jobs"), [])
        data = self.body()
        data["components"] = list(reversed(data["components"]))
        self.app.wake.clear()
        plan = self.plans.create(data)
        self.assertEqual([x["component_role"] for x in plan["components"]], ["base", "update", "dlc"])
        self.assertEqual([x["component_order"] for x in plan["components"]], [0, 1, 2])
        self.assertEqual(self.browse_count, 3)
        self.assertTrue(self.app.wake.is_set())
        self.assertEqual(plan["component_count"], 3)
        self.assertEqual(plan["blocked_count"], 2)

    def test_invalid_last_selection_leaves_no_partial_plan_or_job(self):
        data = self.body()
        data["components"][-1]["file"]["size"] += 1
        self.app.wake.clear()
        with self.assertRaises(server.StoreError):
            self.plans.create(data)
        self.assertEqual(self.app.db.items("jobs"), [])
        self.assertEqual(self.plans.list(), [])
        self.assertFalse(self.app.wake.is_set())

    def test_sql_failure_rolls_back_plan_and_preceding_jobs(self):
        self.app.db.conn.executescript("""CREATE TRIGGER reject_update BEFORE INSERT ON jobs
            WHEN json_extract(NEW.body,'$.component_role')='update'
            BEGIN SELECT RAISE(ABORT,'synthetic transaction failure'); END;""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.plans.create(self.body())
        self.assertEqual(self.app.db.items("jobs"), [])
        self.assertEqual(self.plans.list(), [])

    def test_same_request_replays_without_cloud_calls_or_config_reselection(self):
        data = self.body()
        first = self.plans.create(data)
        self.app.db.set_setting("retain_hours", 12)
        self.app.db.set_setting("download_backend", "fnos")
        self.browse_hook = lambda: self.fail("Replay must not validate a second time")
        repeated = self.plans.create(copy.deepcopy(data))
        self.assertEqual(first["id"], repeated["id"])
        self.assertEqual([x["id"] for x in first["components"]], [x["id"] for x in repeated["components"]])
        self.assertTrue(all(x["download_backend"] == "bdpan" for x in repeated["components"]))

    def test_idempotency_conflicts_include_roles_password_order_and_mode(self):
        original = self.body(roles=("base", "dlc", "dlc"))
        self.plans.create(original)
        alternatives = []
        for change in ({"mode": "download"}, {"share_pwd": "Abc2"}, {"title": "Another game"}, {"retain_hours": 1}):
            alternatives.append({**copy.deepcopy(original), **change})
        changed_role = copy.deepcopy(original)
        changed_role["components"][1]["role"] = "update"
        alternatives.append(changed_role)
        changed_order = copy.deepcopy(original)
        changed_order["components"][1:] = reversed(changed_order["components"][1:])
        alternatives.append(changed_order)
        self.browse_hook = lambda: self.fail("Conflicts must not query cloud")
        for data in alternatives:
            with self.subTest(data=data), self.assertRaises(server.StoreError) as caught:
                self.plans.create(data)
            self.assertEqual(caught.exception.status, 409)

    def test_concurrent_replay_admits_only_one_complete_plan(self):
        entered, release = threading.Event(), threading.Event()
        def delayed():
            entered.set()
            self.assertTrue(release.wait(3))
        self.browse_hook = delayed
        with ThreadPoolExecutor(max_workers=2) as executor:
            one = executor.submit(self.plans.create, self.body())
            self.assertTrue(entered.wait(3))
            two = executor.submit(self.plans.create, self.body())
            release.set()
            results = [one.result(timeout=3), two.result(timeout=3)]
        self.assertEqual(results[0]["id"], results[1]["id"])
        self.assertEqual(len(self.app.db.items("jobs")), 3)
        self.assertEqual(self.browse_count, 3)

    def test_restart_keeps_plan_and_dependency_failures(self):
        data = self.body()
        original = self.plans.create(data)
        jobs = self.jobs(original)
        self.app.db.update(jobs[0]["id"], phase="failed", error="Synthetic failure")
        self.app.close()
        self.app.db.conn.close()
        self.app = server.create_app(self.config, self.baidu, self.engine)
        self.plans = InstallPlans(self.app, server)
        restored = self.plans.create(data)
        self.assertEqual(restored["id"], original["id"])
        self.assertEqual(restored["status"], "blocked")
        self.assertEqual(restored["components"][1]["dependency_state"], "blocked")

    def test_download_or_unverified_completion_does_not_satisfy_install_dependency(self):
        base, update, dlc = self.jobs(self.plans.create(self.body()))
        for phase in ("ready_to_install", "awaiting_package", "failed", "cancelled", "interrupted", "completed"):
            self.app.db.update(base["id"], phase=phase, download_verified=True, installation_verified=False)
            ready, reason = self.plans.eligibility(update)
            self.assertFalse(ready, phase)
            self.assertTrue(reason)
        self.finish(base)
        self.assertEqual(self.plans.eligibility(update), (True, None))
        self.assertFalse(self.plans.eligibility(dlc)[0])
        self.finish(update)
        self.assertEqual(self.plans.eligibility(dlc), (True, None))

    def test_dlc_failures_do_not_block_other_dlc_or_unrelated_jobs(self):
        base, update, first, second = self.jobs(self.plans.create(self.body(roles=("base", "update", "dlc", "dlc"))))
        self.finish(base)
        self.finish(update)
        self.app.db.update(first["id"], phase="failed")
        self.assertEqual(self.plans.eligibility(second), (True, None))
        self.assertEqual(self.plans.eligibility({"mode": "download_install"}), (True, None))

    def test_unverified_predecessor_completion_keeps_whole_plan_visibly_blocked(self):
        plan = self.plans.create(self.body())
        base = self.jobs(plan)[0]
        self.app.db.update(base["id"], phase="completed", download_verified=True, installation_verified=False)
        self.assertEqual(self.plans.get(plan["id"])["status"], "blocked")

    def test_download_only_accepts_unknown_and_has_no_install_dependency(self):
        plan = self.plans.create(self.body(roles=("unknown", "update", "dlc"), mode="download"))
        self.assertTrue(all(self.plans.eligibility(job) == (True, None) for job in self.jobs(plan)))
        for job in self.jobs(plan):
            self.app.db.update(job["id"], phase="ready_to_install", download_verified=True)
        self.assertEqual(self.plans.get(plan["id"])["status"], "ready_to_install")

    def test_manual_install_from_download_plan_requires_verified_predecessors(self):
        base, update, dlc = self.jobs(self.plans.create(self.body(mode="download")))
        for job in (base, update, dlc):
            self.app.db.update(job["id"], phase="ready_to_install", download_verified=True)
        # The action handler checks the effective installation mode before it
        # queues the cached package. An old plan's download mode cannot bypass it.
        self.assertTrue(self.plans.eligibility({**base, "mode": "download_install"})[0])
        self.assertFalse(self.plans.eligibility({**update, "mode": "download_install"})[0])
        self.assertFalse(self.plans.eligibility({**dlc, "mode": "download_install"})[0])
        self.finish(base)
        self.assertTrue(self.plans.eligibility({**update, "mode": "download_install"})[0])
        self.assertFalse(self.plans.eligibility({**dlc, "mode": "download_install"})[0])
        self.finish(update)
        self.assertTrue(self.plans.eligibility({**dlc, "mode": "download_install"})[0])

    def test_manual_install_rejects_unknown_download_component(self):
        job = self.jobs(self.plans.create(self.body(roles=("unknown",), mode="download")))[0]
        ready, reason = self.plans.eligibility({**job, "mode": "download_install"})
        self.assertFalse(ready)
        self.assertIn("确认组件类型", reason)
        with self.assertRaises(server.StoreError):
            self.plans.validate_package(job, self.package())

    def test_invalid_roles_and_repeated_sources_reject_before_remote_io(self):
        variants = [self.body(roles=("base", "base")), self.body(roles=("update", "update")),
                    self.body(roles=("unknown",)), self.body(roles=("BASE",)), self.body(components=[])]
        duplicate = self.body()
        duplicate["components"][2]["file"] = dict(duplicate["components"][0]["file"])
        variants.append(duplicate)
        for data in variants:
            with self.subTest(data=data), self.assertRaises(server.StoreError):
                self.plans.create(data)
        self.assertEqual(self.browse_count, 0)
        self.assertEqual(self.plans.list(), [])

    def test_existing_active_file_prevents_partial_plan(self):
        self.app.create_job({"share_url": fixtures.SHARE, "file": self.files[1], "mode": "download"})
        with self.assertRaises(server.StoreError):
            self.plans.create(self.body())
        self.assertEqual(len(self.app.db.items("jobs")), 1)
        self.assertEqual(self.plans.list(), [])

    def test_account_revision_change_during_validation_rolls_back_all(self):
        def change_account():
            if self.browse_count == 2:
                self.app.cloud._bump("bdpan")
        self.browse_hook = change_account
        with self.assertRaises(server.CloudSettingsError):
            self.plans.create(self.body())
        self.assertEqual(self.plans.list(), [])
        self.assertEqual(self.app.db.items("jobs"), [])

    def test_setting_change_during_admission_never_mixes_component_backends(self):
        def change_setting():
            if self.browse_count == 2:
                self.app.db.set_setting("download_backend", "fnos")
        self.browse_hook = change_setting
        with self.assertRaises(server.StoreError) as caught:
            self.plans.create(self.body())
        self.assertEqual(caught.exception.status, 409)
        self.assertEqual(self.plans.list(), [])
        self.assertEqual(self.app.db.items("jobs"), [])

    def test_public_plan_never_exposes_request_or_archive_secrets(self):
        self.app.baidu = ArchiveBaidu()
        data = self.body(components=[{"role": "base", "archive": True, "archive_password": "test-private-password",
                                     "file": dict(self.app.baidu.files[0])}])
        plan = self.plans.create(data)
        self.assertTrue(plan["components"][0]["archive"])
        text = json.dumps(plan)
        for secret in (REQUEST, "Z9qX", "test-private-password", "request_id", "request_fingerprint", "share_pwd", "archive_password", "owner", "cloud_revisions"):
            self.assertNotIn(secret, text)

    def test_real_role_and_plan_game_identity_are_validated(self):
        base, update, dlc = self.jobs(self.plans.create(self.body()))
        self.plans.validate_package(base, self.package())
        self.plans.validate_package(update, self.package("update"))
        self.plans.validate_package(update, {**self.package("update"), "category": "dp"})
        self.assertEqual(self.plans.get(base["plan_id"])["title_id"], "CUSA00001")
        with self.assertRaises(server.StoreError):
            self.plans.validate_package(update, self.package("update", "CUSA00002"))
        with self.assertRaises(server.StoreError):
            self.plans.validate_package(dlc, self.package("base"))
        # DLC has its own title ID in some packages. Do not invent a parent ID.
        self.plans.validate_package(dlc, self.package("dlc", "CUSA00003"))
        with self.assertRaises(server.StoreError):
            self.plans.validate_package(base, {**self.package(), "package_type": "PS4AC"})
        with self.assertRaises(server.StoreError):
            self.plans.validate_package(base, {**self.package(), "category": "unknown"})

    def test_completed_plan_requires_all_installation_verifications(self):
        plan = self.plans.create(self.body())
        for job in self.jobs(plan):
            self.finish(job)
        result = self.plans.get(plan["id"])
        self.assertEqual((result["status"], result["installed_count"], result["blocked_count"]), ("completed", 3, 0))
        self.assertEqual(self.plans.list()[0]["id"], plan["id"])

    def test_first_install_hook_rejects_declared_dlc_when_parser_returns_base(self):
        job = self.jobs(self.plans.create(self.body(roles=("dlc",))))[0]
        final = self.stage_downloaded_package(job)
        # Exercise the actual first-install entry, hashing and Engine parser;
        # a test of validate_package alone would miss an absent server hook.
        with self.assertRaisesRegex(server.StoreError, "实际安装包类型"):
            self.app._install(job["id"], final)
        self.assertEqual(self.engine.install_calls, [])
        self.assertEqual(self.engine.preflight_calls, 0)
        self.assertFalse(self.app.db.get_job(job["id"]).get("install_attempted"))
        self.assertTrue(final.is_file())

    def test_direct_run_job_cannot_download_or_install_before_verified_dependency(self):
        base, update, dlc = self.jobs(self.plans.create(self.body()))
        initial_browse_count = self.browse_count
        for phase in ("queued", "ready_to_install", "failed", "awaiting_package", "completed"):
            self.app.db.update(base["id"], phase=phase, download_verified=True, installation_verified=False)
            for child in (update, dlc):
                with self.subTest(predecessor=phase, child=child["component_role"]):
                    self.app.run_job(child["id"])
                    self.assertEqual(self.app.db.get_job(child["id"])["phase"], "queued")
                    self.assertNotIn(child["id"], self.app.active_jobs)
                    self.assertFalse((self.app.root / child["id"]).exists())
        self.assertEqual(self.browse_count, initial_browse_count)
        self.assertEqual(self.baidu.transfer_calls, [])
        self.assertEqual(self.baidu.download_calls, [])
        self.assertEqual(self.engine.install_calls, [])
        self.assertEqual(self.engine.readiness_calls, 0)

    def test_install_hook_binds_base_title_and_rejects_other_game_patch(self):
        base, update = self.jobs(self.plans.create(self.body(roles=("base", "update"))))
        self.app._install(base["id"], self.stage_downloaded_package(base))
        self.assertTrue(self.app.db.get_job(base["id"])["installation_verified"])
        self.assertEqual(self.plans.get(base["plan_id"])["title_id"], "CDRR00001")
        self.assertEqual(len(self.engine.install_calls), 1)
        final = self.stage_downloaded_package(update)
        parsed = self.engine.parse(final)
        parsed["head"].update(title_id="CDRR00002", category="gp", package_type="PS4DP",
                              content_id="CD0000-CDRR00002_00-ANOTHERGAME00000")
        with patch.object(self.engine, "parse", return_value=parsed):
            with self.assertRaisesRegex(server.StoreError, "游戏标识不同"):
                self.app._install(update["id"], final)
        self.assertEqual(len(self.engine.install_calls), 1)
        self.assertFalse(self.app.db.get_job(update["id"]).get("install_attempted"))
        self.assertTrue(final.is_file())


if __name__ == "__main__":
    unittest.main()
