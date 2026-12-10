#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Stage pinned upstream engines and apply the same patches as Windows builds."""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys

REPO = Path(__file__).resolve().parent.parent
PINS = {
    "winawdl": ("https://github.com/raph559/winawdl.git", "0db7031589dc2bca03c0893db341176376962047"),
    "owl": ("https://github.com/seemoo-lab/owl.git", "da255a70f221784c836d943dd3f243bc798f223b"),
    "quickshare-cli": ("https://github.com/adityatelange/quickshare-cli-py.git", "891c73b88720587470cec602bfe5a9cc321ef25a"),
    "androp": ("https://github.com/TakeruF/androp.git", "e16323d9adfc14af0683b5e8f602a14760516e45"),
    "wirdrop": ("https://github.com/JungyoKim/WirDrop.git", "7c5308ca7fb9ee3d375e4c4ca93f7f9d6a7542a6"),
    "provision": ("https://github.com/Dadoum/Provision.git", "7717ce1f7b3c9779fe9982005d07b6665071a239"),
    "slf4d": ("https://github.com/andrewlalis/slf4d.git", "06f1c916387690c74816e8f0c7442681cd7c7242"),
    "slirp4netns": ("https://github.com/rootless-containers/slirp4netns.git", "944fa94090e1fd1312232cbc0e6b43585553d824"),
}


def run(*args):
    subprocess.run([str(a) for a in args], check=True, cwd=REPO)


def fetch(name, url, pin, allow_fetch):
    path = REPO / "third_party" / name
    if not path.exists():
        if not allow_fetch:
            raise SystemExit(f"Missing {name}; run with --fetch")
        path.mkdir(parents=True)
        run("git", "-C", path, "init", "-q")
        run("git", "-C", path, "remote", "add", "origin", url)
        run("git", "-C", path, "fetch", "--depth=1", "origin", pin)
        run("git", "-C", path, "checkout", "--detach", "-q", "FETCH_HEAD")
    actual = subprocess.check_output(["git", "-C", str(path), "rev-parse", "HEAD"], text=True).strip()
    dirty = subprocess.check_output(["git", "-C", str(path), "status", "--porcelain", "--untracked-files=no"], text=True)
    if actual != pin or dirty:
        raise SystemExit(f"{path} must be clean at {pin}; refusing to overwrite it")
    if name == "owl" and not (path / "radiotap/radiotap.c").exists():
        if not allow_fetch:
            raise SystemExit("OWL submodules are missing; run with --fetch")
        run("git", "-C", path, "submodule", "update", "--init", "--recursive")
    return path


def copy(source, target):
    if source.is_dir():
        shutil.copytree(source, target, dirs_exist_ok=True, ignore=shutil.ignore_patterns(".git", "__pycache__", "*.pyc"))
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fetch", action="store_true")
    parser.add_argument("--output", type=Path, default=REPO / "dist/nekodrop")
    parser.add_argument("--radio", action="store_true")
    args = parser.parse_args()
    sources = {name: fetch(name, *pin, args.fetch) for name, pin in PINS.items()}
    output = args.output.resolve()
    runtime = output / "runtime"
    # Only generated workers are replaced; never touch configuration or received files.
    for folder in ("airdrop", "bluetooth", "quickshare", "huaweishare"):
        target = runtime / folder
        if target.exists():
            shutil.rmtree(target)
    copy(sources["winawdl"] / "airdrop", runtime / "airdrop")
    run(sys.executable, REPO / "scripts/patch-engine.py", runtime / "airdrop")
    copy(REPO / "installer/nekodrop_identity.py", runtime / "airdrop/nekodrop_identity.py")
    copy(REPO / "linux/airdrop", runtime / "airdrop")
    copy(REPO / "linux/bluetooth", runtime / "bluetooth")
    copy(sources["quickshare-cli"] / "src/quickshare", runtime / "quickshare/quickshare")
    copy(REPO / "installer/quickshare-bridge.py", runtime / "quickshare/quickshare-bridge.py")
    copy(sources["quickshare-cli"] / "LICENSE", runtime / "quickshare/LICENSE.quickshare-cli.txt")
    run(sys.executable, REPO / "scripts/patch-quickshare.py", runtime / "quickshare/quickshare/send.py")
    huawei = runtime / "huaweishare"
    for name in ("huawei_runtime.py", "huawei_tcp.py"):
        copy(sources["androp"] / "Sources" / name, huawei / "androp/Sources" / name)
    for name in ("transfer-probe", "receive-probe", "receive-channels", "auth-probe", "file-batch"):
        copy(sources["androp"] / f"scripts/huawei-{name}.py", huawei / f"androp/scripts/huawei-{name}.py")
    copy(REPO / "installer/huaweishare/shims", huawei / "androp/Sources")
    for name in ("huaweishare-bridge.py", "win_compat.py"):
        copy(REPO / "installer/huaweishare" / name, huawei / name)
    # Linux rename must preserve RENAME_EXCL semantics (os.rename overwrites on POSIX).
    compat = huawei / "win_compat.py"
    text = compat.read_text()
    text = text.replace("    os.rename(source, destination)\n", "    os.link(source, destination)\n    os.unlink(source)\n")
    text = text.replace("base = os.environ.get('LOCALAPPDATA') or str(Path.home())",
                        "base = os.environ.get('XDG_DATA_HOME') or str(Path.home() / '.local' / 'share')")
    compat.write_text(text)
    copy(sources["androp"] / "LICENSE", huawei / "LICENSE.androp.txt")
    copy(sources["androp"] / "NOTICE.en.md", huawei / "NOTICE.androp.md")
    copy(REPO / "linux/frontend", output / "frontend")
    copy(REPO / "linux/integration", runtime / "integration")
    run(sys.executable, REPO / "scripts/stage-plugins-linux.py")
    copy(REPO / "linux/plugins", runtime / "plugins")
    slirp = REPO / "build/linux-slirp-source"
    if slirp.exists():
        shutil.rmtree(slirp)
    # git archive excludes generated local build files and keeps third_party clean.
    import io
    import tarfile
    archive = subprocess.check_output(["git", "-C", str(sources["slirp4netns"]), "archive", "HEAD"])
    with tarfile.open(fileobj=io.BytesIO(archive)) as package:
        package.extractall(slirp, filter="data")
    copy(slirp / "COPYING", runtime / "plugins/LICENSE.slirp4netns")
    copy(slirp / "vendor/parson/LICENSE", runtime / "plugins/LICENSE.parson")
    run(sys.executable, REPO / "scripts/stage-appleid-linux.py", "--wirdrop", sources["wirdrop"],
        "--provision", sources["provision"], "--logging", sources["slf4d"],
        "--build", REPO / "build/linux-appleid", "--runtime", runtime / "appleid")
    copy(REPO / "app/client/Locales", output / "frontend/locales")
    for theme in (REPO / "app/client/Themes").glob("*.nekotheme"):
        copy(theme, output / "frontend/themes" / theme.name)
    copy(REPO / "app/assets/nekodrop.png", output / "nekodrop.png")
    copy(REPO / "LICENSE", output / "LICENSE")
    (output / "sources.json").write_text(json.dumps({name: {"url": pin[0], "revision": pin[1]} for name, pin in PINS.items()}, indent=2) + "\n")
    if args.radio:
        # The entire upstream patcher runs against disposable copies, including all RX safety fixes.
        staged = REPO / "build/linux-deps/winawdl"
        if staged.exists():
            shutil.rmtree(staged)
        copy(sources["winawdl"], staged)
        copy(sources["owl"], staged / "upstream/owl")
        run(sys.executable, REPO / "scripts/patch-awdl.py", staged)
        netutils = staged / "upstream/owl/daemon/netutils.c"
        text = netutils.read_text()
        text = text.replace("struct nl_addr *nl_ipaddr, *nl_llcaddr;", "struct nl_addr *nl_ipaddr = NULL, *nl_llcaddr = NULL;")
        text = text.replace("struct nl_addr *nl_ipaddr;", "struct nl_addr *nl_ipaddr = NULL;")
        text = text.replace("struct nl_msg *m;", "struct nl_msg *m = NULL;")
        text = text.replace("struct nl_cb *cb;", "struct nl_cb *cb = NULL;")
        netutils.write_text(text)
    print(f"Linux engines staged in {runtime}")


if __name__ == "__main__":
    main()
