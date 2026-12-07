# SPDX-License-Identifier: GPL-2.0-only
"""Linux integration checks against the real built protocol host and engines."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
from http.client import HTTPSConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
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
    env = dict(os.environ, XDG_CONFIG_HOME=str(work / "config"), XDG_DATA_HOME=str(work / "data"),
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
                return subprocess.CompletedProcess(args, int(failed), "", "saved connection is unavailable" if failed else "")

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

    def test_doctor_requires_no_privileges_or_mutating_commands(self):
        result = subprocess.run([sys.executable, str(REPO / "linux/radio.py"), "--doctor"],
                                capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(result.stdout)["platform"], "linux")


if __name__ == "__main__":
    unittest.main()
