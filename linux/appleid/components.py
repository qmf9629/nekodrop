# SPDX-License-Identifier: GPL-2.0-only
"""Fetch two pinned ADI libraries from Apple's official Android Music package."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import tempfile
import urllib.request
import zipfile

URL = "https://apps.mzstatic.com/content/android-apple-music-apk/applemusic.apk"
APK_SHA256 = "9aab4e3bfd44b509dd657b030d46df536c5592512c256fc59012cce47a2e9c9c"
LIBRARIES = {
    "x86_64": {"libCoreADI.so": "ece4ffa6bbe4239e8f0d4714da57e62ce5e3c581d19553a83d78ac897783b905",
               "libstoreservicescore.so": "d8be230df34c0044758d43e33a8dabd3236b9a4258c4d48cb366911224d52f68"},
    "arm64-v8a": {"libCoreADI.so": "9d5b557cf3faf88c34c394ab2cd7fc1a3b4acf3aed51f28cd0bc093858107c22",
                  "libstoreservicescore.so": "bd335e6963ba5ae2f5babca613435ad56d2660a9aee37df35f876c458d105ce4"},
}


def components_home():
    value = Path(os.environ.get("XDG_DATA_HOME", ""))
    return (value if value.is_absolute() else Path.home() / ".local/share") / "nekodrop/apple-components"


def architecture():
    arch = {"x86_64": "x86_64", "aarch64": "arm64-v8a", "arm64": "arm64-v8a"}.get(platform.machine())
    if arch is None:
        raise RuntimeError("Local Apple ADI supports x86_64 and arm64 Linux")
    return arch


def verified(folder, arch):
    for name, expected in LIBRARIES[arch].items():
        path = folder / name
        if not path.is_file() or path.is_symlink() or path.stat().st_size > 8 * 1024 * 1024:
            return False
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
                return False
    return True


def install_apk(source, folder, arch):
    with Path(source).open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != APK_SHA256:
            raise ValueError("The Apple Music package did not match the pinned SHA-256; no code was loaded")
    with zipfile.ZipFile(source) as archive:
        for name, expected in LIBRARIES[arch].items():
            entry = archive.getinfo(f"lib/{arch}/{name}")
            if entry.file_size > 8 * 1024 * 1024:
                raise ValueError("Apple ADI library is too large")
            data = archive.read(entry)
            if hashlib.sha256(data).hexdigest() != expected:
                raise ValueError("Apple ADI library digest mismatch")
            (folder / name).write_bytes(data)
    (folder / "source.json").write_text(json.dumps(dict(url=URL, apk_sha256=APK_SHA256, libraries=LIBRARIES[arch]), indent=2))


def prepare(progress=lambda message: None, apk=None):
    root, arch = components_home(), architecture()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    target = root / arch
    with os.fdopen(os.open(root / "prepare.lock", os.O_CREAT | os.O_RDWR | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600), "rb+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if verified(target, arch):
            return target
        with tempfile.TemporaryDirectory(prefix=".prepare-", dir=root) as work:
            work = Path(work)
            source = Path(apk) if apk else work / "applemusic.apk"
            if apk is None:
                progress("Downloading Apple ADI components (Apple Music, about 136 MiB)")
                request = urllib.request.Request(URL, headers={"User-Agent": "nekodrop-linux"})
                with urllib.request.urlopen(request, timeout=30) as response, source.open("wb") as stream:
                    downloaded, reported = 0, 0
                    while data := response.read(1024 * 1024):
                        downloaded += len(data)
                        if downloaded > 192 * 1024 * 1024:
                            raise ValueError("Apple Music download exceeded its size limit")
                        stream.write(data)
                        if downloaded - reported >= 8 * 1024 * 1024:
                            progress(f"Apple ADI components: {downloaded // (1024 * 1024)} MiB")
                            reported = downloaded
            staging = work / "libraries"
            staging.mkdir(mode=0o700)
            install_apk(source, staging, arch)
            # An existing broken directory is kept until both new libraries have
            # been verified. The lock serializes preparation across profiles.
            previous = root / (arch + ".previous")
            if previous.exists():
                shutil.rmtree(previous)
            if target.exists():
                target.replace(previous)
            staging.replace(target)
            if previous.exists():
                shutil.rmtree(previous)
        return target
