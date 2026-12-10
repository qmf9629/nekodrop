#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""GlobalShortcuts portal client; the compositor owns shortcut permission/UI."""
import argparse
import asyncio
import contextlib
import json
import re
import signal
import sys
import uuid

from dbus_fast import BusType, Message, MessageType, Variant
from dbus_fast.aio import MessageBus

DEST = "org.freedesktop.portal.Desktop"
PATH = "/org/freedesktop/portal/desktop"
INTERFACE = "org.freedesktop.portal.GlobalShortcuts"
APP_ID = "io.github.qmf9629.nekodrop"


def trigger(value):
    parts = value.upper().split("+")
    modifiers = {"CTRL": "CTRL", "CONTROL": "CTRL", "ALT": "ALT", "SHIFT": "SHIFT", "META": "LOGO", "SUPER": "LOGO"}
    if len(parts) < 2 or len(parts) > 5 or any(p not in modifiers for p in parts[:-1]):
        raise ValueError("Use a key with Ctrl, Alt, Shift or Meta")
    if not re.fullmatch(r"[A-Z0-9]|F([1-9]|[12][0-9]|3[0-5])|SPACE|RETURN|TAB|ESCAPE", parts[-1]):
        raise ValueError("Unsupported shortcut key")
    mods = list(dict.fromkeys(modifiers[p] for p in parts[:-1]))
    return "+".join([*mods, parts[-1]])


class PortalShortcuts:
    def __init__(self, activated, status, *, bus_address=None):
        self.activated, self.status, self.bus_address = activated, status, bus_address
        self.bus, self.session = None, None
        self.pending = {}
        self.closed = asyncio.Event()
        self.early = {}

    async def call(self, member, signature="", body=None, *, interface=INTERFACE, path=PATH):
        reply = await self.bus.call(Message(destination=DEST, path=path, interface=interface,
                                             member=member, signature=signature, body=body or []))
        if reply.message_type == MessageType.ERROR:
            raise RuntimeError(reply.error_name or "Portal call failed")
        return reply.body

    def received(self, message):
        if message.message_type != MessageType.SIGNAL or message.sender != self.owner:
            return
        if message.interface == "org.freedesktop.portal.Request" and message.member == "Response":
            future = self.pending.get(message.path)
            if future is not None and not future.done():
                future.set_result(message.body)
            elif len(self.early) < 16:
                self.early[message.path] = message.body
        elif message.interface == INTERFACE and message.member == "Activated":
            session, action, _, options = message.body
            if session == self.session and action == "show-window":
                self.activated(options.get("activation_token", Variant("s", "")).value)
        elif (message.interface == "org.freedesktop.portal.Session" and message.member == "Closed"
              and message.path == self.session):
            self.closed.set()

    async def request(self, member, signature, body, options=None):
        token = "nekodrop_" + uuid.uuid4().hex
        sender = self.bus.unique_name.removeprefix(":").replace(".", "_")
        expected = PATH + "/request/" + sender + "/" + token
        options = dict(options or {}, handle_token=Variant("s", token))
        future = asyncio.get_running_loop().create_future()
        self.pending[expected] = future
        actual = expected
        completed = False
        try:
            actual = (await self.call(member, signature + "a{sv}", [*body, options]))[0]
            self.pending[actual] = future
            if actual in self.early and not future.done():
                future.set_result(self.early.pop(actual))
            response, results = await asyncio.wait_for(future, 180)
            completed = True
            if response != 0:
                raise RuntimeError("Shortcut permission was cancelled or denied")
            return {key: value.value for key, value in results.items()}
        finally:
            self.pending.pop(expected, None)
            self.pending.pop(actual, None)
            if not completed:
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(self.call("Close", interface="org.freedesktop.portal.Request", path=actual), 2)

    async def start(self, keys, description):
        keys = trigger(keys)
        self.bus = await MessageBus(bus_address=self.bus_address, bus_type=BusType.SESSION).connect()
        # Register this helper's connection before its first portal method. The
        # app is unsandboxed and has a matching installed desktop entry.
        try:
            await self.call("Register", "sa{sv}", [APP_ID, {}], interface="org.freedesktop.host.portal.Registry")
        except RuntimeError:
            pass  # Older portals do not provide the host Registry interface.
        owner = await self.bus.call(Message(destination="org.freedesktop.DBus", path="/org/freedesktop/DBus",
                                             interface="org.freedesktop.DBus", member="GetNameOwner", signature="s", body=[DEST]))
        if owner.message_type == MessageType.ERROR:
            raise RuntimeError("GlobalShortcuts portal is unavailable")
        self.owner = owner.body[0]
        rule = "type='signal',sender='" + DEST + "'"
        await self.bus.call(Message(destination="org.freedesktop.DBus", path="/org/freedesktop/DBus",
                                    interface="org.freedesktop.DBus", member="AddMatch", signature="s", body=[rule]))
        self.bus.add_message_handler(self.received)
        result = await self.request("CreateSession", "", [], {
            "session_handle_token": Variant("s", "nekodrop_" + uuid.uuid4().hex)})
        self.session = result.get("session_handle")
        if not isinstance(self.session, str) or not self.session.startswith(PATH + "/session/"):
            raise RuntimeError("Invalid global shortcut session")
        result = await self.request("BindShortcuts", "oa(sa{sv})s", [self.session, [
            ["show-window", {"description": Variant("s", description), "preferred_trigger": Variant("s", keys)}]], ""])
        bound = result.get("shortcuts", [])
        if not any(item[0] == "show-window" for item in bound):
            raise RuntimeError("Global shortcut was not assigned")
        label = next((item[1].get("trigger_description", Variant("s", keys)).value for item in bound if item[0] == "show-window"), keys)
        self.status(label)

    async def close(self):
        if self.bus is not None:
            if self.session:
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(self.call("Close", interface="org.freedesktop.portal.Session", path=self.session), 2)
            self.bus.disconnect()
            self.bus = None


async def run(args):
    def emit(event, **values):
        print(json.dumps(dict(event=event, **values)), flush=True)
    portal = PortalShortcuts(lambda token: emit("activated", activation_token=token), lambda label: emit("ready", trigger=label))
    stopped = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stopped.set)
    reader = asyncio.StreamReader()
    transport, _ = await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), sys.stdin)
    async def commands():
        while line := await reader.readline():
            try:
                if json.loads(line).get("do") != "quit":
                    continue
            except (ValueError, AttributeError):
                continue
            break
        stopped.set()
    command_task = asyncio.create_task(commands())
    startup = asyncio.create_task(portal.start(args.trigger, args.description))
    stop = asyncio.create_task(stopped.wait())
    closed = asyncio.create_task(portal.closed.wait())
    try:
        done, _ = await asyncio.wait([startup, stop], return_when=asyncio.FIRST_COMPLETED)
        if startup in done:
            startup.result()
            await asyncio.wait([stop, closed], return_when=asyncio.FIRST_COMPLETED)
    except Exception as error:
        emit("error", detail=str(error))
    finally:
        startup.cancel()
        stop.cancel()
        closed.cancel()
        command_task.cancel()
        await asyncio.gather(startup, stop, closed, command_task, return_exceptions=True)
        await portal.close()
        transport.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trigger", default="Ctrl+Alt+N")
    parser.add_argument("--description", default="Open nekodrop")
    asyncio.run(run(parser.parse_args()))
