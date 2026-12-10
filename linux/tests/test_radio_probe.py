# SPDX-License-Identifier: GPL-2.0-only
"""Pure packet-header parsing tests for the bounded AWDL probe."""
import importlib.util
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]


def load_probe():
    spec = importlib.util.spec_from_file_location("radio", ROOT / "linux/radio.py")
    radio = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(radio)
    spec = importlib.util.spec_from_file_location("radio_probe", ROOT / "linux/radio_probe.py")
    probe = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, radio=radio):
        spec.loader.exec_module(probe)
    return probe


class RadioProbe(unittest.TestCase):
    def test_identifies_action_and_data_frames_after_radiotap(self):
        probe = load_probe()
        radiotap = bytes((0, 0, 8, 0, 0, 0, 0, 0))
        self.assertEqual(probe.monitor_frame_kind(radiotap + bytes((0xd0, 0x00))), "action")
        self.assertEqual(probe.monitor_frame_kind(radiotap + bytes((0x08, 0x00))), "data")
        self.assertIsNone(probe.monitor_frame_kind(radiotap + bytes((0x80, 0x00))))

    def test_extracts_mdns_ports_from_ipv6_ethernet(self):
        probe = load_probe()
        ethernet = bytes(12) + bytes((0x86, 0xdd))
        ipv6 = bytes((0x60, 0, 0, 0, 0, 8, 17, 255)) + bytes(32)
        udp = bytes((0x14, 0xe9, 0x14, 0xe9, 0, 8, 0, 0))
        packet = ethernet + ipv6 + udp
        self.assertEqual(probe.ipv6_udp_ports(packet), (5353, 5353))
        self.assertIsNone(probe.ipv6_udp_ports(bytes(64)))

    def test_handles_vlan_before_ipv6(self):
        probe = load_probe()
        ethernet = bytes(12) + bytes((0x81, 0x00, 0, 1, 0x86, 0xdd))
        ipv6 = bytes((0x60, 0, 0, 0, 0, 8, 17, 255)) + bytes(32)
        udp = bytes((0x14, 0xe9, 0x00, 0x35, 0, 8, 0, 0))
        self.assertEqual(probe.ipv6_udp_ports(ethernet + ipv6 + udp), (5353, 53))

    def test_reports_channel_tuning_and_regulatory_transmit_decisions(self):
        probe = load_probe()
        output = "\n".join((
            "INFO AWDL tuned to channel 149 (slot 2); transmit disabled by regulatory policy",
            "WARN failed to tune AWDL channel 6 (slot 8, error -22)",
            "INFO unrelated service message",
        ))
        self.assertEqual(probe.owl_diagnostic_lines(output), output.splitlines()[:2])


if __name__ == "__main__":
    unittest.main()
