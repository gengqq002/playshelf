"""Release privacy checks use generated data; no real credentials or devices."""
import contextlib
import io
import hashlib
import json
from pathlib import Path
import secrets
import shutil
import subprocess
import tarfile
import tempfile
import unittest
import zipfile
from unittest.mock import patch

from scripts import audit_release as audit


def tar_bytes(entries):
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w") as archive:
        for path, data in entries.items():
            info = tarfile.TarInfo(path)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return output.getvalue()


class ReleasePatternTests(unittest.TestCase):
    def test_source_allowlist_excludes_private_outputs_and_unknown_root_python(self):
        for path in ("server.py", "package_integrity.py", ".env.example", "docs/FNOS.md", "scripts/audit_release.py",
                     "scripts/playshelf_verify_fih.rs", "scripts/ps5upload-fused-verify.patch", "compose.dockge.yaml",
                     "tests/test_release_audit.py", ".github/workflows/check.yml", "web/app.js"):
            self.assertTrue(audit.allowed_source(path), path)
        for path in ("state/store.sqlite3", "test-results/report.json", ".env", "credentials.py",
                     "web/covers/game.jpg", "build/tool", "scripts/local.rs", "../README.md", "C:/Users/name/.env", "web/assets/icon.png"):
            self.assertFalse(audit.allowed_source(path), path)

    def test_reports_only_location_and_type_never_matched_secret(self):
        secret = secrets.token_urlsafe(32)
        content = ('ACCESS_TOKEN = "' + secret + '"\n').encode()
        findings = audit.scan_bytes("server.py", content)
        self.assertEqual([f.kind for f in findings], ["credential_literal"])
        report = json.dumps([audit.asdict(f) for f in findings])
        self.assertNotIn(secret, report)
        self.assertEqual(findings[0].line, 1)

    def test_known_provider_tokens_are_detected_even_in_test_directory(self):
        value = "gh" + "p_" + secrets.token_hex(24)
        findings = audit.scan_bytes("tests/test_example.py", value.encode())
        self.assertEqual([f.kind for f in findings], ["provider_access_token"])

    def test_unlabelled_test_secret_is_not_blanket_exempt(self):
        value = secrets.token_urlsafe(32)
        findings = audit.scan_bytes("tests/test_example.py", ('token="' + value + '"').encode())
        self.assertEqual(findings[0].kind, "credential_literal")

    def test_synthetic_fixtures_examples_and_upstream_project_links_do_not_fail(self):
        content = ('token="synthetic-secret-token"\n'
                   'url="https://pan.baidu.com/s/1SyntheticShareForTests"\n'
                   'url="https://github.com/example/playshelf"\n'
                   'host="192.0.2.25"\nnetwork="192.168.0.0/16"\n').encode()
        self.assertEqual(audit.scan_bytes("tests/test_example.py", content), [])

    def test_nonexample_private_source_address_is_error_but_test_literal_requires_review(self):
        address = bytes([172, 22, 37, 46])
        content = (".".join(map(str, address))).encode()
        self.assertEqual(audit.scan_bytes("server.py", content)[0].severity, "error")
        self.assertEqual(audit.scan_bytes("tests/test_example.py", content)[0].severity, "review")

    def test_fnos_unique_mount_paths_block_in_source_tests_and_image(self):
        identity = "1000-4-" + secrets.token_hex(4)
        directory = "/vol02/" + identity + "/downloads"
        for path in ("server.py", "tests/test_example.py", "layer!app/source.tar.gz!tests/test_example.py"):
            for value in (directory, directory.replace("/", "\\/"), directory.replace("/", "\\")):
                with self.subTest(path=path, escaped=value != directory):
                    findings = audit.scan_bytes(path, value.encode(), image=path.startswith("layer!"))
                    matches = [f for f in findings if f.kind == "personal_fnos_mount_path"]
                    self.assertEqual(len(matches), 1)
                    self.assertEqual(matches[0].severity, "error")
                    self.assertNotIn(identity, json.dumps([audit.asdict(f) for f in findings]))

    def test_fnos_uuid_root_blocks_but_generic_examples_do_not(self):
        groups = [secrets.token_hex(n) for n in (4, 2, 2, 2, 6)]
        content = ("/vol1/" + "-".join(groups)).encode()
        self.assertEqual(audit.scan_bytes("tests/test_example.py", content)[0].kind, "personal_fnos_mount_path")
        examples = ["/vol1/example/downloads/ps5-store", "/vol02/shared", "/vol1/1000/downloads",
                    "/vol1/example-user/downloads", "/vol2/<user-id>/downloads"]
        for value in examples:
            self.assertEqual(audit.scan_bytes("docs/FNOS.md", value.encode()), [])

    def test_sqlite_magic_is_detected_even_when_renamed(self):
        findings = audit.scan_bytes("web/innocent.bin", b"SQLite format 3\0" + bytes(64), image=True)
        self.assertEqual(findings[0].kind, "sqlite_database_content")

    def test_distribution_ca_path_allowed_but_private_key_content_detected(self):
        self.assertIsNone(audit.forbidden_path("etc/ssl/certs/ca-certificates.crt", image=True))
        content = ("-----BEGIN " + "PRIVATE KEY-----\n" + secrets.token_urlsafe(64).replace("-", "A").replace("_", "B")).encode()
        self.assertEqual(audit.scan_bytes("etc/ssl/certs/hidden.crt", content, image=True)[0].kind, "private_key")


@unittest.skipUnless(shutil.which('git'), 'Git source-history checks run separately on the build host')
class SourceAndHistoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.repo = Path(self.temp.name) / "repo"
        self.repo.mkdir()
        self.git("init", "-q")
        self.git("config", "user.name", "Synthetic Release Test")
        self.git("config", "user.email", "release-test@example.invalid")

    def git(self, *args):
        subprocess.run(["git", "-C", str(self.repo), *args], check=True,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=self.repo)

    def write(self, path, content):
        target = self.repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)

    def test_archive_uses_audited_source_bytes_and_has_no_host_ownership(self):
        self.write("server.py", b"print('clean')\n")
        self.write(".gitignore", b"state/\n.env\n")
        self.write("state/store.sqlite3", b"SQLite format 3\0")
        self.write(".env", b"PRIVATE=runtime\n")
        self.git("add", "server.py", ".gitignore")
        findings, approved = audit.audit_source(self.repo)
        self.assertEqual(findings, [])
        self.write("server.py", b"not the audited bytes")
        destination = Path(self.temp.name) / "release.tar.gz"
        audit.write_source_archive(destination, approved)
        with tarfile.open(destination) as archive:
            self.assertEqual(set(archive.getnames()), {"server.py", ".gitignore"})
            self.assertEqual(archive.extractfile("server.py").read(), b"print('clean')\n")
            for member in archive:
                self.assertEqual((member.uid, member.gid, member.uname, member.gname), (0, 0, "", ""))

    def test_tracked_runtime_data_fails_even_if_gitignore_would_ignore_it(self):
        self.write("state/store.sqlite3", b"SQLite format 3\0")
        self.git("add", "state/store.sqlite3")
        findings, approved = audit.audit_source(self.repo)
        self.assertTrue(findings)
        self.assertEqual(approved, [])

    def test_history_finds_removed_secret_and_does_not_print_it(self):
        secret = secrets.token_urlsafe(32)
        self.write("server.py", ('token="' + secret + '"\n').encode())
        self.git("add", "server.py")
        self.git("commit", "-qm", "synthetic old version")
        self.write("server.py", b"print('clean')\n")
        self.git("add", "server.py")
        self.git("commit", "-qm", "synthetic current version")
        self.assertEqual(audit.audit_source(self.repo)[0], [])
        findings, scope = audit.audit_history(self.repo)
        self.assertEqual(scope["commits"], 2)
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].kind, "credential_literal")
        self.assertRegex(findings[0].revision, r"^[a-f0-9]{40}$")
        self.assertNotIn(secret, json.dumps([audit.asdict(f) for f in findings]))

    def test_unknown_untracked_file_only_enters_explicit_precommit_audit(self):
        self.write("server.py", b"print('clean')\n")
        self.write("my-private-settings.py", b"config = {}\n")
        self.git("add", "server.py")
        self.assertEqual(audit.audit_source(self.repo)[0], [])
        findings, _ = audit.audit_source(self.repo, include_untracked=True)
        self.assertEqual(findings[0].path, "my-private-settings.py")


class ImageLayerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "image.tar"

    def image(self, layers, env=None):
        entries = {"config.json": json.dumps({"config": {"Env": env or []}}).encode()}
        names = []
        for index, layer in enumerate(layers):
            name = "layer" + str(index) + "/layer.tar"
            entries[name] = tar_bytes(layer)
            names.append(name)
        entries["manifest.json"] = json.dumps([{"Config": "config.json", "Layers": names}]).encode()
        self.path.write_bytes(tar_bytes(entries))

    def test_scans_earlier_layer_even_when_later_layer_deletes_runtime_database(self):
        self.image([{"state/store.sqlite3": b"SQLite format 3\0"}, {"state/.wh.store.sqlite3": b""}])
        findings, scope = audit.audit_image(self.path)
        self.assertEqual(scope["layers"], 2)
        self.assertTrue(any(f.kind == "sqlite_database_content" and f.path.startswith("layer0/") for f in findings))

    def test_image_environment_credentials_are_detected_without_value_in_report(self):
        secret = secrets.token_urlsafe(32)
        self.image([{"app/server.py": b"print('clean')\n"}], env=["ACCESS_TOKEN=" + secret])
        findings, _ = audit.audit_image(self.path)
        self.assertTrue(any(f.kind == "credential_environment" for f in findings))
        self.assertNotIn(secret, json.dumps([audit.asdict(f) for f in findings]))

    def test_scans_nested_zip_runtime_data_without_extracting_files(self):
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("state/renamed.bin", b"SQLite format 3\0")
        self.image([{"app/bundle.zip": output.getvalue()}])
        findings, _ = audit.audit_image(self.path)
        self.assertTrue(any(f.kind == "sqlite_database_content" and "bundle.zip!" in f.path for f in findings))
        self.assertFalse((Path(self.temp.name) / "state").exists())

    def test_empty_docker_whiteouts_are_not_treated_as_archives(self):
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("public.txt", b"clean distribution file")
        self.image([{"tmp/library.whl": output.getvalue()},
                    {"tmp/.wh.library.whl": b"", "tmp/.wh..wh..opq": b""}])
        findings, scope = audit.audit_image(self.path)
        self.assertEqual(findings, [])
        self.assertEqual(scope["layers"], 2)

    def test_nonempty_whiteout_lookalikes_do_not_hide_credentials(self):
        content = ("TOKEN=" + json.dumps(secrets.token_urlsafe(24))).encode()
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("configuration.txt", content)
        self.image([{"tmp/.wh.configuration.txt": content,
                     "tmp/.wh.library.whl": output.getvalue()}])
        findings, _ = audit.audit_image(self.path)
        self.assertTrue(any("configuration.txt" in f.path and f.kind == "credential_literal" for f in findings))
        self.assertTrue(any(".wh.library.whl!" in f.path and f.kind == "credential_literal" for f in findings))

    def test_clean_minimal_image_does_not_reject_public_ca_or_os_paths(self):
        self.image([{"etc/ssl/certs/ca-certificates.crt": b"public distribution certificate bundle",
                     "app/server.py": b"print('clean')\n", "var/log/apt/history.log": b"distribution package installation"}])
        findings, scope = audit.audit_image(self.path)
        self.assertEqual(findings, [])
        self.assertEqual(scope, {"layers": 1, "regular_files": 3})

    def public_fixture(self, path="usr/lib/reviewed-distribution-file"):
        content = ("TOKEN=" + json.dumps(secrets.token_urlsafe(24)) + "\n").encode()
        rule = {"sha256": hashlib.sha256(content).hexdigest(),
                "kinds": ["credential_literal", "credential_environment"],
                "source": "Synthetic test of a manually reviewed public distribution file"}
        return content, {path: rule}

    def test_exact_public_path_digest_and_kind_remain_visible_for_review(self):
        path = "usr/lib/reviewed-distribution-file"
        content, rules = self.public_fixture(path)
        self.image([{path: content}])
        with patch.dict(audit.PUBLIC_IMAGE_BASELINES, rules):
            findings, _ = audit.audit_image(self.path)
        self.assertTrue(findings)
        for finding in findings:
            self.assertEqual(finding.severity, "review")
            self.assertEqual(finding.public_baseline_sha256, hashlib.sha256(content).hexdigest())
            self.assertEqual(finding.public_baseline_source, rules[path]["source"])
            self.assertIn("manually reviewed", finding.review_note)
        self.assertNotIn(content.decode().strip(), json.dumps([audit.asdict(f) for f in findings]))

    def test_modified_public_bytes_and_same_bytes_at_unapproved_path_block(self):
        path = "usr/lib/reviewed-distribution-file"
        content, rules = self.public_fixture(path)
        for name, data in ((path, content + b"changed"), ("usr/lib/other-file", content)):
            with self.subTest(path=name, changed=data != content):
                self.image([{name: data}])
                with patch.dict(audit.PUBLIC_IMAGE_BASELINES, rules):
                    findings, _ = audit.audit_image(self.path)
                self.assertTrue(findings)
                self.assertTrue(all(f.severity == "error" and f.public_baseline_sha256 is None for f in findings))

    def test_public_rule_never_approves_runtime_paths_or_image_environment(self):
        for path in ("state/credentials", "bdpan-config/token.json", "app/.env"):
            content, rules = self.public_fixture(path)
            self.image([{path: content}], env=[content.decode().strip()])
            with patch.dict(audit.PUBLIC_IMAGE_BASELINES, rules):
                findings, _ = audit.audit_image(self.path)
            self.assertTrue(any(f.path == "config.json" and f.severity == "error" for f in findings))
            self.assertTrue(all(f.severity == "error" for f in findings))

    def test_unreviewed_finding_kind_and_later_modified_layer_still_block(self):
        path = "usr/lib/reviewed-distribution-file"
        content, rules = self.public_fixture(path)
        private_key = ("-----BEGIN " + "PRIVATE KEY-----\n" + "A" * 80).encode()
        content += private_key
        rules[path]["sha256"] = hashlib.sha256(content).hexdigest()
        self.image([{path: content}, {path: content + b"changed"}])
        with patch.dict(audit.PUBLIC_IMAGE_BASELINES, rules):
            findings, _ = audit.audit_image(self.path)
        self.assertTrue(any(f.path.startswith("layer0/") and f.kind == "private_key" and f.severity == "error" for f in findings))
        self.assertTrue(any(f.path.startswith("layer0/") and f.kind == "credential_literal" and f.severity == "review" for f in findings))
        self.assertTrue(all(f.severity == "error" for f in findings if f.path.startswith("layer1/")))

    def test_truncated_public_file_does_not_qualify_for_review(self):
        path = "usr/lib/reviewed-distribution-file"
        content, rules = self.public_fixture(path)
        with patch.dict(audit.PUBLIC_IMAGE_BASELINES, rules):
            findings = audit.scan_stream("layer!" + path, io.BytesIO(content), len(content) + 1, image_path=path)
        self.assertTrue(any(f.kind == "truncated_archive_member" for f in findings))
        self.assertTrue(all(f.severity == "error" for f in findings))

    def test_public_baselines_are_exact_paths_and_never_change_plain_source_scan(self):
        for path, rule in audit.PUBLIC_IMAGE_BASELINES.items():
            self.assertEqual(audit.normalized_path(path), path)
            self.assertNotRegex(path, r"[?*\[\]]")
            self.assertRegex(rule["sha256"], r"^[a-f0-9]{64}$")
            self.assertIsNone(audit.forbidden_path(path, image=True))
            self.assertTrue(rule["source"])
        path = "usr/lib/reviewed-distribution-file"
        content, rules = self.public_fixture(path)
        with patch.dict(audit.PUBLIC_IMAGE_BASELINES, rules):
            findings = audit.scan_bytes(path, content)
        self.assertTrue(findings)
        self.assertTrue(all(f.severity == "error" for f in findings))

    def test_invalid_archive_returns_failure_without_echoing_input_exception(self):
        self.path.write_bytes(b"not a docker archive")
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = audit.main(["--image-only", "--image-tar", str(self.path)])
        self.assertEqual(code, 2)
        report = json.loads(output.getvalue())
        self.assertFalse(report["clean"])
        self.assertNotIn(str(self.path), output.getvalue())


if __name__ == "__main__":
    unittest.main()
