#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Build an installable tar archive; optionally vendor a hashed offline wheelhouse."""
import argparse
from email.parser import BytesParser
import gzip
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parent.parent


def sha256(file):
    with file.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def wheels(folder, python):
    target = folder / 'wheelhouse'
    target.mkdir()
    subprocess.run([str(python), '-m', 'pip', 'download', '--disable-pip-version-check', '--only-binary=:all:',
                    '--dest', str(target), '-r', str(folder / 'requirements.txt')], check=True)
    requirements = []
    for file in sorted(target.glob('*.whl')):
        with zipfile.ZipFile(file) as archive:
            metadata = [n for n in archive.namelist() if n.endswith('.dist-info/METADATA')]
            if len(metadata) != 1:
                raise ValueError('Invalid wheel metadata')
            info = BytesParser().parsebytes(archive.read(metadata[0]))
            requirements.append(info['Name'] + '==' + info['Version'] + ' --hash=sha256:' + sha256(file))
    (folder / 'requirements-offline.txt').write_text('\n'.join(requirements) + '\n')
    with (folder / 'wheelhouse.json').open('w') as output:
        subprocess.run([str(python), '-c', 'import json,sys;print(json.dumps(dict(python=list(sys.version_info[:2]))))'],
                       stdout=output, check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, default=ROOT / 'dist/nekodrop')
    parser.add_argument('--output', type=Path, default=ROOT / 'dist/packages')
    parser.add_argument('--bundle-wheels', action='store_true')
    parser.add_argument('--python', type=Path, default=ROOT / '.venv/bin/python')
    args = parser.parse_args()
    if not (args.source / 'install.py').is_file():
        parser.error('Build the current Linux distribution first')
    machine = platform.machine()
    if machine not in ('x86_64', 'aarch64'):
        parser.error('Unsupported build architecture')
    revision = subprocess.check_output(['git', 'rev-parse', '--short=12', 'HEAD'], cwd=ROOT, text=True).strip()
    dirty = bool(subprocess.check_output(['git', 'status', '--porcelain', '--untracked-files=normal'], cwd=ROOT))
    epoch = int(os.environ.get('SOURCE_DATE_EPOCH') or subprocess.check_output(['git', 'show', '-s', '--format=%ct', 'HEAD'], cwd=ROOT))
    args.output.mkdir(parents=True, exist_ok=True)
    name = f'nekodrop-2.7.13-linux-{machine}-{revision}' + ('-dirty' if dirty else '')
    with tempfile.TemporaryDirectory(prefix='nekodrop-package-') as temporary:
        source = Path(temporary) / 'nekodrop'
        shutil.copytree(args.source, source, symlinks=True, ignore=shutil.ignore_patterns('.venv', '__pycache__', '*.pyc', '*-smoke.png'))
        if args.bundle_wheels:
            wheels(source, args.python)
        (source / 'README-linux.md').write_text('''# nekodrop for Linux

Install as your desktop user:

    python3 install.py install

The installer prepares a private Python environment, verifies startup, then
switches the application atomically. It keeps one previous version. A package
with wheelhouse/ installs offline on the recorded Python minor version; other
packages download the pinned Python dependencies through pip. System Qt/BlueZ,
libsecret, libslirp, libseccomp and native runtime libraries are still required.

    python3 install.py rollback
    python3 install.py uninstall

Uninstall keeps settings, Apple identities, plugin data and received files.
The desktop runs as your normal user. The optional AWDL system service needs
root setup separately; see LINUX.md for commands and current compatibility.
SHA256SUMS covers the extracted files; the archive has its own .sha256 sidecar.
''')
        shutil.copy2(ROOT / 'docs/LINUX.md', source / 'LINUX.md')
        (source / 'package-info.json').write_text(json.dumps(dict(version='2.7.13', revision=revision, dirty=dirty,
            architecture=machine, build_libc=platform.libc_ver(), offline_wheels=args.bundle_wheels), indent=2) + '\n')
        files = sorted(p for p in source.rglob('*') if p.is_file() and not p.is_symlink())
        (source / 'SHA256SUMS').write_text(''.join(sha256(file) + '  ' + file.relative_to(source).as_posix() + '\n' for file in files))
        target = args.output / (name + '.tar.gz')
        staged = target.with_suffix('.tmp')
        try:
            with staged.open('wb') as output, gzip.GzipFile(filename='', mode='wb', fileobj=output, mtime=0) as compressed:
                with tarfile.open(mode='w|', fileobj=compressed) as archive:
                    for file in [source] + sorted(source.rglob('*')):
                        info = archive.gettarinfo(str(file), arcname=file.relative_to(source.parent).as_posix())
                        info.uid = info.gid = 0
                        info.uname = info.gname = 'root'
                        info.mtime = epoch
                        if info.isfile():
                            with file.open('rb') as content:
                                archive.addfile(info, content)
                        else:
                            archive.addfile(info)
            staged.replace(target)
        finally:
            staged.unlink(missing_ok=True)
        target.with_suffix(target.suffix + '.sha256').write_text(sha256(target) + '  ' + target.name + '\n')
        print(target)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
