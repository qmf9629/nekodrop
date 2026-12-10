#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-only
set -euo pipefail

# Install the opt-in iwlmvm active-monitor experiment without replacing the
# distribution module. The overlay is scoped to one kernel tree and can be
# removed independently.

repo_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
default_artifact="${NEKODROP_IWLMVM_MODULE:-$repo_root/../artifacts/nekodrop/iwlmvm-7.3.8-1-cachyos.ko.zst}"
default_kernel="${NEKODROP_IWLMVM_KERNEL:-7.3.8-1-cachyos}"
overlay_name="nekodrop"
experiment_version="nekodrop-active-monitor-7.3.8-1"

usage() {
  cat <<'EOF'
Usage:
  install-iwlmvm-experiment.sh install [--kernel KERNEL] [--module PATH]
  install-iwlmvm-experiment.sh status  [--kernel KERNEL] [--module PATH]
  install-iwlmvm-experiment.sh remove  [--kernel KERNEL]

The install action copies a matching experimental iwlmvm module into an
updates/nekodrop overlay and rebuilds the module dependency index. The
experimental parameter is enabled by default only in this kernel-scoped
module. It never overwrites the distribution module or global modprobe config.
The module is loaded after the next boot; the current Wi-Fi connection is
not changed by this script.

Environment overrides:
  NEKODROP_IWLMVM_MODULE  module artifact path
  NEKODROP_IWLMVM_KERNEL  target kernel release
EOF
}

die() {
  printf 'error: %s\n' "$*" >&2
  exit 1
}

need_root() {
  [[ "$EUID" == 0 ]] || die "install/remove require root; run with sudo"
}

kernel="$default_kernel"
module="$default_artifact"
action=""

while (($#)); do
  case "$1" in
    install|status|remove)
      [[ -z "$action" ]] || die "only one action may be selected"
      action="$1"
      shift
      ;;
    --kernel)
      (($# >= 2)) || die "--kernel requires a value"
      kernel="$2"
      shift 2
      ;;
    --module)
      (($# >= 2)) || die "--module requires a value"
      module="$2"
      shift 2
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      die "unknown argument: $1"
      ;;
  esac
done

[[ -n "$action" ]] || { usage >&2; exit 2; }
[[ "$kernel" =~ ^[a-zA-Z0-9._+-]+$ ]] || die "invalid kernel release: $kernel"

module_tree="/usr/lib/modules/$kernel"
overlay_dir="$module_tree/updates/$overlay_name"
overlay_module="$overlay_dir/iwlmvm.ko.zst"

module_field() {
  modinfo -F "$1" "$2" 2>/dev/null || true
}

validate_artifact() {
  [[ -r "$module" ]] || die "module artifact not found: $module"
  command -v modinfo >/dev/null || die "modinfo is required"
  [[ "$(module_field name "$module")" == iwlmvm ]] || die "artifact is not an iwlmvm module: $module"
  [[ "$(module_field version "$module")" == "$experiment_version" ]] || die "module version marker does not match this experiment: $module"
  local vermagic
  vermagic="$(module_field vermagic "$module")"
  [[ "${vermagic%% *}" == "$kernel" ]] || die "module vermagic '$vermagic' does not match kernel '$kernel'"
  module_field parm "$module" | grep -Eq '(^|[[:space:]])active_monitor:' || \
    die "module does not expose the active_monitor parameter: $module"
}

show_status() {
  printf 'target kernel: %s\n' "$kernel"
  printf 'current kernel: %s\n' "$(uname -r)"
  printf 'artifact: %s\n' "$module"
  if [[ -r "$module" ]]; then
    printf 'artifact sha256: '; sha256sum "$module" | awk '{print $1}'
    printf 'artifact vermagic: %s\n' "$(module_field vermagic "$module")"
    printf 'artifact parameters: %s\n' "$(module_field parm "$module")"
  else
    printf 'artifact status: missing\n'
  fi
  if [[ -e "$overlay_module" ]]; then
    printf 'overlay: %s\n' "$overlay_module"
    printf 'overlay sha256: '; sha256sum "$overlay_module" | awk '{print $1}'
  else
    printf 'overlay: absent\n'
  fi
  if command -v modprobe >/dev/null; then
    printf '%s\n' 'modprobe resolution:'
    modprobe -S "$kernel" --show-depends iwlmvm 2>&1 || true
  fi
  if [[ -r /sys/module/iwlmvm/parameters/active_monitor ]]; then
    printf 'loaded active_monitor: '; cat /sys/module/iwlmvm/parameters/active_monitor
  else
    printf 'loaded active_monitor: module not loaded or parameter unavailable\n'
  fi
}

install_experiment() {
  need_root
  validate_artifact
  [[ -d "$module_tree" ]] || die "kernel module tree not found: $module_tree"
  [[ "$(uname -r)" == "$kernel" ]] || printf 'note: installing for %s while running %s; reboot into the target kernel before testing\n' "$kernel" "$(uname -r)"
  if [[ -e "$overlay_module" && "$(module_field version "$overlay_module")" != "$experiment_version" ]]; then
    die "refusing to overwrite a module not marked as the NekoDrop experiment: $overlay_module"
  fi

  install -d -m 0755 "$overlay_dir"
  install -m 0644 "$module" "$overlay_module.tmp"
  mv -f "$overlay_module.tmp" "$overlay_module"
  depmod -a "$kernel"

  local resolved
  resolved="$(modprobe -S "$kernel" --show-depends iwlmvm 2>/dev/null || true)"
  grep -Fq "updates/$overlay_name/iwlmvm.ko.zst" <<<"$resolved" || {
    printf '%s\n' "$resolved" >&2
    die "modprobe does not resolve iwlmvm to the experiment overlay"
  }
  printf 'installed experimental iwlmvm for %s\n' "$kernel"
  printf 'sha256: '; sha256sum "$overlay_module" | awk '{print $1}'
  printf '%s\n' 'The distribution module remains in kernel/. Reboot into the target kernel, then run status and radio.py --doctor.'
}

remove_experiment() {
  need_root
  rm -f "$overlay_module"
  rmdir "$overlay_dir" 2>/dev/null || true
  depmod -a "$kernel"
  printf 'removed experimental iwlmvm overlay for %s\n' "$kernel"
  printf '%s\n' 'If the experimental module is currently loaded, reboot before using AWDL again.'
}

case "$action" in
  install) install_experiment ;;
  status) show_status ;;
  remove) remove_experiment ;;
esac
