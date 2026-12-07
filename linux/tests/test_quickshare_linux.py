# SPDX-License-Identifier: GPL-2.0-only
"""Linux radio wire compatibility, real stream transport and Wi-Fi lease recovery."""
import asyncio
import base64
import ipaddress
import json
from pathlib import Path
import socket
import struct
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bluetooth"))
from quickshare_bluez import Bluetooth
from quickshare_hotspot import Hotspot, NetworkLease, candidate_addresses, wifi_settings
from quickshare_packets import (BLOOM, build_header, build_medium, parse_header, parse_medium,
                               sdp_channel, sdp_request, sdp_response)

ANDROID = bytes.fromhex("48FC9F5E0000002923FC9F5E5156503018020000000000000000000000000000000006E79AAEE7828E60B4A2047F4D00001234")
SDP = bytes.fromhex("35133511090004350c35031901003505190003080b")


class WireFormat(unittest.TestCase):
    def test_windows_android_vectors_and_private_records(self):
        peer = parse_medium(ANDROID)
        self.assertEqual((peer.endpoint, peer.name, peer.device_type, peer.mac),
                         (b"QVP0", "皮炎", 1, "60:B4:A2:04:7F:4D"))
        private = bytearray(ANDROID)
        private[17] |= 0x10
        self.assertEqual(parse_medium(bytes(private)).name, "")
        fast = parse_medium(bytes.fromhex("4A17234E564C4F111200000000000000000000000000000000ABCD020411223344"))
        self.assertEqual((fast.endpoint, fast.name, fast.mac), (b"NVLO", "", ""))
        for cut in range(len(ANDROID) - 2):
            self.assertIsNone(parse_medium(ANDROID[:cut]))
        for invalid in (b"", b"x" * 700, b"\xff" * 128):
            self.assertIsNone(parse_medium(invalid))

    def test_gatt_header_and_utf8_boundaries(self):
        medium = build_medium(b"PC01", "猫" * 60, "94:BB:43:D2:75:B9")
        peer = parse_medium(medium)
        self.assertEqual(peer.name, "猫" * 37)
        self.assertEqual(peer.mac, "94:BB:43:D2:75:B9")
        header = build_header(medium)
        self.assertEqual(header[:11], b"\x41" + BLOOM)
        self.assertEqual(parse_header(header), (1, header[11:15]))
        self.assertEqual(parse_header(base64.urlsafe_b64encode(header)), parse_header(header))
        self.assertIsNone(parse_header(b"\xff" * 20))
        bad = bytearray(header)
        bad[1] = 0
        self.assertIsNone(parse_header(bytes(bad)))

    def test_sdp_service_search_and_channel_from_protocol_list(self):
        request = sdp_request(1)
        self.assertEqual(request[:5], struct.pack(">BHH", 6, 1, len(request) - 5))
        self.assertIn(bytes.fromhex("a82efa21ae5c3dde9bbcf16da7b16c5a"), request)
        self.assertEqual(sdp_channel(SDP), 11)
        response = struct.pack(">BHHH", 7, 1, len(SDP) + 3, len(SDP)) + SDP + b"\x00"
        self.assertEqual(sdp_response(response, 1), (SDP, b""))
        for invalid in (SDP[:-1], SDP + b"x", SDP.replace(b"\x08\x0b", b"\x08\x00")):
            with self.assertRaises(ValueError):
                sdp_channel(invalid)
        for invalid in (response[:-1], bytes([0]) + response[1:], response[:3] + b"\x00\x00" + response[5:]):
            with self.assertRaises(ValueError):
                sdp_response(invalid, 1)

    def test_hotspot_candidates_cannot_escape_wifi_subnet(self):
        network = ipaddress.IPv4Network("192.168.8.0/24")
        values = ["127.0.0.1", "192.168.8.0", "192.168.8.255", "10.0.0.2", "224.0.0.1", "1.1.1.1", "::1"]
        for address in values:
            with self.subTest(address=address), self.assertRaises(ValueError):
                candidate_addresses(dict(candidates=[dict(address=address, port=4000)]), [network])
        self.assertEqual(candidate_addresses(dict(candidates=[dict(address="192.168.8.1", port=4000)]), [network]),
                         [("192.168.8.1", 4000)])
        for ssid, password in [("", "password"), ("x" * 33, "password"), ("ssid", "short"), (None, "password")]:
            with self.assertRaises(ValueError):
                wifi_settings("join", ssid, password, "test")
        config = wifi_settings("host", "DIRECT-test", "password", "test")
        self.assertFalse(config["connection"]["autoconnect"].value)
        self.assertTrue(config["ipv4"]["never-default"].value)


class StreamTransport(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.logs = []

    async def test_rfcomm_proxy_transfers_both_directions_and_drains_eof(self):
        phone, radio_socket = socket.socketpair()
        phone.setblocking(False)
        async def dial(mac):
            self.assertEqual(mac, "60:B4:A2:04:7F:4D")
            radio_socket.setblocking(False)
            return radio_socket
        radio = Bluetooth("test", self.logs.append, lambda _: None, lambda: None, dial=dial)
        await radio.start()
        radio.accepting = True
        try:
            reader, writer = await asyncio.open_connection("127.0.0.1", radio.proxy_port)
            writer.write(b"CONNECT 60:B4:A2:04:7F:4D\n")
            await writer.drain()
            self.assertEqual(await asyncio.wait_for(reader.readline(), 3), b"OK\n")
            body = b"Quick Share Linux " * 10000
            writer.write(body)
            await writer.drain()
            loop = asyncio.get_running_loop()
            received = bytearray()
            while len(received) < len(body):
                received.extend(await asyncio.wait_for(loop.sock_recv(phone, 65536), 3))
            self.assertEqual(bytes(received), body)
            await loop.sock_sendall(phone, b"final response")
            phone.shutdown(socket.SHUT_WR)
            self.assertEqual(await asyncio.wait_for(reader.readexactly(14), 3), b"final response")
            self.assertEqual(await asyncio.wait_for(reader.read(), 3), b"")
            writer.close()
            await writer.wait_closed()
        finally:
            phone.close()
            await radio.close()
        self.assertEqual(self.logs, [])

    async def test_cancellation_before_ok_cancels_pending_dial(self):
        started, cancelled = asyncio.Event(), asyncio.Event()
        async def dial(_):
            started.set()
            try:
                await asyncio.Future()
            finally:
                cancelled.set()
        radio = Bluetooth("test", self.logs.append, lambda _: None, lambda: None, dial=dial)
        await radio.start()
        radio.accepting = True
        try:
            _, writer = await asyncio.open_connection("127.0.0.1", radio.proxy_port)
            writer.write(b"CONNECT 60:B4:A2:04:7F:4D\n")
            await writer.drain()
            await asyncio.wait_for(started.wait(), 2)
            writer.close()
            await writer.wait_closed()
            await asyncio.wait_for(cancelled.wait(), 2)
            self.assertEqual(radio.streams, {})
        finally:
            await radio.close()

    async def test_hotspot_requires_token_and_restores_cancelled_association(self):
        created, closed = asyncio.Event(), asyncio.Event()
        leases = []
        class Lease:
            def __init__(self, log):
                leases.append(self)
            async def activate(self, *_):
                created.set()
                await asyncio.Future()
            async def close(self):
                closed.set()
        hotspot = Hotspot(self.logs.append, lease_factory=Lease)
        await hotspot.start()
        try:
            for token in ("wrong-token", hotspot.token):
                reader, writer = await asyncio.open_connection("127.0.0.1", hotspot.port)
                writer.write((json.dumps(dict(role="host", token=token)) + "\n").encode())
                await writer.drain()
                if token != hotspot.token:
                    self.assertEqual(json.loads(await asyncio.wait_for(reader.readline(), 2))["state"], "error")
                    self.assertEqual(leases, [])
                else:
                    await asyncio.wait_for(created.wait(), 2)
                writer.close()
                await writer.wait_closed()
            await asyncio.wait_for(closed.wait(), 2)
            for _ in range(10):
                if not hotspot.busy:
                    break
                await asyncio.sleep(.01)
            self.assertFalse(hotspot.busy)
            self.assertEqual(len(leases), 1)
        finally:
            await hotspot.close()

    async def test_checkpoint_rollback_respects_user_changed_wifi(self):
        from unittest.mock import AsyncMock, Mock
        for current, rollback in (("/ours", True), ("/", True), ("/user-selected", False)):
            with self.subTest(current=current):
                lease = NetworkLease(self.logs.append)
                lease.bus = Mock()
                lease.device, lease.active, lease.original_active, lease.checkpoint = "/wifi", "/ours", "/old", "/checkpoint"
                lease.manager = Mock(call_checkpoint_rollback=AsyncMock(return_value={"/wifi": 0}),
                                     call_checkpoint_destroy=AsyncMock())
                lease.properties = AsyncMock(side_effect=lambda path, _: {"ActiveConnection": current} if path == "/wifi" else {"Id": "user"})
                await lease.close()
                self.assertEqual(lease.manager.call_checkpoint_rollback.await_count, int(rollback))
                lease.manager.call_checkpoint_destroy.assert_awaited_once_with("/checkpoint")
                lease.bus.disconnect.assert_called_once()


if __name__ == "__main__":
    unittest.main()
