#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-only
set -euo pipefail
nekodrop_repo="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$nekodrop_repo"
nekodrop_radio=yes
nekodrop_install_deps=yes
case "$(uname -m)" in
  x86_64) nekodrop_rid=linux-x64 ;;
  aarch64) nekodrop_rid=linux-arm64 ;;
  *) printf '%s\n' 'Unsupported architecture; use x86_64 or aarch64.' >&2; exit 1 ;;
esac
for nekodrop_arg in "$@"; do
  case "$nekodrop_arg" in
    --skip-radio) nekodrop_radio=no ;;
    --no-python-deps) nekodrop_install_deps=no ;;
    *) printf 'Unknown argument: %s\n' "$nekodrop_arg" >&2; exit 1 ;;
  esac
done
nekodrop_dotnet="${NEKODROP_DOTNET:-}"
if [[ -z "$nekodrop_dotnet" ]]; then
  if command -v dotnet >/dev/null 2>&1; then
    nekodrop_dotnet="$(command -v dotnet)"
  elif [[ -x "$nekodrop_repo/.tools/dotnet/dotnet" ]]; then
    nekodrop_dotnet="$nekodrop_repo/.tools/dotnet/dotnet"
  else
    printf '%s\n' 'Install the .NET 8 SDK, or set NEKODROP_DOTNET to its absolute path. See docs/LINUX.md.' >&2
    exit 1
  fi
fi
if [[ ! -x .venv/bin/python ]]; then python3 -m venv .venv; fi
if [[ "$nekodrop_install_deps" == yes ]]; then
  .venv/bin/python -m pip install --disable-pip-version-check -r linux/requirements.txt
fi
nekodrop_stage_args=(--fetch)
if [[ "$nekodrop_radio" == yes ]]; then nekodrop_stage_args+=(--radio); fi
.venv/bin/python scripts/stage-linux.py "${nekodrop_stage_args[@]}"
export DOTNET_CLI_TELEMETRY_OPTOUT=1
"$nekodrop_dotnet" publish linux/backend/NekoDrop.Linux.csproj -c Release -r "$nekodrop_rid" \
  --self-contained true -p:DebugType=None -o dist/nekodrop --nologo
if [[ "$nekodrop_radio" == yes ]]; then
  nekodrop_cmake="$(command -v cmake || true)"
  if [[ -z "$nekodrop_cmake" && -x .venv/bin/cmake ]]; then nekodrop_cmake="$nekodrop_repo/.venv/bin/cmake"; fi
  if [[ -z "$nekodrop_cmake" ]]; then
    printf '%s\n' 'Install CMake 3.25+ (or .venv/bin/python -m pip install cmake) to build OWL.' >&2
    exit 1
  fi
  "$nekodrop_cmake" -S build/linux-deps/winawdl/upstream/owl -B build/linux-owl-release \
    -DCMAKE_BUILD_TYPE=Release '-DCMAKE_CXX_FLAGS=-include cstdint' -DCMAKE_POLICY_VERSION_MINIMUM=3.5
  "$nekodrop_cmake" --build build/linux-owl-release --parallel "${NEKODROP_BUILD_JOBS:-4}"
  cp build/linux-owl-release/daemon/owl dist/nekodrop/owl
  cp -a build/linux-deps/winawdl/upstream/owl/COPYING dist/nekodrop/LICENSE.owl
  cp -a build/linux-deps/winawdl/upstream/owl/radiotap/COPYING dist/nekodrop/LICENSE.radiotap
fi
cp linux/launcher.sh dist/nekodrop/nekodrop
cp linux/radio.py dist/nekodrop/radio.py
cp linux/radio_control.py dist/nekodrop/radio_control.py
cp linux/radio_probe.py dist/nekodrop/radio_probe.py
cp linux/requirements.txt dist/nekodrop/requirements.txt
cp -a linux/packaging dist/nekodrop/
cp linux/user_install.py dist/nekodrop/install.py
(
  cd build/linux-slirp-source
  bash autogen.sh
  ./configure
  make -j"${NEKODROP_BUILD_JOBS:-4}"
)
cp build/linux-slirp-source/slirp4netns dist/nekodrop/runtime/plugins/slirp4netns
nekodrop_ldc="${NEKODROP_LDC:-}"
if [[ -z "$nekodrop_ldc" ]]; then
  nekodrop_ldc="$(command -v ldc2 || true)"
  if [[ -z "$nekodrop_ldc" && -x .tools/ldc2-1.43.0-linux-x86_64/bin/ldc2 ]]; then
    nekodrop_ldc="$nekodrop_repo/.tools/ldc2-1.43.0-linux-x86_64/bin/ldc2"
  fi
fi
if [[ -z "$nekodrop_ldc" ]] || ! command -v cargo >/dev/null 2>&1; then
  printf '%s\n' 'The complete Linux build needs Rust 1.95+ and LDC (ldc2) for native Apple ID support.' >&2
  exit 1
fi
export CARGO_HOME="${NEKODROP_CARGO_HOME:-$nekodrop_repo/.tools/cargo}"
cargo build --release --locked --manifest-path build/linux-appleid/login/Cargo.toml
cp build/linux-appleid/login/target/release/appleid dist/nekodrop/runtime/appleid/appleid
"$nekodrop_ldc" -i -O2 -release -link-defaultlib-shared=false -Ibuild/linux-appleid/native/provision -Ibuild/linux-appleid/native/logging \
  -L--no-as-needed -L-lz -od=build/linux-appleid/nativeobj -of=dist/nekodrop/runtime/appleid/anisette-linux linux/appleid/anisette.d
chmod +x dist/nekodrop/nekodrop dist/nekodrop/radio.py
printf '\n%s\n' 'Built dist/nekodrop. Start with: ./dist/nekodrop/nekodrop'
