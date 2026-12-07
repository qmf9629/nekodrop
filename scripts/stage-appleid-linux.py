#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Stage the portable WirDrop login and local Provision ADI helper."""
import argparse
from pathlib import Path
import re
import shutil
import subprocess
import sys

REPO = Path(__file__).resolve().parent.parent


def stage(wirdrop, provision, logging, build, runtime):
    login = build / "login"
    login.mkdir(parents=True, exist_ok=True)
    upstream = build / "patched-upstream"
    shutil.copytree(wirdrop / "crates/appleid/src", upstream / "crates/appleid/src", dirs_exist_ok=True)
    subprocess.run([sys.executable, str(REPO / "scripts/patch-appleid.py"), str(upstream)], check=True)
    shutil.copytree(upstream / "crates/appleid/src", login / "src", dirs_exist_ok=True)
    manifest = (wirdrop / "crates/appleid/Cargo.toml").read_text()
    manifest = manifest.replace('[dependencies]', '[workspace]\n\n[dependencies]\nlibc = "0.2"')
    (login / "Cargo.toml").write_text(manifest)
    lock = REPO / "linux/appleid/Cargo.lock"
    if lock.exists():
        shutil.copy2(lock, login / "Cargo.lock")
    original = (login / "src/anisette.rs").read_text()
    shared = original[original.index("    fn ask("):original.index("\n}\n\nfn local_app_data")]
    clock = original[original.index("pub fn utc_now()"):]
    template = (REPO / "linux/appleid/anisette.rs").read_text()
    (login / "src/anisette.rs").write_text(template.replace("/* SHARED_METHODS */", shared).replace("/* SHARED_CLOCK */", clock))
    shutil.copy2(REPO / "linux/appleid/secret.rs", login / "src/secret.rs")
    http = login / "src/http.rs"
    http.write_text(http.read_text().replace('../../../vendor/owly-airdrop/src/proto/apple_root_ca.der', 'apple_root_ca.der'))
    shutil.copy2(wirdrop / "vendor/owly-airdrop/src/proto/apple_root_ca.der", login / "src/apple_root_ca.der")
    aidc = login / "src/aidc.rs"
    text = aidc.read_text()
    start = text.index('    use std::os::windows::process::CommandExt;', text.index('fn write_identity('))
    end = text.index('    let hashes = record_hashes(record)?;', start)
    text = text[:start] + '''    use std::os::unix::fs::PermissionsExt;
    std::fs::create_dir_all(dir).map_err(|e| e.to_string())?;
    std::fs::set_permissions(dir, std::fs::Permissions::from_mode(0o700)).map_err(|e| e.to_string())?;
''' + text[end:]
    aidc.write_text(text)
    # Windows-only ACL helpers are superseded by Linux directory permissions.
    text = aidc.read_text()
    start = text.find('fn current_user_sid(')
    if start >= 0:
        attribute = text.rfind('\n', 0, start)
        end = text.index('\n}', start) + 2
        aidc.write_text(text[:attribute] + text[end:])
    main = login / "src/main.rs"
    main.write_text(main.read_text().replace('async fn main() {', 'async fn main() {\n    unsafe { libc::umask(0o077); }'))
    gsa = login / "src/gsa.rs"
    text = gsa.read_text().replace('<PC> <Windows;10.0.26100;> <com.apple.AuthKit/1 (com.apple.iCloud/7.21)>',
                                   '<MacBookPro13,2> <macOS;13.1;22C65> <com.apple.AuthKit/1 (com.apple.dt.Xcode/3594.4.19)>')
    gsa.write_text(text)
    # The core ADI loader is used without Provision's HTTP client. Apple HTTPS,
    # response parsing and provisioning stay in the shared, TLS-verified code.
    native = build / "native"
    shutil.copytree(provision / "lib", native / "provision", dirs_exist_ok=True)
    shutil.copytree(logging / "source", native / "logging", dirs_exist_ok=True)
    adi = native / "provision/provision/adi.d"
    text = adi.read_text()
    text = text[:text.index('public class Device {')] + text[text.index('void unwrapADIError('):]
    text = text.replace('import requests;', '')
    text = re.sub(r'version \(LibPlist\) \{.*?\n\} else \{.*?\n\}', '', text, count=1, flags=re.S)
    adi.write_text(text)
    shutil.copy2(REPO / "linux/appleid/anisette.d", native / "main.d")
    runtime.mkdir(parents=True, exist_ok=True)
    for path in (REPO / "linux/appleid").glob("*.py"):
        shutil.copy2(path, runtime / path.name)
    for source, name in ((wirdrop / "LICENSE", "LICENSE.WirDrop"), (provision / "COPYING-LGPLv2", "LICENSE.Provision"),
                         (logging / "LICENSE", "LICENSE.slf4d")):
        shutil.copy2(source, runtime / name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("wirdrop", "provision", "logging", "build", "runtime"):
        parser.add_argument("--" + name, type=Path, required=True)
    stage(**vars(parser.parse_args()))
