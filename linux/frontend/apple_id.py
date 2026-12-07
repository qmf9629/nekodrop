# SPDX-License-Identifier: GPL-2.0-only
"""Interactive Apple ID login; secrets travel only over the private worker pipe."""
import json
import os
from pathlib import Path
import re
import sys

from PySide6.QtCore import QProcess, QProcessEnvironment, Qt, Signal
from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout,
                               QLabel, QLineEdit, QPushButton, QVBoxLayout)

from i18n import localizer, t


def managed_profile(identity):
    value = Path(os.environ.get("XDG_DATA_HOME", ""))
    root = (value if value.is_absolute() else Path.home() / ".local/share") / "nekodrop/appleid"
    path = Path(identity)
    return path.parent.name if (path.name == "identity" and path.parent.parent == root and
                               re.fullmatch(r"[a-f0-9]{32}", path.parent.name)) else None


def latest_profile():
    value = Path(os.environ.get("XDG_DATA_HOME", ""))
    root = (value if value.is_absolute() else Path.home() / ".local/share") / "nekodrop/appleid"
    try:
        profile = json.loads((root / "latest.json").read_text())["profile"]
        if re.fullmatch(r"[a-f0-9]{32}", profile) and (root / profile).is_dir():
            return profile
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


class AppleIdDialog(QDialog):
    identity_ready = Signal(str)

    def __init__(self, runtime, identity="", parent=None):
        super().__init__(parent)
        self.setWindowTitle("登录 Apple ID")
        self.resize(540, 380)
        self.runtime, self.profile = Path(runtime), managed_profile(identity) or latest_profile()
        self.buffer, self.completed, self.closing = bytearray(), False, False
        outer = QVBoxLayout(self)
        note = QLabel("登录通过本机原生组件直接连接 Apple。首次使用需从 Apple 下载约 136 MiB 组件；会话加密保存在桌面密钥环中。")
        note.setWordWrap(True)
        outer.addWidget(note)
        form = QFormLayout()
        self.account, self.password, self.code = QLineEdit(), QLineEdit(), QLineEdit()
        self.account.setPlaceholderText("Apple ID")
        self.password.setEchoMode(QLineEdit.Password)
        self.code.setMaxLength(6)
        self.code.setPlaceholderText("123456")
        form.addRow("Apple ID", self.account)
        form.addRow(t("密码"), self.password)
        self.code_label = QLabel("验证码")
        form.addRow(self.code_label, self.code)
        self.code.hide()
        self.code_label.hide()
        outer.addLayout(form)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.PlainText)
        outer.addWidget(self.status)
        buttons = QHBoxLayout()
        self.login = QPushButton("登录")
        self.verify = QPushButton("提交验证码")
        self.refresh = QPushButton("刷新 Apple 身份")
        self.contacts = QPushButton("同步 iCloud 联系人")
        self.verify.hide()
        for button in (self.login, self.verify, self.refresh, self.contacts):
            buttons.addWidget(button)
        outer.addLayout(buttons)
        self.login.clicked.connect(lambda: self.start("login"))
        self.refresh.clicked.connect(lambda: self.start("refresh"))
        self.contacts.clicked.connect(lambda: self.start("contacts"))
        self.verify.clicked.connect(self.submit_code)
        self.code.returnPressed.connect(self.submit_code)
        self.password.returnPressed.connect(lambda: self.start("login"))
        close = QDialogButtonBox(QDialogButtonBox.Close)
        close.rejected.connect(self.reject)
        outer.addWidget(close)
        self.process = QProcess(self)
        environment = QProcessEnvironment.systemEnvironment()
        environment.insert("NEKODROP_PYTHON", sys.executable)
        self.process.setProcessEnvironment(environment)
        self.process.readyReadStandardOutput.connect(self.read_events)
        self.process.readyReadStandardError.connect(lambda: self.process.readAllStandardError())
        self.process.finished.connect(self.finished)
        self.process.errorOccurred.connect(lambda _: self.status.setText(self.process.errorString()))
        localizer.widgets(self)
        self.controls(False)

    def controls(self, busy):
        available = all((self.runtime / name).is_file() for name in ("appleid", "anisette-linux", "worker.py"))
        self.login.setEnabled(available and not busy)
        self.refresh.setEnabled(available and not busy and bool(self.profile))
        self.contacts.setEnabled(available and not busy and bool(self.profile))
        self.account.setEnabled(not busy)
        self.password.setEnabled(not busy)
        if not available:
            self.status.setText(t("此版本未包含原生 Apple ID 登录组件，请重新构建完整版本。"))

    def start(self, action):
        if self.process.state() != QProcess.NotRunning:
            return
        if action == "login" and (not self.account.text().strip() or not self.password.text()):
            self.status.setText(t("请输入 Apple ID 和密码。"))
            return
        self.completed = False
        self.buffer.clear()
        self.code.hide()
        self.code_label.hide()
        self.verify.hide()
        self.code.clear()
        self.controls(True)
        args = ["-u", str(self.runtime / "worker.py"), action]
        if self.profile and action != "login":
            args.extend(["--profile", self.profile])
        self.process.start(sys.executable, args)
        if not self.process.waitForStarted(1500):
            self.controls(False)
            return
        payload = dict(email=self.account.text().strip(), password=self.password.text()) if action == "login" else dict(do="start")
        self.process.write((json.dumps(payload) + "\n").encode())
        self.password.clear()
        payload.clear()
        self.status.setText(t("正在连接 Apple…"))

    def submit_code(self):
        if re.fullmatch(r"[0-9]{6}", self.code.text().strip()) and self.process.state() == QProcess.Running:
            self.process.write((json.dumps(dict(code=self.code.text().strip())) + "\n").encode())
            self.code.clear()
            self.verify.setEnabled(False)
            self.status.setText(t("正在验证…"))

    def read_events(self):
        self.buffer.extend(bytes(self.process.readAllStandardOutput()))
        while b"\n" in self.buffer:
            line, _, self.buffer = self.buffer.partition(b"\n")
            try:
                event = json.loads(line)
                kind = event.get("ev")
                if kind == "status":
                    self.status.setText(str(event.get("msg", ""))[:2000])
                elif kind == "profile":
                    self.profile = event.get("id")
                elif kind == "need_code":
                    self.status.setText(t("请在 iPhone 上查看验证码并输入。"))
                    self.code.show()
                    self.code_label.show()
                    self.verify.show()
                    self.verify.setEnabled(True)
                    self.code.setFocus()
                elif kind == "done":
                    identity = event.get("identity", "")
                    if managed_profile(identity) == self.profile and all((Path(identity) / name).is_file()
                            for name in ("key.pk8.der", "certificate.der", "validation_record.cms")):
                        self.completed = True
                        self.status.setText(t("Apple 身份已更新。"))
                        self.identity_ready.emit(identity)
                    else:
                        self.status.setText(t("Apple 身份文件尚未就绪，请稍后刷新。"))
                elif kind == "later":
                    self.status.setText(t("Apple 已接受登录，正在等待 AirDrop 凭据；稍后点击刷新 Apple 身份。"))
                elif kind in ("error", "reauth"):
                    self.status.setText(str(event.get("msg", t("Apple ID 操作失败")))[:2000])
            except (ValueError, TypeError):
                self.status.setText(t("Apple ID 操作失败"))

    def finished(self, code, _):
        self.read_events()
        self.code.clear()
        self.password.clear()
        self.verify.hide()
        self.code.hide()
        self.code_label.hide()
        self.controls(False)

    def stop(self):
        if self.process.state() != QProcess.NotRunning:
            self.process.write(b'{"do":"cancel"}\n')
            self.process.closeWriteChannel()
            if not self.process.waitForFinished(2500):
                self.process.terminate()
                if not self.process.waitForFinished(1000):
                    self.process.kill()
                    self.process.waitForFinished(1000)

    def reject(self):
        self.stop()
        super().reject()
