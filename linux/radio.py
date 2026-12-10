#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Run patched OWL with Linux mac80211/nl80211 and restore Wi-Fi on exit.

The desktop never runs as root. This small, separately installed system service
owns only its monitor interface and the NetworkManager state it changed.
"""
import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time

STATE = Path("/run/nekodrop/radio-state.json")
MONITOR = "ndmon0"
MARKER = "nekodrop-awdl-monitor"
AWDL_CHANNEL_FREQUENCIES = {6: 2437, 44: 5220, 149: 5745}


def run(*args, check=True, timeout=30):
    try:
        return subprocess.run(args, check=check, text=True, capture_output=True, timeout=timeout,
                              env=dict(os.environ, LC_ALL="C"))
    except subprocess.CalledProcessError as error:
        detail = error.stderr.strip() or error.stdout.strip() or f"exit status {error.returncode}"
        raise RuntimeError(f"{' '.join(args)}: {detail}") from error


def notify_systemd(message):
    address = os.environ.get("NOTIFY_SOCKET")
    if not address:
        return
    if address.startswith("@"):
        address = "\0" + address[1:]
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as channel:
            channel.sendto(message.encode(), address)
    except OSError as error:
        # A notification failure must never prevent Wi-Fi restoration.
        print(f"nekodrop-awdl: systemd notification failed: {error}", file=sys.stderr, flush=True)


def awdl_link_ready():
    try:
        if not int(Path("/sys/class/net/awdl0/flags").read_text().strip(), 16) & 1:  # IFF_UP
            return False
        for line in Path("/proc/net/if_inet6").read_text().splitlines():
            address, index, prefix, scope, flags, name = line.split()
            # Link-local scope; exclude tentative and failed DAD addresses.
            if name == "awdl0" and int(scope, 16) == 0x20 and not int(flags, 16) & 0x48:
                return True
    except (OSError, ValueError):
        pass
    return False


def interface(value):
    if not re.fullmatch(r"[a-zA-Z0-9_.-]{1,15}", value):
        raise argparse.ArgumentTypeError("Invalid Linux interface name")
    return value


def phy_for(name):
    target = Path("/sys/class/net") / name / "phy80211"
    if not target.exists():
        raise RuntimeError(f"{name} is not an nl80211 wireless interface")
    return target.resolve().name


def monitor_capabilities(phy):
    try:
        result = run("iw", "phy", phy, "info", check=False, timeout=5)
        if result.returncode:
            return {"monitor": None, "active_monitor": None, "error": "Could not read wireless driver capabilities"}
        return {"monitor": bool(re.search(r"^\s*\* monitor\s*$", result.stdout, re.MULTILINE)),
                "active_monitor": "Device supports active monitor" in result.stdout}
    except (OSError, subprocess.SubprocessError):
        return {"monitor": None, "active_monitor": None, "error": "iw capability query is unavailable"}


def channel_capability(phy, channel):
    frequency = AWDL_CHANNEL_FREQUENCIES[channel]
    try:
        result = run("iw", "phy", phy, "info", check=False, timeout=5)
        if result.returncode:
            return {"channel": channel, "frequency_mhz": frequency, "available": None,
                    "reason": "Could not read wireless channel capabilities"}
        match = re.search(rf"^\s*\*\s+{frequency}(?:\.0)? MHz \[{channel}\](.*)$",
                          result.stdout, re.MULTILINE | re.IGNORECASE)
        if not match:
            return {"channel": channel, "frequency_mhz": frequency, "available": False,
                    "reason": "channel is not advertised by this wireless device"}
        flags = match.group(1).lower()
        if "disabled" in flags:
            reason = "channel is disabled by the wireless regulatory domain"
        elif re.search(r"no[ _-]*ir", flags):
            reason = "channel is marked no-IR; the driver cannot initiate AWDL frames on it"
        else:
            return {"channel": channel, "frequency_mhz": frequency, "available": True,
                    "reason": "channel permits frame initiation"}
        return {"channel": channel, "frequency_mhz": frequency, "available": False,
                "reason": reason}
    except (OSError, subprocess.SubprocessError, KeyError):
        return {"channel": channel, "frequency_mhz": frequency, "available": None,
                "reason": "wireless channel capability query is unavailable"}


def wait_nm_available(parent):
    # NetworkManager applies managed=yes asynchronously. Immediately activating
    # the saved connection can otherwise race its UNAVAILABLE -> DISCONNECTED
    # transition, leaving recovery pending even though the adapter is healthy.
    deadline = time.monotonic() + 6
    while True:
        result = run("nmcli", "-g", "GENERAL.STATE", "device", "show", parent, check=False, timeout=5)
        state = result.stdout.strip().split(" ", 1)[0]
        if result.returncode == 0 and state.isdigit() and int(state) >= 30 and int(state) != 110:
            return
        if time.monotonic() >= deadline:
            raise RuntimeError("NetworkManager has not made the original wireless adapter available; recovery can be retried")
        time.sleep(0.2)


def write_state(state):
    STATE.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = STATE.with_suffix(".tmp")
    with temporary.open("w") as stream:
        json.dump(state, stream)
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(STATE)


def restore(state=None):
    if state is None:
        if not STATE.exists():
            return
        state = json.loads(STATE.read_text())
    parent = interface(state["interface"])
    monitor = interface(state.get("monitor", MONITOR))
    alias = Path("/sys/class/net") / monitor / "ifalias"
    failures = []
    if alias.exists() and alias.read_text().strip() == MARKER:
        result = run("iw", "dev", monitor, "del", check=False)
        if result.returncode:
            failures.append(result.stderr.strip())
    if state.get("nm_changed"):
        if not (Path("/sys/class/net") / parent).exists() or phy_for(parent) != state["phy"]:
            failures.append("Original wireless adapter is missing; NetworkManager restoration deferred")
        else:
            result = run("nmcli", "device", "set", parent, "managed", "yes", check=False)
            if result.returncode:
                failures.append(result.stderr.strip())
            connection = state.get("connection", "")
            if connection and re.fullmatch(r"[a-fA-F0-9-]{36}", connection):
                if result.returncode == 0:
                    try:
                        wait_nm_available(parent)
                        result = run("nmcli", "--wait", "20", "connection", "up", "uuid", connection, "ifname", parent, check=False)
                        if result.returncode:
                            failures.append(result.stderr.strip())
                    except (RuntimeError, OSError, subprocess.SubprocessError) as error:
                        failures.append(str(error))
    if failures:
        raise RuntimeError("; ".join(failures))
    STATE.unlink(missing_ok=True)


def recovery_status():
    # Path.exists() hides permission errors in recent Python releases. The
    # service state is root-only; absence cannot be inferred by a desktop user.
    try:
        STATE.stat()
        return {"recovery_pending": True}
    except FileNotFoundError:
        return {"recovery_pending": False}
    except PermissionError:
        return {"recovery_pending": None,
                "recovery_note": "Radio state is root-only; run --doctor as root to check recovery"}


def doctor():
    cards = []
    for entry in Path("/sys/class/net").iterdir():
        if (entry / "phy80211").exists():
            device = (entry / "device").resolve()
            driver = device / "driver"
            cards.append({"interface": entry.name, "phy": (entry / "phy80211").resolve().name,
                          "driver": driver.resolve().name if driver.exists() else None,
                          **monitor_capabilities((entry / "phy80211").resolve().name),
                          "awdl_channels": {str(channel): channel_capability((entry / "phy80211").resolve().name, channel)
                                           for channel in AWDL_CHANNEL_FREQUENCIES}})
    ufw_enabled = None
    try:
        ufw_enabled = any(line.strip().lower() == 'enabled=yes'
                          for line in Path('/etc/ufw/ufw.conf').read_text().splitlines())
    except OSError:
        pass
    unit = 'nekodrop-awdl@.service'
    service_installed = any((Path(folder) / unit).is_file()
                            for folder in ('/etc/systemd/system', '/usr/lib/systemd/system', '/lib/systemd/system'))
    return {"platform": sys.platform, "uid": os.geteuid(), "wireless": cards,
            "tools": {name: shutil.which(name) for name in ("iw", "ip", "nmcli", "openssl", "systemctl")},
            "tun": Path("/dev/net/tun").exists(), "awdl0": Path("/sys/class/net/awdl0").exists(),
            "awdl_link_ready": awdl_link_ready(),
            "awdl_service_installed": service_installed,
            "firewall": {"ufw_config_enabled": ufw_enabled, "mta_tcp": "38771:38779", "mta_udp": "38772:38780",
                         "airdrop_tcp": "8771:8779,18771:18779,28771:28779", "airdrop_udp": "5353",
                         "airdrop_interface": "awdl0", "live_rules_checked": False,
                         "note": "AirDrop needs inbound IPv6 link-local TCP and mDNS on awdl0. BLE bypasses the IP firewall; MTA uses the selected LAN. Check live firewall rules as root."},
            **recovery_status(),
            "modes": ["dedicated", "on-demand"],
            "note": "On-demand pauses Wi-Fi until the service stops. Linux concurrent Wi-Fi/AWDL is not yet validated."}


def serve(args):
    if not args.interface:
        raise RuntimeError("Select the wireless interface explicitly with --interface")
    parent = interface(args.interface)
    phy = phy_for(parent)
    capabilities = monitor_capabilities(phy)
    if capabilities["active_monitor"] is False:
        # NL80211_FEATURE_ACTIVE_MONITOR guarantees ACKs to the monitor MAC.
        # A passive monitor can see discovery frames but cannot provide the
        # reliable unicast link needed by AirDrop. Check before disconnecting.
        raise RuntimeError(f"{parent} ({phy}) does not support active monitor (NL80211_FEATURE_ACTIVE_MONITOR); "
                           "AWDL requires a driver/adapter that acknowledges monitor-interface unicast frames")
    channel = channel_capability(phy, args.channel)
    if channel["available"] is False:
        raise RuntimeError(f"{parent} ({phy}) cannot initiate AWDL frames on channel {args.channel} "
                           f"({channel['frequency_mhz']} MHz): {channel['reason']}; choose a channel "
                           "that iw phy info reports without no-IR or disabled flags")
    if (Path("/sys/class/net") / MONITOR).exists():
        raise RuntimeError(f"{MONITOR} already exists; refusing to take over an existing interface")
    if Path("/sys/class/net/awdl0").exists():
        raise RuntimeError("awdl0 already exists; stop the other AWDL daemon first")
    owl = Path(args.owl).resolve()
    if not owl.is_file() or not os.access(owl, os.X_OK):
        raise RuntimeError("Patched OWL executable was not found: " + str(owl))
    connected = "Connected to " in run("iw", "dev", parent, "link").stdout
    if args.mode == "dedicated" and connected:
        raise RuntimeError("The selected adapter is connected to Wi-Fi; use explicit --mode on-demand to pause and restore it")
    state = {"interface": parent, "phy": phy, "monitor": MONITOR, "nm_changed": False, "connection": ""}
    if args.mode == "on-demand":
        if not shutil.which("nmcli"):
            raise RuntimeError("On-demand recovery currently requires NetworkManager (nmcli)")
        managed = run("nmcli", "-g", "GENERAL.NM-MANAGED", "device", "show", parent).stdout.strip()
        if managed != "yes":
            raise RuntimeError("On-demand requires a NetworkManager-managed adapter")
        state["connection"] = run("nmcli", "-g", "GENERAL.CON-UUID", "device", "show", parent).stdout.strip()
    write_state(state)
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, lambda *_: stop.set())
    process = None
    try:
        notify_systemd("STATUS=Preparing active monitor interface")
        if args.mode == "on-demand":
            # Record intent before the first mutation so ExecStopPost can recover after a crash.
            state["nm_changed"] = True
            write_state(state)
            if connected:
                run("nmcli", "--wait", "15", "device", "disconnect", parent)
            run("nmcli", "device", "set", parent, "managed", "no")
        # mac80211 reserves monitor TXQs only at interface creation. Creating a
        # passive interface first and letting OWL enable ACTIVE later fails
        # with EOPNOTSUPP on drivers using TXQs, including iwlmvm.
        run("iw", "phy", phy, "interface", "add", MONITOR, "type", "monitor", "flags", "active")
        run("ip", "link", "set", "dev", MONITOR, "alias", MARKER)
        print(f"Starting AWDL on {parent} ({args.mode}), channel {args.channel}", flush=True)
        # OWL reapplies the same ACTIVE flag before bringing the interface up.
        process = subprocess.Popen([str(owl), "-i", MONITOR, "-h", "awdl0", "-c", str(args.channel)])
        deadline = time.monotonic() + 20
        ready = False
        notify_systemd("STATUS=Waiting for OWL and awdl0 IPv6")
        while not stop.wait(0.5):
            if process.poll() is not None:
                raise RuntimeError(f"OWL exited with code {process.returncode}")
            if not ready:
                if awdl_link_ready():
                    notify_systemd("READY=1\nSTATUS=OWL running; awdl0 IPv6 ready (peer discovery unverified)")
                    print("AWDL link ready: awdl0 has a usable link-local IPv6 address; peer discovery remains unverified", flush=True)
                    ready = True
                elif time.monotonic() >= deadline:
                    raise RuntimeError("OWL did not bring up awdl0 with usable link-local IPv6 within 20 seconds")
    finally:
        failing = sys.exc_info()[0] is not None
        notify_systemd("STOPPING=1\nSTATUS=Stopping OWL and restoring wireless adapter")
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
        try:
            restore(state)
        except (RuntimeError, OSError, subprocess.SubprocessError) as error:
            if not failing:
                raise
            # Report recovery separately instead of hiding OWL's original
            # failure; ExecStopPost will retry the retained state.
            print(f"nekodrop-awdl: Wi-Fi recovery pending: {error}", file=sys.stderr, flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--doctor", action="store_true", help="Read-only hardware and dependency report")
    parser.add_argument("--restore", action="store_true", help="Recover only state previously changed by this service")
    parser.add_argument("--interface", type=interface)
    parser.add_argument("--mode", choices=("dedicated", "on-demand"), default="dedicated")
    parser.add_argument("--channel", type=int, choices=(6, 44, 149), default=6)
    parser.add_argument("--owl", default=str(Path(__file__).resolve().parent / "owl"))
    args = parser.parse_args()
    if args.doctor:
        print(json.dumps(doctor(), indent=2))
        return 0
    if os.geteuid() != 0:
        parser.error("AWDL radio setup needs root; run --doctor without privileges, or use the systemd service")
    os.umask(0o077)
    STATE.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (STATE.parent / "radio.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.restore:
            restore()
        else:
            if STATE.exists():
                restore()
            serve(args)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (RuntimeError, OSError, subprocess.SubprocessError) as error:
        print(f"nekodrop-awdl: {error}", file=sys.stderr)
        raise SystemExit(1)
