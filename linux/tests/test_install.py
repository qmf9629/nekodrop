# SPDX-License-Identifier: GPL-2.0-only
import importlib.util
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('user_install_test', ROOT / 'linux/user_install.py')
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)


class UserInstaller(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='nekodrop-installer-test-')
        self.root = Path(self.temp.name)
        self.env = patch.dict(os.environ, XDG_RUNTIME_DIR=str(self.root / 'run'), XDG_CONFIG_HOME=str(self.root / 'config'))
        self.env.start()
        self.install = installer.Installation(self.root / 'prefix')
        self.source = self.root / 'build'
        (self.source / 'frontend').mkdir(parents=True)
        (self.source / 'packaging').mkdir()
        shutil.copy2(ROOT / 'linux/frontend/desktop.py', self.source / 'frontend/desktop.py')
        shutil.copy2(ROOT / 'linux/packaging/mime.xml', self.source / 'packaging/mime.xml')
        (self.source / 'frontend/app.py').write_text('fixture')
        (self.source / 'nekodrop-backend').write_text('version one')
        (self.source / 'nekodrop.png').write_bytes(b'icon fixture')
        (self.source / 'nekodrop').write_text('#!/bin/sh\nexit 0\n')
        (self.source / 'nekodrop').chmod(0o755)
        def environment(stage, _):
            binary = stage / '.venv/bin'
            binary.mkdir(parents=True)
            (binary / 'python').symlink_to(sys.executable)
        self.python = patch.object(self.install, 'environment', side_effect=environment)
        self.python.start()

    def tearDown(self):
        self.python.stop(); self.env.stop(); self.temp.cleanup()

    def test_upgrade_rollback_and_uninstall_preserve_user_data(self):
        self.install.install(self.source, Path(sys.executable))
        self.assertTrue(self.install.launcher.is_symlink())
        self.assertIn('KonqPopupMenu/Plugin', self.install.dolphin.read_text())
        self.assertIn('%F', self.install.dolphin.read_text())
        self.assertEqual(self.install.dolphin.stat().st_mode & 0o777, 0o700)
        data = self.install.root / 'appleid/user-data'
        data.parent.mkdir(parents=True)
        data.write_text('preserved')
        (self.source / 'nekodrop-backend').write_text('version two')
        self.install.install(self.source, Path(sys.executable))
        self.assertEqual((self.install.target / 'nekodrop-backend').read_text(), 'version two')
        self.assertEqual((self.install.previous / 'nekodrop-backend').read_text(), 'version one')
        self.install.rollback()
        self.assertEqual((self.install.target / 'nekodrop-backend').read_text(), 'version one')
        self.install.uninstall()
        self.assertFalse(self.install.target.exists())
        self.assertFalse(self.install.launcher.is_symlink())
        self.assertFalse(self.install.dolphin.exists())
        self.assertEqual(data.read_text(), 'preserved')

    def test_failed_startup_never_replaces_the_working_install(self):
        self.install.install(self.source, Path(sys.executable))
        (self.source / 'nekodrop').write_text('#!/bin/sh\nexit 7\n')
        (self.source / 'nekodrop-backend').write_text('broken version')
        with self.assertRaises(subprocess.CalledProcessError):
            self.install.install(self.source, Path(sys.executable))
        self.assertEqual((self.install.target / 'nekodrop-backend').read_text(), 'version one')
        self.assertFalse(self.install.previous.exists())
        self.assertEqual(list(self.install.root.glob('.app-install-*')), [])

    def test_entry_failure_restores_previous_version(self):
        self.install.install(self.source, Path(sys.executable))
        (self.source / 'nekodrop-backend').write_text('version two')
        original = self.install.entries
        attempts = 0
        def fail_once():
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise OSError('simulated desktop entry failure')
            original()
        with patch.object(self.install, 'entries', side_effect=fail_once), self.assertRaises(OSError):
            self.install.install(self.source, Path(sys.executable))
        self.assertEqual((self.install.target / 'nekodrop-backend').read_text(), 'version one')
        self.assertTrue(self.install.launcher.is_symlink())

    def test_unmanaged_and_symlink_targets_are_never_removed(self):
        self.install.target.mkdir(parents=True)
        (self.install.target / 'private').write_text('keep')
        with self.assertRaisesRegex(RuntimeError, 'not a managed'):
            self.install.uninstall()
        self.assertEqual((self.install.target / 'private').read_text(), 'keep')
        shutil.rmtree(self.install.target)
        self.install.target.symlink_to(self.source, target_is_directory=True)
        with self.assertRaisesRegex(RuntimeError, 'symlink'):
            self.install.install(self.source, Path(sys.executable))
        self.assertEqual((self.source / 'nekodrop-backend').read_text(), 'version one')

    def test_corrupt_package_is_rejected_before_installation(self):
        checksum = hashlib.sha256(b'version one').hexdigest()
        (self.source / 'SHA256SUMS').write_text(checksum + '  nekodrop-backend\n')
        (self.source / 'nekodrop-backend').write_text('tampered')
        with self.assertRaisesRegex(RuntimeError, 'checksum failed'):
            self.install.install(self.source, Path(sys.executable))
        self.assertFalse(self.install.target.exists())
        (self.source / 'SHA256SUMS').write_text(checksum + '  ../../outside\n')
        with self.assertRaisesRegex(RuntimeError, 'Invalid package checksum'):
            self.install.install(self.source, Path(sys.executable))
