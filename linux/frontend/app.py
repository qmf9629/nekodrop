#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Native Qt desktop for the shared NekoDrop protocol host on Linux."""
import argparse
import html
from datetime import datetime
import json
import os
from pathlib import Path
import stat
import sys
import uuid

from PySide6.QtCore import QLockFile, QProcess, QProcessEnvironment, Qt, QTimer, QUrl
from PySide6.QtGui import QAction, QCloseEvent, QDesktopServices, QIcon, QPixmap
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
    QFrame, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit, QListWidget,
    QMainWindow, QMenu, QMessageBox, QProgressBar, QPushButton, QScrollArea, QSplitter,
    QSystemTrayIcon, QTabWidget, QTextEdit, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from desktop import autostart_enabled, set_autostart
from i18n import LANGUAGES, localizer, t
from themes import Themes

ROOT = Path(__file__).resolve().parent.parent
PROTOCOLS = {
    "airdrop": ("AirDrop", "AirDropOn"), "localsend": ("LocalSend", "LocalSendOn"),
    "mta2": ("安卓互传 · MTA", "MtaOn"), "quickshare": ("Quick Share", "QuickShareOn"),
    "huawei": ("华为分享", "HuaweiShareOn"), "xiaomi": ("小米互传", "XiaomiShareOn"),
}


def data_home():
    value = os.environ.get("XDG_DATA_HOME", "")
    return Path(value) if value and Path(value).is_absolute() else Path.home() / ".local/share"


def pretty_size(value):
    value = float(value or 0)
    for unit in ("B", "KiB", "MiB", "GiB"):
        if value < 1024 or unit == "GiB":
            return f"{value:.1f} {unit}"
        value /= 1024


def regular_file(path):
    try:
        return stat.S_ISREG(Path(path).stat().st_mode)
    except OSError:
        return False


class Transfer(QWidget):
    def __init__(self, title, cancel):
        super().__init__()
        layout = QVBoxLayout(self)
        row = QHBoxLayout()
        self.title = QLabel(title)
        self.title.setProperty("i18n_skip", True)
        self.title.setTextFormat(Qt.PlainText)
        self.title.setWordWrap(True)
        self.cancel = QPushButton(t("取消"))
        self.cancel.setProperty("i18n_text", "取消")
        self.cancel.clicked.connect(cancel)
        row.addWidget(self.title, 1)
        row.addWidget(self.cancel)
        layout.addLayout(row)
        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.setValue(0)
        self.progress.setTextVisible(False)
        layout.addWidget(self.progress)
        self.detail = QLabel(t("等待连接…"))
        self.detail.setProperty("i18n_skip", True)
        self.detail.setTextFormat(Qt.PlainText)
        self.detail.setObjectName("muted")
        layout.addWidget(self.detail)
        self.buttons = QHBoxLayout()
        layout.addLayout(self.buttons)

    def update_event(self, event):
        done, total = event.get("done", 0), event.get("total", 0)
        if total:
            self.progress.setValue(min(1000, int(done / total * 1000)))
        state = event.get("state") or event.get("event")
        labels = {"asking": "等待对方接收", "sending": "发送中", "sent": "发送完成", "declined": "已拒绝",
                  "incoming": "接收中", "stored": "已保存", "lost": "传输中断", "failed": "失败", "cancelled": "已取消"}
        self.detail.setText(" · ".join(str(x) for x in (
            t(labels.get(state, state)), f"{pretty_size(done)} / {pretty_size(total)}" if total else "",
            event.get("reason", "")) if x))
        if state in ("stored", "sent", "declined", "lost", "failed", "cancelled"):
            self.cancel.setEnabled(False)
            if state in ("stored", "sent"):
                self.progress.setValue(1000)
            for i in range(self.buttons.count()):
                self.buttons.itemAt(i).widget().setEnabled(False)


class Window(QMainWindow):
    def __init__(self, backend, background=False, smoke=False):
        super().__init__()
        self.setWindowTitle("nekodrop · Linux")
        self.resize(1000, 730)
        self.setMinimumSize(760, 540)
        self.setAcceptDrops(True)
        self.icon = QIcon(str(ROOT / "nekodrop.png"))
        self.setWindowIcon(self.icon)
        self.settings, self.peers, self.transfers = {}, {}, {}
        self.relay_sources = {}
        self.out_buffer = bytearray()
        self.error_buffer = bytearray()
        self.stopping = False
        self.dialogs = []
        self.themes = Themes(QApplication.instance())
        self.appearance = None
        self.history_file = data_home() / "nekodrop/history.jsonl"
        self.history_file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        central = QWidget()
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        layout.setContentsMargins(28, 22, 28, 20)
        layout.setSpacing(16)
        heading = QHBoxLayout()
        logo = QLabel()
        logo.setPixmap(QPixmap(str(ROOT / "nekodrop.png")).scaled(52, 52, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        heading.addWidget(logo)
        titles = QVBoxLayout()
        title = QLabel("nekodrop")
        title.setStyleSheet("font-size: 27px; font-weight: 700;")
        titles.addWidget(title)
        self.subtitle = QLabel("与身边的设备分享文件")
        self.subtitle.setProperty("i18n_skip", True)
        self.subtitle.setText(t("与身边的设备分享文件"))
        self.subtitle.setTextFormat(Qt.PlainText)
        self.subtitle.setObjectName("muted")
        titles.addWidget(self.subtitle)
        heading.addLayout(titles, 1)
        self.visible_check = QCheckBox("允许发现与接收")
        self.visible_check.setToolTip("关闭后停止接收；Quick Share、华为与小米模块会暂停，重新打开可恢复。")
        self.visible_check.setChecked(True)
        self.visible_check.clicked.connect(lambda on: self.configure({"Discoverable": on}))
        heading.addWidget(self.visible_check)
        relay_button = QPushButton("中继规则")
        relay_button.clicked.connect(self.show_relay)
        heading.addWidget(relay_button)
        settings_button = QPushButton("设置")
        settings_button.clicked.connect(self.show_settings)
        heading.addWidget(settings_button)
        layout.addLayout(heading)

        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)
        share = QWidget()
        share_layout = QVBoxLayout(share)
        split = QSplitter()
        share_layout.addWidget(split, 1)
        nearby = QWidget()
        nearby_layout = QVBoxLayout(nearby)
        nearby_layout.addWidget(QLabel("附近的设备"))
        self.devices = QTreeWidget()
        self.devices.setHeaderLabels(["设备", "协议"])
        self.devices.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.devices.setRootIsDecorated(False)
        self.devices.setSelectionMode(QTreeWidget.ExtendedSelection)
        self.devices.setAlternatingRowColors(True)
        nearby_layout.addWidget(self.devices, 1)
        self.empty = QLabel("打开对方的分享页面，设备会出现在这里。")
        self.empty.setWordWrap(True)
        self.empty.setObjectName("muted")
        nearby_layout.addWidget(self.empty)
        split.addWidget(nearby)
        sending = QWidget()
        send_layout = QVBoxLayout(sending)
        send_layout.addWidget(QLabel("待发送的文件 · 也可以拖放到窗口"))
        self.files = QListWidget()
        send_layout.addWidget(self.files, 1)
        file_buttons = QHBoxLayout()
        add = QPushButton("添加文件")
        add.clicked.connect(self.choose_files)
        link = QPushButton("添加链接")
        link.clicked.connect(self.choose_url)
        clear = QPushButton("清空")
        clear.clicked.connect(self.files.clear)
        for button in (add, link, clear):
            file_buttons.addWidget(button)
        send_layout.addLayout(file_buttons)
        self.send_button = QPushButton("发送到选中的设备")
        self.send_button.setObjectName("primary")
        self.send_button.clicked.connect(self.send_selected)
        send_layout.addWidget(self.send_button)
        split.addWidget(sending)
        split.setSizes([450, 400])
        self.tabs.addTab(share, "分享")

        transfer_page = QScrollArea()
        transfer_page.setWidgetResizable(True)
        transfer_widget = QWidget()
        self.transfer_layout = QVBoxLayout(transfer_widget)
        self.transfer_layout.addStretch()
        transfer_page.setWidget(transfer_widget)
        self.tabs.addTab(transfer_page, "传输")
        self.history = QTextEdit()
        self.history.setReadOnly(True)
        self.tabs.addTab(self.history, "历史")
        self.log = QTextEdit()
        self.log.setReadOnly(True)
        self.log.document().setMaximumBlockCount(1000)
        self.tabs.addTab(self.log, "日志")
        if self.history_file.exists():
            for line in self.history_file.read_text(errors="replace").splitlines()[-200:]:
                try:
                    record = json.loads(line)
                    self.history.append(html.escape(self.history_text(record)))
                except (ValueError, KeyError):
                    pass

        protocol_row = QHBoxLayout()
        self.protocol_checks, self.protocol_labels = {}, {}
        for name, (label, setting) in PROTOCOLS.items():
            check = QCheckBox(label)
            check.clicked.connect(lambda on, key=setting: self.configure({key: on}))
            protocol_row.addWidget(check)
            self.protocol_checks[name] = check
        layout.addLayout(protocol_row)
        bottom = QHBoxLayout()
        self.status = QLabel(t("正在连接…"))
        self.status.setProperty("i18n_skip", True)
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        self.status.setObjectName("muted")
        bottom.addWidget(self.status, 1)
        open_folder = QPushButton("打开接收文件夹")
        open_folder.clicked.connect(lambda: self.open_folder(self.settings.get("SaveFolder", str(Path.home() / "Downloads/nekodrop"))))
        bottom.addWidget(open_folder)
        layout.addLayout(bottom)
        self.tray = QSystemTrayIcon(self.icon, self)
        menu = QMenu()
        show = menu.addAction("打开 nekodrop")
        show.triggered.connect(self.show_window)
        menu.addAction("打开接收文件夹").triggered.connect(open_folder.click)
        menu.addSeparator()
        menu.addAction("退出").triggered.connect(self.shutdown)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(lambda why: self.show_window() if why == QSystemTrayIcon.Trigger else None)
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.tray.show()
        self.backend = QProcess(self)
        environment = QProcessEnvironment.systemEnvironment()
        environment.insert("NEKODROP_RUNTIME", str(ROOT / "runtime"))
        environment.insert("NEKODROP_PYTHON", sys.executable)
        self.backend.setProcessEnvironment(environment)
        self.backend.readyReadStandardOutput.connect(self.read_events)
        self.backend.readyReadStandardError.connect(self.read_errors)
        self.backend.errorOccurred.connect(lambda error: self.status.setText(t("后台启动失败：{0}", self.backend.errorString())))
        self.backend.finished.connect(self.backend_finished)
        self.backend.start(str(backend), ["--offline"] if smoke else [])
        self.refresh = QTimer(self)
        self.refresh.timeout.connect(lambda: self.post({"do": "look", "on": True}))
        self.refresh.start(30000)
        localizer.widgets(self)
        localizer.widgets(menu)
        if not background or not self.tray.isVisible():
            self.show()

    def show_window(self):
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def post(self, command):
        if self.backend.state() != QProcess.Running:
            return
        self.backend.write((json.dumps(command, ensure_ascii=False) + "\n").encode())

    def configure(self, settings):
        self.post({"do": "set", "settings": settings})

    def read_events(self):
        self.out_buffer.extend(bytes(self.backend.readAllStandardOutput()))
        while b"\n" in self.out_buffer:
            raw, _, rest = self.out_buffer.partition(b"\n")
            self.out_buffer = bytearray(rest)
            try:
                self.handle_event(json.loads(raw))
            except (ValueError, KeyError, TypeError) as error:
                self.log.append(html.escape(t("无效的后台事件：{0}", str(error))))

    def read_errors(self):
        self.error_buffer.extend(bytes(self.backend.readAllStandardError()))
        while b"\n" in self.error_buffer:
            raw, _, rest = self.error_buffer.partition(b"\n")
            self.error_buffer = bytearray(rest)
            self.log.append(html.escape(raw.decode("utf-8", errors="replace")))

    def handle_event(self, event):
        kind, key, protocol = event.get("event"), event.get("id"), event.get("protocol", "airdrop")
        if kind == "ready":
            self.status.setText(t("已启动 · 在下方选择要使用的协议"))
            self.post({"do": "look", "on": True})
        elif kind == "settings":
            self.settings = event["settings"]
            appearance = (self.settings.get("Language", "auto"), self.settings.get("Theme", ""))
            if appearance != self.appearance:
                status_source = next((source for source in (
                    "正在连接…", "已启动 · 在下方选择要使用的协议", "小米账号已登录",
                    "AirDrop 无线连接已就绪", "AirDrop 正在等待无线服务；其他协议可独立使用。")
                    if self.status.text() == t(source)), None)
                self.appearance = appearance
                localizer.use(appearance[0])
                localizer.widgets(self)
                localizer.widgets(self.tray.contextMenu())
                if status_source:
                    self.status.setText(t(status_source))
                self.themes.apply(appearance[1])
                for peer, item in self.peers.items():
                    item.setText(1, t(PROTOCOLS.get(item.data(1, Qt.UserRole), (item.data(1, Qt.UserRole),))[0]))
            self.subtitle.setText(self.settings["DeviceName"] + " · Linux")
            self.visible_check.setChecked(self.settings.get("Discoverable", True))
            for name, (_, setting) in PROTOCOLS.items():
                self.protocol_checks[name].setChecked(self.settings.get(setting, False))
        elif kind == "peer":
            if key not in self.peers:
                item = QTreeWidgetItem(self.devices)
                item.setData(0, Qt.UserRole, key)
                self.peers[key] = item
            item = self.peers[key]
            item.setText(0, event.get("name") or t("未知设备"))
            item.setData(1, Qt.UserRole, protocol)
            item.setText(1, t(PROTOCOLS.get(protocol, (protocol,))[0]))
            item.setToolTip(0, event.get("model", ""))
            self.empty.setVisible(False)
        elif kind == "peer_gone":
            item = self.peers.pop(key, None)
            if item:
                self.devices.takeTopLevelItem(self.devices.indexOfTopLevelItem(item))
            self.empty.setVisible(not self.peers)
        elif kind == "asked":
            endpoint = self.relay_endpoint(protocol, event.get("peer"), event.get("sender", ""))
            if endpoint:
                self.relay_sources[endpoint] = endpoint
            files = event.get("files") or []
            names = [str(f.get("name") or f.get("fileName") or t("文件")) if isinstance(f, dict) else str(f) for f in files]
            title = t("{0} 想发送 {1} 个项目", event.get('sender', t('附近的设备')), len(files) or 1)
            transfer = self.new_transfer(key, title)
            transfer.detail.setText(", ".join(names)[:200] or t("等待你确认接收"))
            for label, accept in (("接收", True), ("拒绝", False)):
                button = QPushButton(t(label))
                button.setProperty("i18n_text", label)
                button.clicked.connect(lambda _, id=key, on=accept, row=transfer: self.answer(id, on, row))
                transfer.buttons.addWidget(button)
            self.tabs.setCurrentIndex(1)
            self.tray.showMessage(t("收到文件请求"), title, QSystemTrayIcon.Information, 8000)
        elif kind in ("incoming", "send", "stored", "lost"):
            transfer = self.transfers.get(key) or self.new_transfer(key, t("文件传输"))
            transfer.update_event(event)
            if kind == "send" and event.get("pin"):
                transfer.title.setText(t("配对码：{0}", event["pin"]))
            if kind == "stored" or kind == "send" and event.get("state") in ("sent", "declined", "failed", "cancelled"):
                self.record(event)
                if kind == "stored":
                    self.tray.showMessage(t("接收完成"), t("文件已保存到接收文件夹"), QSystemTrayIcon.Information, 5000)
        elif kind == "relay":
            detail = str(event.get("detail", ""))
            if event.get("state") == "sending":
                self.new_transfer(key, t("中继：{0}", detail), event.get("peer"))
            self.log.append(html.escape(t("中继：{0}", detail)))
            if event.get("state") in ("kept", "failed", "declined", "cancelled"):
                self.status.setText(t("中继：{0}", detail))
        elif kind in ("error", "fatal"):
            self.status.setText(event.get("detail") or event.get("reason") or t("操作失败"))
            self.log.append(html.escape(json.dumps(event, ensure_ascii=False)))
        elif kind in ("readiness", "protocol_state"):
            if protocol in self.protocol_checks:
                self.protocol_checks[protocol].setToolTip(event.get("detail", ""))
            if not event.get("ready", event.get("running", True)):
                self.log.append(html.escape(protocol + ": " + event.get("detail", "")))
        elif kind == "air":
            self.status.setText("AirDrop · " + str(event.get("state", event.get("status", ""))))
        elif kind == "link" and protocol == "airdrop":
            self.status.setText(t("AirDrop 无线连接已就绪" if event.get("up") else "AirDrop 正在等待无线服务；其他协议可独立使用。"))
        elif kind == "xiaomi_login":
            if event.get("image"):
                dialog = QDialog(self)
                dialog.setWindowTitle("使用小米账号扫码登录")
                box = QVBoxLayout(dialog)
                image = QLabel()
                image.setPixmap(QPixmap(event["image"]).scaled(300, 300, Qt.KeepAspectRatio, Qt.SmoothTransformation))
                box.addWidget(image)
                box.addWidget(QLabel("请用小米手机扫描；只有同账号设备能使用 Lyra 互传。"))
                self.dialogs.append(dialog)
                localizer.widgets(dialog)
                dialog.show()
            else:
                self.status.setText(t("小米账号已登录"))
        elif kind == "xiaomi_pairing":
            payload = event.get("payload")
            if payload:
                # The payload includes network credentials if supplied; only show it locally.
                dialog = QDialog(self)
                dialog.setWindowTitle("小米互传配对")
                box = QVBoxLayout(dialog)
                try:
                    import qrcode
                    from io import BytesIO
                    image = qrcode.make(payload)
                    buffer = BytesIO()
                    image.save(buffer, format="PNG")
                    pixmap = QPixmap()
                    pixmap.loadFromData(buffer.getvalue())
                    label = QLabel()
                    label.setPixmap(pixmap.scaled(320, 320, Qt.KeepAspectRatio, Qt.SmoothTransformation))
                    box.addWidget(label)
                except ImportError:
                    box.addWidget(QLabel("安装 qrcode 以显示配对二维码。"))
                text = QTextEdit()
                text.setPlainText(payload)
                text.setReadOnly(True)
                box.addWidget(text)
                self.dialogs.append(dialog)
                localizer.widgets(dialog)
                dialog.show()
            else:
                self.status.setText(t("请先启用小米互传并连接局域网。"))

    def new_transfer(self, key, title, peer=None):
        transfer = Transfer(title, lambda: self.post({"do": "cancel", "id": key, "peer": peer}))
        self.transfers[key] = transfer
        self.transfer_layout.insertWidget(0, transfer)
        return transfer

    def answer(self, key, accept, row):
        self.post({"do": "answer", "id": key, "accept": accept})
        for i in range(row.buttons.count()):
            row.buttons.itemAt(i).widget().setEnabled(False)
        row.detail.setText(t("准备接收…" if accept else "已拒绝"))

    def add_files(self, paths):
        current = {self.files.item(i).text() for i in range(self.files.count())}
        rejected = []
        for path in paths:
            if regular_file(path):
                value = str(Path(path).absolute())
                if value not in current:
                    self.files.addItem(value)
                    current.add(value)
            else:
                rejected.append(path)
        if rejected:
            self.status.setText(t("请选择普通文件；文件夹请先打包。"))

    def choose_files(self):
        paths, _ = QFileDialog.getOpenFileNames(self, t("选择要分享的文件"))
        self.add_files(paths)

    def choose_url(self):
        value, ok = QInputDialog.getText(self, t("分享链接"), t("网页链接（http / https）"))
        url = QUrl(value.strip())
        if ok and url.isValid() and url.scheme() in ("http", "https") and url.host() and not any(c.isspace() for c in value):
            self.files.addItem(value.strip())

    def send_selected(self):
        peers = self.devices.selectedItems()
        values = [self.files.item(i).text() for i in range(self.files.count())]
        if not peers or not values:
            self.status.setText(t("选择要发送的项目和接收设备。"))
            return
        urls = [value for value in values if value.startswith(("http://", "https://"))]
        files = [value for value in values if value not in urls]
        for item in peers:
            peer = item.data(0, Qt.UserRole)
            for field, payload in (("files", files), ("urls", urls)):
                if not payload:
                    continue
                key = uuid.uuid4().hex
                self.new_transfer(key, t("发送给 {0}", item.text(0)), peer)
                self.post({"do": "send", "id": key, "peer": peer, field: payload})
        self.tabs.setCurrentIndex(1)

    def show_settings(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("nekodrop 设置")
        dialog.resize(550, 360)
        form = QFormLayout(dialog)
        name = QLineEdit(self.settings.get("DeviceName", ""))
        folder = QLineEdit(self.settings.get("SaveFolder", ""))
        choose = QPushButton("选择…")
        choose.clicked.connect(lambda: folder.setText(QFileDialog.getExistingDirectory(dialog, t("接收文件夹"), folder.text()) or folder.text()))
        folder_row = QHBoxLayout()
        folder_row.addWidget(folder, 1)
        folder_row.addWidget(choose)
        ask = QCheckBox("每次接收前询问我")
        ask.setChecked(self.settings.get("Ask", True))
        iface = QLineEdit(self.settings.get("AwdlInterface", "awdl0"))
        identity = QLineEdit(self.settings.get("AppleIdentity", ""))
        receive = QComboBox()
        receive.addItems(["everyone", "contacts"])
        receive.setCurrentText(self.settings.get("Receive", "everyone"))
        form.addRow("设备名称", name)
        form.addRow("接收文件夹", folder_row)
        form.addRow("", ask)
        language = QComboBox()
        for code, label in LANGUAGES.items():
            language.addItem(label, code)
        language.setCurrentIndex(max(0, language.findData(self.settings.get("Language", "auto"))))
        theme = QComboBox()
        for key, label in self.themes.choices(localizer.code):
            theme.addItem(label, key)
        theme.setCurrentIndex(max(0, theme.findData(self.settings.get("Theme", ""))))
        startup = QCheckBox("登录后启动")
        startup.setChecked(autostart_enabled())
        form.addRow("语言", language)
        form.addRow("主题", theme)
        form.addRow("", startup)
        form.addRow("AWDL 接口", iface)
        form.addRow("Apple 身份目录", identity)
        form.addRow("AirDrop 接收范围", receive)
        xiaomi = QPushButton("小米账号扫码登录")
        xiaomi.clicked.connect(lambda: self.post({"do": "xiaomi_login"}))
        pairing = QPushButton("显示小米配对二维码")
        pairing.clicked.connect(lambda: self.post({"do": "xiaomi_pairing"}))
        form.addRow(xiaomi, pairing)
        radio_note = QLabel("AirDrop 需要启动 AWDL 系统服务。无线接口、频道及恢复方法见 Linux 使用文档。")
        radio_note.setWordWrap(True)
        form.addRow(radio_note)
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        localizer.widgets(dialog)
        if dialog.exec() == QDialog.Accepted:
            try:
                if startup.isChecked() != autostart_enabled():
                    set_autostart(startup.isChecked(), ROOT / "nekodrop")
            except (OSError, ValueError) as error:
                self.status.setText(t("无法更新自启动：{0}", error))
            self.configure({"DeviceName": name.text().strip(), "SaveFolder": folder.text(), "Ask": ask.isChecked(),
                            "AwdlInterface": iface.text().strip(), "AppleIdentity": identity.text().strip(), "Receive": receive.currentText(),
                            "Language": language.currentData(), "Theme": theme.currentData()})

    @staticmethod
    def relay_endpoint(protocol, peer, name):
        if protocol not in ("airdrop", "mta2", "localsend"):
            return None
        key = peer if protocol == "localsend" else name
        if not key or not name or "\n" in key or "\n" in name:
            return None
        return "\n".join((protocol, key, name))

    def show_relay(self):
        dialog = QDialog(self)
        dialog.setWindowTitle(t("中继规则"))
        dialog.resize(670, 450)
        layout = QVBoxLayout(dialog)
        enabled = QCheckBox(t("启用规则中继"))
        enabled.setChecked(self.settings.get("RelayOn", False))
        layout.addWidget(enabled)
        hint = QLabel(t("确认接收后，按规则转发文件；始终保留本机副本。AirDrop 和 MTA 按设备名匹配，LocalSend 按设备 ID 匹配。"))
        hint.setWordWrap(True)
        layout.addWidget(hint)
        rules = QListWidget()
        layout.addWidget(rules, 1)

        def label(endpoint):
            protocol, _, name = endpoint.split("\n")
            return name + " · " + t(PROTOCOLS[protocol][0])

        def append(rule):
            rules.addItem(label(rule["From"]) + " → " + label(rule["To"]))
            rules.item(rules.count() - 1).setData(Qt.UserRole, rule)

        endpoints = dict(self.relay_sources)
        for rule in self.settings.get("RelayRules", []):
            append(dict(rule))
            endpoints[rule["From"]] = rule["From"]
            endpoints[rule["To"]] = rule["To"]
        for peer, item in self.peers.items():
            endpoint = self.relay_endpoint(item.data(1, Qt.UserRole), peer, item.text(0))
            if endpoint:
                endpoints[endpoint] = endpoint
        form = QFormLayout()
        source, target = QComboBox(), QComboBox()
        for endpoint in endpoints:
            source.addItem(label(endpoint), endpoint)
            target.addItem(label(endpoint), endpoint)
        form.addRow(t("来自设备"), source)
        form.addRow(t("转发到设备"), target)
        layout.addLayout(form)
        feedback = QLabel(t("请先发现目标设备，或让来源设备发送一次文件。"))
        feedback.setWordWrap(True)
        layout.addWidget(feedback)
        actions = QHBoxLayout()
        add = QPushButton(t("添加规则"))
        remove = QPushButton(t("删除规则"))
        actions.addWidget(add)
        actions.addWidget(remove)
        layout.addLayout(actions)

        def identity(endpoint):
            protocol, key, _ = endpoint.split("\n")
            return protocol, key if protocol == "localsend" else key.casefold()

        def add_rule():
            left, right = source.currentData(), target.currentData()
            if not left or not right or identity(left) == identity(right):
                feedback.setText(t("请选择不同的来源和目标设备。"))
                return
            for index in range(rules.count() - 1, -1, -1):
                if identity(rules.item(index).data(Qt.UserRole)["From"]) == identity(left):
                    rules.takeItem(index)
            append({"From": left, "To": right})
            feedback.setText("")

        add.clicked.connect(add_rule)
        remove.clicked.connect(lambda: rules.takeItem(rules.currentRow()) if rules.currentRow() >= 0 else None)
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec() == QDialog.Accepted:
            self.configure({"RelayOn": enabled.isChecked(),
                            "RelayRules": [rules.item(i).data(Qt.UserRole) for i in range(rules.count())]})

    def record(self, event):
        entry = dict(event, time=datetime.now().astimezone().isoformat(timespec="seconds"))
        # Persist only terminal results, never pairing payloads or login tokens.
        with self.history_file.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(entry, ensure_ascii=False) + "\n")
        self.history.append(html.escape(self.history_text(entry)))

    @staticmethod
    def history_text(entry):
        result = entry.get("state") or entry.get("event", "")
        names = "、".join(entry.get("names", []))
        return f"{entry.get('time', '')}  {entry.get('protocol', '')}  {result}  {names}"

    @staticmethod
    def open_folder(path):
        QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event):
        local = []
        for url in event.mimeData().urls():
            if url.isLocalFile():
                local.append(url.toLocalFile())
            elif url.scheme() in ("http", "https"):
                self.files.addItem(url.toString())
        self.add_files(local)
        self.tabs.setCurrentIndex(0)
        event.acceptProposedAction()

    def closeEvent(self, event: QCloseEvent):
        if self.tray.isVisible() and not self.stopping:
            self.hide()
            event.ignore()
        else:
            self.shutdown()
            event.accept()

    def backend_finished(self, code, status):
        if not self.stopping:
            self.status.setText(t("后台已停止（{0}）；请查看日志。", code))
            self.send_button.setEnabled(False)

    def shutdown(self):
        if self.stopping:
            return
        self.stopping = True
        self.refresh.stop()
        self.post({"do": "quit"})
        if not self.backend.waitForFinished(7000):
            self.backend.kill()
            self.backend.waitForFinished(1000)
        self.tray.hide()
        QApplication.instance().quit()


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--background", action="store_true")
    parser.add_argument("--backend", type=Path, default=ROOT / "nekodrop-backend")
    parser.add_argument("--smoke-test", action="store_true", help="Render and close without network workers")
    parser.add_argument("files", nargs="*")
    args = parser.parse_args()
    args.files = [str(Path(path).absolute()) for path in args.files]
    app = QApplication([sys.argv[0]])
    localizer.use("auto")
    app.setApplicationName("nekodrop")
    app.setDesktopFileName("io.github.qmf9629.nekodrop")
    app.setQuitOnLastWindowClosed(False)
    runtime_value = os.environ.get("XDG_RUNTIME_DIR", "")
    runtime = Path(runtime_value) if runtime_value and Path(runtime_value).is_absolute() else Path.home() / ".cache"
    socket_dir = runtime / "nekodrop"
    socket_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(socket_dir, 0o700)
    socket_path = str(socket_dir / (f"desktop-smoke-{os.getpid()}.sock" if args.smoke_test else "desktop.sock"))
    lock = QLockFile(str(socket_dir / "desktop.lock"))
    lock.setStaleLockTime(0)
    if not args.smoke_test and not lock.tryLock(0):
        client = QLocalSocket()
        client.connectToServer(socket_path)
        if not client.waitForConnected(1500):
            raise SystemExit("Another nekodrop instance owns the desktop lock")
        client.write((json.dumps({"files": args.files}) + "\n").encode())
        client.waitForBytesWritten(1500)
        return 0
    server = QLocalServer()
    server.setSocketOptions(QLocalServer.UserAccessOption)
    QLocalServer.removeServer(socket_path)
    if not server.listen(socket_path):
        raise SystemExit(server.errorString())
    window = Window(args.backend, args.background, args.smoke_test)
    window.add_files(args.files)
    connections = set()

    def connect():
        while server.hasPendingConnections():
            client = server.nextPendingConnection()
            connections.add(client)
            client.setProperty("input", b"")

            def read(client=client):
                raw = bytes(client.property("input")) + bytes(client.readAll())
                if len(raw) > 1024 * 1024:
                    client.disconnectFromServer()
                    return
                if b"\n" not in raw:
                    client.setProperty("input", raw)
                    return
                try:
                    command = json.loads(raw.split(b"\n")[0])
                    window.add_files(command.get("files", []))
                    window.show_window()
                except (ValueError, TypeError):
                    pass
                client.disconnectFromServer()

            client.readyRead.connect(read)
            client.disconnected.connect(lambda client=client: (connections.discard(client), client.deleteLater()))
            if client.bytesAvailable():
                read()

    server.newConnection.connect(connect)
    app.aboutToQuit.connect(window.shutdown)
    if args.smoke_test:
        QTimer.singleShot(800, lambda: (window.grab().save(str(ROOT / "linux-ui-smoke.png")), window.shutdown()))
    result = app.exec()
    server.close()
    if lock.isLocked():
        lock.unlock()
    return result


if __name__ == "__main__":
    raise SystemExit(main())
