#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Recover Wi-Fi or run a bounded AWDL hardware test through systemd."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import radio
import radio_probe

CONFIG = Path("/etc/nekodrop/radio.conf")
COMMAND = Path("/usr/bin/nekodrop-radio")


def units(parent):
    return f"nekodrop-awdl@{parent}.service", f"nekodrop-wifi-restore-{parent}"


def cancel_deadline(parent, expiring=False):
    _, guard = units(parent)
    # The timer callback must not stop its own service. Other callers also
    # cancel an already queued callback before preparing a new test.
    targets = [guard + ".timer"]
    if not expiring:
        targets.append(guard + ".service")
    result = radio.run("systemctl", "stop", *targets, check=False)
    if result.returncode:
        for target in targets:
            active = radio.run("systemctl", "show", "-p", "ActiveState", "--value", target, check=False).stdout.strip()
            if active in ("active", "activating", "reloading", "deactivating"):
                raise RuntimeError("Could not cancel an earlier Wi-Fi recovery deadline")


def saved_state(parent):
    try:
        state = json.loads(radio.STATE.read_text())
    except FileNotFoundError:
        return None
    if state.get("interface") != parent:
        raise RuntimeError("Another wireless adapter has pending recovery; restore that adapter first")
    return state


def restore_wifi(parent, expiring=False):
    snapshot = saved_state(parent)
    service, _ = units(parent)
    stopped = radio.run("systemctl", "stop", service, check=False, timeout=60)
    if stopped.returncode:
        active = radio.run("systemctl", "show", "-p", "ActiveState", "--value", service).stdout.strip()
        if active not in ("inactive", "failed"):
            raise RuntimeError("Could not stop the AWDL service; refusing to restore while it may still own the radio")
    # Use the daemon's lock so a direct systemctl start cannot race recovery.
    with (radio.STATE.parent / "radio.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        saved_state(parent)
        recovery_error = None
        try:
            radio.restore()
        except (RuntimeError, OSError, subprocess.SubprocessError) as error:
            recovery_error = error
        radio.phy_for(parent)
        managed = radio.run("nmcli", "-g", "GENERAL.NM-MANAGED", "device", "show", parent).stdout.strip()
        if managed != "yes":
            radio.run("nmcli", "device", "set", parent, "managed", "yes")
        radio.wait_nm_available(parent)
        state = radio.run("nmcli", "-g", "GENERAL.STATE", "device", "show", parent).stdout.split(" ", 1)[0].strip()
        if state != "100":
            connection = (snapshot or {}).get("connection", "")
            if re.fullmatch(r"[a-fA-F0-9-]{36}", connection):
                radio.run("nmcli", "--wait", "20", "connection", "up", "uuid", connection, "ifname", parent)
            else:
                radio.run("nmcli", "--wait", "20", "device", "connect", parent)
        if recovery_error is not None:
            # A transient NetworkManager failure may have been fixed above.
            # Only the daemon's recovery routine may clear its saved state.
            radio.restore()
    # Keep a scheduled recovery attempt if restoration fails. Canceling is
    # safe only once ownership and the saved Wi-Fi connection are restored.
    cancel_deadline(parent, expiring)
    print(radio.run("nmcli", "-f", "GENERAL.STATE,GENERAL.CONNECTION", "device", "show", parent).stdout.strip(), flush=True)


def preflight(parent, channel):
    phy = radio.phy_for(parent)
    if radio.monitor_capabilities(phy).get("active_monitor") is not True:
        raise RuntimeError("The driver has not confirmed active-monitor support; Wi-Fi was not changed")
    capability = radio.channel_capability(phy, channel)
    if capability.get("available") is not True:
        raise RuntimeError(f"Channel {channel} cannot be used for this test: {capability.get('reason', 'unknown capability')}")
    if not COMMAND.is_file():
        raise RuntimeError("Install the current system radio service first: sudo bash scripts/install-linux.sh --system-radio")
    saved_state(parent)


def configure_test(channel):
    # Only update the two documented radio settings. Never source this file
    # as shell code; preserve other settings and comments.
    text = CONFIG.read_text() if CONFIG.exists() else ""
    for key, value in (("NEKODROP_MODE", "on-demand"), ("NEKODROP_CHANNEL", str(channel))):
        pattern = rf"^{key}=.*$"
        line = f"{key}={value}"
        if re.search(pattern, text, re.MULTILINE):
            text = re.sub(pattern, line, text, flags=re.MULTILINE)
        else:
            text = text.rstrip("\n") + ("\n" if text else "") + line + "\n"
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    temporary = CONFIG.with_suffix(".tmp")
    with temporary.open("w") as output:
        os.fchmod(output.fileno(), 0o600)
        output.write(text)
        output.flush()
        os.fsync(output.fileno())
    temporary.replace(CONFIG)


def test_awdl(parent, channel, seconds, probe_seconds=0):
    preflight(parent, channel)
    # Restore an earlier session before starting the next one. This also
    # ensures the original connection UUID will be saved by the new daemon.
    restore_wifi(parent)
    configure_test(channel)
    service, guard = units(parent)
    # Arm recovery BEFORE any Wi-Fi interruption. PID 1 owns this timer, so
    # closing the terminal or killing this client cannot cancel recovery.
    radio.run("systemd-run", "--unit=" + guard, f"--on-active={seconds}s", "--collect",
              "--timer-property=AccuracySec=1s", "--property=Type=exec",
              "--property=Restart=on-failure", "--property=RestartSec=5s",
              "--property=StartLimitIntervalSec=180s", "--property=StartLimitBurst=5",
              str(COMMAND), "expire", parent)
    try:
        radio.run("systemctl", "start", service, timeout=70)
    except (RuntimeError, OSError, subprocess.SubprocessError):
        try:
            restore_wifi(parent)
        except (RuntimeError, OSError, subprocess.SubprocessError) as error:
            print(f"Wi-Fi recovery needs retry: {error}", file=sys.stderr, flush=True)
        raise
    print(f"AWDL test started on {parent}, channel {channel}; Wi-Fi will be restored within {seconds} seconds plus recovery time.", flush=True)
    print(f"Restore now: sudo nekodrop-radio restore {parent}", flush=True)
    print(f"Radio log: journalctl -u {service} -b --no-pager -n 60", flush=True)
    print(f"Recovery timer: systemctl status {guard}.timer --no-pager", flush=True)
    return probe_seconds


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    for action in ("restore", "test", "expire"):
        command = actions.add_parser(action)
        command.add_argument("interface", type=radio.interface, nargs="?", default="wlan0")
        if action == "test":
            command.add_argument("--channel", type=int, choices=(6, 44, 149), default=6)
            command.add_argument("--seconds", type=int, default=300, help="Restore deadline, 90–3600 seconds (default: 300)")
            command.add_argument("--probe-seconds", type=int, default=0, help="Collect packet counters for 30–120 seconds while AWDL runs")
    args = parser.parse_args()
    if args.action == "test" and not 90 <= args.seconds <= 3600:
        parser.error("--seconds must be between 90 and 3600")
    if args.action == "test" and args.probe_seconds and not 30 <= args.probe_seconds <= 120:
        parser.error("--probe-seconds must be 30–120 when enabled")
    if args.action == "test" and args.probe_seconds and args.probe_seconds + 30 >= args.seconds:
        parser.error("--seconds must exceed --probe-seconds by at least 30 seconds")
    if os.geteuid() != 0:
        parser.error("Radio control requires root; run this command with sudo in a local terminal")
    os.umask(0o077)
    radio.STATE.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (radio.STATE.parent / "control.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX if args.action == "expire" else fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.action == "test":
            probe_seconds = test_awdl(args.interface, args.channel, args.seconds, args.probe_seconds)
        else:
            restore_wifi(args.interface, expiring=args.action == "expire")
    if args.action == "test" and probe_seconds:
        try:
            print(json.dumps(radio_probe.run_probe(args.interface, probe_seconds), indent=2), flush=True)
        except (RuntimeError, OSError, subprocess.SubprocessError):
            restore_wifi(args.interface)
            raise
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"nekodrop-radio: {error}", file=sys.stderr)
        raise SystemExit(1)
