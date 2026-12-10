#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-only
set -euo pipefail
nekodrop_repo="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$nekodrop_repo"
nekodrop_python="${NEKODROP_PYTHON:-$nekodrop_repo/.venv/bin/python}"
if [[ ! -x dist/nekodrop/nekodrop-backend ]]; then
  printf '%s\n' 'Build the Linux distribution first.' >&2; exit 1
fi
mkdir -p build/linux-test-logs
"$nekodrop_python" scripts/test-linux-runtime.py dist/nekodrop
dist/nekodrop/nekodrop-backend --selftest
"$nekodrop_python" -m unittest discover -s linux/tests -v
export CARGO_HOME="${NEKODROP_CARGO_HOME:-$nekodrop_repo/.tools/cargo}"
cargo test --release --locked --manifest-path build/linux-appleid/login/Cargo.toml
"$nekodrop_python" -m unittest discover -s dist/nekodrop/runtime/airdrop/tests -v >build/linux-test-logs/airdrop.log 2>&1
tail -5 build/linux-test-logs/airdrop.log
"$nekodrop_python" scripts/test-mdns-compat.py dist/nekodrop/runtime/airdrop -v
"$nekodrop_python" scripts/test-engine-features.py dist/nekodrop/runtime/airdrop -v
"$nekodrop_python" dist/nekodrop/runtime/quickshare/quickshare-bridge.py --selftest >build/linux-test-logs/quickshare.log 2>&1
tail -6 build/linux-test-logs/quickshare.log
"$nekodrop_python" dist/nekodrop/runtime/huaweishare/huaweishare-bridge.py --selftest
if [[ -x build/linux-owl-release/tests/tests ]]; then build/linux-owl-release/tests/tests; fi
"$nekodrop_python" - <<'PY'
import os
import pathlib
import subprocess
import sys
import tempfile
with tempfile.TemporaryDirectory(prefix='nekodrop-gui-test-') as work:
    root = pathlib.Path(work)
    runtime = root / 'run'
    runtime.mkdir(mode=0o700)
    env = dict(os.environ, QT_QPA_PLATFORM='offscreen', XDG_CONFIG_HOME=str(root / 'config'),
               XDG_DATA_HOME=str(root / 'data'), XDG_RUNTIME_DIR=str(runtime))
    subprocess.run([sys.executable, 'dist/nekodrop/frontend/app.py', '--smoke-test'],
                   check=True, env=env, timeout=20)
    if not pathlib.Path('dist/nekodrop/linux-ui-smoke.png').is_file():
        raise SystemExit('Qt did not render its smoke-test window')
    print('PASS native Qt startup, backend IPC and rendering')
PY
bash -n scripts/build-linux.sh scripts/install-linux.sh scripts/restore-linux-wifi.sh scripts/test-linux-awdl.sh linux/launcher.sh linux/packaging/nekodrop-radio
printf '%s\n' 'Linux checks passed. Physical wireless transfers still require hardware validation.'
