# SPDX-License-Identifier: GPL-2.0-only
"""Linux host adapter for nekodrop's patched, pinned AirDrop engine."""
import os
from pathlib import Path
import socket
import sys
import threading

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "bluetooth"))
import netif
import sender
import identity
from linux_beacon import Beacon


def interface_index(alias):
    try:
        return socket.if_nametoindex(alias)
    except OSError:
        return None


def link_local_address(index):
    # /proc is authoritative even when no multicast route has been installed yet.
    try:
        for line in Path("/proc/net/if_inet6").read_text().splitlines():
            address, idx, _, scope, flags, _ = line.split()
            if int(idx, 16) == index and scope == "20" and not int(flags, 16) & 0x40:
                return socket.inet_ntop(socket.AF_INET6, bytes.fromhex(address))
    except OSError:
        pass
    return None


def keys_directory():
    home = os.environ.get("XDG_DATA_HOME", "")
    base = Path(home) if home and Path(home).is_absolute() else Path.home() / ".local/share"
    return str(base / "nekodrop" / "airdrop" / "keys")


netif.interface_index = interface_index
netif.link_local_address = link_local_address
identity.default_keys_dir = keys_directory
sender.Beacon = Beacon


def adapt_engine():
    import engine
    original = engine.Engine

    class LinuxEngine(original):
        def __init__(self, args, events):
            super().__init__(args, events)
            self.visible = os.environ.get("NEKODROP_DISCOVERABLE", "1") != "0"
            self.visibility_lock = threading.RLock()
            start = self.receiving.start

            def start_visible(*args):
                with self.visibility_lock:
                    if self.visible:
                        start(*args)
            self.receiving.start = start_visible

        def start(self):
            self.events.say("link", up=bool(self._found()))
            super().start()

        def set(self, command):
            super().set(command)
            if "discoverable" in command:
                with self.visibility_lock:
                    self.visible = bool(command["discoverable"])
                    if not self.visible:
                        self.receiving.stop()

    engine.Engine = LinuxEngine
    return engine

if __name__ == "__main__":
    # Certificates and private keys created by upstream retain user-only permissions.
    os.umask(0o077)
    engine = adapt_engine()
    raise SystemExit(engine.main())
