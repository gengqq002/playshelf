#!/usr/bin/env python3
"""Audit source/history and every docker-save layer without printing secrets.

Uses only the standard library. Findings identify paths, revisions, line
numbers and categories, never matched values. This is a release gate for known
data classes, not a proof that arbitrary personal information cannot exist.
Run --history before publishing a repository; a clean current tree does not
erase older blobs. Source archives contain only allowlisted versioned files.
An optional --include-untracked includes allowlisted new files for pre-commit
checks. Docker archives are read, never extracted or executed.
"""
from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass, replace
import hashlib
import io
import ipaddress
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tarfile
import zipfile


ROOT_SOURCE = {
    ".dockerignore", ".env.example", ".gitattributes", ".gitignore", "Dockerfile",
    "compose.yaml", "compose.release.yaml", "compose.dockge.yaml",
    "README.md", "THIRD_PARTY_NOTICES.md", "LICENSE", "SECURITY.md",
    "archive_jobs.py", "archive_support.py", "cache_manager.py", "catalog_view.py",
    "cloud_accounts.py", "cloud_authorization.py", "cloud_control.py", "cloud_library.py", "cloud_settings.py",
    "console_manager.py", "console_connection.py", "fnos_download.py", "fnos_store.py", "resource_search.py",
    "resource_sources.py", "run.py", "server.py", "site_2468c_adapter.py", "site_dabings_adapter.py",
    "source_discovery.py", "qr_svg.py", "resource_links.py", "torrent_files.py", "package_integrity.py",
    "install_plans.py", "component_installer.py", "package_bundles.py",
}
BLOCKED_COMPONENTS = {
    ".git", "state", "data", "downloads", "bdpan-config", "fnos-auth", "fnos-tools",
    "test-results", "deploy", "covers", ".fnos-staging", "__pycache__", ".venv", "venv",
    ".ssh", ".bdpan", ".fnos-cli", "node_modules",
}
RUNTIME_FILES = {"admin-token", "credentials", "credentials.json", "tokens.json", "token.json",
                 "session.json", "sessions.json", "cookies.txt", "id_rsa", "id_ed25519",
                 "store.sqlite3", "cloud-fnos.json"}
IPV4 = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.])")
PRIVATE_NETS = tuple(ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
GENERIC_EXAMPLES = (ipaddress.ip_network("192.168.1.0/24"), ipaddress.ip_network("10.0.0.0/24"))
SHARE = re.compile(r"https?://(?:pan\.baidu\.com/s/|pan\.quark\.cn/s/|115\.com/s/)([A-Za-z0-9_-]{5,})")
FIXTURE_SHARE = re.compile(r"synthetic|test|example|fake|share", re.I)
SECRET_LITERAL = re.compile(
    r'''(?i)(?:["']?(?:[A-Z_]*TOKEN|[A-Z_]*SECRET|PASSWORD|PASSWD|API_KEY|APIKEY|COOKIE|AUTHORIZATION)["']?)'''
    r'''\s*[:=]\s*(["'])([^\r\n"']{8,})\1''')
SECRET_ENV = re.compile(r"(?i)^(?:[A-Z_]*TOKEN|[A-Z_]*SECRET|PASSWORD|PASSWD|API_KEY|APIKEY|COOKIE)=(.{8,})$")
PRIVATE_KEY = re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH )?PRIVATE KEY-----[\r\n]+[A-Za-z0-9+/=]{20,}")
KNOWN_TOKEN = re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}|AKIA[A-Z0-9]{16})\b")
LOCAL_USER_PATH = re.compile(r"(?i)(?:[A-Z]:[/\\]Users[/\\](?!Public\b|Default\b|<|\$)[A-Za-z0-9._-]+|/home/(?!example\b|user\b|<|\$)[A-Za-z0-9._-]+)")
# fnOS imports can include a per-device/user mount identifier. A literal is
# still identifying information when copied into a test fixture. Ordinary
# named example directories and numeric user roots alone are not unique IDs.
FNOS_MOUNT_PATH = re.compile(
    r'''(?i)[/\\]vol[0-9]+[/\\](?:[0-9]+-[0-9]+-[0-9a-f]{8,64}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})(?=$|[/\\\s"'<>])''')
URL_CREDENTIALS = re.compile(r"https?://[^\s/@:'\"]+:[^\s/@'\"]+@")
IDENTITY_LITERAL = re.compile(r'''(?i)["'](?:uk|user_id|uid|account_id|netdisk_name|baidu_name|username)["']\s*:\s*["']([^"']{3,})["']''')
MAX_SOURCE_BYTES = 8 * 1024 * 1024
MAX_NESTED_BYTES = 32 * 1024 * 1024
MAX_NESTED_DEPTH = 3


# Manually reviewed PUBLIC distribution content from a fresh Ubuntu 24.04 build
# (2026-11-28), never a running/personal instance. Only this exact path, whole-file
# SHA256 and recorded finding kind qualify. Package source files were checked
# against dpkg package checksums; generated defaults/pyc were checked against the
# clean image. New APT revisions or pyc bytes fail closed until reviewed again.
# These rules do not apply to image Env/config, source/history, archives, runtime
# paths or unrelated finding kinds. They remain visible as review findings with
# provenance, not silently ignored. Do not add directories, globs or mutable
# package-name-only trust rules. Temporary installer copies are NOT allowlisted.
PUBLIC_IMAGE_BASELINES = {
    "etc/passwd": {
        "sha256": "4c64f40bde7febebe91ea2f99d83c619ebcd7c4050eeba7fc9fa6f1d921c8410",
        "kinds": [
            "personal_local_path"
        ],
        "source": "Ubuntu 24.04 clean image / signed APT; official base image default file"
    },
    "etc/security/access.conf": {
        "sha256": "f68915c4eb637aacbfa01cf26dc469a73f70acb0495efc4b074ecbc626bcb345",
        "kinds": [
            "private_device_address"
        ],
        "source": "Ubuntu 24.04 clean image / signed APT; libpam-modules:amd64 1.5.3-5ubuntu5.7"
    },
    "usr/bin/python3.12": {
        "sha256": "e50d468e8b0adfb05733f5b87b3cff34829c4a8c1aea50c865aa8bdfe4bb150f",
        "kinds": [
            "personal_local_path"
        ],
        "source": "Ubuntu 24.04 clean image / signed APT; python3.12-minimal 3.12.3-1ubuntu0.17"
    },
    "usr/lib/python3.12/__pycache__/ntpath.cpython-312.pyc": {
        "sha256": "b9be421740d80a5baa52e36b4a9c8cf4c43c11ad192359052049ad63de610151",
        "kinds": [
            "personal_local_path"
        ],
        "source": "Ubuntu 24.04 clean image / signed APT; libpython3.12-stdlib:amd64 3.12.3-1ubuntu0.17; compiled from packaged Python source during the clean build"
    },
    "usr/lib/python3.12/_compat_pickle.py": {
        "sha256": "12c8356a3d40bd0a336f13d7c6e2bed50d5c1a876563766a3175a6b328b5855e",
        "kinds": [
            "credential_literal"
        ],
        "source": "Ubuntu 24.04 clean image / signed APT; libpython3.12-minimal:amd64 3.12.3-1ubuntu0.17"
    },
    "usr/lib/python3.12/locale.py": {
        "sha256": "d1134b7212bad37b7b81339061dc37a19a194aa183ec2cb60412cf365993b151",
        "kinds": [
            "account_identity_literal"
        ],
        "source": "Ubuntu 24.04 clean image / signed APT; libpython3.12-minimal:amd64 3.12.3-1ubuntu0.17"
    },
    "usr/lib/python3.12/ntpath.py": {
        "sha256": "c4dd79bf103677daaad873952b89fc1f973425e7b250006cc35af4c164181da8",
        "kinds": [
            "personal_local_path"
        ],
        "source": "Ubuntu 24.04 clean image / signed APT; libpython3.12-stdlib:amd64 3.12.3-1ubuntu0.17"
    },
    "usr/lib/python3.12/urllib/__pycache__/request.cpython-312.pyc": {
        "sha256": "50798d33c5286ec8218736bc7fe2e69368360b72b3aaeea14e98d11883d0e5e5",
        "kinds": [
            "credential_environment",
            "credential_literal",
            "private_device_address"
        ],
        "source": "Ubuntu 24.04 clean image / signed APT; libpython3.12-minimal:amd64 3.12.3-1ubuntu0.17; compiled from packaged Python source during the clean build"
    },
    "usr/lib/python3.12/urllib/request.py": {
        "sha256": "96ae4b051b87eb7694da24f5fa75bf3931486b49b755699934bf15ab0ca5829d",
        "kinds": [
            "credential_environment",
            "credential_literal",
            "private_device_address"
        ],
        "source": "Ubuntu 24.04 clean image / signed APT; libpython3.12-minimal:amd64 3.12.3-1ubuntu0.17"
    },
    "usr/lib/python3.12/venv/scripts/common/Activate.ps1": {
        "sha256": "3795a060dea7d621320d6d841deb37591fadf7f5592c5cb2286f9867af0e91df",
        "kinds": [
            "personal_local_path"
        ],
        "source": "Ubuntu 24.04 clean image / signed APT; libpython3.12-stdlib:amd64 3.12.3-1ubuntu0.17"
    },
    "usr/lib/x86_64-linux-gnu/libgnutls.so.30.37.1": {
        "sha256": "ddbae2995750875c07bc218d12a062d73f8250678f54dedda7e9be5068781c98",
        "kinds": [
            "private_key"
        ],
        "source": "Ubuntu 24.04 clean image / signed APT; libgnutls30t64:amd64 3.8.3-1.1ubuntu3.6"
    },
    "usr/local/bin/ps5upload-engine": {
        "sha256": "7e12197f57f56ddeec8de8123774116a053500cd1249602ef2263a9935e77aab",
        "kinds": [
            "account_identity_literal",
            "credential_environment",
            "credential_literal",
            "personal_local_path",
            "private_device_address"
        ],
        "source": "PS5Upload v12.6.30 Linux x64 official release; SHA256 pinned by Dockerfile and scripts/prepare_build.py"
    },
    "opt/bdpan/bdpan": {
        "sha256": "657392621152ba79a4caf6942eaf3b26ec56b25b03d39456ae227fc680434742",
        "kinds": [
            "cloud_share_link"
        ],
        "source": "Baidu bdpan 3.9.0 official binary; SHA256 pinned by Dockerfile"
    },
    "root/.local/bdpan/versions/3.9.0/bdpan": {
        "sha256": "657392621152ba79a4caf6942eaf3b26ec56b25b03d39456ae227fc680434742",
        "kinds": [
            "cloud_share_link"
        ],
        "source": "Baidu bdpan 3.9.0 official binary; SHA256 pinned by Dockerfile"
    }
}


@dataclass(frozen=True)
class Finding:
    path: str
    kind: str
    revision: str | None = None
    line: int | None = None
    severity: str = "error"
    public_baseline_sha256: str | None = None
    public_baseline_source: str | None = None
    review_note: str | None = None


def normalized_path(value):
    value = str(value).replace("\\", "/")
    while value.startswith("./"):
        value = value[2:]
    if (not value or value.startswith("/") or any(p in {"", ".", ".."} for p in value.split("/"))
            or any(ord(c) < 32 for c in value) or re.match(r"^[A-Za-z]:", value)):
        return None
    return value


def allowed_source(path):
    path = normalized_path(path)
    if path is None:
        return False
    if path in ROOT_SOURCE:
        return True
    parts = PurePosixPath(path).parts
    if any(p.lower() in BLOCKED_COMPONENTS for p in parts):
        return False
    if len(parts) == 2 and parts[0] == "scripts":
        return parts[1].endswith(".py") or parts[1] in {"playshelf_verify_fih.rs", "ps5upload-fused-verify.patch"}
    if len(parts) == 2 and parts[0] == "tests":
        return (parts[1].startswith("test_") and parts[1].endswith(".py")) or parts[1].endswith("_ui.cjs")
    if len(parts) == 2 and parts[0] == "docs":
        return parts[1].endswith(".md")
    if path.startswith(".github/workflows/") and len(parts) == 3:
        return parts[-1].endswith((".yml", ".yaml"))
    return path in {"web/app.js", "web/index.html", "web/styles.css"}


def forbidden_path(path, image=False):
    norm = normalized_path(path)
    if norm is None:
        return "unsafe_archive_path"
    parts = PurePosixPath(norm).parts
    lowered = [p.lower() for p in parts]
    name = lowered[-1]
    if name in RUNTIME_FILES or (name == ".env" or name.startswith(".env.") and name != ".env.example"):
        return "credential_or_runtime_file"
    if re.search(r"\.(?:sqlite\w*|db)(?:[-.].*)?$", name):
        return "database_file"
    if not image:
        if any(p in BLOCKED_COMPONENTS for p in lowered):
            return "runtime_or_private_directory"
        if re.search(r"\.(?:key|pem|p12|pfx|log|pkg|fpkg|elf|png|jpe?g|webp|gif|mp4)$", name):
            return "private_or_runtime_artifact"
    else:
        # Ubuntu ships public CA certificates, distribution logs and libraries;
        # these are not user runtime data. Application state remains prohibited.
        if lowered[0] in {"state", "downloads", "bdpan-config", "data"}:
            return "image_runtime_data"
        if any(p in {"fnos-auth", ".bdpan", ".fnos-cli", ".fnos-staging"} for p in lowered):
            return "image_runtime_data"
        if lowered[0] == "app" and any(p in BLOCKED_COMPONENTS for p in lowered[1:]):
            return "image_runtime_data"
        if any(p == ".ssh" for p in lowered) and name != "known_hosts":
            return "image_ssh_material"
        if name.endswith((".pkg", ".fpkg")):
            return "downloaded_package"
    return None


def synthetic_value(value):
    return (not value or bool(re.search(r"(?i)synthetic|example|fake|test|fixture|placeholder|dummy|redact", value))
            or value.startswith(("${", "$", "<", "{{")) or len(set(value)) <= 2)


def scan_bytes(path, content, *, revision=None, image=False):
    findings = []
    if content.startswith(b"SQLite format 3\0"):
        findings.append(Finding(path, "sqlite_database_content", revision))
    text = content.decode("utf-8", errors="replace")
    fixture = path.startswith("tests/") or "!tests/" in path
    seen = set()
    def add(kind, line, severity="error"):
        if (kind, line) not in seen:
            seen.add((kind, line))
            findings.append(Finding(path, kind, revision, line, severity))
    for match in PRIVATE_KEY.finditer(text):
        add("private_key", text.count("\n", 0, match.start()) + 1)
    for number, line in enumerate(text.splitlines(), 1):
        for match in IPV4.finditer(line):
            try:
                address = ipaddress.ip_address(match.group())
            except ValueError:
                continue
            if not any(address in network for network in PRIVATE_NETS):
                continue
            suffix = line[match.end():]
            cidr = re.match(r"/([0-9]{1,2})(?![0-9])", suffix)
            if cidr:
                try:
                    network = ipaddress.ip_network(match.group() + cidr.group(), strict=True)
                    if network in PRIVATE_NETS or network in GENERIC_EXAMPLES:
                        continue  # Network range validation is application code.
                except ValueError:
                    pass
            if any(address in network for network in GENERIC_EXAMPLES):
                continue
            # Test-only private literals are not proof of real device identity.
            # Keep them visible for manual review without treating a synthetic
            # parser fixture as a confirmed credential disclosure.
            add("private_device_address", number, "review" if fixture else "error")
        for match in SHARE.finditer(line):
            if fixture and (FIXTURE_SHARE.search(match[1]) or len(match[1]) < 12):
                continue
            if synthetic_value(match[1]):
                continue
            add("cloud_share_link", number)
        for match in SECRET_LITERAL.finditer(line):
            fixture_secret = fixture and re.search(r"(?i)secret|private|password|token|sensitive|never|sentinel|mask", match[2])
            if synthetic_value(match[2]) or fixture_secret:
                continue
            add("credential_literal", number)
        env = SECRET_ENV.match(line.strip().strip('"').rstrip(","))
        if env and (image or path.endswith(".env.example")) and not synthetic_value(env[1]) and not fixture:
            add("credential_environment", number)
        if KNOWN_TOKEN.search(line):
            add("provider_access_token", number)
        if URL_CREDENTIALS.search(line) and not fixture:
            add("credential_in_url", number)
        if LOCAL_USER_PATH.search(line) and not fixture:
            add("personal_local_path", number)
        if FNOS_MOUNT_PATH.search(line.replace("\\/", "/")):
            add("personal_fnos_mount_path", number)
        for match in IDENTITY_LITERAL.finditer(line):
            if not fixture and not synthetic_value(match[1]):
                add("account_identity_literal", number)
    return findings


def git(repo, *args):
    repo = Path(repo).resolve()
    result = subprocess.run(["git", "-C", str(repo), *args], stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, check=False, cwd=repo)
    if result.returncode:
        raise ValueError("Git command failed; details suppressed to avoid exposing local paths or credentials")
    return result.stdout


def source_paths(repo, include_untracked=False):
    args = ["ls-files", "-z", "--cached"]
    if include_untracked:
        args += ["--others", "--exclude-standard"]
    return sorted(set(x.decode("utf-8") for x in git(repo, *args).split(b"\0") if x))


def audit_source(repo, include_untracked=False):
    repo = Path(repo).resolve()
    findings, approved = [], []
    for path in source_paths(repo, include_untracked):
        kind = forbidden_path(path)
        if kind or not allowed_source(path):
            findings.append(Finding(path, kind or "not_in_source_allowlist"))
            continue
        target = repo / path
        if target.is_symlink() or not target.is_file() or not target.resolve().is_relative_to(repo):
            findings.append(Finding(path, "source_not_regular_file"))
            continue
        if target.stat().st_size > MAX_SOURCE_BYTES:
            findings.append(Finding(path, "oversized_source_file"))
            continue
        content = target.read_bytes()
        findings.extend(scan_bytes(path, content))
        approved.append((path, content))
    return findings, approved


def audit_history(repo):
    findings, seen = [], set()
    commits = git(repo, "rev-list", "--all").decode().splitlines()
    for commit in commits:
        for entry in git(repo, "ls-tree", "-r", "-z", commit).split(b"\0"):
            if not entry:
                continue
            metadata, raw_path = entry.split(b"\t", 1)
            mode, kind, oid = metadata.decode().split()
            path = raw_path.decode("utf-8")
            if (oid, path) in seen:
                continue
            seen.add((oid, path))
            blocked = forbidden_path(path)
            if blocked or not allowed_source(path):
                findings.append(Finding(path, blocked or "not_in_source_allowlist", commit))
            if kind != "blob" or mode == "120000":
                findings.append(Finding(path, "nonregular_git_entry", commit))
                continue
            size = int(git(repo, "cat-file", "-s", oid).strip())
            if size > MAX_SOURCE_BYTES:
                findings.append(Finding(path, "oversized_history_blob", commit))
                continue
            findings.extend(scan_bytes(path, git(repo, "cat-file", "blob", oid), revision=commit))
    return findings, {"commits": len(commits), "unique_blob_paths": len(seen)}


def write_source_archive(output, approved):
    """Use already-audited bytes; no filesystem re-read or .git directory."""
    target = Path(output)
    if target.exists():
        raise ValueError("Source archive already exists; refusing to overwrite")
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("xb") as raw:
        with tarfile.open(fileobj=raw, mode="w:gz", format=tarfile.PAX_FORMAT) as archive:
            for path, content in approved:
                info = tarfile.TarInfo(path)
                info.size, info.mode, info.mtime = len(content), 0o644, 0
                info.uid = info.gid = 0
                info.uname = info.gname = ""
                archive.addfile(info, io.BytesIO(content))


def reviewed_public_findings(findings, image_path, digest):
    """Narrow review annotation, never blanket approval of third-party paths."""
    if not image_path or forbidden_path(image_path, image=True):
        return findings
    rule = PUBLIC_IMAGE_BASELINES.get(image_path)
    if not rule or digest != rule["sha256"]:
        return findings
    return [replace(finding, severity="review", public_baseline_sha256=digest,
                    public_baseline_source=rule["source"],
                    review_note="Exact public distribution bytes and finding kind manually reviewed; not user credentials.")
            if finding.kind in rule["kinds"] else finding for finding in findings]


def scan_stream(path, stream, size, *, image=True, image_path=None):
    findings, overlap, offset = [], b"", 0
    digest = hashlib.sha256() if image and image_path in PUBLIC_IMAGE_BASELINES else None
    while block := stream.read(1024 * 1024):
        if digest is not None:
            digest.update(block)
        chunk = overlap + block
        for finding in scan_bytes(path, chunk, image=image):
            findings.append(replace(finding, line=None))
        offset += len(block)
        overlap = chunk[-8192:]
    if offset != size:
        findings.append(Finding(path, "truncated_archive_member"))
    if digest is not None and offset == size:
        findings = reviewed_public_findings(findings, image_path, digest.hexdigest())
    return list(dict.fromkeys(findings))


def scan_nested(path, content, depth):
    """Inspect small nested bundles; never silently treat larger ones as clean."""
    findings = []
    if depth > MAX_NESTED_DEPTH:
        return [Finding(path, "nested_archive_depth_limit")]
    try:
        if content.startswith(b"PK\x03\x04"):
            with zipfile.ZipFile(io.BytesIO(content)) as archive:
                for member in archive.infolist():
                    if member.is_dir():
                        continue
                    name = normalized_path(member.filename)
                    if not name:
                        findings.append(Finding(path, "unsafe_nested_archive_path"))
                        continue
                    child = path + "!" + name
                    forbidden = forbidden_path(name, image=True)
                    if forbidden:
                        findings.append(Finding(child, forbidden))
                    if member.file_size > MAX_NESTED_BYTES:
                        findings.append(Finding(child, "nested_member_size_limit"))
                        continue
                    data = archive.read(member)
                    findings.extend(scan_bytes(child, data, image=True))
                    if data.startswith((b"PK\x03\x04", b"\x1f\x8b")) or name.endswith(".tar"):
                        findings.extend(scan_nested(child, data, depth + 1))
        else:
            with tarfile.open(fileobj=io.BytesIO(content), mode="r:*") as archive:
                for member in archive:
                    name = normalized_path(member.name)
                    if not name:
                        findings.append(Finding(path, "unsafe_nested_archive_path"))
                        continue
                    if member.isfile():
                        child = path + "!" + name
                        forbidden = forbidden_path(name, image=True)
                        if forbidden:
                            findings.append(Finding(child, forbidden))
                        if member.size > MAX_NESTED_BYTES:
                            findings.append(Finding(child, "nested_member_size_limit"))
                            continue
                        data = archive.extractfile(member).read()
                        findings.extend(scan_bytes(child, data, image=True))
                        if data.startswith((b"PK\x03\x04", b"\x1f\x8b")) or name.endswith(".tar"):
                            findings.extend(scan_nested(child, data, depth + 1))
    except (tarfile.TarError, zipfile.BadZipFile, RuntimeError, EOFError, OSError):
        findings.append(Finding(path, "nested_archive_unreadable"))
    return findings


def audit_image(archive_path):
    findings, layers_seen, file_count = [], set(), 0
    with tarfile.open(archive_path, mode="r:*") as outer:
        entries = outer.getmembers()
        lookup = {}
        for member in entries:
            if member.isdir() and member.name in {".", "./", "/"}:
                continue
            norm = normalized_path(member.name.rstrip("/"))
            if not norm or norm in lookup:
                raise ValueError("Docker archive has duplicate or unsafe entry paths")
            lookup[norm] = member
        if "manifest.json" not in lookup:
            raise ValueError("Expected docker save archive with manifest.json")
        manifest_member = lookup["manifest.json"]
        if not manifest_member.isfile() or manifest_member.size > MAX_SOURCE_BYTES:
            raise ValueError("Docker manifest is not a bounded regular file")
        manifest = json.load(outer.extractfile(manifest_member))
        if not isinstance(manifest, list) or not manifest:
            raise ValueError("Invalid docker save manifest")
        for image in manifest:
            config_name = normalized_path(image.get("Config", ""))
            config = lookup.get(config_name)
            if not config or not config.isfile() or config.size > MAX_SOURCE_BYTES:
                raise ValueError("Docker image config is missing or invalid")
            raw_config = outer.extractfile(config).read()
            findings.extend(scan_bytes(config_name, raw_config, image=True))
            parsed = json.loads(raw_config)
            for env in (parsed.get("config") or {}).get("Env") or []:
                findings.extend(scan_bytes(config_name, str(env).encode(), image=True))
            layers = image.get("Layers")
            if not isinstance(layers, list):
                raise ValueError("Docker image layer list is invalid")
            for layer_name in layers:
                layer_name = normalized_path(layer_name)
                if layer_name in layers_seen:
                    continue
                layer = lookup.get(layer_name)
                if not layer or not layer.isfile():
                    raise ValueError("Docker layer is missing or not regular")
                layers_seen.add(layer_name)
                with tarfile.open(fileobj=outer.extractfile(layer), mode="r|*") as files:
                    for member in files:
                        if member.isdir() and member.name in {".", "./", "/"}:
                            continue
                        norm = normalized_path(member.name.rstrip("/"))
                        if not norm:
                            findings.append(Finding(layer_name, "unsafe_layer_member_path"))
                            continue
                        # Docker/OCI empty whiteout files delete an older path;
                        # they are not archives even when the old name ends in
                        # .whl/.tar.gz. Every earlier layer is still audited.
                        # Nonempty lookalikes retain normal content scanning.
                        if member.isfile() and member.size == 0 and PurePosixPath(norm).name.startswith(".wh."):
                            continue
                        path = layer_name + "!" + norm
                        forbidden = forbidden_path(norm, image=True)
                        if forbidden and not member.isdir():
                            findings.append(Finding(path, forbidden))
                        if member.isfile():
                            file_count += 1
                            stream = files.extractfile(member)
                            if norm.endswith((".zip", ".whl", ".tar", ".tgz", ".tar.gz")):
                                if member.size > MAX_NESTED_BYTES:
                                    findings.append(Finding(path, "nested_archive_size_limit"))
                                    findings.extend(scan_stream(path, stream, member.size))
                                else:
                                    content = stream.read()
                                    findings.extend(scan_bytes(path, content, image=True))
                                    findings.extend(scan_nested(path, content, 1))
                            else:
                                findings.extend(scan_stream(path, stream, member.size, image_path=norm))
    return list(dict.fromkeys(findings)), {"layers": len(layers_seen), "regular_files": file_count}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=".")
    parser.add_argument("--history", action="store_true")
    parser.add_argument("--include-untracked", action="store_true")
    parser.add_argument("--source-archive", "--bundle", dest="source_archive",
                        help="Write allowlisted audited source only when clean")
    parser.add_argument("--image-tar", help="docker save archive; every historical layer is scanned")
    parser.add_argument("--image-only", action="store_true", help="Skip Git checks (requires --image-tar)")
    args = parser.parse_args(argv)
    report = {"clean": False, "scope": {}, "findings": [],
              "limitation": "Pattern-based checks do not replace manual review of arbitrary personal information."}
    try:
        findings, approved = [], []
        if args.image_only and not args.image_tar:
            raise ValueError("--image-only requires --image-tar")
        if not args.image_only:
            source, approved = audit_source(args.repo, args.include_untracked)
            findings.extend(source)
            report["scope"]["source_files"] = len(approved)
            if args.history:
                history, scope = audit_history(args.repo)
                findings.extend(history)
                report["scope"]["history"] = scope
        if args.image_tar:
            image, scope = audit_image(args.image_tar)
            findings.extend(image)
            report["scope"]["image"] = scope
        report["findings"] = [asdict(finding) for finding in dict.fromkeys(findings)]
        errors = any(finding.severity == "error" for finding in findings)
        report["clean"] = not errors
        report["review_required"] = any(finding.severity == "review" for finding in findings)
        if args.source_archive and not errors:
            if args.image_only:
                raise ValueError("Cannot create source archive in image-only mode")
            write_source_archive(args.source_archive, approved)
            report["source_archive_created"] = True
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 1 if errors else 0
    except (ValueError, OSError, tarfile.TarError, json.JSONDecodeError) as exc:
        # Exceptions may contain filenames or credential-bearing archive data.
        report["error"] = "Audit did not complete; check input archive/Git structure and permissions."
        report["error_type"] = type(exc).__name__
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 2


if __name__ == "__main__":
    sys.exit(main())
