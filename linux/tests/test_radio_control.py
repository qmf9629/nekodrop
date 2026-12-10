# SPDX-License-Identifier: GPL-2.0-only
"""Exercise recovery ordering without changing the host's wireless state."""
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]


def load_control():
    spec = importlib.util.spec_from_file_location("radio", ROOT / "linux/radio.py")
    radio = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(radio)
    spec = importlib.util.spec_from_file_location("radio_probe", ROOT / "linux/radio_probe.py")
    probe = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, radio=radio):
        spec.loader.exec_module(probe)
    spec = importlib.util.spec_from_file_location("radio_control", ROOT / "linux/radio_control.py")
    control = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, radio=radio, radio_probe=probe):
        spec.loader.exec_module(control)
    return control


class RadioControl(unittest.TestCase):
    def test_probe_is_scheduled_after_radio_start(self):
        control = load_control()
        events = []

        def run(*args, **kwargs):
            events.append(args)
            return subprocess.CompletedProcess(args, 0, "", "")

        with patch.object(control, "preflight"), patch.object(control, "restore_wifi"), \
                patch.object(control, "configure_test"), patch.object(control.radio, "run", side_effect=run), \
                redirect_stdout(io.StringIO()):
            probe_seconds = control.test_awdl("wlan-test", 6, 300, 45)
        self.assertEqual(events[-1][:2], ("systemctl", "start"))
        self.assertEqual(probe_seconds, 45)

    def test_prohibited_channel_changes_neither_network_nor_configuration(self):
        control = load_control()
        with patch.object(control.radio, "phy_for", return_value="phy-test"), \
                patch.object(control.radio, "monitor_capabilities", return_value={"active_monitor": True}), \
                patch.object(control.radio, "channel_capability", return_value={"available": False, "reason": "no-IR"}), \
                patch.object(control, "restore_wifi") as restore, \
                patch.object(control, "configure_test") as config, patch.object(control.radio, "run") as run:
            with self.assertRaisesRegex(RuntimeError, "no-IR"):
                control.test_awdl("wlan-test", 149, 300)
        restore.assert_not_called()
        config.assert_not_called()
        run.assert_not_called()

    def test_recovery_is_armed_before_wifi_is_interrupted_and_failed_start_restores(self):
        control = load_control()
        events = []

        def run(*args, **kwargs):
            events.append(args)
            if args[:2] == ("systemctl", "start"):
                self.assertEqual(events[-2][0], "systemd-run")
                raise RuntimeError("OWL startup failed")
            return subprocess.CompletedProcess(args, 0, "", "")

        with patch.object(control, "preflight"), \
                patch.object(control, "restore_wifi", side_effect=lambda parent: events.append(("restore", parent))), \
                patch.object(control, "configure_test"), patch.object(control.radio, "run", side_effect=run):
            with self.assertRaisesRegex(RuntimeError, "OWL startup failed"):
                control.test_awdl("wlan-test", 6, 300)
        self.assertEqual(events[0], ("restore", "wlan-test"))
        self.assertEqual(events[-1], ("restore", "wlan-test"))
        self.assertIn("--on-active=300s", events[1])
        self.assertEqual(events[1][-3:], (str(control.COMMAND), "expire", "wlan-test"))

    def test_failed_deadline_setup_never_starts_the_radio(self):
        control = load_control()
        with patch.object(control, "preflight"), patch.object(control, "restore_wifi"), \
                patch.object(control, "configure_test"), \
                patch.object(control.radio, "run", side_effect=RuntimeError("timer unavailable")) as run:
            with self.assertRaisesRegex(RuntimeError, "timer unavailable"):
                control.test_awdl("wlan-test", 6, 300)
        self.assertEqual(run.call_count, 1)
        self.assertEqual(run.call_args.args[0], "systemd-run")

    def test_saved_connection_is_retried_and_recovery_state_only_cleared_by_daemon(self):
        control = load_control()
        uuid = "11111111-1111-1111-1111-111111111111"
        calls = []

        def run(*args, **kwargs):
            calls.append(args)
            output = ""
            if args[:3] == ("nmcli", "-g", "GENERAL.NM-MANAGED"):
                output = "no\n"
            if args[:3] == ("nmcli", "-g", "GENERAL.STATE"):
                output = "30 (disconnected)\n"
            return subprocess.CompletedProcess(args, 0, output, "")

        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary) / "state.json"
            state.write_text(json.dumps(dict(interface="wlan-test", connection=uuid)))
            with patch.object(control.radio, "STATE", state), patch.object(control.radio, "phy_for"), \
                    patch.object(control.radio, "wait_nm_available"), \
                    patch.object(control.radio, "restore", side_effect=[RuntimeError("NM not ready"), None]) as restore, \
                    patch.object(control.radio, "run", side_effect=run), redirect_stdout(io.StringIO()):
                control.restore_wifi("wlan-test")
            self.assertTrue(state.exists())
        self.assertEqual(restore.call_count, 2)
        self.assertEqual(calls[0], ("systemctl", "stop", "nekodrop-awdl@wlan-test.service"))
        self.assertIn(("nmcli", "--wait", "20", "connection", "up", "uuid", uuid, "ifname", "wlan-test"), calls)
        self.assertFalse(any(call[0] in ("iw", "ip") for call in calls))

    def test_repeated_restore_does_not_reconnect_an_already_connected_adapter(self):
        control = load_control()

        def run(*args, **kwargs):
            output = "yes" if "GENERAL.NM-MANAGED" in args else "100 (connected)"
            return subprocess.CompletedProcess(args, 0, output, "")

        with tempfile.TemporaryDirectory() as temporary, \
                patch.object(control.radio, "STATE", Path(temporary) / "missing.json"), \
                patch.object(control.radio, "phy_for"), patch.object(control.radio, "wait_nm_available"), \
                patch.object(control.radio, "run", side_effect=run) as commands, \
                patch.object(control.radio, "restore"), redirect_stdout(io.StringIO()):
            control.restore_wifi("wlan-test")
            control.restore_wifi("wlan-test")
        self.assertFalse(any("connect" in call.args or "up" in call.args or "set" in call.args
                             for call in commands.call_args_list))

    def test_restore_preserves_a_pending_deadline_when_wifi_recovery_fails(self):
        control = load_control()
        with tempfile.TemporaryDirectory() as temporary, \
                patch.object(control.radio, "STATE", Path(temporary) / "missing.json"), \
                patch.object(control.radio, "restore"), \
                patch.object(control.radio, "phy_for", side_effect=RuntimeError("adapter missing")), \
                patch.object(control.radio, "run", return_value=subprocess.CompletedProcess([], 0, "", "")), \
                patch.object(control, "cancel_deadline") as cancel:
            with self.assertRaisesRegex(RuntimeError, "adapter missing"):
                control.restore_wifi("wlan-test")
        cancel.assert_not_called()

    def test_wrong_adapter_cannot_take_over_another_pending_recovery(self):
        control = load_control()
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary) / "state.json"
            state.write_text(json.dumps(dict(interface="wlan-other")))
            with patch.object(control.radio, "STATE", state), patch.object(control.radio, "run") as run:
                with self.assertRaisesRegex(RuntimeError, "Another wireless adapter"):
                    control.restore_wifi("wlan-test")
        run.assert_not_called()

    def test_timer_callback_does_not_stop_itself(self):
        control = load_control()
        with patch.object(control.radio, "run", return_value=subprocess.CompletedProcess([], 0, "", "")) as run:
            control.cancel_deadline("wlan-test", expiring=True)
        run.assert_called_once_with("systemctl", "stop", "nekodrop-wifi-restore-wlan-test.timer", check=False)

    def test_config_change_preserves_unrelated_settings_and_uses_root_only_permissions(self):
        control = load_control()
        with tempfile.TemporaryDirectory() as temporary:
            config = Path(temporary) / "radio.conf"
            config.write_text("# Keep this comment\nNEKODROP_MODE=dedicated\nNEKODROP_CHANNEL=149\nOTHER=value\n")
            with patch.object(control, "CONFIG", config):
                control.configure_test(6)
            self.assertEqual(config.read_text(), "# Keep this comment\nNEKODROP_MODE=on-demand\nNEKODROP_CHANNEL=6\nOTHER=value\n")
            self.assertEqual(config.stat().st_mode & 0o777, 0o600)

    def test_doctor_reports_unknown_instead_of_absent_for_root_only_state(self):
        control = load_control()
        for error, expected in ((PermissionError, None), (FileNotFoundError, False)):
            with self.subTest(error=error), patch.object(Path, "stat", side_effect=error):
                self.assertIs(control.radio.recovery_status()["recovery_pending"], expected)


if __name__ == "__main__":
    unittest.main()
