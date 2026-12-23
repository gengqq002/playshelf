"""Real package roles, upgrade guards and add-on proof stay independent."""
import copy
import base64
import struct
import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from component_installer import ComponentInstaller, package_role, version_parts


def make_sfo(fields):
    fields = list(fields.items()) if isinstance(fields, dict) else fields
    keys, data, entries = b"", b"", []
    for key, value in fields:
        fmt, raw = value if isinstance(value, tuple) else (0x0204, value.encode("utf-8") + b"\0")
        entries.append(struct.pack("<HHIII", len(keys), fmt, len(raw), len(raw), len(data)))
        keys += key.encode("ascii") + b"\0"
        data += raw
    key_offset = 20 + len(entries) * 16
    return struct.pack("<4sIIII", b"\0PSF", 0x101, key_offset, key_offset + len(keys), len(entries)) + b"".join(entries) + keys + data


class MetadataFS:
    """Bounded PS5 read APIs; no network or real console filesystem."""
    def __init__(self):
        self.nodes = {}
        self.read_hook = None
        self.add("/user/appmeta/addcont", "dir")

    def add(self, path, kind, data=b""):
        for parent in ["/"] + ["/" + "/".join(path.strip("/").split("/")[:i]) for i in range(1, len(path.strip("/").split("/")))]:
            self.nodes.setdefault(parent, {"kind": "dir", "size": 0, "mtime": 1, "mode": 0o40755, "dev": 1})
        self.nodes[path] = {"kind": kind, "size": len(data), "mtime": 1,
                            "mode": 0o100644 if kind == "file" else 0o40755, "dev": 1, "data": data}

    def entries(self, address, path):
        if path not in self.nodes or self.nodes[path]["kind"] != "dir":
            raise StoreError("directory unavailable", 502)
        return [{"name": name.rsplit("/", 1)[-1], **{k: v for k, v in row.items() if k != "data"}}
                for name, row in self.nodes.items() if name != "/" and (name.rsplit("/", 1)[0] or "/") == path]

    def request(self, route, body):
        node = self.nodes[body["path"]]
        if route == "/api/ps5/fs/stat":
            return {k: v for k, v in node.items() if k != "data"}
        if route == "/api/ps5/fs/read-preview":
            result = {"size": len(node["data"]), "base64": base64.b64encode(node["data"]).decode()}
            if self.read_hook:
                self.read_hook(node, result)
            return result
        raise AssertionError(route)


class StoreError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


class ComponentInstallerTests(unittest.TestCase):
    def setUp(self):
        self.package = {"title_id": "CUSA12345", "content_id": "UP0000-CUSA12345_00-EXAMPLE000000000",
                        "category": "gp", "app_ver": "01.10", "package_type": "PS4DP", "fingerprint": "a" * 64}
        self.base = {"kind": "base", "path": "/mnt/ext1/user/app/CUSA12345/app.pkg", "size": 80,
                     "content_id": self.package["content_id"], "fingerprint": "b" * 64}
        self.patch = {"kind": "patch", "path": "/mnt/ext1/user/patch/CUSA12345/patch.pkg", "size": 100,
                      "content_id": self.package["content_id"], "fingerprint": "a" * 64}
        self.job = {"id": "job", "file": {"size": 100}, "package": copy.deepcopy(self.package),
                    "install_attempted": True, "engine_job": "install"}
        self.preflight = {"state": "not_installed", "title_id": "CUSA12345", "category": "gp",
                          "installed_version": "01.09", "installed_artifacts": [self.base]}
        self.apps = {"incomplete": False, "registered_unavailable": False, "titles": [{"title_id": "CUSA12345"}]}
        self.status = {"job": "install", "ps5_addr": "console", "title_id": self.package["title_id"],
                       "content_id": self.package["content_id"], "package_type": "PS4DP", "route": "stream",
                       "phase": "done", "verdict": "installed", "code": 0,
                       "metrics": {"total_bytes": 100, "served_bytes": 100, "sony_rc": 0},
                       "app_ver_before": "01.09", "app_ver_after": "01.10", "patch_verdict": "applied"}
        db = SimpleNamespace(get_job=lambda job_id: copy.deepcopy(self.job), update=self._update)
        engine = SimpleNamespace(preflight=lambda *args: copy.deepcopy(self.preflight), apps=lambda *args: copy.deepcopy(self.apps))
        self.app = SimpleNamespace(db=db, engine=engine, _successful_install_receipt=self._receipt)
        self.installer = ComponentInstaller(self.app, SimpleNamespace(StoreError=StoreError, timestamp=lambda: "time"))

    def _update(self, job_id, **changes):
        self.job.update(copy.deepcopy(changes))

    @staticmethod
    def _receipt(job, address, package, status):
        return (job.get("install_attempted") is True and status.get("job") == job.get("engine_job")
                and status.get("ps5_addr") == address and status.get("title_id") == package["title_id"]
                and status.get("content_id") == package["content_id"] and status.get("package_type") == package["package_type"]
                and status.get("route") == "stream" and status.get("phase") == "done"
                and status.get("verdict") == "installed" and status.get("code") == 0
                and status.get("metrics") == {"total_bytes": job["file"]["size"], "served_bytes": job["file"]["size"], "sony_rc": 0})

    def before(self, artifacts=None):
        return self.installer.check_before("job", "console", self.package, 100, True, self.base,
                                           self.preflight["installed_artifacts"] if artifacts is None else artifacts)

    def after(self, artifacts=None):
        return self.installer.verify_after("job", "console", self.package, self.status,
                                          self.preflight["installed_artifacts"] if artifacts is None else artifacts)

    def installed(self):
        self.preflight.update(state="installed", installed_version=self.package["app_ver"], installed_artifacts=[self.base, self.patch])

    def dlc(self):
        self.package.update(category="ac", package_type="PS4AC", content_id="UP0000-CUSA12345_00-DLC0000000000001")
        self.job["package"] = copy.deepcopy(self.package)
        self.preflight.update(category="ac", installed_artifacts=[], installed_version=None)
        self.patch.update(kind="dlc", content_id=self.package["content_id"], path="/user/addcont/CUSA12345/DLC0000000000001/ac.pkg")
        self.status.update(content_id=self.package["content_id"], package_type="PS4AC")
        self.apps["titles"] = []  # A DLC Title ID does not need independent registration.

    def license_dlc(self):
        self.dlc()
        self.package.update(content_type=0x1C, platform="ps4")
        self.job.update(package=copy.deepcopy(self.package), install_attempted=False, engine_job=None)
        self.fs = MetadataFS()
        self.app.console = SimpleNamespace(_all_entries=self.fs.entries)
        self.app.engine.request = self.fs.request
        self.meta_dir = "/user/appmeta/addcont/CUSA12345/DLC0000000000001"
        self.meta_path = self.meta_dir + "/param.sfo"
        self.meta_fields = {"CONTENT_ID": self.package["content_id"], "TITLE_ID": self.package["title_id"],
                            "CATEGORY": "ac", "APP_VER": self.package["app_ver"]}

    def land_metadata(self, fields=None):
        self.fs.add(self.meta_path, "file", make_sfo(fields if fields is not None else self.meta_fields))
        self.job.update(install_attempted=True, engine_job="install")

    def test_roles_require_consistent_real_metadata(self):
        for category, kind, result in [("gd", "PS4GD", "base"), ("gp", "PS5DP", "update"),
            ("dp", "PS4DP", "update"), ("ac", "PS5AC", "dlc"), ("alc", "PS4AC", "dlc"),
            ("gp", "PS4GD", "unknown"), ("ac", "PS4DP", "unknown"), ("gd", "", "unknown")]:
            with self.subTest(category=category, kind=kind):
                self.assertEqual(package_role({"category": category, "package_type": kind}), result)

    def test_engine_request_normalizes_aliases_and_keeps_non_destructive_options(self):
        import server
        engine = server.EngineClient()
        engine.request = Mock(return_value={"ok": True, "job": "synthetic"})
        for category, package_type, canonical in [("dp", "PS4DP", "gp"), ("gp", "PS5DP", "gp"),
                                                   ("alc", "PS4AC", "ac"), ("ac", "PS5AC", "ac")]:
            package = {**self.package, "category": category, "package_type": package_type}
            original = copy.deepcopy(package)
            with self.subTest(category=category, package_type=package_type):
                engine.install("synthetic-console", "/synthetic/source.pkg", package)
                path, body = engine.request.call_args.args
                self.assertEqual(path, "/api/pkg/install")
                self.assertEqual(body["category"], canonical)
                self.assertEqual(package, original, "canonical wire category must not rewrite source metadata")
                self.assertFalse(body["options"]["allow_destructive_reinstall"])
                self.assertFalse(body["options"]["console_path_fallback"])
                self.assertFalse(body["options"]["delete_source_copy_after"])

    def test_versions_are_numeric_and_support_ps5_three_segments(self):
        self.assertLess(version_parts("01.09"), version_parts("1.10"))
        self.assertLess(version_parts("01.800.700"), version_parts("01.800.905"))
        self.assertEqual(version_parts("01.10"), version_parts("1.10.0"))
        for invalid in [None, "", "1", "1.0-beta", "1.0.0.0.1", "1.-1"]:
            self.assertIsNone(version_parts(invalid))

    def test_existing_base_does_not_skip_or_block_normal_update(self):
        self.assertEqual(self.before(), (None, None))
        self.assertEqual(self.job["component_preflight"]["installed_version"], "01.09")

    def test_same_content_ps5_preflight_installed_still_allows_newer_update(self):
        self.preflight["state"] = "installed"
        self.assertEqual(self.before(), (None, None))

    def test_same_version_or_downgrade_is_not_blindly_reinstalled(self):
        for version in ["01.10", "01.11", None, "unknown"]:
            self.preflight["installed_version"] = version
            with self.subTest(version=version), self.assertRaises(StoreError):
                self.before()

    def test_exact_same_patch_and_version_can_reuse(self):
        self.installed()
        artifact, evidence = self.before()
        self.assertEqual(artifact, self.patch)
        self.assertTrue(evidence["version_verified"])
        self.assertEqual(evidence["component_role"], "update")

    def test_stale_patch_file_is_not_reused_after_newer_version(self):
        self.installed()
        self.preflight["installed_version"] = "01.11"
        with self.assertRaises(StoreError):
            self.before()

    def test_base_registration_or_artifact_missing_blocks_update(self):
        self.apps["titles"] = []
        with self.assertRaises(StoreError):
            self.before()
        self.apps["titles"] = [{"title_id": self.package["title_id"]}]
        self.preflight["installed_artifacts"] = []
        with self.assertRaises(StoreError):
            self.before()

    def test_unknown_or_wrong_preflight_identity_blocks(self):
        for key, value in [("state", "unknown"), ("title_id", "CUSA99999"), ("category", "gd"), ("installed_artifacts", None)]:
            old = copy.deepcopy(self.preflight)
            self.preflight[key] = value
            with self.subTest(key=key), self.assertRaises(StoreError):
                self.before()
            self.preflight = old

    def test_update_needs_bound_receipt_fresh_version_and_exact_patch(self):
        self.before()
        self.installed()
        artifact, evidence = self.after()
        self.assertEqual(artifact, self.patch)
        self.assertEqual(evidence["method"], "component_patch_exact_version")
        self.assertEqual(evidence["version_before"], "01.09")
        self.assertTrue(evidence["version_verified"])

    def test_failed_noop_regression_or_unverified_receipt_never_completes(self):
        self.before()
        self.installed()
        for key, value in [("patch_verdict", "did_not_apply"), ("patch_verdict", "regressed"),
                           ("patch_verdict", None), ("app_ver_before", "01.08"),
                           ("app_ver_after", "01.09"), ("verdict", "unverified"), ("job", "other")]:
            old = copy.deepcopy(self.status)
            self.status[key] = value
            with self.subTest(key=key, value=value), self.assertRaises(StoreError):
                self.after()
            self.status = old

    def test_source_binding_and_before_snapshot_cannot_be_fabricated(self):
        self.before()
        self.installed()
        for key, value in [("source_fingerprint", "b" * 64), ("source_size", 99), ("address", "other")]:
            old = copy.deepcopy(self.job["component_preflight"])
            self.job["component_preflight"][key] = value
            with self.subTest(key=key), self.assertRaises(StoreError):
                self.after()
            self.job["component_preflight"] = old

    def test_fresh_version_below_target_fails_even_with_success_receipt(self):
        self.before()
        self.installed()
        self.preflight["installed_version"] = "01.09"
        with self.assertRaises(StoreError):
            self.after()

    def test_dlc_without_own_registration_can_install_and_verify(self):
        self.dlc()
        self.assertEqual(self.before(), (None, None))
        self.preflight.update(state="installed", installed_artifacts=[self.patch])
        artifact, evidence = self.after()
        self.assertEqual(artifact, self.patch)
        self.assertEqual(evidence["component_role"], "dlc")
        self.assertFalse(evidence["version_verified"])

    def fih_dlc(self):
        self.dlc()
        title, label = "PPSA12345", "EXAMPLE000000001"
        cid = f"UP0000-{title}_00-{label}"
        self.package.update(title_id=title, content_id=cid, package_type="PS5AC", platform="ps5",
            category="ac", authenticity="fake_debug", content_type=0x21, content_flags=0x0a020000,
            kind={"kind": "ps5_finalized", "signed_byte": 0, "format_version": 3})
        cnt, cnt_size = 128 * 1024, 64 * 1024
        self.prefix = bytearray(b"P" * (cnt + cnt_size))
        self.prefix[:8] = b"\x7fFIH\x01\x00\x03\x00"
        struct.pack_into("<QQ", self.prefix, 0x58, cnt, cnt_size)
        self.prefix[cnt:cnt + 4] = b"\x7fCNT"
        self.prefix[cnt + 0x40:cnt + 0x64] = cid.encode("ascii")
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.source = Path(folder.name) / "fixture.pkg"
        self.source.write_bytes(self.prefix + b"PK\x03\x04metadata")
        def signature(path):
            st = path.stat()
            return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
        self.installer.s.file_signature = signature
        self.installer.s.file_identity = lambda path: {"device": path.stat().st_dev, "inode": path.stat().st_ino}
        self.app.job_paths = lambda job: (None, self.source, None)
        size = self.source.stat().st_size
        self.job.update(package=copy.deepcopy(self.package), file={"size": size}, local_path=str(self.source),
            file_identity=self.installer.s.file_identity(self.source))
        self.preflight.update(title_id=title, state="not_installed")
        self.status.update(title_id=title, content_id=cid, package_type="PS5AC",
            metrics={"total_bytes": size, "served_bytes": size, "sony_rc": 0})
        self.patch.update(kind="dlc", content_id=cid, size=len(self.prefix), fingerprint="c" * 64,
            path=f"/mnt/ext1/user/addcont/{title}/{label}/ac.pkg")
        self.assertEqual(self.installer.check_before("job", "console", self.package, size, False, None, []), (None, None))
        self.preflight.update(state="installed", installed_artifacts=[self.patch])

        def read(route, body):
            self.assertEqual(route, "/api/ps5/fs/read-preview")
            self.assertEqual(body["path"], self.patch["path"])
            chunk = self.prefix[body["offset"]:body["offset"] + body["max_bytes"]]
            return {"size": len(chunk), "base64": base64.b64encode(chunk).decode()}
        self.app.engine.request = Mock(side_effect=read)

    def test_fih_dlc_verifies_the_same_prefix_with_another_addon_installed(self):
        self.fih_dlc()
        sibling = {**self.patch, "content_id": self.patch["content_id"][:-1] + "2",
                   "path": self.patch["path"].replace("001/ac.pkg", "002/ac.pkg")}
        self.preflight["installed_artifacts"].append(sibling)
        artifact, proof = self.after()
        self.assertEqual(artifact, self.patch)
        self.assertEqual(proof["method"], "component_dlc_fih_prefix")
        self.assertEqual(self.app.engine.request.call_count, 2)
        _, existing = self.installer.check_before("job", "console", self.package, self.job["file"]["size"],
            False, None, self.preflight["installed_artifacts"])
        self.assertEqual(existing["method"], "component_existing_dlc_prefix")

    def test_fih_dlc_refuses_another_addon_ambiguous_inventory_or_truncation(self):
        self.fih_dlc()
        for rows in ([], [self.base], [{**self.patch, "content_id": self.patch["content_id"][:-1] + "2"}],
                     [self.patch, {**self.patch, "path": self.patch["path"].replace("ext1", "ext0")}],
                     [self.patch, {**self.patch, "content_id": ""}],
                     [{**self.patch, "fingerprint": "e" * 64}], [{**self.patch, "size": len(self.prefix) - 1}]):
            with self.subTest(rows=rows), self.assertRaises(StoreError):
                self.after(artifacts=rows)
        self.assertFalse(self.app.engine.request.called)
        self.patch["path"] = self.patch["path"].replace("001/ac.pkg", "002/ac.pkg")
        with self.assertRaises(StoreError):
            self.after()
        self.patch["path"] = self.patch["path"].replace("002/ac.pkg", "001/ac.pkg")
        self.patch["size"] -= 1
        with self.assertRaises(StoreError):
            self.after()
        self.patch["size"] += 1
        self.prefix[-1] ^= 1
        with self.assertRaises(StoreError):
            self.after()
        self.prefix[-1] ^= 1
        self.app.engine.request.side_effect = lambda *args: {"size": 1, "base64": "YQ=="}
        with self.assertRaisesRegex(StoreError, "读取不完整"):
            self.after()

    def test_fih_dlc_needs_source_identity_si_boundary_and_bound_receipt(self):
        self.fih_dlc()
        self.status["content_id"] = self.status["content_id"][:-1] + "2"
        with self.assertRaisesRegex(StoreError, "成功回执"):
            self.after()
        self.status["content_id"] = self.package["content_id"]
        self.job["file_identity"]["inode"] += 1
        with self.assertRaisesRegex(StoreError, "来源文件身份"):
            self.after()
        self.job["file_identity"] = self.installer.s.file_identity(self.source)
        with self.source.open("r+b") as source:
            source.seek(len(self.prefix))
            source.write(b"xxxx")
        with self.assertRaises(StoreError):
            self.after()
        self.assertFalse(self.app.engine.request.called)

    def test_dlc_receipt_cannot_be_rebound_to_replaced_source_same_cid_size(self):
        self.dlc()
        self.before()
        self.preflight.update(state="installed", installed_artifacts=[self.patch])
        self.package["fingerprint"] = "d" * 64
        self.job["package"] = copy.deepcopy(self.package)
        self.patch["fingerprint"] = "d" * 64
        with self.assertRaisesRegex(StoreError, "来源绑定"):
            self.after()

    def test_other_dlc_same_title_does_not_block_new_content_id(self):
        self.dlc()
        self.preflight["state"] = "different_version_installed"
        self.preflight["installed_artifacts"] = [{**self.patch, "content_id": "UP0000-CUSA12345_00-DLC0000000000002"}]
        self.assertEqual(self.before(), (None, None))

    def test_unreadable_other_dlc_identity_cannot_prove_safe_new_install(self):
        self.dlc()
        self.preflight["state"] = "different_version_installed"
        for cid in ["", None, "UP0000-CUSA12345_00-"]:
            self.preflight["installed_artifacts"] = [{**self.patch, "content_id": cid}]
            with self.subTest(cid=cid), self.assertRaises(StoreError):
                self.before()

    def test_same_dlc_id_different_file_blocks_before_install(self):
        self.dlc()
        self.preflight.update(state="different_version_installed", installed_artifacts=[{**self.patch, "fingerprint": "c" * 64}])
        with self.assertRaises(StoreError):
            self.before()

    def test_exact_existing_dlc_reuses_without_appdb(self):
        self.dlc()
        self.preflight.update(state="installed", installed_artifacts=[self.patch])
        artifact, evidence = self.before()
        self.assertEqual(artifact, self.patch)
        self.assertEqual(evidence["component_role"], "dlc")

    def test_dlc_license_only_receipt_without_artifact_never_claims_verified(self):
        self.dlc()
        self.before()
        self.preflight["state"] = "installed"
        with self.assertRaisesRegex(StoreError, "仅解锁型"):
            self.after()

    def test_license_metadata_requires_prior_absence_and_exact_content_identity(self):
        self.license_dlc()
        self.before()
        before = self.job["component_preflight"]["metadata_before"]
        self.assertEqual(before["state"], "absent")
        self.assertEqual(before["missing_path"], "/user/appmeta/addcont/CUSA12345")
        self.land_metadata()
        artifact, proof = self.after()
        self.assertEqual(artifact["kind"], "dlc_registration")
        self.assertNotIn("fingerprint", artifact)
        self.assertEqual(proof["method"], "component_dlc_registration")
        self.assertEqual(proof["source_fingerprint"], self.package["fingerprint"])
        self.assertEqual(proof["registration_path"], self.meta_path)
        self.assertNotEqual(proof["metadata_sha256"], proof["source_fingerprint"])
        self.assertEqual(proof["before_nonce"], before["nonce"])

    def test_license_metadata_preexisting_or_unreadable_parent_is_not_absence(self):
        self.license_dlc()
        self.fs.add(self.meta_dir, "dir")
        with self.assertRaisesRegex(StoreError, "已有登记目录"):
            self.before()
        self.license_dlc()
        self.app.console._all_entries = Mock(side_effect=StoreError("pagination failed", 502))
        with self.assertRaisesRegex(StoreError, "pagination failed"):
            self.before()
        self.assertNotIn("component_preflight", self.job)

    def test_license_metadata_cannot_create_before_evidence_after_submission(self):
        self.license_dlc()
        self.job.update(install_attempted=True, engine_job="install")
        with self.assertRaisesRegex(StoreError, "不能补造"):
            self.before()

    def test_license_metadata_missing_or_rebound_before_record_is_rejected(self):
        self.license_dlc()
        self.before()
        self.land_metadata()
        original = copy.deepcopy(self.job["component_preflight"]["metadata_before"])
        for change in [None, {"address": "other"}, {"source_fingerprint": "b" * 64},
                       {"source_size": 101}, {"path": self.meta_dir + "2"}, {"nonce": ""},
                       {"missing_path": "/other"}, {"parent_path": "/"}]:
            self.job["component_preflight"]["metadata_before"] = None if change is None else {**original, **change}
            with self.subTest(change=change), self.assertRaisesRegex(StoreError, "安装前不存在"):
                self.after()

    def test_license_metadata_wrong_optional_fields_or_missing_full_cid_rejected(self):
        for change in [{"CONTENT_ID": "UP0000-CUSA12345_00-DLC0000000000002"}, {"CONTENT_ID": ""},
                       {"TITLE_ID": "CUSA99999"}, {"CATEGORY": "gd"}, {"APP_VER": "01.11"}]:
            self.license_dlc()
            self.before()
            self.land_metadata({**self.meta_fields, **change})
            with self.subTest(change=change), self.assertRaises(StoreError):
                self.after()

    def test_license_metadata_rejects_links_empty_dirs_and_changed_reads(self):
        self.license_dlc()
        self.before()
        self.land_metadata()
        self.fs.nodes[self.meta_path]["kind"] = "link"
        with self.assertRaisesRegex(StoreError, "符号链接"):
            self.after()
        self.fs.nodes[self.meta_path]["kind"] = "file"
        self.fs.read_hook = lambda node, result: node.update(mtime=2)
        with self.assertRaisesRegex(StoreError, "发生变化"):
            self.after()
        self.fs.read_hook = None
        del self.fs.nodes[self.meta_path]
        with self.assertRaisesRegex(StoreError, "没有含完整"):
            self.after()

    def test_license_metadata_rejects_truncated_duplicate_or_invalid_sfo(self):
        self.license_dlc()
        self.before()
        valid = make_sfo(self.meta_fields)
        duplicate = make_sfo(list(self.meta_fields.items()) + [("CONTENT_ID", self.package["content_id"])])
        for data in [valid[:-1], duplicate, b"x" * 25]:
            self.fs.add(self.meta_path, "file", data)
            self.job.update(install_attempted=True, engine_job="install")
            with self.subTest(size=len(data)), self.assertRaises(StoreError):
                self.after()

    def test_license_metadata_accepts_unrelated_binary_but_not_binary_identity(self):
        self.license_dlc()
        self.before()
        self.land_metadata({**self.meta_fields, "PARAMS": (0x0004, b"\xff\xfe\x80"),
                            "ATTRIBUTE": (0x0404, struct.pack("<I", 1))})
        _, proof = self.after()
        self.assertEqual(proof["method"], "component_dlc_registration")
        self.land_metadata({**self.meta_fields,
                            "CONTENT_ID": (0x0004, self.package["content_id"].encode() + b"\0")})
        with self.assertRaisesRegex(StoreError, "Content ID"):
            self.after()

    def test_license_metadata_does_not_hide_conflicting_pkg_or_unverified_receipt(self):
        self.license_dlc()
        self.before()
        self.land_metadata()
        self.preflight["installed_artifacts"] = [{**self.patch, "fingerprint": "b" * 64}]
        with self.assertRaisesRegex(StoreError, "文件未通过"):
            self.after()
        self.preflight["installed_artifacts"] = []
        self.status["verdict"] = "unverified"
        with self.assertRaisesRegex(StoreError, "成功回执"):
            self.after()

    def test_license_metadata_supports_sce_sys_sfo_without_general_json_fallback(self):
        self.license_dlc()
        self.before()
        self.meta_path = self.meta_dir + "/sce_sys/param.sfo"
        self.land_metadata()
        artifact, proof = self.after()
        self.assertEqual(artifact["path"], self.meta_path)
        self.assertEqual(proof["registration_path"], self.meta_path)

    def test_license_metadata_branch_never_applies_to_ps5_or_data_dlc(self):
        for variant in [{"package_type": "PS5AC", "platform": "ps5"}, {"content_type": 0x1B},
                        {"content_type": True}, {"content_type": None}]:
            with self.subTest(variant=variant):
                self.assertFalse(ComponentInstaller._license_only({"package_type": "PS4AC", "category": "ac",
                    "platform": "ps4", "content_type": 0x1C, **variant}))

    def test_real_complete_records_registration_without_claiming_pkg_location(self):
        import server
        import test_server as fixtures
        self.license_dlc()
        self.before()
        self.land_metadata()
        artifact, proof = self.after()
        harness = fixtures.StoreCase()
        harness.setUp()
        try:
            job_id = harness.new_job()
            harness.app.db.update(job_id, package=self.package, download_verified=True)
            harness.app.console._appdb = Mock(side_effect=AssertionError("DLC has no independent appdb record"))
            harness.app._complete(job_id, artifact, verification=proof)
            saved = harness.app.db.get_job(job_id)
            self.assertEqual(saved["phase"], "completed")
            self.assertIsNone(saved["installation"]["path"])
            self.assertEqual(saved["installation"]["medium"], "仅解锁内容，无独立数据包")
            self.assertEqual(saved["installation"]["registration_path"], self.meta_path)
            self.assertEqual(saved["installation"]["metadata_sha256"], proof["metadata_sha256"])
            self.assertEqual(saved["install_verification"]["source_fingerprint"], self.package["fingerprint"])
        finally:
            harness.tearDown()

    def test_artifact_path_kind_and_content_must_match(self):
        self.dlc()
        self.before()
        for change in [{"kind": "base"}, {"path": "/data/ac.pkg"},
                       {"path": "/user/addcont/CUSA12345/../ac.pkg"},
                       {"content_id": "other"}, {"size": True}, {"fingerprint": "c" * 64}]:
            self.preflight.update(state="installed", installed_artifacts=[{**self.patch, **change}])
            with self.subTest(change=change), self.assertRaises(StoreError):
                self.after()

    def test_ps5_fih_update_uses_inner_artifact_plus_fresh_version(self):
        self.package.update(title_id="PPSA12345", content_id="UP0000-PPSA12345_00-EXAMPLE000000000", package_type="PS5DP",
                            app_ver="01.800.905", platform="ps5", authenticity="fake_debug", content_type=0x20,
                            content_flags=0x40000000, kind={"kind": "ps5_finalized", "signed_byte": 0, "format_version": 3})
        self.job["package"] = copy.deepcopy(self.package)
        self.base.update(content_id=self.package["content_id"], path="/mnt/ext1/user/app/PPSA12345/app.pkg")
        self.apps["titles"] = [{"title_id": "PPSA12345"}]
        self.preflight.update(title_id="PPSA12345", installed_version="01.800.700", installed_artifacts=[self.base])
        self.before()
        # The pinned engine's old two-segment parser returns inconclusive for
        # PS5 versions. A new actual appinfo reading must still prove the rise.
        self.status.update(title_id="PPSA12345", content_id=self.package["content_id"], package_type="PS5DP",
                           app_ver_before="01.800.700", app_ver_after="01.800.700", patch_verdict="inconclusive")
        self.preflight.update(state="installed", installed_version="01.800.905")
        artifact, evidence = self.after()
        self.assertEqual(artifact, self.base)
        self.assertEqual(evidence["method"], "component_patch_inner_version")
        self.assertTrue(evidence["version_verified"])
        self.preflight["installed_version"] = "01.800.700"
        with self.assertRaises(StoreError):
            self.after()

    def test_ps4_never_uses_loose_inner_image_rule(self):
        self.before()
        self.installed()
        self.patch["fingerprint"] = "b" * 64
        with self.assertRaises(StoreError):
            self.after()


if __name__ == "__main__":
    unittest.main()
