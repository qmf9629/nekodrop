# SPDX-License-Identifier: GPL-2.0-only
import argparse
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import queue
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'linux/plugins'))
import package as packages
import sandbox as isolation
import settings as module_settings
spec = importlib.util.spec_from_file_location('plugin_supervisor_test', ROOT / 'linux/plugins/worker.py')
supervisor = importlib.util.module_from_spec(spec)
spec.loader.exec_module(supervisor)
BACKEND = ROOT / 'dist/nekodrop/nekodrop-backend'
SAMPLE = ROOT / 'docs/plugins/folder-drop'


class Plugins(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='nekodrop-plugin-test-')
        self.root = Path(self.temporary.name)
        self.env = patch.dict(os.environ, XDG_DATA_HOME=str(self.root / 'data'), XDG_CONFIG_HOME=str(self.root / 'config'),
                              NEKODROP_BACKEND=str(BACKEND), NEKODROP_RUNTIME=str(ROOT / 'dist/nekodrop/runtime'),
                              NEKODROP_PYTHON=sys.executable)
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.temporary.cleanup()

    def sample(self):
        file = packages.pack(SAMPLE, self.root / 'sample.nekoplugin')
        return packages.inspect_package(file)

    def archive(self, files):
        file = self.root / 'bad.nekoplugin'
        with zipfile.ZipFile(file, 'w') as output:
            output.writestr('plugin.json', (SAMPLE / 'plugin.json').read_bytes())
            output.writestr('bridge.py', (SAMPLE / 'bridge.py').read_bytes())
            for name, value in files:
                output.writestr(name, value)
        return file

    def test_package_permissions_hash_paths_and_native_entry(self):
        sample = self.sample()
        self.assertEqual(sample.manifest['Api'], 2)
        with self.assertRaisesRegex(ValueError, 'SHA-256'):
            packages.inspect_package(self.root / 'sample.nekoplugin', expected='0' * 64)
        for path in ('../escape', '/absolute', 'a/../../escape', 'a\\bad', 'C:bad', 'a//b', '.nekodrop-receipt.json', 'BRIDGE.PY', 'bridge.py/subfile'):
            with self.subTest(path=path), self.assertRaises((ValueError, zipfile.BadZipFile)):
                packages.inspect_package(self.archive([(path, 'bad')]))
        symlink = zipfile.ZipInfo('link')
        symlink.create_system = 3
        symlink.external_attr = (stat.S_IFLNK | 0o777) << 16
        with self.assertRaisesRegex(ValueError, 'ordinary'):
            packages.inspect_package(self.archive([(symlink, '/etc/passwd')]))
        manifest = json.loads((SAMPLE / 'plugin.json').read_text())
        for change in ({'permissions': ['unknown']}, {'builtin': True}, {'id': 'org.nekodrop.private'},
                       {'entry': {'type': 'exe', 'program': 'windows.exe'}},
                       {'settings': [{'key': 'folder', 'type': 'folder', 'label': 'Folder', 'default': '/tmp'}]}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                packages.backend('--plugin-manifest', json.dumps(manifest | change))

    def test_atomic_install_update_uninstall_preserves_data(self):
        sample = self.sample()
        plugin_id = packages.install(sample)
        data = packages.data_home() / 'plugins' / plugin_id
        data.mkdir(parents=True)
        (data / 'keep').write_text('user data')
        installed = packages.data_home() / 'plugin-packages' / plugin_id
        self.assertEqual((installed / 'bridge.py').stat().st_mode & 0o777, 0o700)
        packages.install(sample, reviewed=False)
        receipt = json.loads((installed / packages.RECEIPT).read_text())
        self.assertEqual(receipt['source'], 'file')
        self.assertFalse(receipt['reviewed'])
        packages.uninstall(plugin_id)
        self.assertFalse(installed.exists())
        self.assertEqual((data / 'keep').read_text(), 'user data')

    def test_native_entry_uses_linux_override_and_rejects_non_elf(self):
        manifest = json.loads((SAMPLE / 'plugin.json').read_text())
        manifest['entry'] = dict(type='exe', program='windows/bridge.exe', linux=dict(type='exe', program='linux/bridge'))
        file = self.root / 'native.nekoplugin'
        for content, valid in ((Path('/usr/bin/true').read_bytes(), True), (b'MZwindows', False)):
            with zipfile.ZipFile(file, 'w') as output:
                output.writestr('plugin.json', json.dumps(manifest))
                output.writestr('linux/bridge', content)
            if valid:
                self.assertEqual(packages.inspect_package(file).manifest['Entry'], 'linux/bridge')
            else:
                with self.assertRaisesRegex(ValueError, 'must be ELF'):
                    packages.inspect_package(file)

    def test_confirmed_publication_never_overwrites_or_follows_links(self):
        receive, save = self.root / 'received', self.root / 'save'
        receive.mkdir(); save.mkdir()
        (receive / 'report.txt').write_bytes(b'new')
        (save / 'report.txt').write_bytes(b'old')
        (save / 'report (1).txt').mkdir()
        result = supervisor.publish(receive, save, ['report.txt'], 3, 1)
        self.assertEqual(result, ['report (2).txt'])
        self.assertEqual((save / 'report.txt').read_bytes(), b'old')
        (receive / 'link').symlink_to(save / 'report.txt')
        with self.assertRaises(OSError):
            supervisor.publish(receive, save, ['link'], 10, 1)
        (receive / 'large').write_bytes(b'four')
        with self.assertRaisesRegex(ValueError, 'approved size'):
            supervisor.publish(receive, save, ['large'], 3, 1)
        with self.assertRaises(ValueError):
            supervisor.publish(receive, save, ['../report.txt'], 100, 1)
        self.assertEqual(sorted(p.name for p in save.iterdir()), ['report (1).txt', 'report (2).txt', 'report.txt'])

    def test_bridge_rejects_spoofed_events_calls_and_unapproved_receives(self):
        sample = self.sample()
        packages.install(sample)
        args = argparse.Namespace(package=packages.data_home() / 'plugin-packages' / sample.manifest['Id'], folder=self.root / 'save')
        worker = supervisor.Supervisor(args)
        worker.receive = self.root / 'received'
        worker.receive.mkdir()
        (worker.receive / 'file.txt').write_text('private')
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            worker.event(dict(event='settings', id='x', settings={'Ask': False}))
            worker.event(dict(event='air', id='x', state='ready'))
            worker.event(dict(event='peer', id='ls:spoof', name='device', address='private'))
            worker.event(dict(call='clipboard', seq=1, text='unauthorized'))
            worker.event(dict(event='asked', id='r', sender='phone', files=[{'name': 'file.txt'}], total=7))
            worker.event(dict(event='stored', id='r', names=['file.txt']))
        events = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertEqual([e['event'] for e in events], ['peer', 'asked', 'lost'])
        self.assertTrue(events[0]['id'].startswith('plugin:' + sample.manifest['Id'] + ':'))
        self.assertNotIn('address', events[0])
        self.assertEqual(events[-1]['reason'], 'Receive was not approved')
        self.assertFalse(args.folder.exists())

    def test_secret_settings_never_store_plaintext_and_bind_to_plugin(self):
        manifest = self.sample().manifest
        manifest['Settings'].append(dict(Key='token', Type='secret', Default='', MaxLength=200, Options=[]))
        helper = module_settings.crypto()
        key = os.urandom(32)
        with patch.object(helper, 'master_key', return_value=key), patch.object(module_settings, 'crypto', return_value=helper):
            module_settings.save(manifest, dict(token='secret-fixture'))
            root = packages.data_home() / 'module-settings'
            self.assertNotIn('secret-fixture', (root / (manifest['Id'] + '.json')).read_text())
            self.assertNotIn(b'secret-fixture', (root / (manifest['Id'] + '.secrets')).read_bytes())
            self.assertEqual(module_settings.load(manifest)['token'], 'secret-fixture')
            with self.assertRaises(Exception):
                helper.unprotect((root / (manifest['Id'] + '.secrets')).read_bytes(), key, module_settings.scope('other.plugin'))

    def test_store_rejects_untrusted_signature(self):
        with self.assertRaisesRegex(ValueError, 'signature rejected'):
            packages.backend('--store-verify', json.dumps(dict(data='e30=', signature='AAAA')))

    def sandbox(self, permissions, command):
        root = self.root / ('sandbox-' + str(time.monotonic_ns()))
        root.mkdir()
        for name in ('package', 'data', 'receive', 'send'):
            (root / name).mkdir()
        manifest = dict(Api=2, Permissions=permissions, Firewall=[])
        try:
            return isolation.Sandbox(root, manifest, root / 'package', root / 'data', root / 'receive', root / 'send', [], command)
        except RuntimeError as error:
            if any(message in str(error) for message in ('No permissions to create', 'Creating new namespace failed', 'Install plugin sandbox dependencies')):
                self.skipTest('Host policy prevents sandbox execution: ' + str(error))
            raise

    def test_real_namespaces_hide_host_files_dbus_and_drop_capabilities(self):
        script = '''import ctypes,json,os,pathlib,socket,subprocess
status=pathlib.Path('/proc/self/status').read_text()
libc=ctypes.CDLL(None,use_errno=True)
result=dict(home=pathlib.Path('/home/qmf').exists(),dbus=pathlib.Path('/run/user/1000/bus').exists(),
caps=[line for line in status.splitlines() if line.startswith('Cap')],nnp='NoNewPrivs:\t1' in status,
unshare=libc.unshare(0x10000000),nft=subprocess.run(['/usr/sbin/nft','add','table','inet','escape'],capture_output=True).returncode)
print(json.dumps(result),flush=True)'''
        for permissions in ([], ['send-files'], ['internet']):
            with self.subTest(permissions=permissions):
                sandbox = self.sandbox(permissions, ['/usr/bin/python3', '-I', '-c', script])
                try:
                    output, error = sandbox.process.communicate(timeout=10)
                    self.assertEqual(sandbox.process.returncode, 0, error)
                    result = json.loads(output)
                    self.assertFalse(result['home']); self.assertFalse(result['dbus'])
                    self.assertTrue(result['nnp'])
                    self.assertEqual(result['unshare'], -1)
                    self.assertNotEqual(result['nft'], 0)
                    self.assertTrue(all(line.split()[-1] == '0000000000000000' for line in result['caps']))
                finally:
                    sandbox.close()

    def test_real_network_cannot_reach_host_services_or_host_socket_families(self):
        hosts, _ = isolation.network_info()
        host = next((ip for ip in hosts if not ip.startswith('127.')), None)
        if not host:
            self.skipTest('No host LAN address')
        with socket.socket() as listener:
            listener.bind(('0.0.0.0', 0)); listener.listen(); listener.setblocking(False)
            port = listener.getsockname()[1]
            script = '''import errno,json,socket
result=[]
for host in HOSTS:
 s=socket.socket(); s.settimeout(.5)
 result.append(s.connect_ex((host,PORT)));s.close()
try:
 socket.socket(40,socket.SOCK_STREAM);vsock=False
except OSError as error:
 vsock=error.errno==errno.EPERM
print(json.dumps(dict(connect=result,vsock=vsock)),flush=True)'''.replace('HOSTS', repr([host, '10.0.2.2'])).replace('PORT', str(port))
            sandbox = self.sandbox(['internet', 'lan'], ['/usr/bin/python3', '-I', '-c', script])
            try:
                output, error = sandbox.process.communicate(timeout=10)
                self.assertEqual(sandbox.process.returncode, 0, error)
                result = json.loads(output)
                self.assertTrue(all(code != 0 for code in result['connect']))
                self.assertTrue(result['vsock'])
                with self.assertRaises(BlockingIOError): listener.accept()
            finally:
                sandbox.close()

    def test_sandbox_stop_kills_detached_descendants(self):
        child = 'import time; f=open("/data/heartbeat","ab",buffering=0)\nwhile True: f.write(b"x"); time.sleep(.02)'
        script = 'import subprocess,sys,time; subprocess.Popen([sys.executable,"-c",' + repr(child) + '],start_new_session=True); print("ready",flush=True); time.sleep(30)'
        sandbox = self.sandbox([], ['/usr/bin/python3', '-I', '-c', script])
        heartbeat = sandbox.root / 'data/heartbeat'
        try:
            self.assertEqual(sandbox.process.stdout.readline().strip(), 'ready')
            deadline = time.monotonic() + 3
            while not heartbeat.exists() and time.monotonic() < deadline:
                time.sleep(.02)
            self.assertTrue(heartbeat.exists())
        finally:
            sandbox.close()
        size = heartbeat.stat().st_size
        time.sleep(.15)
        self.assertEqual(heartbeat.stat().st_size, size)

    def test_declared_tcp_port_forwards_only_to_isolated_listener(self):
        hosts, subnets = isolation.network_info()
        host = next((ip for ip in hosts if not ip.startswith('127.')), None)
        if not host:
            self.skipTest('No host LAN address')
        with socket.socket() as reserve:
            reserve.bind((host, 0)); port = reserve.getsockname()[1]
        root = self.root / 'forward'
        root.mkdir()
        for name in ('package', 'data', 'receive', 'send'):
            (root / name).mkdir()
        manifest = dict(Api=2, Permissions=['lan'], Firewall=[dict(Item1='tcp', Item2=str(port))])
        script = ('import socket; s=socket.socket();s.bind(("0.0.0.0",' + str(port) + '));'
                  's.listen();print("ready",flush=True); c,a=s.accept();c.sendall(b"isolated listener")')
        sandbox = isolation.Sandbox(root, manifest, root / 'package', root / 'data', root / 'receive', root / 'send', [],
                                    ['/usr/bin/python3', '-I', '-c', script], host)
        try:
            self.assertEqual(sandbox.process.stdout.readline().strip(), 'ready')
            with socket.create_connection((host, port), timeout=3) as connection:
                self.assertEqual(connection.recv(64), b'isolated listener')
            policy = (root / 'policy/network.nft').read_text()
            self.assertIn('ip saddr { ' + ', '.join(subnets) + ' } accept', policy)
            self.assertNotIn('ip saddr 10.0.2.2 accept', policy)
        finally:
            sandbox.close()

    def test_real_plugin_roundtrip_requires_answer_even_when_ask_is_off(self):
        if isolation.requirements():
            self.skipTest('Missing sandbox dependencies')
        sample = self.sample()
        plugin_id = packages.install(sample)
        config = self.root / 'config/nekodrop'
        config.mkdir(parents=True)
        save = self.root / 'saved'
        (config / 'settings.json').write_text(json.dumps(dict(AirDropOn=False, Ask=False, SaveFolder=str(save), PluginsOn=[plugin_id])))
        process = subprocess.Popen([str(BACKEND)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=os.environ.copy())
        events = queue.Queue()
        stderr = []
        threading.Thread(target=lambda: [events.put(json.loads(line)) for line in process.stdout], daemon=True).start()
        threading.Thread(target=lambda: stderr.extend(process.stderr.readlines()), daemon=True).start()
        def post(value):
            process.stdin.write(json.dumps(value) + '\n'); process.stdin.flush()
        def wait(predicate, timeout=20):
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                event = events.get(timeout=max(.01, deadline - time.monotonic()))
                if event.get('event') == 'protocol_state' and event.get('running') is False:
                    detail = event.get('detail', '')
                    if 'No permissions to create' in detail or 'Creating new namespace failed' in detail:
                        self.skipTest(detail)
                    raise AssertionError(detail)
                if predicate(event):
                    return event
            self.fail('Plugin event timed out: ' + ''.join(stderr)[-1000:])
        try:
            wait(lambda e: e.get('event') == 'ready')
            post(dict(do='look', on=True))
            peer = wait(lambda e: e.get('event') == 'peer')
            self.assertEqual(peer['protocol'], 'plugin:' + plugin_id)
            selected = self.root / 'selected.txt'
            selected.write_bytes(b'selected file content')
            post(dict(do='send', id='send-fixture', peer=peer['id'], files=[str(selected)]))
            wait(lambda e: e.get('event') == 'send' and e.get('state') == 'sent')
            data = packages.data_home() / 'plugins' / plugin_id
            self.assertEqual((data / 'outbox/selected.txt').read_bytes(), selected.read_bytes())
            (data / 'inbox/incoming.txt').write_bytes(b'approved content')
            asked = wait(lambda e: e.get('event') == 'asked')
            time.sleep(.2)
            self.assertFalse((save / 'incoming.txt').exists(), 'Ask=false must never auto-accept plugin files')
            post(dict(do='answer', id=asked['id'], accept=True))
            stored = wait(lambda e: e.get('event') == 'stored')
            self.assertEqual(stored['names'], ['incoming.txt'])
            self.assertEqual((save / 'incoming.txt').read_bytes(), b'approved content')
            post(dict(do='set', settings={'PluginsOn': []}))
            wait(lambda e: e.get('event') == 'peer_gone')
        finally:
            if process.poll() is None:
                post(dict(do='quit'))
            try:
                process.wait(timeout=8)
            except subprocess.TimeoutExpired:
                process.kill(); process.wait()
            process.stdin.close(); process.stdout.close(); process.stderr.close()


if __name__ == '__main__':
    unittest.main()
