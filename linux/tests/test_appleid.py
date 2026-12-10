# SPDX-License-Identifier: GPL-2.0-only
"""Native identity components and private credential/cancellation boundaries."""
import hashlib
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import zipfile

from cryptography.exceptions import InvalidTag

REPO = Path(__file__).resolve().parents[2]
RUNTIME = REPO / "dist/nekodrop/runtime/appleid"
sys.path.insert(0, str(RUNTIME))
import components
import secret_service


class NativeAppleId(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="nekodrop-appleid-")
        self.addCleanup(temporary.cleanup)
        self.work = Path(temporary.name)

    def test_encrypted_credentials_bind_to_profile_and_reject_tampering(self):
        key, payload = os.urandom(32), b"test session: never store plaintext"
        first = secret_service.protect(payload, key, b"profile one")
        second = secret_service.protect(payload, key, b"profile one")
        self.assertNotEqual(first, second)
        self.assertNotIn(payload, first)
        self.assertEqual(secret_service.unprotect(first, key, b"profile one"), payload)
        for data, used_key, scope in ((first[:-1] + bytes([first[-1] ^ 1]), key, b"profile one"),
                                      (first, os.urandom(32), b"profile one"), (first, key, b"profile two")):
            with self.assertRaises(InvalidTag):
                secret_service.unprotect(data, used_key, scope)
        with self.assertRaises(ValueError):
            secret_service.unprotect(payload, key, b"profile one")

    def test_official_components_require_both_archive_and_library_digests(self):
        apk, target = self.work / "test.apk", self.work / "libraries"
        target.mkdir()
        data = {"libCoreADI.so": b"test ADI", "libstoreservicescore.so": b"test storeservices"}
        with zipfile.ZipFile(apk, "w") as archive:
            for name, body in data.items():
                archive.writestr("lib/x86_64/" + name, body)
        with self.assertRaises(ValueError):
            components.install_apk(apk, target, "x86_64")
        self.assertEqual(list(target.iterdir()), [])
        digest = hashlib.sha256(apk.read_bytes()).hexdigest()
        hashes = {"x86_64": {name: hashlib.sha256(body).hexdigest() for name, body in data.items()}}
        with patch.object(components, "APK_SHA256", digest), patch.object(components, "LIBRARIES", hashes):
            components.install_apk(apk, target, "x86_64")
            self.assertTrue(components.verified(target, "x86_64"))
            (target / "libCoreADI.so").write_bytes(b"changed")
            self.assertFalse(components.verified(target, "x86_64"))

    def test_native_binary_validation_and_missing_keyring_fail_closed(self):
        result = subprocess.run([str(RUNTIME / "appleid"), "--json"], input='{}\n', text=True,
                                capture_output=True, timeout=5,
                                env=dict(os.environ, APPLEID_OUT=str(self.work / "profile")))
        self.assertEqual(result.returncode, 1)
        error = json.loads(result.stdout)
        self.assertEqual(error["ev"], "error")
        self.assertIn("password", error["msg"])
        result = subprocess.run([sys.executable, str(RUNTIME / "secret_service.py"), "encrypt", str(self.work / "token")],
                                input=b"secret", capture_output=True, timeout=10,
                                env=dict(os.environ, DBUS_SESSION_BUS_ADDRESS="unix:path=/nonexistent-nekodrop-keyring",
                                         XDG_RUNTIME_DIR=str(self.work)))
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, b"")
        self.assertFalse((self.work / "token").exists())

    def test_supervisor_cancel_kills_login_child_and_discards_new_profile(self):
        # A real supervisor + forked child, with only preparation/keyring replaced
        # by isolated fixtures. It never connects to Apple or the user's keyring.
        root = self.work / "runtime"
        root.mkdir()
        shutil.copy2(RUNTIME / "worker.py", root / "worker.py")
        (root / "components.py").write_text("def prepare(progress):\n    return '/test-libraries'\n")
        (root / "secret_service.py").write_text("raise SystemExit(0)\n")
        marker = self.work / "child.pid"
        native = root / "appleid"
        native.write_text('#!' + sys.executable + '\nimport os,sys,time\n'
                          'sys.stdin.readline()\nchild=os.fork()\n'
                          'if child == 0:\n    time.sleep(120)\nelse:\n'
                          f'    open({str(marker)!r}, "w").write(str(child))\n'
                          '    print(\'{"ev":"need_code","sent":true}\',flush=True)\n'
                          '    time.sleep(120)\n')
        native.chmod(0o700)
        env = dict(os.environ, XDG_DATA_HOME=str(self.work / "data"))
        process = subprocess.Popen([sys.executable, "-u", str(root / "worker.py"), "login"], stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
        try:
            process.stdin.write('{"email":"fixture@example.org","password":"test-only"}\n')
            process.stdin.flush()
            deadline = time.monotonic() + 5
            while not marker.exists() and time.monotonic() < deadline:
                time.sleep(.02)
            self.assertTrue(marker.exists())
            child = int(marker.read_text())
            process.stdin.write('{"do":"cancel"}\n')
            process.stdin.flush()
            process.wait(timeout=5)
            state = Path(f"/proc/{child}/stat")
            self.assertTrue(not state.exists() or state.read_text().split()[2] == "Z")
            self.assertEqual(list((self.work / "data/nekodrop/appleid").iterdir()), [])
            output = process.stdout.read()
            self.assertNotIn("test-only", output)
            self.assertNotIn("fixture@example.org", output)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
            for stream in (process.stdin, process.stdout, process.stderr):
                stream.close()

    def test_identity_writer_lock_refuses_parallel_refresh(self):
        root = self.work / "runtime"
        root.mkdir()
        shutil.copy2(RUNTIME / "worker.py", root / "worker.py")
        (root / "components.py").write_text("def prepare(progress):\n    return '/test-libraries'\n")
        profile_id = "a" * 32
        profile = self.work / "data/nekodrop/appleid" / profile_id
        profile.mkdir(parents=True)
        with (profile / ".writer.lock").open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            process = subprocess.Popen([sys.executable, "-u", str(root / "worker.py"), "refresh", "--profile", profile_id],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                env=dict(os.environ, XDG_DATA_HOME=str(self.work / "data")))
            try:
                process.stdin.write('{"do":"start"}\n'); process.stdin.flush()
                process.wait(timeout=5)
                self.assertNotEqual(process.returncode, 0)
                self.assertIn("already using this profile", process.stdout.read())
                self.assertTrue(profile.is_dir())
            finally:
                if process.poll() is None: process.kill(); process.wait()
                for stream in (process.stdin, process.stdout, process.stderr): stream.close()


if __name__ == "__main__":
    unittest.main()
