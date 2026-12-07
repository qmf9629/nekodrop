#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-only
set -euo pipefail
nekodrop_repo="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
nekodrop_source="$nekodrop_repo/dist/nekodrop"
if [[ ! -x "$nekodrop_source/nekodrop-backend" ]]; then
  printf '%s\n' 'Run scripts/build-linux.sh before installing.' >&2; exit 1
fi
case "${1:---user}" in
  --user)
    if [[ "$EUID" == 0 ]]; then printf '%s\n' 'Run --user as your desktop user.' >&2; exit 1; fi
    nekodrop_data="${XDG_DATA_HOME:-$HOME/.local/share}"
    nekodrop_target="$nekodrop_data/nekodrop/app"
    mkdir -p "$nekodrop_target" "$HOME/.local/bin" "$nekodrop_data/applications" "$nekodrop_data/icons/hicolor/256x256/apps"
    cp -a "$nekodrop_source/." "$nekodrop_target/"
    if [[ ! -x "$nekodrop_target/.venv/bin/python" ]]; then python3 -m venv "$nekodrop_target/.venv"; fi
    "$nekodrop_target/.venv/bin/python" -m pip install --disable-pip-version-check -r "$nekodrop_target/requirements.txt"
    ln -sfn "$nekodrop_target/nekodrop" "$HOME/.local/bin/nekodrop"
    cp "$nekodrop_target/nekodrop.png" "$nekodrop_data/icons/hicolor/256x256/apps/io.github.qmf9629.nekodrop.png"
    # Desktop Exec follows the freedesktop quoted-argument syntax, including paths with spaces.
    python3 - "$nekodrop_target/nekodrop" "$nekodrop_data/applications/io.github.qmf9629.nekodrop.desktop" <<'PY'
import sys
from pathlib import Path
program = sys.argv[1].replace('\\', '\\\\').replace('"', '\\"').replace('`', '\\`').replace('$', '\\$').replace('%', '%%')
Path(sys.argv[2]).write_text('[Desktop Entry]\nType=Application\nName=nekodrop\nComment=Share files with nearby devices\n'
    'Comment[zh_CN]=与附近的设备分享文件\nExec="' + program + '" %F\nIcon=io.github.qmf9629.nekodrop\n'
    'Terminal=false\nCategories=Network;FileTransfer;\nStartupNotify=true\nMimeType=application/octet-stream;\n')
PY
    printf 'Installed desktop app to %s\n' "$nekodrop_target"
    ;;
  --system-radio)
    if [[ "$EUID" != 0 ]]; then printf '%s\n' 'The radio service installation needs root.' >&2; exit 1; fi
    if [[ ! -x "$nekodrop_source/owl" ]]; then printf '%s\n' 'Rebuild without --skip-radio first.' >&2; exit 1; fi
    install -Dm755 "$nekodrop_source/owl" /usr/lib/nekodrop/owl
    install -Dm755 "$nekodrop_source/radio.py" /usr/lib/nekodrop/radio.py
    install -Dm644 "$nekodrop_repo/linux/packaging/nekodrop-awdl@.service" /usr/lib/systemd/system/nekodrop-awdl@.service
    if [[ ! -f /etc/nekodrop/radio.conf ]]; then
      install -Dm600 "$nekodrop_repo/linux/packaging/radio.conf" /etc/nekodrop/radio.conf
    fi
    systemctl daemon-reload
    printf '%s\n' 'Installed radio service. Configure /etc/nekodrop/radio.conf, then start nekodrop-awdl@<interface>.'
    ;;
  *) printf '%s\n' 'Usage: scripts/install-linux.sh [--user|--system-radio]' >&2; exit 1 ;;
esac
