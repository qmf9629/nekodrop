# SPDX-License-Identifier: GPL-2.0-only
"""Linux integration checks against the real built protocol host and engines."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr
import hashlib
from http.client import HTTPSConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import io
import json
import os
from pathlib import Path
import queue
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from urllib.parse import urlencode
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[2]
DIST = REPO / "dist/nekodrop"


class JsonProcess:
    def __init__(self, command, env):
        self.events, self.errors = queue.Queue(), []
        self.seen = []
        self.process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE, text=True, encoding="utf-8", env=env)
        self.stdout_thread = threading.Thread(target=self.read, daemon=True)
        self.stderr_thread = threading.Thread(target=self.read_errors, daemon=True)
        self.stdout_thread.start()
        self.stderr_thread.start()

    def read(self):
        for line in self.process.stdout:
            try:
                self.events.put(json.loads(line))
            except ValueError:
                self.errors.append(line)

    def read_errors(self):
        for line in self.process.stderr:
            self.errors.append(line)

    def post(self, command):
        self.process.stdin.write(json.dumps(command) + "\n")
        self.process.stdin.flush()

    def until(self, predicate, timeout=15):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                event = self.events.get(timeout=max(0.01, deadline - time.monotonic()))
            except queue.Empty:
                break
            self.seen.append(event)
            if predicate(event):
                return event
        raise AssertionError("Expected event not received; process logs:\n" + "".join(self.errors[-25:]))

    def close(self):
        if self.process.poll() is None:
            self.post({"do": "quit"})
            self.process.stdin.close()
            try:
                self.process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=3)
        self.stdout_thread.join(2)
        self.stderr_thread.join(2)
        for stream in (self.process.stdin, self.process.stdout, self.process.stderr):
            stream.close()


def environment(work):
    env = dict(os.environ, XDG_CONFIG_HOME=str(work / "config"), XDG_DATA_HOME=str(work / "data"), XDG_STATE_HOME=str(work / "state"),
               NEKODROP_RUNTIME=str(DIST / "runtime"), NEKODROP_PYTHON=sys.executable)
    return env


def http(method, path, body=b"", json_body=None):
    connection = HTTPSConnection("127.0.0.1", 53317, timeout=10,
                                             context=ssl._create_unverified_context())
    headers = {}
    if json_body is not None:
        body = json.dumps(json_body).encode()
        headers["Content-Type"] = "application/json"
    try:
        connection.request(method, "/api/localsend/v2/" + path, body, headers)
        response = connection.getresponse()
        payload = response.read()
        return response.status, json.loads(payload) if payload else None
    finally:
        connection.close()


class ProtocolIntegration(unittest.TestCase):
    def setUp(self):
        if not (DIST / "nekodrop-backend").exists():
            self.fail("Build the Linux distribution before running integration tests")
        self.temporary = tempfile.TemporaryDirectory(prefix="nekodrop-integration-")
        self.addCleanup(self.temporary.cleanup)
        self.work = Path(self.temporary.name)
        self.env = environment(self.work)

    def backend(self, settings):
        config = self.work / "config/nekodrop/settings.json"
        config.parent.mkdir(parents=True)
        values = dict(DeviceName="Linux integration", SaveFolder=str(self.work / "received"), AirDropOn=False)
        values.update(settings)
        config.write_text(json.dumps(values))
        process = JsonProcess([str(DIST / "nekodrop-backend")], self.env)
        self.addCleanup(process.close)
        process.until(lambda e: e.get("event") == "ready")
        return process

    def require_localsend_port(self):
        with socket.socket() as probe:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                probe.bind(("0.0.0.0", 53317))
            except OSError:
                self.skipTest("LocalSend port 53317 is already owned by another app")

    def test_localsend_real_https_receive_and_send(self):
        self.require_localsend_port()
        process = self.backend({"LocalSendOn": True, "Ask": True})
        status, info = http("GET", "info")
        self.assertEqual(status, 200)
        self.assertEqual(info["deviceModel"], "Linux")
        payload = os.urandom(1024 * 1024 + 33)
        offer = {"info": {"alias": "sender", "fingerprint": "integration-sender"}, "files": {
            "first": {"fileName": "../报告.txt", "size": len(payload), "fileType": "application/octet-stream",
                      "sha256": hashlib.sha256(payload).hexdigest()}}}
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(http, "POST", "prepare-upload", json_body=offer)
            request = process.until(lambda e: e.get("event") == "asked")
            process.post({"do": "answer", "id": request["id"], "accept": True})
            status, session = pending.result(timeout=10)
        self.assertEqual(status, 200)
        query = urlencode({"sessionId": session["sessionId"], "fileId": "first", "token": session["files"]["first"]})
        status, _ = http("POST", "upload?" + query, payload)
        self.assertEqual(status, 200)
        stored = process.until(lambda e: e.get("event") == "stored")
        self.assertEqual(stored["names"], ["报告.txt"])
        self.assertEqual((self.work / "received/报告.txt").read_bytes(), payload)
        self.assertFalse((self.work / "报告.txt").exists())

        received = []

        class Receiver(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                if self.path.endswith("prepare-upload"):
                    request = json.loads(body)
                    answer = {"sessionId": "outgoing", "files": {key: "token" for key in request["files"]}}
                    output = json.dumps(answer).encode()
                elif "/upload?" in self.path:
                    received.append(body)
                    output = b"{}"
                else:
                    output = b"{}"
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(output)))
                self.end_headers()
                self.wfile.write(output)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Receiver)
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.shutdown)
        http("POST", "register", json_body={"alias": "fixture receiver", "fingerprint": "outgoing-fixture",
             "protocol": "http", "port": server.server_port, "deviceModel": "fixture", "version": "2.1"})
        peer = process.until(lambda e: e.get("event") == "peer" and e.get("id") == "ls:outgoing-fixture")
        outgoing = self.work / "outgoing.bin"
        outgoing.write_bytes(payload)
        process.post({"do": "send", "id": "outgoing", "peer": peer["id"], "files": [str(outgoing)]})
        sent = process.until(lambda e: e.get("event") == "send" and e.get("state") in ("sent", "failed"))
        self.assertEqual(sent["state"], "sent", sent)
        self.assertEqual(received, [payload])
        identity = self.work / "data/nekodrop/localsend-identity.pfx"
        self.assertEqual(identity.stat().st_mode & 0o777, 0o600)

    def test_invalid_settings_do_not_replace_the_last_valid_configuration(self):
        process = self.backend({})
        process.post({"do": "set", "settings": {"SaveFolder": "relative/path"}})
        process.until(lambda e: e.get("event") == "error")
        process.post({"do": "get"})
        settings = process.until(lambda e: e.get("event") == "settings")["settings"]
        self.assertEqual(settings["SaveFolder"], str(self.work / "received"))

    def test_receive_policy_contacts_name_opt_in_and_legacy_ask_updates(self):
        self.require_localsend_port()
        process = self.backend(dict(LocalSendOn=True, AutoAcceptMode='contacts'))
        offer = dict(info=dict(alias='Policy phone', fingerprint='policy-phone', deviceModel='fixture'),
                     files=dict(first=dict(fileName='policy.txt', size=4)))
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(http, 'POST', 'prepare-upload', json_body=offer)
            request = process.until(lambda e: e.get('event') == 'asked')
            self.assertFalse(request['auto_accept'], 'LAN senders are not verified Apple contacts')
            process.post(dict(do='answer', id=request['id'], accept=False))
            self.assertEqual(pending.result(timeout=10)[0], 403)
            process.post(dict(do='set', settings=dict(AlwaysAccept=[request['sender'] + '|' + request['model']])))
            process.until(lambda e: e.get('event') == 'settings' and bool(e['settings']['AlwaysAccept']))
            pending = pool.submit(http, 'POST', 'prepare-upload', json_body=offer)
            request = process.until(lambda e: e.get('event') == 'asked')
            self.assertTrue(request['auto_accept'])
            status, session = pending.result(timeout=10)
            self.assertEqual(status, 200)
        query = urlencode(dict(sessionId=session['sessionId'], fileId='first', token=session['files']['first']))
        self.assertEqual(http('POST', 'upload?' + query, b'keep')[0], 200)
        process.until(lambda e: e.get('event') == 'stored')
        self.assertEqual((self.work / 'received/policy.txt').read_bytes(), b'keep')
        for ask, mode in ((False, 'everyone'), (True, 'off')):
            process.post(dict(do='set', settings=dict(Ask=ask)))
            settings = process.until(lambda e: e.get('event') == 'settings' and e['settings']['Ask'] == ask)['settings']
            self.assertEqual(settings['AutoAcceptMode'], mode)

    def test_relay_rules_reject_ambiguous_or_invalid_sources_without_losing_settings(self):
        process = self.backend({})
        source = "localsend\nls:source\nSource"
        target = "localsend\nls:target\nTarget"
        rule = {"From": source, "To": target}
        for invalid in (None, [None], [dict(From=source, To=source)], [rule, rule],
                        [dict(From="localsend\nDisplay name\nSource", To=target)],
                        [dict(From="quickshare\nqs:source\nSource", To=target)]):
            with self.subTest(rules=invalid):
                process.post({"do": "set", "settings": {"RelayRules": invalid}})
                process.until(lambda e: e.get("event") == "error")
                process.post({"do": "get"})
                settings = process.until(lambda e: e.get("event") == "settings")["settings"]
                self.assertEqual(settings["RelayRules"], [])

    def test_relay_forwards_accepted_files_and_keeps_local_copy_on_every_outcome(self):
        self.require_localsend_port()
        received = []
        outcome = [200]

        class Receiver(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                if self.path.endswith("prepare-upload"):
                    request = json.loads(body)
                    answer = {"sessionId": "relay", "files": {key: "token" for key in request["files"]}}
                    status = outcome[0]
                else:
                    received.append(body)
                    answer, status = {}, 200
                output = json.dumps(answer).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(output)))
                self.end_headers()
                self.wfile.write(output)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Receiver)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        rule = {"From": "localsend\nls:relay-source\nSource", "To": "localsend\nls:relay-target\nTarget"}
        process = self.backend({"LocalSendOn": True, "Ask": True, "RelayOn": True, "RelayRules": [rule]})
        for fingerprint in ("relay-source", "relay-target", "impostor"):
            http("POST", "register", json_body={"alias": "Source" if fingerprint != "relay-target" else "Target",
                "fingerprint": fingerprint, "protocol": "http", "port": server.server_port,
                "deviceModel": "fixture", "version": "2.1"})
            process.until(lambda e: e.get("event") == "peer" and e.get("id") == "ls:" + fingerprint)
        payload = os.urandom(128 * 1024 + 3)
        for scenario in ("sent", "declined", "disabled", "impostor", "unavailable"):
            with self.subTest(scenario=scenario):
                received.clear()
                outcome[0] = 403 if scenario == "declined" else 200
                active_rule = dict(rule)
                if scenario == "unavailable":
                    active_rule["To"] = "localsend\nls:not-here\nMissing"
                process.post({"do": "set", "settings": {"RelayOn": True, "RelayRules": [active_rule]}})
                process.until(lambda e: e.get("event") == "settings")
                name = scenario + ".bin"
                offer = {"info": {"alias": "Source", "fingerprint": "impostor" if scenario == "impostor" else "relay-source"},
                         "files": {"file": {"fileName": name, "size": len(payload), "fileType": "application/octet-stream"}}}
                with ThreadPoolExecutor(max_workers=1) as pool:
                    pending = pool.submit(http, "POST", "prepare-upload", json_body=offer)
                    request = process.until(lambda e: e.get("event") == "asked")
                    self.assertFalse(pending.done(), "A relay rule must not bypass receive confirmation")
                    process.post({"do": "answer", "id": request["id"], "accept": True})
                    status, session = pending.result(timeout=10)
                self.assertEqual(status, 200)
                if scenario == "disabled":
                    process.post({"do": "set", "settings": {"RelayOn": False}})
                    process.until(lambda e: e.get("event") == "settings")
                query = urlencode({"sessionId": session["sessionId"], "fileId": "file", "token": session["files"]["file"]})
                self.assertEqual(http("POST", "upload?" + query, payload)[0], 200)
                process.until(lambda e: e.get("event") == "stored" and e.get("id") == request["id"])
                if scenario != "impostor":
                    expected = "kept" if scenario in ("disabled", "unavailable") else scenario
                    relay = process.until(lambda e: e.get("event") == "relay" and e.get("state") == expected)
                    self.assertEqual(relay.get("source") or relay["id"], request["id"])
                else:
                    time.sleep(0.1)
                self.assertEqual(received, [payload] if scenario == "sent" else [])
                self.assertEqual((self.work / "received" / name).read_bytes(), payload)

    def test_hidden_receiver_declines_before_requesting_user_approval(self):
        self.require_localsend_port()
        process = self.backend({"LocalSendOn": True, "XiaomiShareOn": True, "Discoverable": False})
        status, _ = http("POST", "prepare-upload", json_body={"files": {"fixture": {"fileName": "hidden.txt", "size": 1}}})
        self.assertEqual(status, 403)
        process.post({"do": "xiaomi_pairing"})
        unavailable = process.until(lambda e: e.get("event") == "error")
        self.assertTrue(unavailable.get("detail"))

    def test_unrelated_settings_keep_the_existing_airdrop_worker(self):
        process = self.backend({"AirDropOn": True})
        start = len(process.seen)
        process.post({"do": "set", "settings": {"Language": "en"}})
        process.until(lambda e: e.get("event") == "settings" and e.get("settings", {}).get("Language") == "en")
        remaining = []
        deadline = time.monotonic() + 0.5
        while time.monotonic() < deadline:
            try:
                remaining.append(process.events.get(timeout=0.05))
            except queue.Empty:
                pass
        observed = process.seen[start:] + remaining
        self.assertFalse(any(e.get("event") == "protocol_state" and e.get("detail") == "Worker started" for e in observed))
        self.assertFalse(any(e.get("event") == "fatal" for e in observed), observed)

    def test_quickshare_linux_wrapper_starts_via_host_and_stops_all_children(self):
        # A missing system bus exercises the actual LAN fallback without starting
        # radio discovery or changing the user's NetworkManager connection.
        self.env["DBUS_SYSTEM_BUS_ADDRESS"] = "unix:path=/nonexistent-nekodrop-test-bus"
        with socket.socket() as probe:
            try:
                probe.bind(("0.0.0.0", 53318))
            except OSError:
                self.skipTest("Quick Share port is owned by another application")
        process = self.backend({"QuickShareOn": True})
        ready = process.until(lambda e: e.get("event") == "qs-bt-ready")
        self.assertGreater(ready["port"], 0)
        self.assertEqual(ready["protocol"], "quickshare")
        process.post({"do": "set", "settings": {"QuickShareOn": False}})
        process.until(lambda e: e.get("event") == "settings" and not e["settings"]["QuickShareOn"])
        # The bridge's RFCOMM receive proxy must be gone after disabling it.
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            try:
                connection = socket.create_connection(("127.0.0.1", ready["port"]), timeout=0.2)
            except OSError:
                break
            connection.close()
            time.sleep(0.05)
        else:
            self.fail("Quick Share worker did not close its receive listener")

    def test_desktop_settings_validate_on_load_as_well_as_updates(self):
        process = self.backend({})
        for changes in ({"HotkeyKeys": None}, {"DefaultDevices": ["bad"]}, {"AwdlInterface": "../wlan0"}):
            process.post({"do": "set", "settings": changes})
            process.until(lambda e: e.get("event") == "error")
        process.close()
        config = self.work / "config/nekodrop/settings.json"
        config.write_text(json.dumps(dict(DeviceName="test", SaveFolder=str(self.work), DefaultDevices=None)))
        invalid = JsonProcess([str(DIST / "nekodrop-backend")], self.env)
        self.addCleanup(invalid.close)
        fatal = invalid.until(lambda e: e.get("event") == "fatal")
        self.assertIn("desktop integration", fatal["detail"])

    def test_airdrop_linux_worker_transfers_over_real_loopback_tls(self):
        receiver_dir = self.work / "receiver"
        sender_dir = self.work / "sender"
        receiver_dir.mkdir()
        sender_dir.mkdir()
        with socket.socket(socket.AF_INET6) as probe:
            probe.bind(("::1", 0))
            port = probe.getsockname()[1]
        script = str(DIST / "runtime/airdrop/linux-engine.py")
        receiver = JsonProcess([sys.executable, script, "--loopback", "--name", "receiver", "--outdir", str(receiver_dir),
                                "--port", str(port), "--keys", str(self.work / "receiver-keys")], self.env)
        self.addCleanup(receiver.close)
        receiver.until(lambda e: e.get("event") == "receiving" and e.get("on"))
        sender = JsonProcess([sys.executable, script, "--loopback", "--name", "sender", "--outdir", str(sender_dir),
                              "--port", "0", "--peer", f"[::1]:{port}", "--keys", str(self.work / "sender-keys")], self.env)
        self.addCleanup(sender.close)
        sender.until(lambda e: e.get("event") == "ready")
        sender.post({"do": "look", "on": True})
        peer = sender.until(lambda e: e.get("event") == "peer")
        payload = os.urandom(256 * 1024 + 7)
        path = sender_dir / "hello.bin"
        path.write_bytes(payload)
        sender.post({"do": "send", "id": "linux-airdrop", "peer": peer["id"], "files": [str(path)]})
        request = receiver.until(lambda e: e.get("event") == "asked")
        receiver.post({"do": "answer", "id": request["id"], "accept": True})
        stored = receiver.until(lambda e: e.get("event") == "stored")
        self.assertEqual(stored["names"], ["hello.bin"])
        self.assertEqual((receiver_dir / "hello.bin").read_bytes(), payload)
        sent = sender.until(lambda e: e.get("event") == "send" and e.get("state") in ("sent", "failed"))
        self.assertEqual(sent["state"], "sent", sent)


class RadioRecovery(unittest.TestCase):
    @staticmethod
    def module():
        spec = importlib.util.spec_from_file_location("radio", REPO / "linux/radio.py")
        radio = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(radio)
        return radio

    def test_recovery_does_not_delete_an_unowned_interface(self):
        radio = self.module()
        calls = []
        with tempfile.TemporaryDirectory() as work:
            state = Path(work) / "state.json"
            state.write_text("{}")
            with patch.object(radio, "STATE", state), patch.object(radio, "run", side_effect=lambda *args, **kwargs: calls.append(args)):
                radio.restore({"interface": "wlan-test", "monitor": "not-a-device", "nm_changed": False})
            self.assertEqual(calls, [])
            self.assertFalse(state.exists())

    def test_failed_network_recovery_keeps_the_state_for_retry(self):
        radio = self.module()
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "state.json"
            path.write_text("{}")
            original_exists = Path.exists
            original_read = Path.read_text

            def exists(path):
                return str(path).startswith("/sys/class/net/") or original_exists(path)

            def read(path, *args, **kwargs):
                return radio.MARKER if path.name == "ifalias" else original_read(path, *args, **kwargs)

            def command(*args, **kwargs):
                failed = args[:4] == ("nmcli", "--wait", "20", "connection")
                return subprocess.CompletedProcess(args, int(failed), "30 (disconnected)", "saved connection is unavailable" if failed else "")

            snapshot = {"interface": "wlan-test", "monitor": "ndmon0", "phy": "phy-test", "nm_changed": True,
                        "connection": "11111111-1111-1111-1111-111111111111"}
            with patch.object(radio, "STATE", path), patch.object(radio, "phy_for", return_value="phy-test"), \
                    patch.object(Path, "exists", exists), patch.object(Path, "read_text", read), \
                    patch.object(radio, "run", side_effect=command) as commands:
                with self.assertRaisesRegex(RuntimeError, "saved connection is unavailable"):
                    radio.restore(snapshot)
                self.assertIn(unittest.mock.call("iw", "dev", "ndmon0", "del", check=False), commands.call_args_list)
                self.assertIn(unittest.mock.call("nmcli", "device", "set", "wlan-test", "managed", "yes", check=False), commands.call_args_list)
            self.assertTrue(path.exists())

    def test_active_monitor_is_checked_before_disconnecting_wifi(self):
        radio = self.module()
        args = SimpleNamespace(interface="wlan-test", mode="on-demand", channel=149, owl="not-used")
        with patch.object(radio, "phy_for", return_value="phy-test"), \
                patch.object(radio, "monitor_capabilities", return_value={"monitor": True, "active_monitor": False}), \
                patch.object(radio, "write_state") as state, patch.object(radio, "run") as commands, \
                patch.object(radio.subprocess, "Popen") as start:
            with self.assertRaisesRegex(RuntimeError, "does not support active monitor"):
                radio.serve(args)
        commands.assert_not_called()
        state.assert_not_called()
        start.assert_not_called()

    def test_monitor_capabilities_distinguish_passive_active_and_unknown(self):
        radio = self.module()
        passive = "Wiphy phy-test\n\tSupported interface modes:\n\t\t * monitor\n"
        for code, output, expected in ((0, passive, False),
                (0, passive + "Device supports active monitor (which will ACK incoming frames)\n", True),
                (1, "", None)):
            with self.subTest(expected=expected), patch.object(radio, "run",
                    return_value=subprocess.CompletedProcess([], code, output, "")):
                capabilities = radio.monitor_capabilities("phy-test")
                self.assertIs(capabilities["active_monitor"], expected)
                if expected is not None:
                    self.assertTrue(capabilities["monitor"])

    def test_channel_capability_distinguishes_injectable_no_ir_and_disabled(self):
        radio = self.module()
        info = ("Wiphy phy-test\n"
                "\t\t\t* 2437.0 MHz [6] (22.0 dBm)\n"
                "\t\t\t* 5220.0 MHz [44] (22.0 dBm) (no IR)\n"
                "\t\t\t* 5745.0 MHz [149] (disabled)\n")
        with patch.object(radio, "run", return_value=subprocess.CompletedProcess([], 0, info, "")):
            self.assertTrue(radio.channel_capability("phy-test", 6)["available"])
            self.assertFalse(radio.channel_capability("phy-test", 44)["available"])
            self.assertIn("no-IR", radio.channel_capability("phy-test", 44)["reason"])
            self.assertFalse(radio.channel_capability("phy-test", 149)["available"])
            self.assertIn("disabled", radio.channel_capability("phy-test", 149)["reason"])

    def test_no_ir_channel_is_rejected_before_wifi_mutation(self):
        radio = self.module()
        args = SimpleNamespace(interface="wlan-test", mode="on-demand", channel=149, owl="not-used")
        with patch.object(radio, "phy_for", return_value="phy-test"), \
                patch.object(radio, "monitor_capabilities", return_value={"monitor": True, "active_monitor": True}), \
                patch.object(radio, "channel_capability", return_value={"channel": 149, "frequency_mhz": 5745,
                                                                            "available": False,
                                                                            "reason": "channel is marked no-IR"}), \
                patch.object(radio, "write_state") as state, patch.object(radio, "run") as commands:
            with self.assertRaisesRegex(RuntimeError, "cannot initiate AWDL frames"):
                radio.serve(args)
        state.assert_not_called()
        commands.assert_not_called()

    def test_reconnect_waits_for_networkmanager_to_make_the_device_available(self):
        radio = self.module()
        replies = [subprocess.CompletedProcess([], 0, state, "")
                   for state in ("20 (unavailable)", "20 (unavailable)", "30 (disconnected)")]
        with patch.object(radio, "run", side_effect=replies) as commands, \
                patch.object(radio.time, "sleep"):
            radio.wait_nm_available("wlan-test")
        self.assertEqual(commands.call_count, 3)

    def test_owl_failure_is_not_hidden_by_a_secondary_recovery_error(self):
        radio = self.module()
        with tempfile.TemporaryDirectory() as work:
            owl = Path(work) / "owl"
            owl.write_text("fixture")
            owl.chmod(0o700)
            args = SimpleNamespace(interface="wlan-test", mode="dedicated", channel=149, owl=str(owl))
            errors = io.StringIO()
            with patch.object(radio, "phy_for", return_value="phy-test"), \
                    patch.object(radio, "monitor_capabilities", return_value={"active_monitor": True}), \
                    patch.object(radio, "channel_capability", return_value={"available": True}), \
                    patch.object(Path, "exists", return_value=False), \
                    patch.object(radio, "run", return_value=subprocess.CompletedProcess([], 0, "", "")), \
                    patch.object(radio, "write_state"), patch.object(radio.signal, "signal"), \
                    patch.object(radio.subprocess, "Popen") as start, \
                    patch.object(radio, "notify_systemd") as notify, \
                    patch.object(radio, "restore", side_effect=RuntimeError("recovery fixture failed")), \
                    patch.object(radio.threading, "Event") as event, redirect_stderr(errors):
                event.return_value.wait.return_value = False
                start.return_value.poll.return_value = 7
                start.return_value.returncode = 7
                with self.assertRaisesRegex(RuntimeError, "OWL exited with code 7"):
                    radio.serve(args)
                self.assertFalse(any("READY=1" in call.args[0] for call in notify.call_args_list))
            self.assertIn("Wi-Fi recovery pending: recovery fixture failed", errors.getvalue())

    def test_active_monitor_txqs_are_requested_at_creation_and_readiness_waits_for_ipv6(self):
        radio = self.module()
        with tempfile.TemporaryDirectory() as work:
            owl = Path(work) / "owl"
            owl.write_text("fixture")
            owl.chmod(0o700)
            args = SimpleNamespace(interface="wlan-test", mode="dedicated", channel=149, owl=str(owl))
            active_txqs = False
            notifications = []

            def command(*args, **kwargs):
                nonlocal active_txqs
                if args[:5] == ("iw", "phy", "phy-test", "interface", "add"):
                    active_txqs = args[-2:] == ("flags", "active")
                return subprocess.CompletedProcess(args, 0, "", "")

            with patch.object(radio, "phy_for", return_value="phy-test"), \
                    patch.object(radio, "monitor_capabilities", return_value={"active_monitor": True}), \
                    patch.object(radio, "channel_capability", return_value={"available": True}), \
                    patch.object(Path, "exists", return_value=False), \
                    patch.object(radio, "run", side_effect=command), \
                    patch.object(radio, "write_state"), patch.object(radio.signal, "signal"), \
                    patch.object(radio.subprocess, "Popen") as start, \
                    patch.object(radio, "restore") as restore, \
                    patch.object(radio.time, "monotonic", return_value=0), \
                    patch.object(radio, "notify_systemd", side_effect=notifications.append), \
                    patch.object(radio.threading, "Event") as event:
                # Model mac80211/OWL: changing a passive monitor to ACTIVE
                # cannot allocate the missing TXQs and the child would exit.
                start.return_value.poll.side_effect = lambda: None if active_txqs else 1
                start.return_value.returncode = 1
                event.return_value.wait.side_effect = [False, False, False, True]

                def link_ready():
                    if event.return_value.wait.call_count < 3:
                        self.assertFalse(any("READY=1" in item for item in notifications))
                        return False
                    return True

                with patch.object(radio, "awdl_link_ready", side_effect=link_ready):
                    radio.serve(args)
                self.assertTrue(active_txqs)
                self.assertEqual(sum("READY=1" in item for item in notifications), 1)
                start.return_value.terminate.assert_called_once()
                restore.assert_called_once()

    def test_missing_awdl_ipv6_times_out_and_restores_wifi_without_announcing_ready(self):
        radio = self.module()
        with tempfile.TemporaryDirectory() as work:
            owl = Path(work) / "owl"
            owl.write_text("fixture")
            owl.chmod(0o700)
            args = SimpleNamespace(interface="wlan-test", mode="dedicated", channel=149, owl=str(owl))
            with patch.object(radio, "phy_for", return_value="phy-test"), \
                    patch.object(radio, "monitor_capabilities", return_value={"active_monitor": True}), \
                    patch.object(radio, "channel_capability", return_value={"available": True}), \
                    patch.object(Path, "exists", return_value=False), \
                    patch.object(radio, "run", return_value=subprocess.CompletedProcess([], 0, "", "")), \
                    patch.object(radio, "write_state"), patch.object(radio.signal, "signal"), \
                    patch.object(radio.subprocess, "Popen") as start, \
                    patch.object(radio, "restore") as restore, \
                    patch.object(radio, "notify_systemd") as notify, \
                    patch.object(radio, "awdl_link_ready", return_value=False), \
                    patch.object(radio.time, "monotonic", side_effect=[0, 21]), \
                    patch.object(radio.threading, "Event") as event:
                start.return_value.poll.return_value = None
                event.return_value.wait.return_value = False
                with self.assertRaisesRegex(RuntimeError, "usable link-local IPv6"):
                    radio.serve(args)
                self.assertFalse(any("READY=1" in call.args[0] for call in notify.call_args_list))
                start.return_value.terminate.assert_called_once()
                restore.assert_called_once()

    def test_awdl_readiness_requires_an_up_link_and_non_tentative_link_local_ipv6(self):
        radio = self.module()
        for up, scope, flags, name, expected in (
                ("0x0", "20", "80", "awdl0", False),
                ("0x1", "20", "c0", "awdl0", False),
                ("0x1", "20", "88", "awdl0", False),
                ("0x1", "00", "80", "awdl0", False),
                ("0x1", "20", "80", "wlan0", False),
                ("0x1", "20", "80", "awdl0", True)):
            with self.subTest(up=up, scope=scope, flags=flags, name=name):
                rows = f"fe800000000000000000000000000001 05 40 {scope} {flags} {name}\n"
                with patch.object(Path, "read_text", side_effect=[up, rows]):
                    self.assertIs(radio.awdl_link_ready(), expected)
        with patch.object(Path, "read_text", side_effect=FileNotFoundError):
            self.assertFalse(radio.awdl_link_ready())

    def test_systemd_readiness_is_delivered_to_filesystem_and_abstract_sockets(self):
        radio = self.module()
        with tempfile.TemporaryDirectory() as work:
            for abstract in (False, True):
                path = str(Path(work) / "notify")
                address = "\0" + path if abstract else path
                env_address = "@" + path if abstract else path
                with self.subTest(abstract=abstract), socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as receiver:
                    receiver.bind(address)
                    receiver.settimeout(1)
                    with patch.dict(os.environ, NOTIFY_SOCKET=env_address):
                        radio.notify_systemd("READY=1\nSTATUS=link ready")
                    self.assertEqual(receiver.recv(1024), b"READY=1\nSTATUS=link ready")

    def test_failed_radio_commands_preserve_the_kernel_error_in_the_journal(self):
        radio = self.module()
        failure = subprocess.CalledProcessError(95, ["iw"], output="", stderr="Operation not supported (-95)\n")
        with patch.object(radio.subprocess, "run", side_effect=failure):
            with self.assertRaisesRegex(RuntimeError, "Operation not supported \\(-95\\)"):
                radio.run("iw", "phy", "phy-test", "interface", "add", "ndmon0")

    def test_doctor_requires_no_privileges_or_mutating_commands(self):
        result = subprocess.run([sys.executable, str(REPO / "linux/radio.py"), "--doctor"],
                                capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(result.stdout)["platform"], "linux")


if __name__ == "__main__":
    unittest.main()
