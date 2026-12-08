# SPDX-License-Identifier: GPL-2.0-only
"""BlueZ GATT/scanning RPC for the shared MTA engine. No root or Windows APIs.

All protocol cryptography and file transfer remain in app/client/MtaEngine.cs.
This process only translates Bluetooth operations to BlueZ D-Bus and Bleak.
"""
import asyncio
import base64
import json
import secrets
import sys

from bleak import BleakClient, BleakScanner
from dbus_fast import BusType, DBusError, Message, MessageType, PropertyAccess, Variant
from dbus_fast.aio import MessageBus
from dbus_fast.service import ServiceInterface, dbus_property, method

ROOT = "/org/nekodrop/mta"
SERVICE = "org.bluez.GattService1"
CHARACTERISTIC = "org.bluez.GattCharacteristic1"
ADVERTISEMENT = "org.bluez.LEAdvertisement1"
MTA_DISCOVERY_UUID = "00008881-0000-1000-8000-00805f9b34fb"


def mta_local_name(name, identifier):
    # OShare's 8881 scanner consumes six ID characters and one device-type
    # character before the display name; a plain name shorter than eight
    # characters is discarded (upstream nekodrop issue #389). B denotes a PC.
    # Leave the complete name within the 31-byte legacy scan-response packet:
    # two AD bytes + seven ASCII header bytes + up to 22 UTF-8 display bytes.
    display = "".join(c for c in (name or "") if c.isprintable()).strip() or "nekodrop"
    display = display.encode("utf-8")[:22].decode("utf-8", errors="ignore")
    return identifier + "B" + display


def emit(**data):
    print(json.dumps(data, ensure_ascii=False), flush=True)


class Service(ServiceInterface):
    def __init__(self, uuid):
        super().__init__(SERVICE)
        self.uuid = uuid
        self.path = ROOT + "/service_" + uuid.replace("-", "")
        self.chars = []

    @dbus_property(access=PropertyAccess.READ)
    def UUID(self) -> "s":
        return self.uuid

    @dbus_property(access=PropertyAccess.READ)
    def Primary(self) -> "b":
        return True

    @dbus_property(access=PropertyAccess.READ)
    def Includes(self) -> "ao":
        return []

    def properties(self):
        return {"UUID": Variant("s", self.uuid), "Primary": Variant("b", True), "Includes": Variant("ao", [])}


class Characteristic(ServiceInterface):
    def __init__(self, owner, service, uuid, flags):
        super().__init__(CHARACTERISTIC)
        self.owner, self.service, self.uuid, self.flags = owner, service, uuid, flags
        self.path = service.path + "/char_" + uuid.replace("-", "")
        self.value = b""
        self.notifying = False

    @dbus_property(access=PropertyAccess.READ)
    def UUID(self) -> "s":
        return self.uuid

    @dbus_property(access=PropertyAccess.READ)
    def Service(self) -> "o":
        return self.service.path

    @dbus_property(access=PropertyAccess.READ)
    def Flags(self) -> "as":
        return self.flags

    @dbus_property(access=PropertyAccess.READ)
    def Value(self) -> "ay":
        return self.value

    @dbus_property(access=PropertyAccess.READ)
    def Notifying(self) -> "b":
        return self.notifying

    @method()
    async def ReadValue(self, options: "a{sv}") -> "ay":
        reply = await self.owner.request("read", self.uuid, offset=options.get("offset", Variant("q", 0)).value)
        if reply.get("error"):
            raise DBusError("org.bluez.Error.InvalidOffset", "Invalid read offset")
        return base64.b64decode(reply.get("value", ""), validate=True)

    @method()
    async def WriteValue(self, value: "ay", options: "a{sv}"):
        await self.owner.request("write", self.uuid, value=base64.b64encode(value).decode(),
                                 response=options.get("type", Variant("s", "request")).value != "command")

    @method()
    def StartNotify(self):
        self.notifying = True
        self.emit_properties_changed({"Notifying": True})
        emit(event="subscribed", uuid=self.uuid, on=True)

    @method()
    def StopNotify(self):
        self.notifying = False
        self.emit_properties_changed({"Notifying": False})
        emit(event="subscribed", uuid=self.uuid, on=False)

    def properties(self):
        return {"UUID": Variant("s", self.uuid), "Service": Variant("o", self.service.path),
                "Flags": Variant("as", self.flags), "Value": Variant("ay", self.value),
                "Notifying": Variant("b", self.notifying)}


class Application(ServiceInterface):
    def __init__(self, owner):
        super().__init__("org.freedesktop.DBus.ObjectManager")
        self.owner = owner

    @method()
    def GetManagedObjects(self) -> "a{oa{sa{sv}}}":
        result = {}
        for service in self.owner.services.values():
            result[service.path] = {SERVICE: service.properties()}
            for char in service.chars:
                result[char.path] = {CHARACTERISTIC: char.properties()}
        return result


class Advertisement(ServiceInterface):
    def __init__(self, uuid, discoverable=False, local_name=None, identifier=None):
        super().__init__(ADVERTISEMENT)
        self.uuid = uuid
        self.discoverable = bool(discoverable)
        self.local_name = (mta_local_name(local_name, identifier or secrets.token_hex(3).upper())
                           if uuid == MTA_DISCOVERY_UUID else local_name or "")
        self.path = ROOT + "/advertisement"

    @dbus_property(access=PropertyAccess.READ)
    def Type(self) -> "s":
        return "peripheral"

    @dbus_property(access=PropertyAccess.READ)
    def ServiceUUIDs(self) -> "as":
        return [self.uuid]

    @dbus_property(access=PropertyAccess.READ)
    def Discoverable(self) -> "b":
        return self.discoverable

    @dbus_property(access=PropertyAccess.READ)
    def Includes(self) -> "as":
        # BlueZ rejects an advertisement that provides LocalName and also asks
        # for the local-name include. LocalName already emits the name.
        return []

    @dbus_property(access=PropertyAccess.READ)
    def LocalName(self) -> "s":
        return self.local_name

    @method()
    def Release(self):
        pass


class Worker:
    def __init__(self):
        self.bus = None
        self.adapter = None
        self.interfaces = {}
        self.services, self.clients, self.devices = {}, {}, {}
        self.watchers = set()
        self.active_services = set()
        self.scanner = None
        self.advertisement = None
        # Stable across Bluetooth registration retries, without exposing the MAC
        # or keeping a persistent tracking identifier across application runs.
        self.discovery_id = secrets.token_hex(3).upper()
        self.application = Application(self)
        self.registered = False
        self.requests = {}
        self.sequence = 0
        self.setup_lock = asyncio.Lock()
        self.scan_lock = asyncio.Lock()
        self.gatt_lock = asyncio.Lock()
        self.client_locks = {}
        self.lost = asyncio.Event()
        self.disconnect_task = None

    def changed(self, message):
        if message.message_type != MessageType.SIGNAL:
            return
        body = message.body
        if (message.interface == 'org.freedesktop.DBus' and message.member == 'NameOwnerChanged'
                and len(body) == 3 and body[0] == 'org.bluez' and body[1]):
            self.lost.set()
        elif (message.interface == 'org.freedesktop.DBus.Properties' and message.member == 'PropertiesChanged'
              and message.path == self.adapter and len(body) == 3 and body[0] == 'org.bluez.Adapter1'
              and 'Powered' in body[1] and not body[1]['Powered'].value):
            self.lost.set()
        elif (message.interface == 'org.freedesktop.DBus.ObjectManager' and message.member == 'InterfacesRemoved'
              and len(body) == 2 and body[0] == self.adapter and 'org.bluez.Adapter1' in body[1]):
            self.lost.set()

    async def disconnected(self, bus):
        try:
            await bus.wait_for_disconnect()
        except Exception:
            pass
        self.lost.set()

    async def setup(self):
        async with self.setup_lock:
            if self.bus is not None:
                return
            self.adapter, self.interfaces = None, {}
            bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
            try:
                bus.add_message_handler(self.changed)
                for rule in (
                    "type='signal',sender='org.freedesktop.DBus',interface='org.freedesktop.DBus',member='NameOwnerChanged',arg0='org.bluez'",
                    "type='signal',sender='org.bluez',interface='org.freedesktop.DBus.Properties',member='PropertiesChanged',arg0='org.bluez.Adapter1'",
                    "type='signal',sender='org.bluez',interface='org.freedesktop.DBus.ObjectManager',member='InterfacesRemoved'",
                ):
                    reply = await bus.call(Message(destination='org.freedesktop.DBus', path='/org/freedesktop/DBus',
                                                   interface='org.freedesktop.DBus', member='AddMatch', signature='s', body=[rule]))
                    if reply.message_type == MessageType.ERROR:
                        raise RuntimeError('Could not monitor BlueZ connection changes')
                info = await bus.introspect("org.bluez", "/")
                obj = bus.get_proxy_object("org.bluez", "/", info)
                objects = await obj.get_interface("org.freedesktop.DBus.ObjectManager").call_get_managed_objects()
                for path, interfaces in objects.items():
                    if "org.bluez.Adapter1" in interfaces and interfaces["org.bluez.Adapter1"].get("Powered", Variant("b", False)).value:
                        self.adapter, self.interfaces = path, interfaces
                        break
                if self.adapter is None:
                    raise RuntimeError("No powered Bluetooth adapter; enable Bluetooth in system settings")
                info = await bus.introspect("org.bluez", self.adapter)
                self.proxy = bus.get_proxy_object("org.bluez", self.adapter, info)
                self.bus = bus
                self.disconnect_task = asyncio.create_task(self.disconnected(bus))
            except BaseException:
                bus.disconnect()
                raise

    async def request(self, event, uuid, **fields):
        self.sequence += 1
        key = self.sequence
        future = asyncio.get_running_loop().create_future()
        self.requests[key] = future
        emit(event=event, uuid=uuid, request=key, **fields)
        try:
            return await asyncio.wait_for(future, 20)
        finally:
            self.requests.pop(key, None)

    def found(self, device, adv):
        self.devices[device.address] = device
        emit(event="advertisement", address=device.address, name=adv.local_name or "", rssi=adv.rssi,
             uuids=adv.service_uuids,
             service_data={k: base64.b64encode(v).decode() for k, v in adv.service_data.items()},
             manufacturer_data={str(k): base64.b64encode(v).decode() for k, v in adv.manufacturer_data.items()})

    async def dispatch(self, command):
        op = command["method"]
        if op == "request_response":
            future = self.requests.get(command["request"])
            if future is not None and not future.done():
                future.set_result(command)
            return {}
        await self.setup()
        if op == "adapter":
            props = self.interfaces.get("org.bluez.LEAdvertisingManager1", {})
            return {"available": True, "peripheral": bool(props),
                    "extended": "secondary-channel" in props.get("SupportedIncludes", Variant("as", [])).value}
        if op in ("scan_start", "scan_stop"):
            async with self.scan_lock:
                if op == "scan_start":
                    self.watchers.add(command["watcher"])
                    if self.scanner is None:
                        scanner = BleakScanner(self.found, adapter=self.adapter.rsplit("/", 1)[-1])
                        try:
                            await scanner.start()
                            self.scanner = scanner
                        except BaseException:
                            self.watchers.discard(command["watcher"])
                            raise
                else:
                    self.watchers.discard(command["watcher"])
                    if not self.watchers and self.scanner is not None:
                        await self.scanner.stop()
                        self.scanner = None
            return {}
        if op in ("connect", "disconnect", "services", "read", "write"):
            address = command["address"]
            async with self.client_locks.setdefault(address, asyncio.Lock()):
                if op == "connect":
                    client = self.clients.get(address)
                    if client is None or not client.is_connected:
                        client = BleakClient(self.devices.get(address, address), timeout=20)
                        await client.connect()
                        self.clients[address] = client
                    device = self.devices.get(address)
                    return {"name": device.name or "" if device else ""}
                client = self.clients[address]
                if op == "disconnect":
                    await client.disconnect()
                    self.clients.pop(address, None)
                elif op == "services":
                    return {"services": [{"uuid": s.uuid, "chars": [{"uuid": c.uuid, "properties": ",".join(c.properties)}
                            for c in s.characteristics]} for s in client.services]}
                elif op == "read":
                    return {"value": base64.b64encode(await client.read_gatt_char(command["uuid"])).decode()}
                elif op == "write":
                    await client.write_gatt_char(command["uuid"], base64.b64decode(command["value"], validate=True),
                                                 response=command.get("response", True))
                return {}
        async with self.gatt_lock:
            if op == "create_service":
                if self.registered:
                    raise RuntimeError("Stop the GATT application before replacing its services")
                self.services[command["uuid"]] = Service(command["uuid"])
            elif op == "create_characteristic":
                service = self.services[command["service"]]
                service.chars.append(Characteristic(self, service, command["uuid"], command["flags"]))
            elif op == "advertise":
                if not self.registered:
                    self.bus.export(ROOT, self.application)
                    for service in self.services.values():
                        self.bus.export(service.path, service)
                        for char in service.chars:
                            self.bus.export(char.path, char)
                    try:
                        await self.proxy.get_interface("org.bluez.GattManager1").call_register_application(ROOT, {})
                        self.registered = True
                    except BaseException:
                        self.unexport()
                        raise
                self.active_services.add(command["uuid"])
                if command.get("discoverable") and self.advertisement is None:
                    adv = Advertisement(command["uuid"], command.get("discoverable", False),
                                        command.get("local_name"), self.discovery_id)
                    self.bus.export(adv.path, adv)
                    try:
                        await self.proxy.get_interface("org.bluez.LEAdvertisingManager1").call_register_advertisement(adv.path, {})
                        self.advertisement = adv
                    except BaseException:
                        self.bus.unexport(adv.path)
                        self.active_services.discard(command["uuid"])
                        raise
            elif op == "stop_service":
                self.active_services.discard(command["uuid"])
                if self.advertisement is not None and self.advertisement.uuid == command["uuid"]:
                    try:
                        await self.proxy.get_interface("org.bluez.LEAdvertisingManager1").call_unregister_advertisement(self.advertisement.path)
                    finally:
                        self.bus.unexport(self.advertisement.path)
                        self.advertisement = None
                if not self.active_services and self.registered:
                    try:
                        await self.proxy.get_interface("org.bluez.GattManager1").call_unregister_application(ROOT)
                    finally:
                        self.registered = False
                        self.unexport()
                        self.services.clear()
            elif op == "notify":
                char = next(c for s in self.services.values() for c in s.chars if c.uuid == command["uuid"])
                char.value = base64.b64decode(command["value"], validate=True)
                if char.notifying:
                    char.emit_properties_changed({"Value": char.value})
            else:
                raise ValueError("Unknown BlueZ operation: " + op)
            return {}

    def unexport(self):
        self.bus.unexport(ROOT)
        for service in self.services.values():
            self.bus.unexport(service.path)
            for char in service.chars:
                self.bus.unexport(char.path)

    async def close(self):
        async def cleanup():
            operations = [client.disconnect() for client in self.clients.values()]
            if self.scanner is not None:
                operations.append(self.scanner.stop())
            await asyncio.gather(*operations, return_exceptions=True)
        try:
            await asyncio.wait_for(cleanup(), 2)
        except asyncio.TimeoutError:
            pass
        finally:
            if self.bus is not None:
                self.bus.disconnect()  # BlueZ removes registrations when this connection closes.
            if self.disconnect_task is not None:
                self.disconnect_task.cancel()
                await asyncio.gather(self.disconnect_task, return_exceptions=True)


async def main():
    worker = Worker()
    active = set()
    reader = asyncio.StreamReader(limit=1024 * 1024 + 1)
    transport, _ = await asyncio.get_running_loop().connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), sys.stdin)
    disconnected = asyncio.create_task(worker.lost.wait())
    reading = None

    async def run(command):
        try:
            result = await worker.dispatch(command)
            emit(id=command["id"], **result)
        except Exception as error:
            emit(id=command.get("id"), error=f"{type(error).__name__}: {error}")

    try:
        while True:
            reading = asyncio.create_task(reader.readline())
            done, _ = await asyncio.wait((reading, disconnected), return_when=asyncio.FIRST_COMPLETED)
            if disconnected in done:
                print('BlueZ connection changed; restarting Bluetooth worker', file=sys.stderr, flush=True)
                break
            try:
                line = await reading
                if not line:
                    break
                if len(line) > 1024 * 1024:
                    raise ValueError("Oversized Bluetooth command")
                command = json.loads(line)
                if not isinstance(command, dict) or not isinstance(command.get('method'), str):
                    raise ValueError('Bluetooth command must be an object with a method')
                task = asyncio.create_task(run(command))
                active.add(task)
                task.add_done_callback(active.discard)
            except (ValueError, TypeError) as error:
                emit(error=str(error))
    finally:
        if reading is not None:
            reading.cancel()
        disconnected.cancel()
        await asyncio.gather(*(task for task in (reading, disconnected) if task is not None), return_exceptions=True)
        transport.close()
        for task in list(active):
            task.cancel()
        await asyncio.gather(*active, return_exceptions=True)
        await worker.close()


if __name__ == "__main__":
    asyncio.run(main())
