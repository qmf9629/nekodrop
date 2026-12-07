# SPDX-License-Identifier: GPL-2.0-only
"""Nearby Connections BLE discovery/GATT and unpaired RFCOMM for BlueZ.

The original Quick Share bridge owns UKEY2, consent and all file operations.
This adapter only supplies Bluetooth streams and public discovery records.
"""
import asyncio
import contextlib
import json
import socket
import time

from bleak import BleakClient, BleakScanner
from dbus_fast import BusType, DBusError, PropertyAccess, Variant
from dbus_fast.aio import MessageBus
from dbus_fast.service import ServiceInterface, dbus_property, method

from quickshare_packets import (COPRESENCE, FAST_INIT, FAST_INIT_DATA, RFCOMM,
                               build_header, build_medium, mac_address, parse_header,
                               parse_medium, sdp_channel, sdp_request, sdp_response, slot_uuid)

ROOT = "/org/nekodrop/quickshare"
GATT_SERVICE = "org.bluez.GattService1"
GATT_CHAR = "org.bluez.GattCharacteristic1"
ADV = "org.bluez.LEAdvertisement1"


async def pump(reader, writer, sock):
    """Drain both halves; a normal EOF must not discard a final buffered frame."""
    loop = asyncio.get_running_loop()

    async def to_socket():
        while data := await reader.read(65536):
            await loop.sock_sendall(sock, data)
        with contextlib.suppress(OSError):
            sock.shutdown(socket.SHUT_WR)

    async def to_tcp():
        while data := await loop.sock_recv(sock, 65536):
            writer.write(data)
            await writer.drain()
        if writer.can_write_eof():
            writer.write_eof()

    tasks = [asyncio.create_task(to_socket()), asyncio.create_task(to_tcp())]
    try:
        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
        # Nearby finishes over the same channel; bound a peer that never closes.
        if pending:
            await asyncio.wait_for(asyncio.gather(*pending), 10)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def dial_rfcomm(mac):
    """Resolve the advertised UUID using SDP, rather than guessing channel 1."""
    mac = mac_address(mac)
    loop = asyncio.get_running_loop()
    with socket.socket(socket.AF_BLUETOOTH, socket.SOCK_SEQPACKET, socket.BTPROTO_L2CAP) as query:
        query.setblocking(False)
        await loop.sock_connect(query, (mac, 1))
        continuation, attributes = b"", bytearray()
        for transaction in range(1, 33):
            await loop.sock_sendall(query, sdp_request(transaction, continuation))
            part, continuation = sdp_response(await loop.sock_recv(query, 65535), transaction)
            attributes.extend(part)
            if len(attributes) > 65535:
                raise ValueError("SDP attribute limit exceeded")
            if not continuation:
                break
        else:
            raise ValueError("SDP continuation limit exceeded")
        channel = sdp_channel(bytes(attributes))
    stream = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_STREAM, socket.BTPROTO_RFCOMM)
    try:
        stream.setblocking(False)
        # Application-level UKEY2 authenticates the PIN; do not force OS pairing.
        stream.setsockopt(274, 4, bytes([1, 0]))  # SOL_BLUETOOTH / BT_SECURITY_LOW
        await loop.sock_connect(stream, (mac, channel))
        return stream
    except BaseException:
        stream.close()
        raise


class Service(ServiceInterface):
    path = ROOT + "/service0"

    def __init__(self):
        super().__init__(GATT_SERVICE)

    @dbus_property(access=PropertyAccess.READ)
    def UUID(self) -> "s":
        return COPRESENCE

    @dbus_property(access=PropertyAccess.READ)
    def Primary(self) -> "b":
        return True

    def properties(self):
        return {"UUID": Variant("s", COPRESENCE), "Primary": Variant("b", True)}


class Slot(ServiceInterface):
    path = Service.path + "/slot0"

    def __init__(self, value):
        super().__init__(GATT_CHAR)
        self.value = value

    @dbus_property(access=PropertyAccess.READ)
    def UUID(self) -> "s":
        return slot_uuid(0)

    @dbus_property(access=PropertyAccess.READ)
    def Service(self) -> "o":
        return Service.path

    @dbus_property(access=PropertyAccess.READ)
    def Flags(self) -> "as":
        return ["read"]

    @method()
    def ReadValue(self, options: "a{sv}") -> "ay":
        offset = options.get("offset", Variant("q", 0)).value
        if offset > len(self.value):
            raise DBusError("org.bluez.Error.InvalidOffset", "Invalid slot offset")
        return self.value[offset:]

    def properties(self):
        return {"UUID": Variant("s", slot_uuid(0)), "Service": Variant("o", Service.path),
                "Flags": Variant("as", ["read"])}


class Application(ServiceInterface):
    def __init__(self, slot):
        super().__init__("org.freedesktop.DBus.ObjectManager")
        self.slot = slot

    @method()
    def GetManagedObjects(self) -> "a{oa{sa{sv}}}":
        return {Service.path: {GATT_SERVICE: Service().properties()},
                Slot.path: {GATT_CHAR: self.slot.properties()}}


class Advertisement(ServiceInterface):
    def __init__(self, path, uuid, data, connectable):
        super().__init__(ADV)
        self.path, self.uuid, self.data, self.connectable = path, uuid, data, connectable

    @dbus_property(access=PropertyAccess.READ)
    def Type(self) -> "s":
        return "peripheral" if self.connectable else "broadcast"

    @dbus_property(access=PropertyAccess.READ)
    def ServiceData(self) -> "a{sv}":
        return {self.uuid: Variant("ay", self.data)}

    @dbus_property(access=PropertyAccess.READ)
    def Duration(self) -> "q":
        return 2

    @method()
    def Release(self):
        pass


class Profile(ServiceInterface):
    path = ROOT + "/profile"

    def __init__(self, owner):
        super().__init__("org.bluez.Profile1")
        self.owner = owner

    @method()
    def Release(self):
        self.owner.registered_profile = False

    @method()
    def NewConnection(self, device: "o", fd: "h", properties: "a{sv}"):
        stream = socket.socket(fileno=fd)
        try:
            mac = mac_address(device.rsplit("/dev_", 1)[-1].replace("_", ":"))
            if not self.owner.accepting or len(self.owner.streams) >= 8:
                raise DBusError("org.bluez.Error.Rejected", "Quick Share is unavailable or busy")
            stream.setblocking(False)
            self.owner.streams[stream] = device
            self.owner.spawn(self.owner.incoming(stream, mac))
        except BaseException:
            stream.close()
            raise

    @method()
    def RequestDisconnection(self, device: "o"):
        for stream, path in list(self.owner.streams.items()):
            if path == device:
                with contextlib.suppress(OSError):
                    stream.shutdown(socket.SHUT_RDWR)
                stream.close()


class Bluetooth:
    def __init__(self, name, log, on_peer, on_nudge, *, dial=dial_rfcomm):
        self.name, self.log, self.on_peer, self.on_nudge = name, log, on_peer, on_nudge
        self.dial = dial
        self.endpoint, self.rx_port, self.proxy_port = b"", 0, 0
        self.bus, self.adapter, self.proxy, self.manager = None, None, None, None
        self.profile, self.application, self.scanner = Profile(self), None, None
        self.registered_profile = self.registered_app = False
        self.advertisements, self.streams, self.tasks = {}, {}, set()
        self.inflight, self.cooldown = set(), {}
        self.gatt_slots = asyncio.Semaphore(2)
        self.looking = self.accepting = self.closed = False
        self.last_error = ""

    def spawn(self, coroutine):
        task = asyncio.create_task(coroutine)
        self.tasks.add(task)
        def finished(task):
            self.tasks.discard(task)
            if not task.cancelled() and task.exception():
                self.log("Quick Share Bluetooth: " + str(task.exception()))
        task.add_done_callback(finished)
        return task

    async def start(self):
        self.server = await asyncio.start_server(self.outgoing, "127.0.0.1", 0, limit=256)
        self.proxy_port = self.server.sockets[0].getsockname()[1]

    async def setup(self):
        if self.bus is not None:
            return
        bus = await MessageBus(bus_type=BusType.SYSTEM, negotiate_unix_fd=True).connect()
        try:
            info = await bus.introspect("org.bluez", "/")
            objects = await bus.get_proxy_object("org.bluez", "/", info).get_interface(
                "org.freedesktop.DBus.ObjectManager").call_get_managed_objects()
            for path, interfaces in objects.items():
                adapter = interfaces.get("org.bluez.Adapter1", {})
                if adapter.get("Powered", Variant("b", False)).value:
                    self.adapter = path
                    self.mac = mac_address(adapter["Address"].value)
                    break
            else:
                raise RuntimeError("No powered Bluetooth adapter")
            info = await bus.introspect("org.bluez", self.adapter)
            self.proxy = bus.get_proxy_object("org.bluez", self.adapter, info)
            info = await bus.introspect("org.bluez", "/org/bluez")
            self.manager = bus.get_proxy_object("org.bluez", "/org/bluez", info).get_interface("org.bluez.ProfileManager1")
            bus.export(Profile.path, self.profile)
            self.bus = bus
        except BaseException:
            bus.disconnect()
            raise

    async def advertise(self, key, uuid, data, connectable):
        if key in self.advertisements:
            return
        advert = Advertisement(ROOT + "/" + key, uuid, data, connectable)
        self.bus.export(advert.path, advert)
        try:
            await self.proxy.get_interface("org.bluez.LEAdvertisingManager1").call_register_advertisement(advert.path, {})
            self.advertisements[key] = advert
        except BaseException:
            self.bus.unexport(advert.path)
            raise

    async def unadvertise(self, key):
        advert = self.advertisements.pop(key, None)
        if advert is not None:
            try:
                await asyncio.wait_for(self.proxy.get_interface("org.bluez.LEAdvertisingManager1").call_unregister_advertisement(advert.path), 2)
            except (Exception, asyncio.CancelledError):
                pass
            self.bus.unexport(advert.path)

    async def sync(self, endpoint, rx_port, looking, yielded=False):
        self.endpoint, self.rx_port = endpoint, rx_port
        self.accepting = len(endpoint) == 4 and rx_port > 0 and not self.closed
        self.looking = self.accepting and looking and not yielded
        if not self.accepting:
            return
        try:
            async with asyncio.timeout(10):
                await self.setup()
                if not self.registered_profile:
                    await self.manager.call_register_profile(Profile.path, RFCOMM, {
                        "Name": Variant("s", "NearbySharing"), "Role": Variant("s", "server"),
                        "Channel": Variant("q", 0), "RequireAuthentication": Variant("b", False),
                        "RequireAuthorization": Variant("b", False), "AutoConnect": Variant("b", False)})
                    self.registered_profile = True
                    self.log("Quick Share RFCOMM registered (" + self.mac + ")")
                if yielded:
                    await self.unadvertise("nearby")
                else:
                    if not self.registered_app:
                        medium = build_medium(endpoint, self.name, self.mac)
                        slot = Slot(medium)
                        self.application = Application(slot)
                        self.bus.export(ROOT, self.application)
                        self.bus.export(Service.path, Service())
                        self.bus.export(Slot.path, slot)
                        try:
                            await self.proxy.get_interface("org.bluez.GattManager1").call_register_application(ROOT, {})
                        except BaseException:
                            for path in (Slot.path, Service.path, ROOT):
                                self.bus.unexport(path)
                            raise
                        self.registered_app = True
                        self.header = build_header(medium)
                    await self.advertise("nearby", COPRESENCE, self.header, True)
                if self.looking and self.scanner is None:
                    scanner = BleakScanner(self.found, adapter=self.adapter.rsplit("/", 1)[-1])
                    try:
                        await scanner.start()
                    except BaseException:
                        with contextlib.suppress(Exception):
                            await scanner.stop()
                        raise
                    self.scanner = scanner
                elif not self.looking and self.scanner is not None:
                    await self.scanner.stop()
                    self.scanner = None
                if not self.looking:
                    await self.unadvertise("fastinit")
                else:
                    # Controllers with one advertising instance still retain the
                    # connectable GATT advertisement when Fast Initiation fails.
                    try:
                        await self.advertise("fastinit", FAST_INIT, FAST_INIT_DATA, False)
                    except Exception as error:
                        self.error("Fast Initiation unavailable: " + str(error))
        except Exception as error:
            self.error(str(error))
            if self.bus is not None and not self.bus.connected:
                await self.reset()

    def error(self, message):
        if message != self.last_error:
            self.last_error = message
            self.log("Quick Share Bluetooth: " + message)

    def report(self, raw):
        peer = parse_medium(raw)
        if (peer and self.looking and peer.name and peer.name != "(unnamed device)" and peer.mac
                and peer.endpoint != self.endpoint and peer.mac != self.mac):
            self.on_peer(peer)

    def found(self, device, advertisement):
        if not self.looking:
            return
        data = advertisement.service_data
        if data.get(FAST_INIT, b"").startswith(FAST_INIT_DATA[:3]):
            self.on_nudge()
        raw = data.get(COPRESENCE, b"")
        if parse_medium(raw) is not None:
            self.report(raw)
            return
        header = parse_header(raw)
        if header is None:
            return
        slots, digest = header
        key = (device.address, digest)
        if len(self.inflight) >= 4 or key in self.inflight or self.cooldown.get(key, 0) > time.monotonic():
            return
        self.inflight.add(key)
        self.spawn(self.fetch_slots(device, slots, key))

    async def fetch_slots(self, device, slots, key):
        success = False
        try:
            async with asyncio.timeout(8), self.gatt_slots:
                if not self.looking:
                    return
                async with BleakClient(device, timeout=5, pair=False) as client:
                    for index in range(slots):
                        if not self.looking:
                            break
                        characteristic = client.services.get_characteristic(slot_uuid(index))
                        if characteristic is not None and "read" in characteristic.properties:
                            self.report(bytes(await client.read_gatt_char(characteristic)))
                            success = True
        except Exception:
            pass  # Nearby advertisements may be stale or out of range.
        finally:
            self.inflight.discard(key)
            if len(self.cooldown) >= 256:
                self.cooldown = {k: until for k, until in self.cooldown.items() if until > time.monotonic()}
                if len(self.cooldown) >= 256:
                    self.cooldown.clear()
            self.cooldown[key] = time.monotonic() + (15 if success else 30)

    async def incoming(self, stream, mac):
        writer = None
        try:
            reader, writer = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", self.rx_port), 3)
            writer.write((json.dumps({"bt_mac": mac}) + "\n").encode())
            await writer.drain()
            await pump(reader, writer, stream)
        except (OSError, TimeoutError, ValueError):
            pass
        finally:
            self.streams.pop(stream, None)
            stream.close()
            if writer is not None:
                writer.close()
                with contextlib.suppress(OSError):
                    await writer.wait_closed()

    async def outgoing(self, reader, writer):
        stream = None
        task = asyncio.current_task()
        self.tasks.add(task)
        try:
            async with asyncio.timeout(12):
                command = (await reader.readline()).decode("ascii").strip()
                if not command.startswith("CONNECT ") or len(command) > 128 or not self.accepting or len(self.streams) >= 8:
                    raise ValueError("Invalid RFCOMM proxy request")
                mac = mac_address(command[8:])
                dialing = asyncio.create_task(self.dial(mac))
                closing = asyncio.create_task(reader.read(1))
                try:
                    done, _ = await asyncio.wait([dialing, closing], return_when=asyncio.FIRST_COMPLETED)
                    if closing in done:
                        # Parent cancelled or sent data before OK: close a late
                        # connection as well, without leaving an orphan socket.
                        return
                    stream = dialing.result()
                finally:
                    dialing.cancel()
                    closing.cancel()
                    await asyncio.gather(dialing, closing, return_exceptions=True)
                    if stream is None and not dialing.cancelled() and dialing.exception() is None:
                        dialing.result().close()
                self.streams[stream] = "outgoing: " + mac
                writer.write(b"OK\n")
                await writer.drain()
            await pump(reader, writer, stream)
        except (OSError, ValueError, TimeoutError) as error:
            self.log("Quick Share RFCOMM dial: " + str(error))
            with contextlib.suppress(OSError):
                writer.write(b"ERR rfcomm_dial\n")
                await writer.drain()
        finally:
            if stream is not None:
                self.streams.pop(stream, None)
                stream.close()
            writer.close()
            with contextlib.suppress(OSError):
                await writer.wait_closed()
            self.tasks.discard(task)

    async def reset(self):
        if self.scanner is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self.scanner.stop(), 2)
            self.scanner = None
        if self.bus is not None:
            for key in list(self.advertisements):
                await self.unadvertise(key)
            if self.registered_app:
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(self.proxy.get_interface("org.bluez.GattManager1").call_unregister_application(ROOT), 2)
            if self.registered_profile:
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(self.manager.call_unregister_profile(Profile.path), 2)
            self.bus.disconnect()
            self.bus = None
        self.registered_app = self.registered_profile = False

    async def close(self):
        self.closed, self.accepting, self.looking = True, False, False
        self.server.close()
        await self.server.wait_closed()
        for stream in list(self.streams):
            with contextlib.suppress(OSError):
                stream.shutdown(socket.SHUT_RDWR)
            stream.close()
        for task in list(self.tasks):
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        await self.reset()
