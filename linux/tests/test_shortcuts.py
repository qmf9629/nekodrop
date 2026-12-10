# SPDX-License-Identifier: GPL-2.0-only
"""Portal protocol tests on a private D-Bus, without granting real shortcuts."""
import asyncio
from pathlib import Path
import shutil
import subprocess
import sys
import unittest

from dbus_fast import Message, MessageType, Variant
from dbus_fast.aio import MessageBus

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "frontend"))
from shortcut_worker import APP_ID, DEST, INTERFACE, PATH, PortalShortcuts, trigger


class ShortcutPortal(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        if not shutil.which("dbus-daemon"):
            self.skipTest("Private D-Bus requires dbus-daemon")
        self.daemon = subprocess.Popen(["dbus-daemon", "--session", "--nofork", "--print-address=1"],
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.address = await asyncio.to_thread(self.daemon.stdout.readline)
        self.server = await MessageBus(bus_address=self.address.strip()).connect()
        await self.server.request_name(DEST)
        self.calls, self.labels, self.activations = [], [], []
        self.session = PATH + "/session/test/s1"
        self.denied = False

        def respond(message):
            if message.message_type != MessageType.METHOD_CALL:
                return
            self.calls.append(message)
            if message.member == "Register":
                self.assertEqual(message.body[0], APP_ID)
                self.server.send(Message.new_method_return(message))
            elif message.member == "Close":
                self.server.send(Message.new_method_return(message))
            elif message.member in ("CreateSession", "BindShortcuts"):
                token = message.body[-1]["handle_token"].value
                sender = message.sender.removeprefix(":").replace(".", "_")
                path = PATH + "/request/" + sender + "/" + token
                results = {"session_handle": Variant("s", self.session)} if message.member == "CreateSession" else {
                    "shortcuts": Variant("a(sa{sv})", [["show-window", {"trigger_description": Variant("s", "Ctrl+Alt+N")}]] )}
                if message.member == "BindShortcuts":
                    self.assertEqual(message.signature, "oa(sa{sv})sa{sv}")
                    self.assertEqual(message.body[1][0][1]["preferred_trigger"].value, "CTRL+ALT+N")
                # Deliberately emit Response before the method reply.
                self.server.send(Message.new_signal(path, "org.freedesktop.portal.Request", "Response", "ua{sv}",
                                                     [1 if self.denied else 0, results]))
                self.server.send(Message.new_method_return(message, "o", [path]))
            else:
                return
            return True
        self.server.add_message_handler(respond)
        self.client = PortalShortcuts(self.activations.append, self.labels.append, bus_address=self.address.strip())

    async def asyncTearDown(self):
        if hasattr(self, "client"):
            await self.client.close()
        if hasattr(self, "server"):
            self.server.disconnect()
        if hasattr(self, "daemon"):
            self.daemon.terminate()
            await asyncio.to_thread(self.daemon.wait, 3)
            self.daemon.stdout.close()
            self.daemon.stderr.close()

    async def test_binding_race_activation_and_session_cleanup(self):
        await asyncio.wait_for(self.client.start("Ctrl+Alt+N", "Open nekodrop"), 5)
        self.assertEqual(self.labels, ["Ctrl+Alt+N"])
        self.server.send(Message.new_signal(PATH, INTERFACE, "Activated", "osta{sv}",
            [self.session, "show-window", 1, {"activation_token": Variant("s", "test-activation")}]))
        for _ in range(20):
            if self.activations:
                break
            await asyncio.sleep(.01)
        self.assertEqual(self.activations, ["test-activation"])
        await self.client.close()
        self.assertEqual(self.calls[-1].member, "Close")
        self.assertEqual(self.calls[-1].path, self.session)
        self.assertEqual(self.client.pending, {})

    async def test_denial_does_not_register_or_activate_a_shortcut(self):
        self.denied = True
        with self.assertRaisesRegex(RuntimeError, "denied"):
            await asyncio.wait_for(self.client.start("Ctrl+Alt+N", "Open nekodrop"), 5)
        self.assertFalse(any(c.member == "BindShortcuts" for c in self.calls))
        self.assertEqual(self.activations, [])


class ShortcutSyntax(unittest.TestCase):
    def test_portal_accelerators(self):
        self.assertEqual(trigger("Ctrl+Alt+N"), "CTRL+ALT+N")
        self.assertEqual(trigger("Meta+F12"), "LOGO+F12")
        for value in ("N", "Ctrl+", "Ctrl+Ctrl+Command", "Ctrl+mouse", "Ctrl+F99"):
            with self.assertRaises(ValueError):
                trigger(value)


if __name__ == "__main__":
    unittest.main()
