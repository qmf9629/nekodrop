# SPDX-License-Identifier: GPL-2.0-only
"""Qt desktop integrations that keep the protocol worker independent of the UI."""
import json
import os
from pathlib import Path
import sys

from PySide6.QtCore import QObject, QProcess, Qt, Signal
from PySide6.QtWidgets import QApplication, QLabel, QToolButton, QVBoxLayout, QWidget

from i18n import t


class Shortcuts(QObject):
    activated = Signal()
    status = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.process = QProcess(self)
        self.process.readyReadStandardOutput.connect(self.read)
        self.process.errorOccurred.connect(lambda _: self.status.emit(t("无法注册全局快捷键")))
        self.buffer, self.current = bytearray(), None

    def apply(self, enabled, keys):
        state = bool(enabled), keys
        if state == self.current:
            return
        self.stop()
        self.current = state
        if enabled:
            self.process.start(sys.executable, [str(Path(__file__).with_name("shortcut_worker.py")),
                                                "--trigger", keys, "--description", t("打开 nekodrop")])

    def read(self):
        self.buffer.extend(bytes(self.process.readAllStandardOutput()))
        if len(self.buffer) > 65536:
            self.buffer.clear()
            self.stop()
            return
        while b"\n" in self.buffer:
            line, _, self.buffer = self.buffer.partition(b"\n")
            try:
                message = json.loads(line)
                if message.get("event") == "activated":
                    token = message.get("activation_token")
                    if isinstance(token, str) and len(token) < 4096:
                        os.environ["XDG_ACTIVATION_TOKEN"] = token
                    self.activated.emit()
                elif message.get("event") == "ready":
                    self.status.emit(t("全局快捷键：{0}", message.get("trigger", "")))
                elif message.get("event") == "error":
                    self.status.emit(t("无法注册全局快捷键") + ": " + str(message.get("detail", "")))
                    self.process.write(b'{"do":"quit"}\n')
            except (ValueError, AttributeError):
                continue

    def stop(self):
        if self.process.state() != QProcess.NotRunning:
            self.process.write(b'{"do":"quit"}\n')
            if not self.process.waitForFinished(2500):
                self.process.kill()
                self.process.waitForFinished(1000)
        self.buffer.clear()


def default_target(protocol, peer, name):
    if protocol not in ("airdrop", "mta2", "localsend", "quickshare", "huawei"):
        return None
    key = peer if protocol == "localsend" else name.strip()
    if not key or not name or "\n" in key or "\n" in name:
        return None
    return "\n".join((protocol, key, name))


def match_defaults(targets, peers):
    """Resolve only unique targets; names are untrusted and may be ambiguous."""
    resolved, waiting, ambiguous = [], [], []
    for raw in dict.fromkeys(targets):
        if not isinstance(raw, str) or len(raw.split("\n")) != 3:
            continue
        protocol, key, _ = raw.split("\n")
        if not key or protocol not in ("airdrop", "mta2", "localsend", "quickshare", "huawei"):
            continue
        matches = [peer for peer, name, proto in peers if proto == protocol and (
            peer == key if protocol == "localsend" else name.strip().casefold() == key.casefold())]
        if len(matches) == 1:
            if matches[0] not in resolved:
                resolved.append(matches[0])
        elif len(matches) > 1:
            ambiguous.append(raw)
        else:
            waiting.append(raw)
    return resolved, waiting, ambiguous


class DropWindow(QWidget):
    dropped = Signal(list)
    opened = Signal()
    disabled = Signal()

    def __init__(self):
        super().__init__(None, Qt.Tool | Qt.WindowStaysOnTopHint)
        self.setWindowTitle("nekodrop")
        self.setAcceptDrops(True)
        self.setFixedSize(240, 160)
        self.stopping = False
        layout = QVBoxLayout(self)
        label = QLabel("拖放文件或网页链接到这里")
        label.setWordWrap(True)
        label.setAlignment(Qt.AlignCenter)
        layout.addWidget(label)
        self.hint = QLabel()
        self.hint.setWordWrap(True)
        self.hint.setTextFormat(Qt.PlainText)
        layout.addWidget(self.hint)
        button = QToolButton()
        button.setText("打开 nekodrop")
        button.clicked.connect(self.opened)
        layout.addWidget(button)
        screen = QApplication.primaryScreen()
        if screen is not None:
            available = screen.availableGeometry()
            self.move(available.right() - self.width() - 20, available.center().y() - self.height() // 2)

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event):
        urls = [url.toString() for url in event.mimeData().urls()]
        if urls:
            self.dropped.emit(urls)
            event.acceptProposedAction()

    def closeEvent(self, event):
        event.accept()
        if not self.stopping:
            self.disabled.emit()
