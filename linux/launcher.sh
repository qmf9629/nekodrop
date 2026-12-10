#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-only
set -euo pipefail
umask 077
nekodrop_launcher_path="$(readlink -f -- "${BASH_SOURCE[0]}")"
nekodrop_app_root="$(cd -- "$(dirname -- "$nekodrop_launcher_path")" && pwd)"
nekodrop_python="${NEKODROP_PYTHON:-}"
if [[ -z "$nekodrop_python" ]]; then
  if [[ -x "$nekodrop_app_root/.venv/bin/python" ]]; then
    nekodrop_python="$nekodrop_app_root/.venv/bin/python"
  elif [[ -x "$nekodrop_app_root/../../.venv/bin/python" ]]; then
    nekodrop_python="$nekodrop_app_root/../../.venv/bin/python"
  else
    nekodrop_python=python3
  fi
fi
export NEKODROP_PYTHON="$nekodrop_python"
export NEKODROP_RUNTIME="$nekodrop_app_root/runtime"
case "${1:-}" in
  --headless) shift; exec "$nekodrop_app_root/nekodrop-backend" "$@" ;;
  --selftest) exec "$nekodrop_app_root/nekodrop-backend" --selftest ;;
  --network-info) exec "$nekodrop_app_root/nekodrop-backend" --network-info ;;
esac
if [[ "${1:-}" == --doctor ]]; then
  shift
  exec "$nekodrop_python" "$nekodrop_app_root/radio.py" --doctor "$@"
fi
exec "$nekodrop_python" "$nekodrop_app_root/frontend/app.py" "$@"
