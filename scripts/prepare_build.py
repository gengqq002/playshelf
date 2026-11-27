#!/usr/bin/env python3
"""Fetch the pinned Linux amd64 build inputs; never execute downloaded programs.

Python 3.10+ standard library only. HTTPS certificate validation stays enabled.
Existing files with a different digest cause a failure, not an automatic update.
"""
import argparse
import gzip
import hashlib
import os
from pathlib import Path
import ssl
import sys
import tarfile
import tempfile
from urllib.request import Request, urlopen


PS5_SOURCE = "https://raw.githubusercontent.com/phantomptr/ps5upload/v12.6.30/"
DOWNLOADS = {
    "ps5upload-engine": (
        "https://github.com/phantomptr/ps5upload/releases/download/v12.6.30/ps5upload-engine-12.6.30-linux-x64",
        "7e12197f57f56ddeec8de8123774116a053500cd1249602ef2263a9935e77aab"),
    # Installer 3.8.4 is the upstream installer used to install CLI 3.9.0.
    "bdpan-installer-linux-amd64": (
        "https://issuecdn.baidupcs.com/issue/netdisk/ai-bdpan/installer/3.8.4/bdpan-installer-linux-amd64",
        "02050e9a5ed5c5ddc314bf920c103238a669366a130e3bd43a125d83fdd00548"),
    "fnos-cli-0.6.2-linux-x64.gz": (
        "https://github.com/fnnas-labs/fnos-cli-skill/releases/download/v0.6.2/fnos-cli-0.6.2-linux-x64.gz",
        "f3233408662bf667355135771ce0d6db856ef334f16c5a552a53970976ffdc79"),
    # The release tag has no root LICENSE. Extract only package/LICENSE from
    # the pinned official release package; never install or execute its code.
    "fnnas-labs-fnos-cli-0.6.2.tgz": (
        "https://github.com/fnnas-labs/fnos-cli-skill/releases/download/v0.6.2/fnnas-labs-fnos-cli-0.6.2.tgz",
        "19f28e0b42e399e9c790f9c8c3ad904fbac4be6c283d51c37e1c3f9713da7f66"),
    "zxing-cpp.whl": (
        "https://files.pythonhosted.org/packages/be/ae/8a2e64399ca41ec604fa3c02968d73135b388a0649b20dd4defdeb3d95ac/zxing_cpp-3.2.0-cp312-abi3-manylinux_2_27_x86_64.manylinux_2_28_x86_64.whl",
        "4e4731740113992feb35601c5c322aac7c96a7d89c5b956337c95ff53c8a3a65"),
    "7z2606-linux-x64.tar.xz": (
        "https://github.com/ip7z/7zip/releases/download/26.06/7z2606-linux-x64.tar.xz",
        "2b539cf067b2ad48e1baa5093dbaa8818b73542d1222a0ffde9dc5f2922ea62e"),
    "licenses/bdpan-storage/LICENSE": (
        "https://raw.githubusercontent.com/baidu-netdisk/bdpan-storage/68cf5c7ba3246036ca350af96d4123de459c22b3/LICENSE",
        "0cd316fc47fbc9b219c301c7446a7d4e7cc9ffe4a5fec8a93caa0809cdc136a9"),
    "licenses/zxing-cpp/LICENSE": (
        "https://raw.githubusercontent.com/zxing-cpp/zxing-cpp/v3.2.0/LICENSE",
        "c6596eb7be8581c18be736c846fb9173b69eccf6ef94c5135893ec56bd92ba08"),
}
PS5_LICENSES = {
    "LICENSE": "3972dc9744f6499f0f9b2dbf76696f2ae7ad8af9b23dde66d6af86c9dfb36986",
    "LICENSES/AGPL-3.0.txt": "0d96a4ff68ad6d4b6f1f30f713b18d5184912ba8dd389f86aa7710db079abcb0",
    "LICENSES/FidelityFX-FSR-MIT.txt": "b893a60b5d01166bbd22111afc1889ac99df5b2afa31831a517f791652fee029",
    "LICENSES/Noto-OFL-1.1.txt": "e66b927311b1128d6e6993ec2dbf0147ab0db79a4f12ac32bd251ab4dbfc59cd",
    "LICENSES/README.md": "137cb0d00eec422cfd49fbd2cdc8c49e7f8581947c3580a126f13563db996c3f",
    "LICENSES/UnRAR-exception.md": "b6596371fc9f4da30b64d30813b798b545b08ecc754547ed1b10c923ffb84666",
    "LICENSES/UnRAR-license.txt": "d462353c1ec39604430d578dba3076833cf5af897d1542b3b052b38cfde2e2d0",
    "LICENSES/playactor-ISC.txt": "5efd9530a388a3d65491447be04e45d646c4684ab5ef99bb84b7d9c3c30adbfc",
}
for relative, digest in PS5_LICENSES.items():
    DOWNLOADS["licenses/ps5upload/" + relative] = (PS5_SOURCE + relative, digest)

EXTRACTED = {
    "7zzs": "0b58a64e71ebdf53751cd954cad1cc552c6a11ef51336bee6acafbdc54c28c1f",
    "License.txt": "1790374e5352329cedb46ee3808930a88e9ca2f08b82b10fcf5cf605d2c301b1",
}
FNOS_BINARY_SHA256 = "08e6cd9f3017ce55b6d864ab304aba9d054b6a2af9d421a648e4d13ac62b0572"
FNOS_LICENSE_SHA256 = "5e19aabf43e19a283afe448ebce49453d81693e65b23b87d860f58e109728dfa"


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def check(path, expected):
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"Missing regular file: {path}")
    if sha256(path) != expected:
        raise ValueError(f"SHA256 mismatch: {path}; inspect/remove the bad input before retrying")


def atomic_write(path, source, expected=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=path.name + ".", suffix=".partial", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "wb") as target:
            count = 0
            for block in iter(lambda: source.read(1024 * 1024), b""):
                count += len(block)
                if count > 256 * 1024 * 1024:
                    raise ValueError(f"Unexpected input larger than 256 MiB: {path.name}")
                target.write(block)
        if expected:
            check(temporary, expected)
        # These are public build inputs, not credentials. mkstemp starts at 0600;
        # APT's unprivileged downloader must be able to read the CA bundle.
        temporary.chmod(0o644)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def prepare(build, context, verify_only):
    for relative, (url, expected) in DOWNLOADS.items():
        path = build / relative
        if path.exists() or path.is_symlink() or verify_only:
            check(path, expected)
        else:
            print(f"Downloading {relative}", flush=True)
            request = Request(url, headers={"User-Agent": "PlayShelf-build-inputs/1"})
            with urlopen(request, timeout=60, context=context) as response:
                if not response.geturl().startswith("https://"):
                    raise ValueError("Refusing non-HTTPS download redirect")
                atomic_write(path, response, expected)
        print(f"Verified {relative}", flush=True)

    with tarfile.open(build / "7z2606-linux-x64.tar.xz", "r:xz") as archive:
        for name, expected in EXTRACTED.items():
            path = build / "7zip-linux" / name
            if path.exists() or path.is_symlink() or verify_only:
                check(path, expected)
                continue
            matches = [member for member in archive.getmembers() if member.name in (name, "./" + name)]
            if len(matches) != 1 or not matches[0].isfile() or matches[0].size > 8 * 1024 * 1024:
                raise ValueError(f"Unexpected archive member: {name}")
            with archive.extractfile(matches[0]) as source:
                atomic_write(path, source, expected)

    path = build / "fnos-cli" / "fnos-cli"
    if path.exists() or path.is_symlink() or verify_only:
        check(path, FNOS_BINARY_SHA256)
    else:
        with gzip.open(build / "fnos-cli-0.6.2-linux-x64.gz", "rb") as source:
            atomic_write(path, source, FNOS_BINARY_SHA256)
    print("Verified fnos-cli/fnos-cli", flush=True)

    path = build / "licenses" / "fnos-cli" / "LICENSE"
    if path.exists() or path.is_symlink() or verify_only:
        check(path, FNOS_LICENSE_SHA256)
    else:
        with tarfile.open(build / "fnnas-labs-fnos-cli-0.6.2.tgz", "r:gz") as archive:
            matches = [member for member in archive.getmembers() if member.name == "package/LICENSE"]
            if len(matches) != 1 or not matches[0].isfile() or matches[0].size > 1024 * 1024:
                raise ValueError("Unexpected fnOS CLI license archive member")
            with archive.extractfile(matches[0]) as source:
                atomic_write(path, source, FNOS_LICENSE_SHA256)
    print("Verified licenses/fnos-cli/LICENSE", flush=True)

    if not verify_only:
        for relative in ("ps5upload-engine", "bdpan-installer-linux-amd64", "7zip-linux/7zzs", "fnos-cli/fnos-cli"):
            (build / relative).chmod(0o755)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path(__file__).resolve().parent.parent / "build")
    parser.add_argument("--ca-bundle", type=Path, help="Explicit trusted PEM CA bundle, also used for HTTPS downloads")
    parser.add_argument("--verify-only", action="store_true", help="Validate prepared files without network or writes")
    args = parser.parse_args()
    build = args.output.resolve()
    context = ssl.create_default_context(cafile=str(args.ca_bundle) if args.ca_bundle else None)
    if args.verify_only:
        bundle = build / "ca-certificates.crt"
        if bundle.is_symlink() or not bundle.is_file():
            raise ValueError("Missing regular CA bundle")
        if not ssl.create_default_context(cafile=str(bundle)).get_ca_certs():
            raise ValueError("CA bundle contains no trusted CA certificates")
    else:
        build.mkdir(parents=True, exist_ok=True)
        certificates = context.get_ca_certs(binary_form=True)
        if not certificates:
            raise ValueError("No trusted CA certificates; provide --ca-bundle with a trusted PEM bundle")
        # Trust anchors belong to the build host; they are not a pinned upstream artifact.
        import io
        pem = "".join(ssl.DER_cert_to_PEM_cert(cert) for cert in certificates).encode("ascii")
        atomic_write(build / "ca-certificates.crt", io.BytesIO(pem))
    prepare(build, context, args.verify_only)
    print(f"Linux amd64 build inputs ready: {build}")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, tarfile.TarError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)
