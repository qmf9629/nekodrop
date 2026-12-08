# SPDX-License-Identifier: GPL-2.0-only
"""Drive the real MTA sender through a simulated BLE phone and real LAN TLS."""
import base64
from http.client import HTTPSConnection
import io
import json
import os
from pathlib import Path
import socket
import ssl
import struct
import tempfile
import time
import unittest
import zipfile

from test_linux import DIST, JsonProcess, environment


PHONE = r'''
import base64,json,os,pathlib,sys
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives import serialization,padding
from cryptography.hazmat.primitives.ciphers import Cipher,algorithms,modes
folder=pathlib.Path(os.environ['NEKODROP_MTA_TEST'])
key=ec.generate_private_key(ec.SECP256R1())
public=base64.b64encode(key.public_key().public_bytes(serialization.Encoding.DER,serialization.PublicFormat.SubjectPublicKeyInfo)).decode()
uuid=lambda n:'0000'+n+'-0000-1000-8000-00805f9b34fb'
def dec(value):
    cipher=Cipher(algorithms.AES(aes),modes.CBC(b'0102030405060708')).decryptor()
    raw=cipher.update(base64.b64decode(value))+cipher.finalize()
    unpad=padding.PKCS7(128).unpadder()
    return (unpad.update(raw)+unpad.finalize()).decode()
for line in sys.stdin:
    command=json.loads(line)
    op=command['method']
    reply=dict(id=command['id'])
    if op=='adapter': reply.update(available=True,peripheral=True,extended=False)
    if op=='services': reply.update(services=[dict(uuid=uuid('9999'),chars=[dict(uuid=uuid('9897'),properties='read'),dict(uuid=uuid('9896'),properties='write')])])
    if op=='read': reply.update(value=base64.b64encode(json.dumps(dict(state=0,key=public)).encode()).decode())
    if op=='write':
        value=json.loads(base64.b64decode(command['value']))
        if 'key' in value:
            peer=serialization.load_der_public_key(base64.b64decode(value['key']))
            aes=base64.b64encode(key.exchange(ec.ECDH(),peer))[:16]
        elif 'wlan' in value:
            (folder/'endpoint.json').write_text(json.dumps(dict(host=dec(value['ip']),port=int(dec(value['port'])))))
    print(json.dumps(reply),flush=True)
    if op=='scan_start':
        print(json.dumps(dict(event='advertisement',address='11:22:33:44:55:66',name='MTA phone fixture',rssi=-30,uuids=[],manufacturer_data={},service_data={uuid('3334'):base64.b64encode(b'MTA phone fixture').decode()})),flush=True)
'''


def exact(stream, count):
    result = bytearray()
    while len(result) < count:
        part = stream.recv(count - len(result))
        if not part:
            raise EOFError('Connection closed during WebSocket frame')
        result.extend(part)
    return bytes(result)


def receive(stream):
    opcode, size = exact(stream, 2)
    if opcode != 0x81 or size & 0x80:
        raise AssertionError('Expected an unmasked text frame')
    if size == 126:
        size, = struct.unpack('!H', exact(stream, 2))
    if size == 127:
        size, = struct.unpack('!Q', exact(stream, 8))
    if size > 65536:
        raise AssertionError('Unexpected large protocol message')
    return exact(stream, size).decode()


def send(stream, text):
    payload, mask = text.encode(), os.urandom(4)
    header = bytes([0x81, 0x80 | len(payload)]) if len(payload) < 126 else b'\x81\xfe' + struct.pack('!H', len(payload))
    stream.sendall(header + mask + bytes(value ^ mask[index % 4] for index, value in enumerate(payload)))


class MtaLanTransport(unittest.TestCase):
    def test_send_performs_ecdh_offer_wss_negotiation_and_zip_download(self):
        with tempfile.TemporaryDirectory(prefix='nekodrop-mta-lan-') as temporary:
            work = Path(temporary)
            runtime = work / 'runtime/bluetooth'
            runtime.mkdir(parents=True)
            (runtime / 'bluez-worker.py').write_text(PHONE)
            config = work / 'config/nekodrop/settings.json'
            config.parent.mkdir(parents=True)
            config.write_text(json.dumps(dict(DeviceName='MTA sender fixture', SaveFolder=str(work / 'received'),
                                              AirDropOn=False, MtaOn=True)))
            env = dict(environment(work), NEKODROP_RUNTIME=str(runtime.parent), NEKODROP_MTA_TEST=str(work))
            process = JsonProcess([str(DIST / 'nekodrop-backend')], env)
            self.addCleanup(process.close)
            process.until(lambda event: event.get('event') == 'ready')
            process.post(dict(do='look', on=True))
            peer = process.until(lambda event: event.get('event') == 'peer' and event.get('protocol') == 'mta2')
            payload = os.urandom(128 * 1024 + 7)
            selected = work / 'private-name-must-not-enter-stage-log.bin'
            selected.write_bytes(payload)
            process.post(dict(do='send', id='mta-lan-fixture', peer=peer['id'], files=[str(selected)]))
            process.until(lambda event: event.get('event') == 'send' and event.get('state') == 'asking')
            deadline = time.monotonic() + 8
            endpoint = work / 'endpoint.json'
            while not endpoint.exists() and time.monotonic() < deadline:
                time.sleep(.03)
            self.assertTrue(endpoint.exists(), ''.join(process.errors))
            route = json.loads(endpoint.read_text())
            context = ssl._create_unverified_context()
            with socket.create_connection((route['host'], route['port']), timeout=5) as tcp, \
                    context.wrap_socket(tcp, server_hostname='MTA fixture') as ws:
                ws.sendall(b'GET /websocket HTTP/1.1\r\nHost: fixture\r\nConnection: Upgrade\r\nUpgrade: websocket\r\nSec-WebSocket-Version: 13\r\nSec-WebSocket-Key: MDEyMzQ1Njc4OWFiY2RlZg==\r\n\r\n')
                header = bytearray()
                while not header.endswith(b'\r\n\r\n'):
                    header.extend(exact(ws, 1))
                    self.assertLess(len(header), 32768)
                self.assertTrue(header.startswith(b'HTTP/1.1 101'), header)
                self.assertEqual(receive(ws), 'action:0:wlanBandwidth?{}')
                send(ws, 'ack:0:wlanBandwidth?{"speed":"10"}')
                self.assertIn(':versionNegotiation?', receive(ws))
                send(ws, 'ack:1:versionNegotiation?{"version":1,"threadLimit":1}')
                request = receive(ws)
                self.assertTrue(request.startswith('action:2:sendRequest?'))
                task = json.loads(request.split('?', 1)[1])
                send(ws, 'ack:2:sendRequest')
                http = HTTPSConnection(route['host'], route['port'], timeout=5, context=context)
                try:
                    http.request('GET', '/download?taskId=' + task['id'])
                    response = http.getresponse()
                    self.assertEqual(response.status, 200)
                    with zipfile.ZipFile(io.BytesIO(response.read())) as archive:
                        self.assertEqual(archive.namelist(), [selected.name])
                        self.assertEqual(archive.read(selected.name), payload)
                finally:
                    http.close()
                send(ws, 'action:100:status?' + json.dumps(dict(taskId=task['id'], type=1)))
                sent = process.until(lambda event: event.get('event') == 'send' and event.get('state') in ('sent', 'failed'))
                self.assertEqual(sent['state'], 'sent', sent)
                log = work / 'state/nekodrop/mta.log'
                stages = log.read_text()
                for stage in ('LAN listener ready', 'TCP connected', 'TLS connected', 'WSS ready', 'download completed'):
                    self.assertIn(stage, stages)
                self.assertNotIn(selected.name, stages)
                self.assertNotIn(task['id'], stages)
                self.assertEqual(log.stat().st_mode & 0o777, 0o600)
            process.close()


if __name__ == '__main__':
    unittest.main()
