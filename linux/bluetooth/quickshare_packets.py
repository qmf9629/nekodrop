# SPDX-License-Identifier: GPL-2.0-only
"""Nearby BLE v2 and SDP wire formats, shared with the Windows implementation."""
import base64
import hashlib
import re
import secrets
import struct
import uuid
from dataclasses import dataclass

COPRESENCE = "0000fef3-0000-1000-8000-00805f9b34fb"
FAST_INIT = "0000fe2c-0000-1000-8000-00805f9b34fb"
RFCOMM = "a82efa21-ae5c-3dde-9bbc-f16da7b16c5a"
SERVICE_HASH = bytes.fromhex("fc9f5e")
LEGACY_HASH = hashlib.sha256(b"[ 0x4e 0x65 0x61 0x72 0x62 0x79 0x53 0x68 0x61 0x72 0x69 0x6e 0x67 ]").digest()[:3]
BLOOM = bytes.fromhex("20000010020000030000")
FAST_INIT_DATA = bytes.fromhex("fc128e0442")


def mac_address(value):
    clean = value.replace(":", "").replace("-", "")
    if not re.fullmatch(r"[0-9a-fA-F]{12}", clean) or int(clean, 16) == 0:
        raise ValueError("Invalid Bluetooth address")
    return ":".join(clean[i:i + 2].upper() for i in range(0, 12, 2))


def slot_uuid(slot):
    if not 0 <= slot < 16:
        raise ValueError("Invalid GATT slot")
    return f"00000000-0000-3000-8000-{slot:012x}"


@dataclass(frozen=True)
class Peer:
    endpoint: bytes
    name: str
    device_type: int
    mac: str


def build_medium(endpoint, name, mac):
    if len(endpoint) != 4:
        raise ValueError("Endpoint ID must contain four bytes")
    name = name.encode("utf-8")[:113].decode("utf-8", errors="ignore").encode("utf-8")
    info = b"\x06" + secrets.token_bytes(16) + bytes([len(name)]) + name
    inner = b"\x23" + SERVICE_HASH + endpoint + bytes([len(info)]) + info
    inner += bytes.fromhex(mac_address(mac).replace(":", "")) + b"\x00\x00"
    return b"\x48" + SERVICE_HASH + struct.pack(">I", len(inner)) + inner + secrets.token_bytes(2)


def build_header(medium):
    # Legacy connectable advertisements always expose GATT slot 0. No dependency
    # on experimental BlueZ extended advertising or controllers with large MTUs.
    return b"\x41" + BLOOM + hashlib.sha256(secrets.token_bytes(4) + medium).digest()[:4]


def parse_header(raw):
    if len(raw) in (20, 23, 24):
        try:
            raw = base64.b64decode(raw + b"=" * (-len(raw) % 4), altchars=b"-_", validate=True)
        except ValueError:
            return None
    if len(raw) not in (15, 17) or raw[0] >> 5 != 2 or not raw[0] & 15:
        return None
    if any(a & b != b for a, b in zip(raw[1:11], BLOOM)):
        return None
    return raw[0] & 15, raw[11:15]


def parse_medium(raw):
    if len(raw) < 2:
        return None
    version, socket_version, fast = raw[0] >> 5, (raw[0] >> 2) & 7, bool(raw[0] & 2)
    if version not in (1, 2) or socket_version not in (1, 2):
        return None
    if fast:
        size, pos = raw[1], 2
    else:
        if len(raw) < 8 or raw[1:4] != (LEGACY_HASH if version == 1 else SERVICE_HASH):
            return None
        size, pos = int.from_bytes(raw[4:8], "big"), 8
    if not 0 < size <= 512 or pos + size > len(raw):
        return None
    data = raw[pos:pos + size]
    if len(data) < (6 if fast else 15) or data[0] >> 5 != 1 or not 1 <= data[0] & 31 <= 3:
        return None
    pos = 1
    if not fast:
        if data[pos:pos + 3] != SERVICE_HASH:
            return None
        pos += 3
    endpoint, size = data[pos:pos + 4], data[pos + 4]
    pos += 5
    if not 17 <= size <= (17 if fast else 131) or pos + size + (0 if fast else 6) > len(data):
        return None
    info = data[pos:pos + size]
    if info[0] >> 5 > 1:
        return None
    name = ""
    if not info[0] & 16:
        if len(info) < 18 or not info[17] or 18 + info[17] > len(info):
            return None
        try:
            name = info[18:18 + info[17]].decode("utf-8").strip()
        except UnicodeError:
            return None
    mac_bytes = data[pos + size:pos + size + 6] if not fast else b""
    mac = ":".join(f"{b:02X}" for b in mac_bytes) if any(mac_bytes) else ""
    device_type = (info[0] >> 1) & 7
    return Peer(endpoint, name, 0 if device_type == 7 else device_type, mac)


def sdp_request(transaction, continuation=b""):
    if len(continuation) > 16:
        raise ValueError("Invalid SDP continuation")
    pattern = b"\x35\x11\x1c" + uuid.UUID(RFCOMM).bytes
    attributes = b"\x35\x03\x09\x00\x04"  # ProtocolDescriptorList only
    body = pattern + b"\xff\xff" + attributes + bytes([len(continuation)]) + continuation
    return struct.pack(">BHH", 6, transaction, len(body)) + body


def sdp_response(packet, transaction):
    if len(packet) < 8 or packet[0] != 7:
        raise ValueError("Invalid SDP response")
    _, tid, size, count = struct.unpack(">BHHH", packet[:7])
    if tid != transaction or size != len(packet) - 5 or 8 + count > len(packet):
        raise ValueError("Invalid SDP response length or transaction")
    length = packet[7 + count]
    if length > 16 or 8 + count + length != len(packet):
        raise ValueError("Invalid SDP continuation")
    return packet[7:7 + count], packet[8 + count:]


def _element(data, pos=0, depth=0):
    if depth > 8 or pos >= len(data):
        raise ValueError("Invalid SDP element")
    kind, length_code = data[pos] >> 3, data[pos] & 7
    pos += 1
    if length_code < 5:
        size = 0 if kind == 0 else 1 << length_code
    else:
        width = 1 << (length_code - 5)
        if pos + width > len(data):
            raise ValueError("Truncated SDP length")
        size = int.from_bytes(data[pos:pos + width], "big")
        pos += width
    end = pos + size
    if end > len(data):
        raise ValueError("Truncated SDP value")
    if kind in (6, 7):
        value = []
        while pos < end:
            child, pos = _element(data[:end], pos, depth + 1)
            value.append(child)
    else:
        value = data[pos:end]
    return (kind, value), end


def sdp_channel(attributes):
    root, end = _element(attributes)
    if end != len(attributes) or root[0] != 6:
        raise ValueError("Invalid SDP attribute lists")
    for record in root[1]:
        if record[0] != 6:
            continue
        fields = record[1]
        for key, value in zip(fields[::2], fields[1::2]):
            if key != (1, b"\x00\x04") or value[0] != 6:
                continue
            for protocol in value[1]:
                if protocol[0] != 6 or len(protocol[1]) != 2:
                    continue
                proto, channel = protocol[1]
                if proto == (3, b"\x00\x03") and channel[0] == 1 and len(channel[1]) == 1:
                    port = int.from_bytes(channel[1], "big")
                    if 1 <= port <= 30:
                        return port
    raise ValueError("NearbySharing RFCOMM service unavailable")
