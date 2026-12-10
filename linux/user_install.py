#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Atomic user installation, one-version rollback and data-preserving removal."""
import argparse
import fcntl
import importlib.util
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time

APP_ID = 'io.github.qmf9629.nekodrop'
MARKER = '.nekodrop-install.json'


def xdg(name, fallback):
    value = Path(os.environ.get(name, ''))
    return value if value.is_absolute() else Path.home() / fallback


class Installation:
    def __init__(self, prefix=None):
        self.share = prefix / 'share' if prefix else xdg('XDG_DATA_HOME', '.local/share')
        self.bin = prefix / 'bin' if prefix else Path.home() / '.local/bin'
        self.config = xdg('XDG_CONFIG_HOME', '.config')
        self.root = self.share / 'nekodrop'
        self.target = self.root / 'app'
        self.previous = self.root / 'app.previous'
        self.launcher = self.bin / 'nekodrop'
        self.desktop = self.share / 'applications' / (APP_ID + '.desktop')
        self.icon = self.share / 'icons/hicolor/256x256/apps' / (APP_ID + '.png')
        self.mime = self.share / 'mime/packages' / (APP_ID + '.xml')
        self.dolphin = self.share / 'kio/servicemenus' / (APP_ID + '.desktop')

    def managed(self, target):
        if target.is_symlink():
            raise RuntimeError('Refusing a symlink at the managed application path')
        if target.exists():
            marked = (target / MARKER).is_file()
            # Recognize the first development installer, before markers existed.
            legacy = (target / 'nekodrop-backend').is_file() and (target / 'frontend/app.py').is_file() and self.launcher.is_symlink() and self.launcher.resolve() == self.target / 'nekodrop'
            if not marked and not legacy:
                raise RuntimeError('The application folder is not a managed nekodrop installation')

    def stop_desktop(self):
        if not self.target.exists():
            return
        runtime = xdg('XDG_RUNTIME_DIR', '.cache')
        path = runtime / 'nekodrop/desktop.sock'
        if not path.exists():
            return
        with socket.socket(socket.AF_UNIX) as client:
            client.settimeout(5)
            try:
                client.connect(str(path))
            except (ConnectionRefusedError, FileNotFoundError):
                return
            client.sendall((json.dumps(dict(do='prepare_update', path=str(self.target))) + '\n').encode())
            reply = client.recv(4096)
            if reply and json.loads(reply).get('different'):
                return
            if not reply or not json.loads(reply).get('ready'):
                raise RuntimeError('Close nekodrop after its transfers finish, then run the installer again')
        # The desktop first restores the optional proxy controller (up to ten
        # seconds), then finishes its ordinary protocol shutdown.
        deadline = time.monotonic() + 25
        while path.exists() and time.monotonic() < deadline:
            with socket.socket(socket.AF_UNIX) as probe:
                try:
                    probe.connect(str(path))
                except (ConnectionRefusedError, FileNotFoundError):
                    return
            time.sleep(.1)
        if path.exists():
            raise RuntimeError('Desktop did not finish shutting down')

    def environment(self, stage, python):
        destination = stage / '.venv'
        if (self.target / '.venv/bin/python').is_file():
            shutil.copytree(self.target / '.venv', destination, symlinks=True)
        else:
            subprocess.run([str(python), '-m', 'venv', str(destination)], check=True)
        command = [str(destination / 'bin/python'), '-m', 'pip', 'install', '--disable-pip-version-check']
        if (stage / 'wheelhouse').is_dir():
            expected = json.loads((stage / 'wheelhouse.json').read_text())['python']
            actual = json.loads(subprocess.check_output([str(destination / 'bin/python'), '-c', 'import json,sys;print(json.dumps(list(sys.version_info[:2])))']))
            if actual != expected:
                raise RuntimeError('This offline package needs Python ' + '.'.join(map(str, expected)))
            command += ['--no-index', '--find-links', str(stage / 'wheelhouse'), '--require-hashes',
                        '-r', str(stage / 'requirements-offline.txt')]
        else:
            command += ['-r', str(stage / 'requirements.txt')]
        subprocess.run(command, check=True)
        # Python locates pyvenv.cfg relative to its executable after relocation;
        # rewrite generated console-script shebangs as well.
        old = str(stage).encode()
        replacement = str(self.target).encode()
        for file in (destination / 'bin').iterdir():
            if file.is_file() and not file.is_symlink():
                content = file.read_bytes()
                if content.startswith(b'#!') or file.name.startswith('activate'):
                    file.write_bytes(content.replace(old, replacement))

    def validate(self, stage):
        with tempfile.TemporaryDirectory(prefix='nekodrop-install-check-') as temporary:
            root = Path(temporary)
            (root / 'run').mkdir(mode=0o700)
            env = dict(os.environ, QT_QPA_PLATFORM='offscreen', XDG_CONFIG_HOME=str(root / 'config'),
                       XDG_DATA_HOME=str(root / 'data'), XDG_RUNTIME_DIR=str(root / 'run'),
                       NEKODROP_PYTHON=str(stage / '.venv/bin/python'))
            subprocess.run([str(stage / 'nekodrop'), '--smoke-test'], check=True, timeout=30, env=env)

    def entries(self):
        self.bin.mkdir(parents=True, exist_ok=True)
        if self.launcher.exists() and (not self.launcher.is_symlink() or self.launcher.resolve() != self.target / 'nekodrop'):
            raise RuntimeError('Refusing to replace an unrelated nekodrop command')
        temp_link = self.bin / ('.nekodrop-link-' + str(os.getpid()))
        try:
            temp_link.symlink_to(self.target / 'nekodrop')
            temp_link.replace(self.launcher)
        finally:
            temp_link.unlink(missing_ok=True)
        spec = importlib.util.spec_from_file_location('nekodrop_desktop_entry', self.target / 'frontend/desktop.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        entries = [(self.desktop, module.desktop_entry(self.target / 'nekodrop').encode()),
                   (self.dolphin, module.dolphin_entry(self.target / 'nekodrop').encode()),
                   (self.icon, (self.target / 'nekodrop.png').read_bytes())]
        if (self.target / 'packaging/mime.xml').is_file():
            entries.append((self.mime, (self.target / 'packaging/mime.xml').read_bytes()))
        for path, content in entries:
            path.parent.mkdir(parents=True, exist_ok=True)
            atomic(path, content)
            if path == self.dolphin: path.chmod(0o700)
        self.refresh()

    def refresh(self):
        for command, folder in (('update-desktop-database', self.desktop.parent), ('update-mime-database', self.share / 'mime')):
            if shutil.which(command) and folder.is_dir():
                subprocess.run([command, str(folder)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False, timeout=20)

    def install(self, source, python):
        source = source.resolve(strict=True)
        self.managed(self.target); self.managed(self.previous)
        if source == self.target.resolve():
            raise RuntimeError('Install from an extracted build, not the installed app folder')
        if not (source / 'nekodrop-backend').is_file() or not (source / 'frontend/app.py').is_file():
            raise RuntimeError('This is not a built Linux distribution')
        verify_source(source)
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        stage = Path(tempfile.mkdtemp(prefix='.app-install-', dir=self.root))
        try:
            shutil.copytree(source, stage, dirs_exist_ok=True, symlinks=True,
                            ignore=shutil.ignore_patterns('.venv', '__pycache__', '*.pyc', '*-smoke.png'))
            self.environment(stage, python)
            atomic(stage / MARKER, json.dumps(dict(app=APP_ID, format=1, source=str(source))).encode())
            self.validate(stage)
            self.stop_desktop()
            if self.previous.exists():
                shutil.rmtree(self.previous)
            if self.target.exists():
                self.target.rename(self.previous)
            try:
                stage.rename(self.target)
                self.entries()
            except BaseException:
                if self.target.exists():
                    shutil.rmtree(self.target)
                if self.previous.exists():
                    self.previous.rename(self.target)
                    self.entries()
                raise
            print('Installed:', self.target)
        finally:
            shutil.rmtree(stage, ignore_errors=True)

    def rollback(self):
        self.managed(self.target); self.managed(self.previous)
        if not self.previous.is_dir():
            raise RuntimeError('No previous version is available')
        self.stop_desktop()
        temporary = self.root / ('.rollback-' + str(os.getpid()))
        self.target.rename(temporary)
        self.previous.rename(self.target)
        temporary.rename(self.previous)
        self.entries()
        print('Restored previous version:', self.target)

    def uninstall(self):
        self.managed(self.target); self.managed(self.previous)
        self.stop_desktop()
        if self.launcher.is_symlink() and self.launcher.resolve() == self.target / 'nekodrop':
            self.launcher.unlink()
        for path in (self.desktop, self.icon, self.mime, self.dolphin):
            path.unlink(missing_ok=True)
        autostart = self.config / 'autostart' / (APP_ID + '.desktop')
        if autostart.is_file() and str(self.target) in autostart.read_text():
            autostart.unlink()
        for folder in (self.target, self.previous):
            if folder.exists():
                shutil.rmtree(folder)
        self.refresh()
        print('Removed application. Settings, identities, plugins and received files were kept.')


def verify_source(source):
    manifest = source / 'SHA256SUMS'
    if not manifest.is_file():
        return
    if manifest.stat().st_size > 8 * 1024 * 1024:
        raise RuntimeError('Package checksum list is too large')
    seen = set()
    for line in manifest.read_text().splitlines():
        digest, name = line.split('  ', 1)
        file = source / name
        if len(digest) != 64 or name in seen or not file.resolve().is_relative_to(source) or not file.is_file():
            raise RuntimeError('Invalid package checksum entry')
        seen.add(name)
        with file.open('rb') as content:
            if hashlib.file_digest(content, 'sha256').hexdigest() != digest:
                raise RuntimeError('Package checksum failed: ' + name)


def atomic(path, content):
    fd, temporary = tempfile.mkstemp(prefix='.nekodrop-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(content)
        Path(temporary).replace(path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('install', 'rollback', 'uninstall'), nargs='?', default='install')
    parser.add_argument('--source', type=Path, default=Path(__file__).resolve().parent)
    parser.add_argument('--prefix', type=Path)
    parser.add_argument('--python', type=Path, default=Path(sys.executable))
    args = parser.parse_args()
    if os.geteuid() == 0:
        parser.error('Run the desktop installer as your normal user')
    if args.prefix and not args.prefix.is_absolute():
        parser.error('--prefix must be absolute')
    install = Installation(args.prefix)
    install.root.mkdir(parents=True, exist_ok=True, mode=0o700)
    with open(install.root / 'install.lock', 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            if args.action == 'install':
                install.install(args.source, args.python)
            else:
                getattr(install, args.action)()
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
            print('Installation failed: ' + str(error), file=sys.stderr)
            return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
