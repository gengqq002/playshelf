"""PS5 FIH completion uses the engine's inner-image rule, never blind reuse."""
import base64
import copy
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import server
import test_server as fixtures


TITLE = "PPSA08560"
CONTENT = "UP0006-PPSA08560_00-SPLITGAME0000000"
INNER_FP = "3" * 64


class Ps5Engine(fixtures.FakeEngine):
    def __init__(self):
        super().__init__()
        self.header_changes = {}
        self.artifact_changes = {}
        self.preflight_changes = {}
        self.receipt_changes = {}
        self.metrics_changes = {}
        self.installed_version = None

    def parse(self, path):
        result = super().parse(path)
        result["head"].update(title_id=TITLE, content_id=CONTENT, app_ver="01.500.000", package_type="PS5GD",
                              kind={"kind": "ps5_finalized", "signed_byte": 0, "format_version": 3},
                              authenticity="fake_debug", platform="ps5", content_type=32, content_flags=33685504)
        result["head"].update(copy.deepcopy(self.header_changes))
        return result

    def artifact(self):
        return {"kind": "base", "path": f"/mnt/ext1/user/app/{TITLE}/app.pkg", "size": len(fixtures.PAYLOAD) - 10,
                "fingerprint": INNER_FP, "content_id": CONTENT, **self.artifact_changes}

    def apps(self, address):
        result = super().apps(address)
        result["titles"] = [{"title_id": TITLE}] if self.present else []
        return result

    def preflight(self, address, package, size):
        self.preflight_calls += 1
        if not self.present:
            return {"state": "not_installed"}
        return {"state": "installed", "title_id": TITLE, "category": "gd", "installed_version": self.installed_version,
                "installed_artifacts": copy.deepcopy(self.artifacts), **copy.deepcopy(self.preflight_changes)}

    def job_status(self, job_id):
        result = super().job_status(job_id)
        result.update(job=job_id, ps5_addr="192.168.1.100", title_id=TITLE, content_id=CONTENT,
                      package_type="PS5GD", route="stream")
        result.update(self.receipt_changes)
        result["metrics"].update(self.metrics_changes)
        return result

    def request(self, path, data=None, timeout=15):
        if path == "/api/mgmt/call" and data["method"] == 56:
            entries = [{"title_id": TITLE, "name": "Synthetic PS5 game", "app_id": 100}] if self.present and self.registered else []
            payload = {"apps": entries, "source": "sqlite", "more": False, "total": len(entries), "next": len(entries)}
            return {"ok": True, "result": {"kind": "bytes", "body_b64": base64.b64encode(json.dumps(payload).encode()).decode()}}
        return super().request(path, data, timeout)


class Ps5PostInstallTests(unittest.TestCase):
    def setUp(self):
        fixtures.StoreCase.setUp(self)
        self.engine = Ps5Engine()
        self.app.engine = self.engine
        self.app.console.engine = self.engine

    tearDown = fixtures.StoreCase.tearDown
    new_job = fixtures.StoreCase.new_job

    def execute(self, job_id):
        self.app.run_job(job_id)
        return self.app.db.get_job(job_id)

    def legacy_failure(self):
        job_id = self.new_job()
        with patch.object(self.app, "_ps5_inner_image_match", return_value=(None, None)):
            result = self.execute(job_id)
        self.assertEqual(result["phase"], "failed")
        self.assertTrue(result["engine_job"])
        self.assertEqual(result["engine_receipt"]["status"]["verdict"], "installed")
        return job_id

    def test_ps5_fih_inner_size_and_fingerprint_are_verified_without_claiming_version(self):
        job = self.execute(self.new_job())
        self.assertEqual(job["phase"], "completed", job["error"])
        self.assertEqual(len(self.engine.install_calls), 1)
        self.assertTrue(job["installation_verified"])
        self.assertEqual(job["installation"]["verification_method"], "ps5_fih_inner_image")
        self.assertFalse(job["installation"]["version_verified"])
        self.assertIsNone(job["installation"]["installed_version"])
        self.assertIn("未进行版本比对", job["installation"]["verification_note"])
        self.assertEqual(job["install_verification"]["source_fingerprint"], fixtures.FINGERPRINT)
        self.assertEqual(job["install_verification"]["artifact"]["fingerprint"], INNER_FP)
        self.assertEqual(job["installation"]["medium"], "M.2")
        self.assertNotIn("engine_receipt", self.app.public_job(job))

    def test_reported_same_version_is_recorded_as_checked(self):
        self.engine.installed_version = "01.500.000"
        job = self.execute(self.new_job())
        self.assertEqual(job["phase"], "completed", job["error"])
        self.assertTrue(job["installation"]["version_verified"])

    def test_reported_different_version_does_not_complete(self):
        self.engine.installed_version = "01.400.000"
        job = self.execute(self.new_job(retain_hours=0))
        self.assertEqual(job["phase"], "failed")
        self.assertIsNone(job["cleanup_at"])
        self.assertTrue(Path(job["local_path"]).is_file())

    def test_same_content_old_inner_image_is_not_preinstall_reuse(self):
        self.engine.present = True
        self.engine.artifacts = [self.engine.artifact()]
        job = self.execute(self.new_job())
        self.assertEqual(job["phase"], "failed")
        self.assertEqual(self.engine.install_calls, [])
        self.assertEqual(self.engine.preflight_calls, 0)

    def test_fih_fallback_does_not_accept_ps4_patch_dlc_retail_or_unknown_layout(self):
        variants = [{"package_type": "PS4GD", "platform": "ps4"},
                    {"package_type": "PS5DP", "category": "gp"}, {"category": "ac"},
                    {"authenticity": "retail"}, {"kind": {"kind": "cnt_container"}},
                    {"kind": {"kind": "ps5_finalized", "signed_byte": 0, "format_version": 4}},
                    {"content_flags": 0x40100000}, {"content_type": 0x21}]
        for changes in variants:
            with self.subTest(changes=changes):
                self.engine.present, self.engine.artifacts = False, []
                self.engine.header_changes = changes
                job = self.execute(self.new_job())
                self.assertEqual(job["phase"], "failed")
                self.assertFalse(job.get("installation_verified"))

    def test_wrong_artifact_identity_kind_path_or_shape_is_rejected(self):
        variants = [{"content_id": "UP0000-PPSA00000_00-DIFFERENT0000000"}, {"kind": "dlc"},
                    {"path": f"/mnt/ext1/user/app/{TITLE}/../app.pkg"}, {"path": "/data/app.pkg"},
                    {"size": 0}, {"size": True}, {"fingerprint": ""}]
        for changes in variants:
            with self.subTest(changes=changes):
                self.engine.present, self.engine.artifacts = False, []
                self.engine.artifact_changes = changes
                job = self.execute(self.new_job())
                self.assertEqual(job["phase"], "failed")
                self.assertFalse(job.get("installation_verified"))

    def test_preflight_must_bind_the_same_game_category_and_live_artifact(self):
        variants = [{"state": "unknown"}, {"state": "different_version_installed"}, {"title_id": "PPSA00000"},
                    {"category": "gp"}, {"installed_artifacts": []},
                    {"installed_artifacts": [{**self.engine.artifact(), "fingerprint": "4" * 64}]}]
        for changes in variants:
            with self.subTest(changes=changes):
                self.engine.present, self.engine.artifacts = False, []
                self.engine.preflight_changes = changes
                job = self.execute(self.new_job())
                self.assertEqual(job["phase"], "failed")

    def test_receipt_must_bind_original_job_device_source_and_complete_stream(self):
        variants = [("receipt", {"job": "other"}), ("receipt", {"ps5_addr": "192.168.1.101"}),
                    ("receipt", {"title_id": "PPSA00000"}), ("receipt", {"content_id": "other"}),
                    ("receipt", {"package_type": "PS5DP"}), ("receipt", {"route": "path"}),
                    ("receipt", {"code": None}), ("metrics", {"sony_rc": None}),
                    ("metrics", {"served_bytes": len(fixtures.PAYLOAD)-1}), ("metrics", {"total_bytes": 0})]
        for where, changes in variants:
            with self.subTest(where=where, changes=changes):
                self.engine.present, self.engine.artifacts = False, []
                self.engine.receipt_changes = changes if where == "receipt" else {}
                self.engine.metrics_changes = changes if where == "metrics" else {}
                job = self.execute(self.new_job())
                self.assertEqual(job["phase"], "failed")

    def test_registration_is_still_required_before_cleanup(self):
        self.engine.registered = False
        job = self.execute(self.new_job(retain_hours=0))
        self.assertEqual(job["phase"], "failed")
        self.assertIn("注册", job["error"])
        self.assertFalse(job.get("installation_verified"))
        self.assertIsNone(job["cleanup_at"])
        self.assertTrue(Path(job["local_path"]).is_file())

    def test_recheck_skips_archive_hash_download_and_install(self):
        job_id = self.legacy_failure()
        self.app.db.update(job_id, archive={"kind": "rar"})
        self.assertTrue(self.app.public_job(self.app.db.get_job(job_id))["can_recheck"])
        self.app.action(job_id, "recheck")
        with patch.object(self.app.archives, "run", side_effect=AssertionError("Must not extract")), \
                patch.object(server, "file_hashes", side_effect=AssertionError("Must not hash 80 GB")), \
                patch.object(self.baidu, "download", side_effect=AssertionError("Must not download")), \
                patch.object(self.engine, "install", side_effect=AssertionError("Must not resubmit")):
            job = self.execute(job_id)
        self.assertEqual(job["phase"], "completed", job["error"])
        self.assertEqual(len(self.engine.install_calls), 1)

    def test_regular_retry_of_saved_job_also_uses_recheck_only(self):
        job_id = self.legacy_failure()
        self.app.action(job_id, "retry")
        with patch.object(server, "file_hashes", side_effect=AssertionError("No whole-file rehash")):
            job = self.execute(job_id)
        self.assertEqual(job["phase"], "completed", job["error"])
        self.assertEqual(len(self.engine.install_calls), 1)

    def test_404_after_engine_restart_uses_bound_success_receipt_and_fresh_verification(self):
        job_id = self.legacy_failure()
        self.app.close()
        self.app.db.conn.close()
        self.app = server.create_app(self.config, self.baidu, self.engine)
        self.app.action(job_id, "recheck")
        before = self.engine.preflight_calls
        with patch.object(self.engine, "job_status", side_effect=server.StoreError("安装引擎请求失败（HTTP 404）", 502)):
            job = self.execute(job_id)
        self.assertEqual(job["phase"], "completed", job["error"])
        self.assertEqual(self.engine.preflight_calls, before + 1)
        self.assertEqual(job["install_verification"]["engine_status_source"], "saved_engine_status")
        self.assertEqual(len(self.engine.install_calls), 1)

    def test_404_with_only_old_ui_state_cannot_fabricate_success_receipt(self):
        job_id = self.legacy_failure()
        self.app.db.update(job_id, engine_receipt=None)
        self.app.action(job_id, "recheck")
        with patch.object(self.engine, "job_status", side_effect=server.StoreError("HTTP 404", 502)):
            job = self.execute(job_id)
        self.assertEqual(job["phase"], "failed")
        self.assertFalse(job.get("installation_verified"))
        self.assertEqual(len(self.engine.install_calls), 1)

    def test_unavailable_engine_does_not_use_cached_receipt(self):
        job_id = self.legacy_failure()
        self.app.action(job_id, "recheck")
        with patch.object(self.engine, "job_status", side_effect=server.StoreError("HTTP 503", 502)):
            job = self.execute(job_id)
        self.assertEqual(job["phase"], "failed")
        self.assertIn("503", job["error"])

    def test_a_newer_nonterminal_receipt_invalidates_older_saved_success(self):
        job_id = self.legacy_failure()
        older = self.app.db.get_job(job_id)["engine_receipt"]["status"]
        self.app.action(job_id, "recheck")
        self.config.install_timeout = 10
        newer = {**older, "phase": "install", "verdict": None}
        with patch.object(self.engine, "job_status", side_effect=[newer, server.StoreError("HTTP 404", 502)]) as status:
            job = self.execute(job_id)
        self.assertEqual(status.call_count, 2)
        self.assertEqual(job["phase"], "failed")
        self.assertIsNone(job["engine_receipt"]["status"]["verdict"])

    def test_cached_receipt_requires_complete_success_fields(self):
        for field, value in (("code", None), ("verdict", "unverified"), ("job", "other-job")):
            with self.subTest(field=field):
                self.engine.present, self.engine.artifacts = False, []
                job_id = self.legacy_failure()
                receipt = self.app.db.get_job(job_id)["engine_receipt"]
                receipt["status"][field] = value
                self.app.db.update(job_id, engine_receipt=receipt)
                self.app.action(job_id, "recheck")
                with patch.object(self.engine, "job_status", side_effect=server.StoreError("HTTP 404", 502)):
                    job = self.execute(job_id)
                self.assertEqual(job["phase"], "failed")
                self.assertFalse(job.get("installation_verified"))

    def test_receipt_wrong_source_binding_is_rejected_after_restart(self):
        job_id = self.legacy_failure()
        receipt = self.app.db.get_job(job_id)["engine_receipt"]
        receipt["package_fingerprint"] = "0" * 64
        self.app.db.update(job_id, engine_receipt=receipt)
        self.app.action(job_id, "recheck")
        with patch.object(self.engine, "job_status", side_effect=server.StoreError("HTTP 404", 502)):
            job = self.execute(job_id)
        self.assertEqual(job["phase"], "failed")

    def test_recheck_changed_source_identity_stops_before_engine_status(self):
        job_id = self.legacy_failure()
        job = self.app.db.get_job(job_id)
        Path(job["local_path"]).write_bytes(b"changed")
        self.app.action(job_id, "recheck")
        with patch.object(self.engine, "job_status", side_effect=AssertionError("No source identity")):
            job = self.execute(job_id)
        self.assertEqual(job["phase"], "failed")
        self.assertIn("身份或大小", job["error"])

    def test_recheck_without_existing_install_is_rejected(self):
        job_id = self.new_job()
        self.app.db.update(job_id, phase="failed")
        with self.assertRaises(server.StoreError):
            self.app.action(job_id, "recheck")
        self.assertEqual(self.engine.install_calls, [])


class RecheckHttpTests(unittest.TestCase):
    setUp = fixtures.HttpCase.setUp
    tearDown = fixtures.HttpCase.tearDown
    request = fixtures.HttpCase.request

    def test_recheck_endpoint_only_queues_existing_install_for_authenticated_owner(self):
        job = self.app.create_job({"share_url": fixtures.SHARE, "file": dict(fixtures.FILE), "mode": "download_install"})
        self.app.db.update(job["id"], phase="failed")
        route = f"/api/jobs/{job['id']}/recheck"
        self.assertEqual(self.request("POST", route, {})[0], 401)
        self.assertEqual(self.request("POST", route, {}, self.app.token)[0], 409)
        self.app.db.update(job["id"], engine_job="saved-engine-job", install_attempted=True)
        status, _, result = self.request("POST", route, {}, self.app.token)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(result)["phase"], "queued")
        self.assertEqual(self.engine.install_calls, [])
        self.assertEqual(self.baidu.download_calls, [])


if __name__ == "__main__":
    unittest.main()
