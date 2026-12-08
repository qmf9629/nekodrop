# SPDX-License-Identifier: GPL-2.0-only
"""MTA recovery uses the actual backend and a separate Bluetooth RPC process."""
import asyncio
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from dbus_fast import PropertyAccess, Variant
from dbus_fast.aio import MessageBus
from dbus_fast.service import ServiceInterface, dbus_property, method

from test_linux import DIST, REPO, JsonProcess, environment


FAKE_WORKER = r'''
import json, os, pathlib, sys
folder = pathlib.Path(os.environ['NEKODROP_BLUEZ_TEST'])
record = folder / 'calls.jsonl'
seen = set()
with record.open('a') as log:
    log.write(json.dumps(dict(method='boot', pid=os.getpid())) + '\n')
for line in sys.stdin:
    request = json.loads(line)
    operation = request['method']
    with record.open('a') as log:
        log.write(json.dumps(dict(request, pid=os.getpid())) + '\n')
    if (folder / 'unavailable').exists():
        reply = dict(id=request['id'], error='No powered Bluetooth adapter')
    else:
        reply = dict(id=request['id'])
        if operation == 'request_response' and (folder / 'expire-write').exists():
            reply['error'] = 'GATT request expired'
        if operation == 'adapter':
            reply.update(available=True, peripheral=True, extended=False)
        if operation == 'advertise' and '9999' in request['uuid'] and (folder / 'registration-failure-once').exists():
            (folder / 'registration-failure-once').unlink()
            reply['error'] = 'BlueZ registration not ready'
        if operation == 'scan_start':
            seen.add('scan')
        if operation == 'advertise' and '8881' in request['uuid']:
            seen.add('advertise')
    print(json.dumps(reply), flush=True)
    if seen == {'scan', 'advertise'} and (folder / 'expire-write').exists() and not (folder / 'write-emitted').exists():
        (folder / 'write-emitted').touch()
        print(json.dumps(dict(event='write', uuid='00009896-0000-1000-8000-00805f9b34fb', request=99, value='e30=', response=False)), flush=True)
    if seen == {'scan', 'advertise'} and (folder / 'crash-once').exists():
        (folder / 'crash-once').unlink()
        os._exit(42)
'''


class BluezRecovery(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='nekodrop-bluez-recovery-')
        self.addCleanup(self.temporary.cleanup)
        self.work = Path(self.temporary.name)
        runtime = self.work / 'runtime/bluetooth'
        runtime.mkdir(parents=True)
        (runtime / 'bluez-worker.py').write_text(FAKE_WORKER)
        config = self.work / 'config/nekodrop/settings.json'
        config.parent.mkdir(parents=True)
        config.write_text(json.dumps(dict(DeviceName='Bluetooth recovery fixture',
            SaveFolder=str(self.work / 'received'), AirDropOn=False, MtaOn=True)))
        self.env = dict(environment(self.work), NEKODROP_RUNTIME=str(runtime.parent), NEKODROP_BLUEZ_TEST=str(self.work))

    def start(self):
        process = JsonProcess([str(DIST / 'nekodrop-backend')], self.env)
        self.addCleanup(process.close)
        process.until(lambda event: event.get('event') == 'ready')
        process.post(dict(do='look', on=True))
        return process

    def calls(self):
        try:
            return [json.loads(line) for line in (self.work / 'calls.jsonl').read_text().splitlines()]
        except (FileNotFoundError, json.JSONDecodeError):
            return []

    def wait_for_radio(self, process, replacement=False):
        deadline = time.monotonic() + 24
        while time.monotonic() < deadline:
            calls = self.calls()
            boots = [item['pid'] for item in calls if item['method'] == 'boot']
            if boots and (not replacement or len(boots) >= 2):
                latest = [item for item in calls if item['pid'] == boots[-1]]
                if any(item['method'] == 'scan_start' for item in latest) and any(
                        item['method'] == 'advertise' and '8881' in item['uuid'] for item in latest):
                    return boots
            self.assertIsNone(process.process.poll(), ''.join(process.errors))
            time.sleep(.05)
        self.fail('MTA did not restore advertising and scanning:\n' + ''.join(process.errors[-30:]))

    def test_worker_crash_recreates_gatt_and_scan_without_restarting_backend(self):
        (self.work / 'crash-once').touch()
        process = self.start()
        backend_pid = process.process.pid
        boots = self.wait_for_radio(process, replacement=True)
        self.assertEqual(len(boots), 2, 'A single lost connection should create one replacement')
        self.assertEqual(process.process.pid, backend_pid)
        self.assertTrue(any('BlueZ connection lost' in line or '8881 aborted' in line for line in process.errors))
        replacement = [item for item in self.calls() if item['pid'] == boots[-1]]
        self.assertFalse(any(item['method'] == 'stop_service' for item in replacement),
                         'Stale provider cleanup must not unregister the replacement services')
        process.close()
        for pid in boots:
            self.assertFalse(Path('/proc', str(pid)).exists(), 'Bluetooth child survived application shutdown')

    def test_bluetooth_unavailable_at_start_recovers_after_it_becomes_available(self):
        unavailable = self.work / 'unavailable'
        unavailable.touch()
        process = self.start()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not any('No powered' in line for line in process.errors):
            time.sleep(.03)
        self.assertTrue(any('No powered' in line for line in process.errors))
        unavailable.unlink()
        self.wait_for_radio(process)

    def test_failed_initial_gatt_registration_does_not_leave_a_stuck_receiver(self):
        (self.work / 'registration-failure-once').touch()
        process = self.start()
        self.wait_for_radio(process)
        self.assertTrue(any('BlueZ registration not ready' in line for line in process.errors))

    def test_receiver_advertisement_sets_a_name_and_discoverable_flag(self):
        process = self.start()
        self.wait_for_radio(process)
        advertisements = [item for item in self.calls()
                          if item['method'] == 'advertise' and '8881' in item['uuid']]
        self.assertTrue(advertisements)
        self.assertTrue(advertisements[-1].get('discoverable'))
        self.assertEqual(advertisements[-1].get('local_name'), 'Bluetooth recovery fixture')

    def test_expired_write_deferral_cannot_terminate_the_backend(self):
        (self.work / 'expire-write').touch()
        process = self.start()
        self.wait_for_radio(process)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not any(item['method'] == 'request_response' for item in self.calls()):
            time.sleep(.03)
        self.assertTrue(any(item['method'] == 'request_response' for item in self.calls()))
        time.sleep(.15)
        self.assertIsNone(process.process.poll(), ''.join(process.errors))
        process.post(dict(do='get'))
        process.until(lambda event: event.get('event') == 'settings')


class Adapter(ServiceInterface):
    def __init__(self):
        super().__init__('org.bluez.Adapter1')

    @dbus_property(access=PropertyAccess.READ)
    def Powered(self) -> 'b':
        return True


class Objects(ServiceInterface):
    def __init__(self):
        super().__init__('org.freedesktop.DBus.ObjectManager')

    @method()
    def GetManagedObjects(self) -> 'a{oa{sa{sv}}}':
        return {'/org/bluez/hci0': {'org.bluez.Adapter1': {'Powered': Variant('b', True)}}}


class BluezBusChanges(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        daemon = subprocess.run(['dbus-daemon', '--session', '--fork', '--print-address=1', '--print-pid=1'],
                                check=True, capture_output=True, text=True)
        address, pid = daemon.stdout.strip().splitlines()
        self.daemon_pid = int(pid)
        self.server = await MessageBus(bus_address=address).connect()
        self.server.export('/', Objects())
        self.adapter = Adapter()
        self.server.export('/org/bluez/hci0', self.adapter)
        await self.server.request_name('org.bluez')
        spec = importlib.util.spec_from_file_location('bluez_recovery_worker', REPO / 'linux/bluetooth/bluez-worker.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.worker = module.Worker()
        with patch.object(module, 'MessageBus', lambda **_: MessageBus(bus_address=address)):
            await self.worker.setup()

    async def asyncTearDown(self):
        await self.worker.close()
        self.server.disconnect()
        await self.server.wait_for_disconnect()
        os.kill(self.daemon_pid, 15)

    async def test_private_bus_bluez_name_loss_invalidates_the_worker(self):
        await self.server.release_name('org.bluez')
        await asyncio.wait_for(self.worker.lost.wait(), 3)

    async def test_private_bus_power_off_invalidates_the_worker(self):
        self.adapter.emit_properties_changed({'Powered': False})
        await asyncio.wait_for(self.worker.lost.wait(), 3)


class AdvertisementProperties(unittest.TestCase):
    @staticmethod
    def module():
        spec = importlib.util.spec_from_file_location('bluez_worker_properties', REPO / 'linux/bluetooth/bluez-worker.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_local_name_is_not_duplicated_in_includes(self):
        advertisement = self.module().Advertisement('00008881-0000-1000-8000-00805f9b34fb', True, 'CachyOS')
        self.assertTrue(advertisement.Discoverable)
        self.assertEqual(advertisement.LocalName[7:], 'CachyOS')
        self.assertEqual(advertisement.Includes, [])

    def test_oshare_scanner_can_parse_a_short_computer_name(self):
        # ColorOS 17.x ignores names shorter than eight characters, then
        # removes a six-character ID and one device type before displaying it.
        advertisement = self.module().Advertisement('00008881-0000-1000-8000-00805f9b34fb',
                                                   True, 'CachyOS', 'A1B2C3')
        record = advertisement.LocalName
        self.assertGreaterEqual(len(record), 8)
        self.assertEqual(record[:6], 'A1B2C3')
        self.assertEqual(record[6], 'B')
        self.assertEqual(record[7:], 'CachyOS')

    def test_oshare_name_fits_legacy_scan_response_and_preserves_utf8(self):
        module = self.module()
        for display in ('a' * 80, '电脑📦' * 20, '', '\x00\n'):
            with self.subTest(display=display):
                advertisement = module.Advertisement(module.MTA_DISCOVERY_UUID, True, display, 'A1B2C3')
                raw = advertisement.LocalName.encode('utf-8')
                self.assertLessEqual(len(raw) + 2, 31, 'AD length and type need two scan-response bytes')
                self.assertEqual(raw.decode('utf-8')[:7], 'A1B2C3B')
                name = raw.decode('utf-8')[7:]
                self.assertTrue(name)
                self.assertNotIn('\ufffd', name)
                if display and display.isprintable():
                    self.assertTrue(display.startswith(name))

    def test_non_mta_advertisements_keep_their_original_name(self):
        advertisement = self.module().Advertisement('00009999-0000-1000-8000-00805f9b34fb', True, 'CachyOS')
        self.assertEqual(advertisement.LocalName, 'CachyOS')


if __name__ == '__main__':
    unittest.main()
