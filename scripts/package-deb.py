#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Package the native build for Ubuntu 24.04 with its own Python environment."""
import argparse
import ctypes.util
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent.parent
APP_ID = 'io.github.qmf9629.nekodrop'


def output(*args):
    return subprocess.check_output(args, text=True).strip()


def owner(file):
    # usrmerge may leave dpkg's file list using /lib while ld.so uses /usr/lib.
    path = Path(file)
    candidates = [str(path), str(path.resolve())]
    for name in list(candidates):
        if name.startswith('/usr/lib/'): candidates.append(name[4:])
        elif name.startswith('/lib/'): candidates.append('/usr' + name)
    for name in dict.fromkeys(candidates):
        query = subprocess.run(['dpkg-query', '-S', name], text=True, capture_output=True)
        if query.returncode == 0:
            package = query.stdout.splitlines()[0].split(': ', 1)[0].split(':', 1)[0]
            if re.fullmatch(r'[a-z0-9][a-z0-9+.-]+', package): return package
    raise RuntimeError('No system package owns runtime library: ' + str(file))


def dependencies(app):
    packages = {'python3.12', 'openssl', 'bluez', 'bubblewrap', 'nftables', 'iproute2'}
    libraries = []
    binaries = [app / 'owl', app / 'nekodrop-backend', app / 'runtime/appleid/appleid',
                app / 'runtime/appleid/anisette-linux', app / 'runtime/plugins/slirp4netns']
    qt = app / '.venv/lib/python3.12/site-packages/PySide6/Qt'
    binaries += [qt / 'lib' / ('libQt6' + name + '.so.6') for name in ('Core', 'Gui', 'Widgets', 'Network', 'DBus')]
    binaries += list((qt / 'plugins/platforms').glob('libq*xcb*.so'))
    binaries += list((qt / 'plugins/platforms').glob('libq*wayland*.so'))
    missing = set()
    for binary in binaries:
        if not binary.is_file(): raise RuntimeError('Required binary is missing: ' + str(binary))
        result = output('ldd', str(binary))
        missing.update(re.findall(r'(\S+)\s+=>\s+not found', result))
        libraries += re.findall(r'=>\s+(/\S+)', result)
    if missing: raise RuntimeError('Install the missing native runtime libraries: ' + ', '.join(sorted(missing)))
    cache = output('ldconfig', '-p')
    for name in ('ssl', 'crypto', 'icuuc', 'secret-1'):
        soname = ctypes.util.find_library(name)
        matches = re.findall(r'^\s*' + re.escape(soname or 'missing') + r'\s+.*=>\s+(\S+)', cache, re.M)
        if not matches: raise RuntimeError('Install the native runtime library: ' + name)
        libraries.append(matches[0])
    for library in set(libraries):
        if not Path(library).resolve().is_relative_to(app.resolve()): packages.add(owner(library))
    return ', '.join(package + ' (>= ' + output('dpkg-query', '-W', '-f=$' + '{Version}', package) + ')'
                     for package in sorted(packages))


def write(path, value, mode=0o644):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(value)
    path.chmod(mode)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, default=ROOT / 'dist/nekodrop')
    parser.add_argument('--output', type=Path, default=ROOT / 'dist/packages')
    parser.add_argument('--python', type=Path, default=Path('/usr/bin/python3.12'))
    args = parser.parse_args()
    release = platform.freedesktop_os_release()
    if release.get('ID') != 'ubuntu' or release.get('VERSION_ID') != '24.04':
        parser.error('Build this package inside Ubuntu 24.04; use package-linux.py for the portable user archive')
    if not (args.source / 'owl').is_file(): parser.error('Build the complete distribution including OWL first')
    python = args.python.resolve(strict=True)
    if output(str(python), '-c', 'import sys;print("%s.%s"%sys.version_info[:2])') != '3.12':
        parser.error('The Ubuntu package requires its system Python 3.12')
    info = json.loads((args.source / 'package-info.json').read_text()) if (args.source / 'package-info.json').exists() else {}
    revision = info.get('revision') or output('git', '-C', str(ROOT), 'rev-parse', '--short=12', 'HEAD')
    if not re.fullmatch(r'[0-9a-f]{7,40}', revision): parser.error('Invalid source revision')
    architecture = output('dpkg', '--print-architecture')
    if architecture not in ('amd64', 'arm64'): parser.error('Unsupported architecture')
    version = '2.7.13+git' + revision[:12]
    args.output.mkdir(parents=True, exist_ok=True)
    archive = args.output.resolve() / f'nekodrop_{version}_ubuntu24.04_{architecture}.deb'
    with tempfile.TemporaryDirectory(prefix='nekodrop-deb-') as temporary:
        stage = Path(temporary)
        app = stage / 'usr/lib/nekodrop'
        shutil.copytree(args.source, app, symlinks=True, ignore=shutil.ignore_patterns(
            '.venv', '__pycache__', '*.pyc', '*-smoke.png', 'SHA256SUMS', 'wheelhouse', 'requirements-offline.txt', 'wheelhouse.json'))
        shutil.copy2(ROOT / 'docs/LINUX.md', app / 'LINUX.md')
        subprocess.run([str(python), '-m', 'venv', str(app / '.venv')], check=True)
        subprocess.run([str(app / '.venv/bin/python'), '-m', 'pip', 'install', '--disable-pip-version-check',
                        '-r', str(app / 'requirements.txt')], check=True)
        original = str(app).encode()
        for file in (app / '.venv/bin').iterdir():
            if file.is_file() and not file.is_symlink():
                data = file.read_bytes()
                if data.startswith(b'#!') or file.name.startswith('activate'):
                    file.write_bytes(data.replace(original, b'/usr/lib/nekodrop'))
        for folder in app.rglob('__pycache__'): shutil.rmtree(folder)
        spec = importlib.util.spec_from_file_location('desktop_entry', ROOT / 'linux/frontend/desktop.py')
        desktop = importlib.util.module_from_spec(spec); spec.loader.exec_module(desktop)
        write(stage / f'usr/share/applications/{APP_ID}.desktop', desktop.desktop_entry(Path('/usr/lib/nekodrop/nekodrop')))
        write(stage / f'usr/share/kio/servicemenus/{APP_ID}.desktop', desktop.dolphin_entry(Path('/usr/lib/nekodrop/nekodrop')))
        icon = stage / f'usr/share/icons/hicolor/256x256/apps/{APP_ID}.png'
        icon.parent.mkdir(parents=True); shutil.copy2(app / 'nekodrop.png', icon)
        mime = stage / f'usr/share/mime/packages/{APP_ID}.xml'
        mime.parent.mkdir(parents=True); shutil.copy2(app / 'packaging/mime.xml', mime)
        (stage / 'usr/bin').mkdir(parents=True)
        (stage / 'usr/bin/nekodrop').symlink_to('../lib/nekodrop/nekodrop')
        write(stage / 'usr/bin/nekodrop-radio', (app / 'packaging/nekodrop-radio').read_text(), 0o755)
        write(stage / 'usr/lib/systemd/system/nekodrop-awdl@.service', (app / 'packaging/nekodrop-awdl@.service').read_text())
        write(stage / 'etc/nekodrop/radio.conf', (app / 'packaging/radio.conf').read_text())
        write(stage / 'DEBIAN/conffiles', '/etc/nekodrop/radio.conf\n')
        write(stage / 'usr/share/doc/nekodrop/copyright',
              'nekodrop Linux port, GPL-2.0-only.\nSource: https://github.com/qmf9629/nekodrop\n\n' +
              (app / 'LICENSE').read_text() +
              '\nBundled protocol/Qt/Python dependencies keep their licenses under /usr/lib/nekodrop.\n')
        write(stage / 'usr/share/doc/nekodrop/README.Debian',
              'Run nekodrop as your desktop user. The AWDL service is installed but never enabled or started automatically.\n'
              'Configure /etc/nekodrop/radio.conf and start nekodrop-awdl@INTERFACE only when needed.\n'
              'The on-demand radio mode pauses Wi-Fi and restores it when stopped.\n'
              'Removing this package keeps user settings, identities and received files.\n'
              'See /usr/lib/nekodrop/LINUX.md for current hardware and protocol validation limits.\n')
        native = dependencies(app)
        metadata = dict(info, version='2.7.13', revision=revision, architecture=architecture,
                        format='deb', distribution='ubuntu24.04', python='3.12', build_libc=platform.libc_ver())
        write(app / 'package-info.json', json.dumps(metadata, indent=2) + '\n')
        size = sum(file.stat().st_size for file in stage.rglob('*') if file.is_file() and not file.is_symlink()) // 1024
        write(stage / 'DEBIAN/control', f'''Package: nekodrop
Version: {version}
Architecture: {architecture}
Maintainer: nekodrop Linux port <noreply@github.com>
Section: net
Priority: optional
Installed-Size: {size}
Depends: {native}
Recommends: network-manager, iw, systemd
Homepage: https://github.com/qmf9629/nekodrop
Description: Native Linux nearby file sharing desktop
 Qt desktop, shared protocols, BlueZ and optional manually started AWDL radio.
 Includes a private Python environment. User data is kept when removed.
''')
        write(stage / 'DEBIAN/postinst', '''#!/bin/sh
set -e
if command -v systemctl >/dev/null 2>&1; then systemctl daemon-reload >/dev/null 2>&1 || true; fi
exit 0
''', 0o755)
        write(stage / 'DEBIAN/prerm', '''#!/bin/sh
set -e
case "$1" in remove|deconfigure|upgrade)
  if command -v systemctl >/dev/null 2>&1; then
    systemctl stop 'nekodrop-wifi-restore-*.timer' 'nekodrop-wifi-restore-*.service' >/dev/null 2>&1 || true
    systemctl stop 'nekodrop-awdl@*.service' >/dev/null 2>&1 || true
  fi
esac
exit 0
''', 0o755)
        write(stage / 'DEBIAN/postrm', '''#!/bin/sh
set -e
if command -v systemctl >/dev/null 2>&1; then systemctl daemon-reload >/dev/null 2>&1 || true; fi
exit 0
''', 0o755)
        for path in stage.rglob('*'):
            if path.is_symlink(): continue
            path.chmod(0o755 if path.is_dir() or path.stat().st_mode & 0o111 else 0o644)
        stage.chmod(0o755)
        subprocess.run(['dpkg-deb', '--root-owner-group', '--threads-max=2', '-Zxz', '-z6', '--build', str(stage), str(archive)], check=True)
    with archive.open('rb') as stream: digest = hashlib.file_digest(stream, 'sha256').hexdigest()
    archive.with_suffix('.deb.sha256').write_text(digest + '  ' + archive.name + '\n')
    print(archive)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
