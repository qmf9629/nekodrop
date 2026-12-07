# SPDX-License-Identifier: GPL-2.0-only
"""User-owned freedesktop login entry; never starts the privileged radio."""
import os
from pathlib import Path
import tempfile

APP_ID = "io.github.qmf9629.nekodrop"


def config_home():
    value = os.environ.get("XDG_CONFIG_HOME", "")
    return Path(value) if value and Path(value).is_absolute() else Path.home() / ".config"


def autostart_path():
    return config_home() / "autostart" / (APP_ID + ".desktop")


def autostart_enabled():
    try:
        text = autostart_path().read_text()
        return "Hidden=true" not in text and "X-GNOME-Autostart-enabled=false" not in text
    except OSError:
        return False


def exec_path(launcher):
    program = str(Path(launcher).resolve())
    if any(c in program for c in "\n\r\x00"):
        raise ValueError("The launcher path contains a control character")
    # Desktop strings and Exec quoting are two separate escaping layers.
    for char in ("\\", '"', chr(96), "$"):
        program = program.replace(char, "\\" + char)
    program = program.replace("%", "%%").replace("\\", "\\\\")
    return f'/usr/bin/env -- "{program}"'


def desktop_entry(launcher, background=False):
    # GIO checks the executable before expanding %% field codes. Keep the
    # executable fixed so installations in paths containing % launch too.
    arguments = "--background" if background else "%F"
    return ('[Desktop Entry]\nType=Application\nName=nekodrop\n'
            f'Exec={exec_path(launcher)} {arguments}\nIcon={APP_ID}\nTerminal=false\n'
            + ('X-GNOME-Autostart-enabled=true\n' if background else
               'Categories=Network;FileTransfer;\nStartupNotify=true\nMimeType=application/x-nekodrop-plugin;application/x-nekodrop-theme;\n'))


def dolphin_entry(launcher):
    return ('[Desktop Entry]\nType=Service\nMimeType=application/octet-stream;\n'
            'X-KDE-ServiceTypes=KonqPopupMenu/Plugin\nActions=send;\nX-KDE-Priority=TopLevel\n'
            '[Desktop Action send]\nName=Send with nekodrop\nName[zh_CN]=使用 nekodrop 发送\n'
            f'Icon={APP_ID}\nExec={exec_path(launcher)} %F\n')


def set_autostart(enabled, launcher):
    target = autostart_path()
    if not enabled:
        target.unlink(missing_ok=True)
        return
    entry = desktop_entry(launcher, background=True)
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temporary = tempfile.mkstemp(prefix=".nekodrop-", dir=target.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(entry)
        os.replace(temporary, target)
    finally:
        Path(temporary).unlink(missing_ok=True)
