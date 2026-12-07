#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Linux radio adapters around the unchanged shared Quick Share protocol worker."""
import argparse
import asyncio
import importlib.util
import os
from pathlib import Path
import signal
import sys
import threading

from quickshare_bluez import Bluetooth
from quickshare_hotspot import Hotspot


def load_bridge():
    path = Path(__file__).resolve().parent.parent / "quickshare/quickshare-bridge.py"
    spec = importlib.util.spec_from_file_location("nekodrop_quickshare_bridge", path)
    module = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(path.parent))
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


async def run(args, bridge):
    def log(message):
        print(message, file=sys.stderr, flush=True)

    worker = None
    def found(peer):
        if worker is not None:
            worker.record_ble_peer(peer.endpoint.hex(), peer.name, peer.device_type, peer.mac)

    radio = Bluetooth(args.name, log, found, lambda: worker.announce_nudge.set())
    hotspot = Hotspot(log) if args.hotspot else None
    await radio.start()
    if hotspot is not None:
        await hotspot.start()
    worker = bridge.Worker(args.name, args.address, Path(args.folder).resolve(), bt_proxy_port=radio.proxy_port,
                           hotspot_proxy=bridge.HotspotProxy(hotspot.port, hotspot.token) if hotspot else None)
    # Prefer the phone's hotspot. Linux can also host when role negotiation asks.
    worker.prefer_hotspot_client.set()
    ready = {}
    original_emit, emit_lock = bridge.emit, threading.Lock()

    def emit(event, **data):
        if event == "qs-bt-ready":
            ready.update(data)
        with emit_lock:
            original_emit(event, **data)

    bridge.emit = emit
    failures = []
    def serve():
        try:
            worker.run()
        except BaseException as error:
            failures.append(error)
        finally:
            worker.stop.set()

    thread = threading.Thread(target=serve, daemon=True, name="quickshare-protocol")
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, worker.stop.set)
    thread.start()
    previous, last_sync = None, 0
    try:
        while not worker.stop.is_set():
            if ready:
                # The privileged AWDL controller owns Wi-Fi while its interface
                # exists. Hotspot requests then retain RFCOMM/LAN fallback.
                awdl = os.environ.get("NEKODROP_AWDL_INTERFACE", "awdl0")
                owns_wifi = Path("/sys/class/net", awdl).exists()
                (worker.radio_yield.set if owns_wifi else worker.radio_yield.clear)()
                state = (worker.looking.is_set(), owns_wifi or bool(hotspot and hotspot.busy))
                if state != previous or loop.time() - last_sync >= 5:
                    await radio.sync(bytes.fromhex(ready["endpoint_id"]), int(ready["port"]), *state)
                    previous, last_sync = state, loop.time()
            await asyncio.sleep(0.2)
    finally:
        worker.stop.set()
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.remove_signal_handler(sig)
        if hotspot is not None:
            await hotspot.close()
        await radio.close()
        await asyncio.to_thread(thread.join, 5)
    if failures:
        raise failures[0]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--name", default="nekodrop")
    parser.add_argument("--address", action="append")
    parser.add_argument("--folder", default=str(Path.home() / "Downloads/nekodrop"))
    parser.add_argument("--hotspot", action="store_true")
    parser.add_argument("--selftest", action="store_true")
    args = parser.parse_args()
    bridge = load_bridge()
    if args.selftest:
        bridge.self_test()
    else:
        asyncio.run(run(args, bridge))


if __name__ == "__main__":
    main()
