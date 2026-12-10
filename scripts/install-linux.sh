#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-only
set -euo pipefail
nekodrop_repo="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
nekodrop_source="$nekodrop_repo/dist/nekodrop"
if [[ "${1:---user}" != --uninstall-user && "${1:---user}" != --rollback-user && ! -x "$nekodrop_source/nekodrop-backend" ]]; then
  printf '%s\n' 'Run scripts/build-linux.sh before installing.' >&2; exit 1
fi
case "${1:---user}" in
  --user)
    exec python3 "$nekodrop_repo/linux/user_install.py" install --source "$nekodrop_source"
    ;;
  --rollback-user)
    exec python3 "$nekodrop_repo/linux/user_install.py" rollback
    ;;
  --uninstall-user)
    exec python3 "$nekodrop_repo/linux/user_install.py" uninstall
    ;;
  --system-radio)
    if [[ "$EUID" != 0 ]]; then printf '%s\n' 'The radio service installation needs root.' >&2; exit 1; fi
    if [[ ! -x "$nekodrop_source/owl" ]]; then printf '%s\n' 'Rebuild without --skip-radio first.' >&2; exit 1; fi
    install -Dm755 "$nekodrop_source/owl" /usr/lib/nekodrop/owl
    install -Dm755 "$nekodrop_repo/linux/radio.py" /usr/lib/nekodrop/radio.py
    install -Dm755 "$nekodrop_repo/linux/radio_control.py" /usr/lib/nekodrop/radio_control.py
    install -Dm644 "$nekodrop_repo/linux/radio_probe.py" /usr/lib/nekodrop/radio_probe.py
    install -Dm755 "$nekodrop_repo/linux/packaging/nekodrop-radio" /usr/bin/nekodrop-radio
    install -Dm644 "$nekodrop_repo/linux/packaging/nekodrop-awdl@.service" /usr/lib/systemd/system/nekodrop-awdl@.service
    if [[ ! -f /etc/nekodrop/radio.conf ]]; then
      install -Dm600 "$nekodrop_repo/linux/packaging/radio.conf" /etc/nekodrop/radio.conf
    fi
    systemctl daemon-reload
    printf '%s\n' 'Installed radio service and nekodrop-radio. Existing radio.conf is preserved.' \
      'Timed test (channel 6, 5 minutes): sudo nekodrop-radio test <interface>' \
      'Restore Wi-Fi now: sudo nekodrop-radio restore <interface>'
    ;;
  --system-firewall)
    if [[ "$EUID" != 0 ]]; then printf '%s\n' 'The firewall profile installation needs root.' >&2; exit 1; fi
    install -Dm644 "$nekodrop_source/packaging/ufw-nekodrop" /etc/ufw/applications.d/nekodrop
    printf '%s\n' 'Installed UFW application profiles. No rules were opened. Allow only the chosen LAN subnet or AWDL interface.'
    ;;
  *) printf '%s\n' 'Usage: scripts/install-linux.sh [--user|--rollback-user|--uninstall-user|--system-radio|--system-firewall]' >&2; exit 1 ;;
esac
