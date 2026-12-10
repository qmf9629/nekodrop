# SPDX-License-Identifier: GPL-2.0-only
"""Real UNIX HTTP controller, executable authentication, lease and shutdown."""
from http.server import BaseHTTPRequestHandler
import importlib.util
import json
import os
from pathlib import Path
import shutil
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('clash_controller_test', REPO / 'linux/integration/clash_worker.py')
clash = importlib.util.module_from_spec(spec)
spec.loader.exec_module(clash)


class UnixServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True


class ClashIntegration(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='nd-clash-')
        self.addCleanup(self.temporary.cleanup)
        self.work = Path(self.temporary.name)
        self.state = dict(interface='tun-original', fail=False)
        self.requests = []
        state, requests = self.state, self.requests

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                self.answer()

            def do_PATCH(self):
                self.answer(patch=True)

            def answer(self, patch=False):
                requests.append(dict(method=self.command, path=self.path, token=self.headers.get('Authorization')))
                if patch:
                    data = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                    if not state['fail']:
                        state['interface'] = data['interface-name']
                output = json.dumps({'interface-name': state['interface']}).encode()
                self.send_response(503 if patch and state['fail'] else 200)
                self.send_header('Content-Length', str(len(output)))
                self.end_headers()
                self.wfile.write(output)

        self.endpoint = str(self.work / 'core.sock')
        self.server = UnixServer(self.endpoint, Handler)
        self.addCleanup(self.server.server_close)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.shutdown)
        self.controller = clash.Controller(self.endpoint, sys.executable, 'fixture-token')
        self.lease = self.work / 'data/lease.json'

    def test_interface_switch_and_restore_keep_original_across_multiple_networks(self):
        link = clash.Link(self.controller, self.lease)
        self.assertEqual(link.reconcile('wlan0'), ('linked', 'wlan0'))
        link.reconcile('enp6s0')
        self.assertEqual(self.state['interface'], 'enp6s0')
        self.assertEqual(json.loads(self.lease.read_text())['previous'], 'tun-original')
        self.assertEqual(self.lease.stat().st_mode & 0o777, 0o600)
        self.assertEqual(link.reconcile(None), ('restored', 'tun-original'))
        self.assertFalse(self.lease.exists())
        self.assertTrue(all(item['token'] == 'Bearer fixture-token' and item['path'] == '/configs' for item in self.requests))

    def test_restart_recovers_persisted_lease_and_manual_override_is_preserved(self):
        clash.Link(self.controller, self.lease).reconcile('wlan0')
        replacement = clash.Link(self.controller, self.lease)
        self.state['interface'] = 'manual-user-interface'
        self.assertEqual(replacement.reconcile(None), ('restored', 'manual-user-interface'))
        self.assertEqual(self.state['interface'], 'manual-user-interface')

    def test_failed_patch_keeps_recovery_lease_and_cannot_change_another_controller(self):
        self.state['fail'] = True
        link = clash.Link(self.controller, self.lease)
        with self.assertRaises(OSError):
            link.reconcile('wlan0')
        self.assertTrue(self.lease.exists())
        self.controller.identity = dict(socket='/different/core.sock', core=str(Path(sys.executable).resolve()))
        with self.assertRaisesRegex(ValueError, 'existing controller lease'):
            clash.Link(self.controller, self.lease)

    def test_wrong_executable_is_rejected_before_any_token_or_http_request(self):
        controller = clash.Controller(self.endpoint, shutil.which('true'), 'must-never-be-sent')
        with self.assertRaises(PermissionError):
            controller.get()
        time.sleep(.03)
        self.assertEqual(self.requests, [])

    def test_worker_eof_restores_interface_and_ends_without_leftover_lease(self):
        backend = self.work / 'network-info'
        backend.write_text('#!' + sys.executable + '\nprint(' + repr(json.dumps(dict(name='wlan0', physical=True, default_route=True))) + ')\n')
        backend.chmod(0o700)
        process = subprocess.Popen([sys.executable, '-u', str(REPO / 'linux/integration/clash_worker.py')],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(lambda: process.kill() if process.poll() is None else None)
        process.stdin.write(json.dumps(dict(socket=self.endpoint, core=sys.executable, data=str(self.lease.parent), backend=str(backend))) + '\n')
        process.stdin.flush()
        import select
        self.assertTrue(select.select([process.stdout], [], [], 5)[0])
        self.assertEqual(json.loads(process.stdout.readline())['phase'], 'linked')
        self.assertEqual(self.state['interface'], 'wlan0')
        process.stdin.close()
        self.assertEqual(process.wait(timeout=7), 0, process.stderr.read())
        self.assertEqual(json.loads(process.stdout.readline())['phase'], 'restored')
        self.assertEqual(self.state['interface'], 'tun-original')
        self.assertFalse(self.lease.exists())
        process.stdout.close(); process.stderr.close()

    def test_token_storage_is_encrypted_and_a_wrong_key_does_not_fall_back(self):
        frontend = REPO / 'linux/frontend'
        sys.path.insert(0, str(frontend))
        self.addCleanup(lambda: sys.path.remove(str(frontend)))
        import clash as desktop
        service_spec = importlib.util.spec_from_file_location('clash_keyring_fixture', REPO / 'linux/appleid/secret_service.py')
        helper = importlib.util.module_from_spec(service_spec); service_spec.loader.exec_module(helper)
        helper.master_key = lambda **_: b'k' * 32
        link = desktop.ClashLink(REPO / 'dist/nekodrop')
        with patch.dict(os.environ, XDG_DATA_HOME=str(self.work / 'user-data')), patch.object(link, 'crypto', return_value=helper):
            link.save(dict(enabled=True, socket=self.endpoint, core=sys.executable, secret='encrypted-controller-token'))
            for file in desktop.data_home().iterdir():
                self.assertNotIn(b'encrypted-controller-token', file.read_bytes())
            self.assertEqual(link.load(secret=True)['secret'], 'encrypted-controller-token')
            helper.master_key = lambda **_: b'z' * 32
            with self.assertRaises(Exception):
                link.load(secret=True)


if __name__ == '__main__':
    unittest.main()
