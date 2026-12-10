# SPDX-License-Identifier: GPL-2.0-only
"""Opt-in Nearby bandwidth upgrade with volatile NetworkManager connections.

An NM checkpoint covers only the selected Wi-Fi device. Its watchdog restores
the old connection after a crash; no persistent Wi-Fi profiles are installed.
"""
import asyncio
import contextlib
import hmac
import ipaddress
import json
import secrets
import socket
import uuid

from dbus_fast import BusType, DBusError, Variant
from dbus_fast.aio import MessageBus

from quickshare_bluez import pump

NM = "org.freedesktop.NetworkManager"
NM_PATH = "/org/freedesktop/NetworkManager"
DEVICE = NM + ".Device"
WIRELESS = DEVICE + ".Wireless"
ACTIVE = NM + ".Connection.Active"


def wifi_settings(role, ssid, password, identifier):
    if not isinstance(ssid, str) or not isinstance(password, str):
        raise ValueError("Invalid hotspot credentials")
    if role not in ("host", "join") or not 1 <= len(ssid.encode()) <= 32:
        raise ValueError("Invalid hotspot SSID")
    if not 8 <= len(password.encode()) <= 63 or any(ord(c) < 32 for c in ssid + password):
        raise ValueError("Invalid hotspot passphrase")
    return {
        "connection": {"id": Variant("s", identifier), "uuid": Variant("s", str(uuid.uuid4())),
                       "type": Variant("s", "802-11-wireless"), "autoconnect": Variant("b", False)},
        "802-11-wireless": {"ssid": Variant("ay", ssid.encode()),
                            "mode": Variant("s", "ap" if role == "host" else "infrastructure")},
        "802-11-wireless-security": {"key-mgmt": Variant("s", "wpa-psk"),
                                     "psk": Variant("s", password), "proto": Variant("as", ["rsn"])},
        "ipv4": {"method": Variant("s", "shared" if role == "host" else "auto"),
                 "never-default": Variant("b", True), "ignore-auto-dns": Variant("b", True)},
        "ipv6": {"method": Variant("s", "disabled")},
    }


def candidate_addresses(credentials, networks):
    candidates = credentials.get("candidates")
    if not isinstance(candidates, list) or not 1 <= len(candidates) <= 16:
        raise ValueError("Invalid hotspot address candidates")
    result = []
    for item in candidates:
        try:
            address = ipaddress.ip_address(item["address"])
            port = item["port"]
            if (isinstance(port, int) and not isinstance(port, bool) and 0 < port <= 65535
                    and address.version == 4 and not address.is_loopback and not address.is_multicast
                    and not address.is_unspecified and address.is_private
                    and any(address in net and address not in (net.network_address, net.broadcast_address) for net in networks)):
                result.append((str(address), port))
        except (KeyError, TypeError, ValueError):
            continue
    if not result:
        raise ValueError("Hotspot candidate is outside the selected Wi-Fi subnet")
    return result


class NetworkLease:
    def __init__(self, log):
        self.log = log
        self.bus = self.manager = self.device = self.checkpoint = self.active = None
        self.identifier = "nekodrop-quickshare-" + secrets.token_hex(6)

    async def interface(self, path, interface):
        info = await self.bus.introspect(NM, path)
        return self.bus.get_proxy_object(NM, path, info).get_interface(interface)

    async def properties(self, path, interface):
        proxy = await self.interface(path, "org.freedesktop.DBus.Properties")
        return {key: value.value for key, value in (await proxy.call_get_all(interface)).items()}

    async def activate(self, role, ssid, password):
        settings = wifi_settings(role, ssid, password, self.identifier)
        self.bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
        self.manager = await self.interface(NM_PATH, NM)
        devices = []
        for path in await self.manager.call_get_devices():
            properties = await self.properties(path, DEVICE)
            if properties.get("DeviceType") != 2 or not properties.get("Managed") or properties.get("State", 0) < 30:
                continue
            wireless = await self.properties(path, WIRELESS)
            if role == "host" and not wireless.get("WirelessCapabilities", 0) & 0x40:
                continue
            devices.append((properties.get("ActiveConnection", "/") != "/", path))
        if not devices:
            raise RuntimeError("No NetworkManager Wi-Fi adapter supports this hotspot role")
        self.device = sorted(devices)[0][1]
        self.original_active = (await self.properties(self.device, DEVICE)).get("ActiveConnection", "/")
        # Do not destroy other applications' checkpoints, and never checkpoint
        # all devices. NM owns crash recovery even after this process is killed.
        self.checkpoint = await self.manager.call_checkpoint_create([self.device], 90, 0)
        _, self.active, _ = await self.manager.call_add_and_activate_connection2(settings, self.device, "/", {
            "persist": Variant("s", "volatile"), "bind-activation": Variant("s", "dbus-client")})
        for _ in range(80):
            props = await self.properties(self.active, ACTIVE)
            state = props.get("State")
            if state == 2:
                break
            if state == 4:
                raise RuntimeError("Hotspot connection activation failed")
            await asyncio.sleep(0.25)
        else:
            raise TimeoutError("Hotspot activation timed out")
        props = await self.properties(self.device, DEVICE)
        config = await self.properties(props["Ip4Config"], NM + ".IP4Config")
        addresses = config.get("AddressData", [])
        self.addresses = [(str(ipaddress.IPv4Address(a["address"].value)), a["prefix"].value) for a in addresses]
        if not self.addresses:
            raise RuntimeError("Hotspot has no IPv4 address")
        wireless = await self.properties(self.device, WIRELESS)
        ap = wireless.get("ActiveAccessPoint", "/")
        frequency = (await self.properties(ap, NM + ".AccessPoint")).get("Frequency", 0) if ap != "/" else 0
        return self.addresses, frequency

    async def maintain(self):
        while True:
            await asyncio.sleep(20)
            props = await self.properties(self.device, DEVICE)
            if props.get("ActiveConnection") != self.active:
                raise ConnectionAbortedError("Wi-Fi connection changed during Quick Share")
            await self.manager.call_checkpoint_adjust_rollback_timeout(self.checkpoint, 90)

    async def close(self):
        if self.bus is None:
            return
        try:
            if self.checkpoint is not None:
                async with asyncio.timeout(15):
                    # A user may have selected another Wi-Fi network meanwhile.
                    # Respect that choice instead of restoring over it.
                    props = await self.properties(self.device, DEVICE)
                    current = props.get("ActiveConnection", "/")
                    ours = current == self.active or current == "/"
                    if not ours:
                        active = await self.properties(current, ACTIVE)
                        ours = active.get("Id") == self.identifier
                    if ours or current == self.original_active:
                        results = await self.manager.call_checkpoint_rollback(self.checkpoint)
                        if any(code != 0 for code in results.values()):
                            self.log("Quick Share: NetworkManager could not restore all Wi-Fi state")
                    # Rollback does not destroy the checkpoint on all NM versions.
                    with contextlib.suppress(Exception):
                        await self.manager.call_checkpoint_destroy(self.checkpoint)
        except Exception as error:
            self.log("Quick Share Wi-Fi restoration: " + str(error) + "; NetworkManager watchdog remains active")
        finally:
            self.bus.disconnect()


class Hotspot:
    def __init__(self, log, *, lease_factory=NetworkLease):
        self.log, self.lease_factory = log, lease_factory
        self.token, self.port = secrets.token_urlsafe(32), 0
        self.busy, self.closed = False, False
        self.tasks = set()

    async def start(self):
        self.server = await asyncio.start_server(self.handle, "127.0.0.1", 0, limit=8192)
        self.port = self.server.sockets[0].getsockname()[1]

    async def handle(self, reader, writer):
        task = asyncio.current_task()
        self.tasks.add(task)
        lease = stream = listener = guard = disconnect = None
        acquired = False
        connected = False
        try:
            async with asyncio.timeout(3):
                request = json.loads(await reader.readline())
            if not isinstance(request, dict):
                raise ValueError("Invalid hotspot request")
            token = request.get("token")
            role = request.get("role")
            if (not isinstance(token, str) or not hmac.compare_digest(token, self.token)
                    or role not in ("host", "join") or self.busy or self.closed):
                raise ValueError("Hotspot authorization failed or adapter busy")
            self.busy, acquired = True, True
            lease = self.lease_factory(self.log)

            async def establish():
                nonlocal listener
                if role == "host":
                    ssid, password = "DIRECT-" + secrets.token_hex(4), secrets.token_urlsafe(18)
                    addresses, frequency = await lease.activate(role, ssid, password)
                    address = addresses[0][0]
                    listener = socket.socket()
                    listener.setblocking(False)
                    listener.bind((address, 0))
                    listener.listen(1)
                    credentials = dict(ssid=ssid, password=password, frequency=frequency,
                                       candidates=[dict(address=address, port=listener.getsockname()[1])])
                    writer.write((json.dumps(dict(state="ready", credentials=credentials)) + "\n").encode())
                    await writer.drain()
                    stream, _ = await asyncio.get_running_loop().sock_accept(listener)
                    stream.setblocking(False)
                    return stream
                credentials = request.get("credentials", {})
                if not isinstance(credentials, dict):
                    raise ValueError("Invalid hotspot credentials")
                addresses, _ = await lease.activate(role, credentials.get("ssid", ""), credentials.get("password", ""))
                networks = [ipaddress.IPv4Network((address, prefix), strict=False) for address, prefix in addresses]
                candidates = candidate_addresses(credentials, networks)
                for address, port in candidates:
                    stream = socket.socket()
                    try:
                        stream.setblocking(False)
                        stream.bind((addresses[0][0], 0))
                        await asyncio.wait_for(asyncio.get_running_loop().sock_connect(stream, (address, port)), 3)
                        return stream
                    except BaseException:
                        stream.close()
                        if asyncio.current_task().cancelling():
                            raise
                raise ConnectionError("No hotspot address candidate accepted the connection")

            # Parent cancellation during Wi-Fi association must release the lease.
            setup = asyncio.create_task(establish())
            disconnect = asyncio.create_task(reader.read(1))
            try:
                async with asyncio.timeout(30):
                    done, _ = await asyncio.wait([setup, disconnect], return_when=asyncio.FIRST_COMPLETED)
                    if disconnect in done:
                        return
                    stream = setup.result()
            finally:
                setup.cancel()
                disconnect.cancel()
                await asyncio.gather(setup, disconnect, return_exceptions=True)
                if stream is None and not setup.cancelled() and setup.exception() is None:
                    setup.result().close()
            writer.write(b'{"state":"connected"}\n')
            await writer.drain()
            connected = True
            guard = asyncio.create_task(lease.maintain())
            transfer = asyncio.create_task(pump(reader, writer, stream))
            try:
                done, _ = await asyncio.wait([guard, transfer], return_when=asyncio.FIRST_COMPLETED)
                for result in done:
                    result.result()
            finally:
                guard.cancel()
                transfer.cancel()
                await asyncio.gather(guard, transfer, return_exceptions=True)
        except (OSError, ValueError, KeyError, TypeError, TimeoutError, RuntimeError, DBusError) as error:
            # Credentials never enter stdout/stderr/history. In particular DBus
            # failures may contain device state, so report only the error class.
            self.log("Quick Share hotspot: " + type(error).__name__)
            if not connected:
                with contextlib.suppress(OSError):
                    writer.write(b'{"state":"error","reason":"Linux hotspot unavailable"}\n')
                    await writer.drain()
        finally:
            if listener is not None:
                listener.close()
            if stream is not None:
                stream.close()
            if lease is not None:
                await lease.close()
            if acquired:
                self.busy = False
            writer.close()
            with contextlib.suppress(OSError):
                await writer.wait_closed()
            self.tasks.discard(task)

    async def close(self):
        self.closed = True
        self.server.close()
        await self.server.wait_closed()
        tasks = list(self.tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
