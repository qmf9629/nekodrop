# SPDX-License-Identifier: GPL-2.0-only
"""Reference-counted Apple BLE wake advertisement through BlueZ."""
import asyncio
import os
import re
import secrets
import threading
import time

from dbus_fast import BusType, PropertyAccess, Variant
from dbus_fast.aio import MessageBus
from dbus_fast.service import ServiceInterface, dbus_property, method


def payload():
    known = os.environ.get("NEKODROP_BLE_HASHES", "")
    hashes = bytes.fromhex(known) if re.fullmatch(r"[0-9a-fA-F]{16}", known) else secrets.token_bytes(8)
    return b"\x05\x12" + bytes(8) + b"\x01" + hashes + b"\x00"


class AppleAdvertisement(ServiceInterface):
    def __init__(self):
        super().__init__("org.bluez.LEAdvertisement1")
        self.payload = payload()

    @dbus_property(access=PropertyAccess.READ)
    def Type(self) -> "s":
        return "broadcast"

    @dbus_property(access=PropertyAccess.READ)
    def ManufacturerData(self) -> "a{qv}":
        return {0x004C: Variant("ay", self.payload)}

    @method()
    def Release(self):
        pass


class Beacon:
    _lock = threading.Lock()
    _owner = None
    _refs = 0

    def __init__(self, script=None, standby_pulse=0, role="looking"):
        self.on, self.said = False, ""
        self.ready = threading.Event()
        self.loop = None
        self.stop = None
        self.pulse = None
        self.thread = None
        self.last_pulse = 0
        self.entered = False

    def __enter__(self):
        with Beacon._lock:
            if Beacon._owner is None:
                Beacon._owner = self
                self.thread = threading.Thread(target=self.run, daemon=True)
                self.thread.start()
            owner = Beacon._owner
            Beacon._refs += 1
            self.entered = True
        owner.ready.wait(6)
        self.on = owner.on
        self.said = owner.said if owner.ready.is_set() else "BlueZ advertisement timed out"
        return self

    def run(self):
        try:
            asyncio.run(self.serve())
        except Exception as error:
            self.said = f"{type(error).__name__}: {error}"
            self.on = False
            self.ready.set()

    async def serve(self):
        self.loop = asyncio.get_running_loop()
        self.stop = asyncio.Event()
        self.pulse = asyncio.Event()
        bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
        try:
            info = await bus.introspect("org.bluez", "/")
            root = bus.get_proxy_object("org.bluez", "/", info)
            objects = await root.get_interface("org.freedesktop.DBus.ObjectManager").call_get_managed_objects()
            adapter = next((p for p, interfaces in objects.items()
                            if "org.bluez.LEAdvertisingManager1" in interfaces
                            and interfaces.get("org.bluez.Adapter1", {}).get("Powered", Variant("b", False)).value), None)
            if adapter is None:
                raise RuntimeError("No powered Bluetooth adapter with BLE advertising support")
            info = await bus.introspect("org.bluez", adapter)
            manager = bus.get_proxy_object("org.bluez", adapter, info).get_interface("org.bluez.LEAdvertisingManager1")
            path = "/org/nekodrop/airdrop/advertisement"
            advert = AppleAdvertisement()
            bus.export(path, advert)
            await manager.call_register_advertisement(path, {})
            self.on = True
            self.ready.set()
            while not self.stop.is_set():
                stop_wait = asyncio.create_task(self.stop.wait())
                pulse_wait = asyncio.create_task(self.pulse.wait())
                await asyncio.wait((stop_wait, pulse_wait), return_when=asyncio.FIRST_COMPLETED)
                for task in (stop_wait, pulse_wait):
                    task.cancel()
                await asyncio.gather(stop_wait, pulse_wait, return_exceptions=True)
                await manager.call_unregister_advertisement(path)
                self.on = False
                if self.stop.is_set():
                    break
                self.pulse.clear()
                try:
                    await asyncio.wait_for(self.stop.wait(), 2.5)
                    break
                except asyncio.TimeoutError:
                    pass
                advert.payload = payload()
                await manager.call_register_advertisement(path, {})
                self.on = True
        finally:
            self.on = False
            bus.disconnect()

    def repulse(self):
        with Beacon._lock:
            owner = Beacon._owner
            if owner is None or not owner.on or time.monotonic() - owner.last_pulse < 3:
                return False
            owner.last_pulse = time.monotonic()
            if owner.loop is not None and owner.pulse is not None and not owner.loop.is_closed():
                owner.loop.call_soon_threadsafe(owner.pulse.set)
            return True

    def __exit__(self, *_):
        close = None
        with Beacon._lock:
            if self.entered:
                self.entered = False
                Beacon._refs -= 1
                if Beacon._refs == 0:
                    close = Beacon._owner
                    Beacon._owner = None
        if close is not None:
            if close.loop is not None and close.stop is not None and not close.loop.is_closed():
                close.loop.call_soon_threadsafe(close.stop.set)
            if close.thread is not None:
                close.thread.join(3)
