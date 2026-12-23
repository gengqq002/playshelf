#!/usr/bin/env python3
"""Create audited source and deployment bundles; never copy a running instance."""
import argparse
import hashlib
import io
from pathlib import Path
import re
import sys
import tarfile
import tempfile

from audit_release import audit_source, write_source_archive


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--version', default='0.3.0')
    parser.add_argument('--include-untracked', action='store_true')
    args = parser.parse_args()
    if not re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+(?:-[a-z0-9.-]+)?', args.version):
        raise SystemExit('Invalid release version')
    root = Path(__file__).resolve().parent.parent
    findings, approved = audit_source(root, args.include_untracked)
    if any(item.severity == 'error' for item in findings):
        for item in findings:
            print(item.path + ': ' + item.kind, file=sys.stderr)
        raise SystemExit('Source audit failed')
    files = dict(approved)
    out = root/'dist'
    if out.is_symlink():
        raise SystemExit('Release output must not be a symlink')
    out.mkdir(exist_ok=True)
    deploy = {
        'compose.yaml': files['compose.release.yaml'],
        '.env.example': re.sub(rb'(?m)^IMAGE_TAG=[^\r\n]*', ('IMAGE_TAG='+args.version).encode(), files['.env.example']),
        'README.md': files['README.md'],
        'THIRD_PARTY_NOTICES.md': files['THIRD_PARTY_NOTICES.md'],
    }
    deploy.update({name: data for name, data in approved if name.startswith('docs/')})
    with tempfile.TemporaryDirectory(prefix='.release-', dir=out) as temporary:
        staging = Path(temporary)
        write_source_archive(staging/'source.tar.gz', approved)
        with tarfile.open(staging/'deploy.tar.gz', 'w:gz') as archive:
            for name, content in sorted(deploy.items()):
                member = tarfile.TarInfo(name)
                member.size, member.mode, member.mtime = len(content), 0o644, 0
                archive.addfile(member, io.BytesIO(content))
        lines = [hashlib.sha256((staging/name).read_bytes()).hexdigest()+'  '+name for name in ('source.tar.gz','deploy.tar.gz')]
        (staging/'SHA256SUMS').write_text('\n'.join(lines)+'\n', encoding='ascii')
        for name in ('source.tar.gz','deploy.tar.gz','SHA256SUMS'):
            (staging/name).replace(out/name)
    print('Created audited source and deployment bundles for '+args.version)


if __name__ == '__main__':
    main()
