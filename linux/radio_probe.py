#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Collect privacy-preserving AWDL radio and mDNS counters during a test."""
import os
from pathlib import Path
import select
import signal
import socket
import time

import radio

ETH_P_ALL = 0x0003
PACKET_OUTGOING = 4
OWL_DIAGNOSTIC_TOKENS = (
    "STATISTICS", "TX action", "RX action", "Cannot inject frames",
    "AWDL tuned to channel", "failed to tune AWDL channel",
    "could not verify transmit permission",
)


def monitor_frame_kind(packet):
    """Return management-action/data for an 802.11 frame with optional radiotap."""
    offset = 0
    if len(packet) >= 8 and packet[0] == 0:
        radiotap_length = int.from_bytes(packet[2:4], "little")
        if 8 <= radiotap_length <= len(packet) - 2:
            offset = radiotap_length
    if len(packet) < offset + 2:
        return None
    frame_control = int.from_bytes(packet[offset:offset + 2], "little")
    frame_type = (frame_control >> 2) & 0x3
    subtype = (frame_control >> 4) & 0xf
    if frame_type == 0 and subtype == 13:
        return "action"
    if frame_type == 2:
        return "data"
    return None


def ipv6_udp_ports(packet):
    """Return UDP ports for a direct IPv6/UDP Ethernet packet, otherwise None."""
    if len(packet) < 14:
        return None
    offset = 14
    ether_type = int.from_bytes(packet[12:14], "big")
    while ether_type in (0x8100, 0x88a8):
        if len(packet) < offset + 4:
            return None
        ether_type = int.from_bytes(packet[offset + 2:offset + 4], "big")
        offset += 4
    if ether_type != 0x86dd or len(packet) < offset + 44:
        return None
    ipv6 = packet[offset:]
    if ipv6[0] >> 4 != 6 or ipv6[6] != 17:
        return None
    udp = offset + 40
    return int.from_bytes(packet[udp:udp + 2], "big"), int.from_bytes(packet[udp + 2:udp + 4], "big")


def interface_counters(name):
    root = Path("/sys/class/net") / name / "statistics"
    try:
        return {key: int((root / f"{key}_packets").read_text()) for key in ("rx", "tx")}
    except (OSError, ValueError):
        return None


def active_owl_pid(unit):
    main = int(radio.run("systemctl", "show", "-p", "MainPID", "--value", unit).stdout.strip() or "0")
    if main <= 0:
        raise RuntimeError(f"{unit} has no running main process")
    children = Path(f"/proc/{main}/task/{main}/children").read_text().split()
    if not children:
        raise RuntimeError("Could not locate the OWL child process")
    return int(children[0])


def relevant_ufw_lines():
    result = radio.run("ufw", "status", "verbose", check=False, timeout=10)
    if result.returncode:
        return [result.stderr.strip() or "Could not read active UFW rules"]
    selected = []
    for line in result.stdout.splitlines():
        lower = line.lower()
        if (line.startswith("Status:") or line.startswith("Default:") or
                any(term in lower for term in ("awdl0", "5353", "8771", "18771", "28771"))):
            selected.append(line.strip())
    return selected or ["No UFW status lines matched the AirDrop interface or ports"]


def ufw_ipv6_enabled():
    try:
        for line in Path("/etc/default/ufw").read_text().splitlines():
            if line.strip().startswith("IPV6="):
                return line.split("=", 1)[1].strip().lower() == "yes"
    except OSError:
        pass
    return None


def owl_diagnostic_lines(output):
    return [line.strip() for line in output.splitlines()
            if any(token in line for token in OWL_DIAGNOSTIC_TOKENS)]


def run_probe(parent, seconds):
    """Count frames only; do not save or print packet contents. Must run as root."""
    if os.geteuid() != 0:
        raise RuntimeError("AWDL probe requires root; run it through sudo nekodrop-radio test")
    service = f"nekodrop-awdl@{parent}.service"
    state = radio.run("systemctl", "is-active", service, check=False).stdout.strip()
    if state != "active":
        raise RuntimeError(f"{service} is not active")

    sockets = {}
    before = {name: interface_counters(name) for name in ("ndmon0", "awdl0")}
    counters = {
        "ndmon0": {"packets_in": 0, "packets_out": 0, "action_in": 0, "action_out": 0, "data_in": 0, "data_out": 0},
        "awdl0": {"packets_in": 0, "packets_out": 0, "mdns_udp_in": 0, "mdns_udp_out": 0},
    }
    try:
        for name in counters:
            capture = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(ETH_P_ALL))
            capture.bind((name, 0))
            capture.setblocking(False)
            sockets[capture] = name
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            ready, _, _ = select.select(list(sockets), [], [], min(1.0, deadline - time.monotonic()))
            for capture in ready:
                packet, address = capture.recvfrom(65535)
                name = sockets[capture]
                direction = "out" if len(address) > 2 and address[2] == PACKET_OUTGOING else "in"
                counters[name][f"packets_{direction}"] += 1
                if name == "ndmon0":
                    kind = monitor_frame_kind(packet)
                    if kind:
                        counters[name][f"{kind}_{direction}"] += 1
                else:
                    ports = ipv6_udp_ports(packet)
                    if ports and 5353 in ports:
                        counters[name][f"mdns_udp_{direction}"] += 1
    finally:
        for capture in sockets:
            capture.close()

    owl_pid = active_owl_pid(service)
    os.kill(owl_pid, signal.SIGUSR1)
    time.sleep(0.3)
    journal = radio.run("journalctl", "-u", service, "-b", "--no-pager", "-n", "100", check=False, timeout=10)
    stat_lines = owl_diagnostic_lines(journal.stdout)
    listener = radio.run("ss", "-H", "-ulpn", check=False, timeout=5)
    mdns_listeners = [line.strip() for line in listener.stdout.splitlines() if ":5353" in line]
    neighbors = radio.run("ip", "-6", "neigh", "show", "dev", "awdl0", check=False, timeout=5)
    addresses = radio.run("ip", "-6", "addr", "show", "dev", "awdl0", check=False, timeout=5)
    return {
        "capture_seconds": seconds,
        "packet_contents_saved": False,
        "packet_socket_counts": counters,
        "interface_counter_deltas": {name: ({key: after[key] - before[name][key] for key in ("rx", "tx")}
                                                  if before[name] and (after := interface_counters(name)) else None)
                                          for name in counters},
        "awdl_link_local_addresses": sum(1 for line in addresses.stdout.splitlines() if "inet6 fe80:" in line),
        "awdl_neighbor_count": sum(1 for line in neighbors.stdout.splitlines() if line.strip()),
        "mdns_listeners": mdns_listeners,
        "ufw_ipv6_enabled": ufw_ipv6_enabled(),
        "ufw_airdrop_status": relevant_ufw_lines(),
        "owl_statistics": stat_lines,
    }
