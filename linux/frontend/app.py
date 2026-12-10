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
import time

from PySide6.QtCore import QLockFile, QProcess, QProcessEnvironment, Qt, QTimer, QUrl
from PySide6.QtGui import QAction, QCloseEvent, QDesktopServices, QIcon, QPixmap
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
    QFrame, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit, QListWidget,
    QMainWindow, QMenu, QMessageBox, QProgressBar, QPushButton, QScrollArea, QSplitter,
    QStackedWidget, QSystemTrayIcon, QTabWidget, QTextEdit, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from desktop import autostart_enabled, set_autostart
from apple_id import AppleIdDialog, IdentityRefresh
from desktop_widgets import DropWindow, Shortcuts, default_target, match_defaults
from i18n import LANGUAGES, localizer, t
from themes import Themes, ThemeSurface, themes_home
from theme_pack import read_pack
from plugins import PluginsDialog
from device_views import Grid, Radar, hub_kind
from history import HistoryView, paths as history_paths
from media import FileActions, Media
from clash import ClashLink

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
        self.speed_enabled, self.last_sample, self.speed = True, None, 0

    def update_event(self, event):
        done, total = event.get("done", 0), event.get("total", 0)
        now = time.monotonic()
        if self.last_sample is not None and done >= self.last_sample[1] and now - self.last_sample[0] >= .15:
            measured = (done - self.last_sample[1]) / (now - self.last_sample[0])
            self.speed = measured if not self.speed else self.speed * .65 + measured * .35
            self.last_sample = now, done
        elif self.last_sample is None:
            self.last_sample = now, done
        if total:
            self.progress.setValue(min(1000, int(done / total * 1000)))
        state = event.get("state") or event.get("event")
        labels = {"asking": "等待对方接收", "sending": "发送中", "sent": "发送完成", "declined": "已拒绝",
                  "incoming": "接收中", "stored": "已保存", "lost": "传输中断", "failed": "失败", "cancelled": "已取消"}
        self.detail.setText(" · ".join(str(x) for x in (
            t(labels.get(state, state)), f"{pretty_size(done)} / {pretty_size(total)}" if total else "",
            pretty_size(self.speed) + "/s" if self.speed_enabled and self.speed > 0 and state in ("incoming", "sending") else "",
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
        self.transfer_details = {}
        self.relay_sources = {}
        self.out_buffer = bytearray()
        self.error_buffer = bytearray()
        self.stopping = False
        self.smoke = smoke
        self.drop_window = None
        self.pending_drop = None
        self.dialogs = []
        self.themes = Themes(QApplication.instance())
        self.media = Media(self)
        self.identity_refresh = IdentityRefresh(ROOT / "runtime/appleid", self)
        self.clash = ClashLink(ROOT, self)
        self.identity_refresh.updated.connect(lambda _: self.post({"do": "get"}))
        self.appearance = None
        self.history_file = data_home() / "nekodrop/history.jsonl"
        self.history_file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        central = ThemeSurface(self.themes)
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        layout.setContentsMargins(28, 22, 28, 20)
        layout.setSpacing(16)
        heading = QHBoxLayout()
        logo = self.logo = QLabel()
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
        pages = QHBoxLayout()
        self.sidebar = QListWidget()
        self.sidebar.setFixedWidth(150)
        self.sidebar.setObjectName('finderSidebar')
        self.sidebar.hide()
        self.sidebar.currentRowChanged.connect(self.tabs.setCurrentIndex)
        self.tabs.currentChanged.connect(self.sidebar.setCurrentRow)
        pages.addWidget(self.sidebar); pages.addWidget(self.tabs, 1)
        layout.addLayout(pages, 1)
        share = QWidget()
        share_layout = QVBoxLayout(share)
        split = self.share_split = QSplitter()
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
        self.devices.setContextMenuPolicy(Qt.CustomContextMenu)
        self.devices.customContextMenuRequested.connect(self.device_menu)
        self.radar = Radar()
        self.grid = Grid()
        self.device_stack = QStackedWidget()
        self.device_stack.addWidget(self.devices); self.device_stack.addWidget(self.radar)
        self.device_stack.addWidget(self.grid)
        nearby_layout.addWidget(self.device_stack, 1)
        self.radar_timer = QTimer(self)
        self.radar_timer.setSingleShot(True); self.radar_timer.setInterval(60)
        self.radar_timer.timeout.connect(self.update_radar)
        for canvas in (self.radar, self.grid):
            canvas.selected.connect(self.select_radar_peers)
            canvas.activated.connect(lambda key: self.send_selected() if self.files.count() else self.choose_files())
            canvas.context_requested.connect(lambda key, pos: self.target_menu(self.peers.get(key), pos))
            canvas.dropped.connect(self.drop_on_peer)
        self.devices.itemSelectionChanged.connect(self.sync_selections)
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
        clear.clicked.connect(lambda: (self.cancel_default_send(), self.files.clear()))
        paste = QPushButton("从剪贴板添加")
        paste.clicked.connect(self.paste_items)
        for button in (add, link, paste, clear):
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
        self.history = HistoryView(self.history_file, media=self.media)
        self.media.converted.connect(self.history.converted)
        self.tabs.addTab(self.history, "历史")
        self.log = QTextEdit()
        self.log.setReadOnly(True)
        self.log.document().setMaximumBlockCount(1000)
        self.tabs.addTab(self.log, "日志")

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
        self.identity_refresh.status.connect(self.status.setText)
        self.clash.status.connect(self.status.setText)
        if not smoke:
            QTimer.singleShot(0, self.clash.start)
        self.media.status.connect(self.status.setText)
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
        self.shortcuts = Shortcuts(self)
        self.shortcuts.activated.connect(self.show_window)
        self.shortcuts.status.connect(lambda text: self.log.append(html.escape(text)))
        self.default_timer = QTimer(self)
        self.default_timer.setSingleShot(True)
        self.default_timer.timeout.connect(self.defaults_expired)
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
                self.apply_theme(appearance[1])
                for peer, item in self.peers.items():
                    item.setText(1, t(PROTOCOLS.get(item.data(1, Qt.UserRole), (item.data(1, Qt.UserRole),))[0]))
                self.history.reload()
                self.sync_sidebar()
            self.subtitle.setText(self.settings["DeviceName"] + " · Linux")
            self.visible_check.setChecked(self.settings.get("Discoverable", True))
            for name, (_, setting) in PROTOCOLS.items():
                self.protocol_checks[name].setChecked(self.settings.get(setting, False))
            if not self.smoke:
                self.shortcuts.apply(self.settings.get("Hotkey", False), self.settings.get("HotkeyKeys", "Ctrl+Alt+N"))
                self.identity_refresh.apply(self.settings)
            self.sync_drop_window()
            self.device_stack.setCurrentWidget({'radar': self.radar, 'grid': self.grid}.get(self.settings.get("DeviceView"), self.devices))
            self.finder_layout(self.settings.get('FinderLook', False))
            self.radar_timer.start()
            for transfer in self.transfers.values(): transfer.speed_enabled = self.settings.get("ShowTransferSpeed", True)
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
            item.setData(0, Qt.UserRole + 1, event.get("kind", "default"))
            item.setIcon(0, self.themes.icon(item.data(0, Qt.UserRole + 1)))
            self.empty.setVisible(False)
            self.dispatch_defaults()
            self.radar_timer.start()
        elif kind == "peer_gone":
            item = self.peers.pop(key, None)
            if item:
                self.devices.takeTopLevelItem(self.devices.indexOfTopLevelItem(item))
            self.empty.setVisible(not self.peers)
            self.radar_timer.start()
        elif kind == "asked":
            self.transfer_details[key] = dict(sender=str(event.get("sender", "")), folder=self.settings.get("SaveFolder", ""))
            endpoint = self.relay_endpoint(protocol, event.get("peer"), event.get("sender", ""))
            if endpoint:
                self.relay_sources[endpoint] = endpoint
            files = event.get("files") or []
            names = [str(f.get("name") or f.get("fileName") or t("文件")) if isinstance(f, dict) else str(f) for f in files]
            title = t("{0} 想发送 {1} 个项目", event.get('sender', t('附近的设备')), len(files) or 1)
            transfer = self.new_transfer(key, title)
            transfer.detail.setText(", ".join(names)[:200] or t("等待你确认接收"))
            for label, accept in (() if event.get('auto_accept') else (("接收", True), ("拒绝", False))):
                button = QPushButton(t(label))
                button.setProperty("i18n_text", label)
                button.clicked.connect(lambda _, id=key, on=accept, row=transfer: self.answer(id, on, row))
                transfer.buttons.addWidget(button)
            if event.get('auto_accept'): transfer.detail.setText(t('准备接收…'))
            self.tabs.setCurrentIndex(1)
            self.tray.showMessage(t("收到文件请求"), title, QSystemTrayIcon.Information, 8000)
        elif kind in ("incoming", "send", "stored", "lost"):
            transfer = self.transfers.get(key) or self.new_transfer(key, t("文件传输"))
            transfer.update_event(event)
            if kind == "send" and event.get("pin"):
                transfer.title.setText(t("配对码：{0}", event["pin"]))
            if kind in ("stored", "lost") or kind == "send" and event.get("state") in ("sent", "declined", "failed", "cancelled"):
                entry = self.record(event)
                if entry and (files := history_paths(entry)):
                    if not hasattr(transfer, 'file_actions'):
                        transfer.file_actions = FileActions(self.media)
                        transfer.layout().addWidget(transfer.file_actions)
                        transfer.file_actions.set_files(files, lambda entry=entry: history_paths(entry))
                    if kind == 'stored':
                        if self.settings.get('AutoConvertHeic', True): self.media.convert(files)
                        if protocol == 'airdrop' and self.settings.get('AutoCopyReceivedText', False): self.media.copy_text(files)
                if kind == "stored":
                    self.tray.showMessage(t("接收完成"), t("文件已保存到接收文件夹"), QSystemTrayIcon.Information, 5000)
        elif kind == 'answered' and event.get('how') != 'accepted':
            state = 'declined' if event.get('how') == 'declined' else 'cancelled'
            terminal = dict(event, event='lost', state=state, reason=event.get('how', ''))
            if transfer := self.transfers.get(key): transfer.update_event(terminal)
            self.record(terminal)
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
        elif kind == "plugin_call" and protocol == "plugin:" + str(event.get("plugin")):
            accepted = False
            args = event.get("args", {})
            name = str(event.get("name", event["plugin"]))
            if event.get("call") == "notify":
                self.tray.showMessage(name + " · " + args.get("title", ""), args.get("text", ""), QSystemTrayIcon.Information, 5000)
                accepted = True
            elif event.get("call") == "clipboard":
                QApplication.clipboard().setText(args.get("text", ""))
                self.status.setText(t("插件已写入剪贴板：{0}", name))
                accepted = True
            elif event.get("call") == "open_url":
                box = QMessageBox(QMessageBox.Question, t("插件请求打开网页"),
                                  name + "\n" + args.get("url", ""), QMessageBox.Yes | QMessageBox.No, self)
                box.setTextFormat(Qt.PlainText)
                box.setDefaultButton(QMessageBox.No)
                if box.exec() == QMessageBox.Yes:
                    accepted = QDesktopServices.openUrl(QUrl(args["url"]))
            self.post(dict(do="plugin_reply", plugin=event["plugin"], seq=event["seq"], ok=accepted, error="" if accepted else "declined or unavailable"))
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
        transfer.speed_enabled = self.settings.get("ShowTransferSpeed", True)
        self.transfers[key] = transfer
        self.transfer_layout.insertWidget(0, transfer)
        return transfer

    def answer(self, key, accept, row):
        self.post({"do": "answer", "id": key, "accept": accept})
        for i in range(row.buttons.count()):
            row.buttons.itemAt(i).widget().setEnabled(False)
        row.detail.setText(t("准备接收…" if accept else "已拒绝"))
        if not accept: row.cancel.setEnabled(False)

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

    def open_items(self, paths):
        if len(paths) == 1 and str(paths[0]).lower().endswith(".nekoplugin"):
            self.show_plugins(paths[0])
        elif len(paths) == 1 and str(paths[0]).lower().endswith((".nekotheme", ".nekotheme.json")):
            self.import_theme(paths[0], confirm=True)
        else:
            self.add_files(paths)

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
        self.send_payload(peers, values)

    def send_payload(self, peers, values):
        urls = [value for value in values if value.startswith(("http://", "https://"))]
        files = [value for value in values if value not in urls]
        for item in peers:
            peer = item.data(0, Qt.UserRole)
            for field, payload in (("files", files), ("urls", urls)):
                if not payload:
                    continue
                key = uuid.uuid4().hex
                self.transfer_details[key] = dict(peer_name=item.text(0), **{field: list(payload)})
                self.new_transfer(key, t("发送给 {0}", item.text(0)), peer)
                self.post({"do": "send", "id": key, "peer": peer, field: payload})
        self.tabs.setCurrentIndex(1)

    def device_menu(self, position):
        item = self.devices.itemAt(position)
        self.target_menu(item, self.devices.viewport().mapToGlobal(position))

    def target_menu(self, item, screen_position):
        if item is None:
            return
        target = default_target(item.data(1, Qt.UserRole), item.data(0, Qt.UserRole), item.text(0))
        if target is None:
            return
        defaults = list(self.settings.get("DefaultDevices", []))
        menu = QMenu(self)
        action = menu.addAction(t("取消默认设备" if target in defaults else "设为默认设备"))
        if menu.exec(screen_position) == action:
            if target in defaults:
                defaults.remove(target)
            else:
                defaults.append(target)
            self.configure({"DefaultDevices": defaults})

    def update_radar(self):
        peers = [(key, item.text(0), item.text(1), item.icon(0)) for key, item in self.peers.items()]
        selected = [item.data(0, Qt.UserRole) for item in self.devices.selectedItems()]
        self.radar.sync(peers, selected, self.themes.icon(hub_kind(self.settings.get("HubIcon", "auto"))),
                        self.settings.get("DeviceName", "nekodrop"))
        self.grid.sync(peers, selected)

    def sync_selections(self):
        keys = [item.data(0, Qt.UserRole) for item in self.devices.selectedItems()]
        for canvas in (self.radar, self.grid): canvas.select(keys)

    def select_radar_peers(self, keys):
        self.devices.blockSignals(True)
        for key, item in self.peers.items(): item.setSelected(key in keys)
        self.devices.blockSignals(False)
        self.sync_selections()

    def sync_sidebar(self):
        self.sidebar.blockSignals(True)
        self.sidebar.clear()
        self.sidebar.addItems([t(label) for label in ('分享', '传输', '历史', '日志')])
        self.sidebar.setCurrentRow(self.tabs.currentIndex())
        self.sidebar.blockSignals(False)

    def finder_layout(self, enabled):
        self.tabs.tabBar().setVisible(not enabled)
        self.sidebar.setVisible(enabled)
        orientation = Qt.Vertical if enabled else Qt.Horizontal
        if self.share_split.orientation() != orientation:
            self.share_split.setOrientation(orientation)
            self.share_split.setSizes([380, 170] if enabled else [450, 400])

    def drop_on_peer(self, key, urls):
        values = []
        for raw in urls:
            url = QUrl(raw)
            if url.isLocalFile() and regular_file(url.toLocalFile()): values.append(url.toLocalFile())
            elif url.scheme() in ("http", "https") and url.host(): values.append(raw)
        if values and key in self.peers: self.send_payload([self.peers[key]], values)

    def sync_drop_window(self):
        if self.settings.get("DragFloatWindow", False):
            if self.drop_window is None:
                self.drop_window = DropWindow()
                self.drop_window.opened.connect(self.show_window)
                self.drop_window.dropped.connect(self.drop_items)
                self.drop_window.disabled.connect(lambda: self.configure({"DragFloatWindow": False}))
            count = len(self.settings.get("DefaultDevices", []))
            self.drop_window.hint.setText(t("将发送到 {0} 个默认设备", count) if count else t("投递后在主窗口选择接收设备"))
            localizer.widgets(self.drop_window)
            self.drop_window.show()
        elif self.drop_window is not None:
            self.drop_window.stopping = True
            self.drop_window.close()
            self.drop_window.deleteLater()
            self.drop_window = None
        if self.pending_drop and self.pending_drop["targets"] != self.settings.get("DefaultDevices", []):
            self.cancel_default_send()

    def paste_items(self):
        mime = QApplication.clipboard().mimeData()
        values = [url.toString() for url in mime.urls()] if mime.hasUrls() else [mime.text().strip()]
        self.add_items(values)

    def add_items(self, values):
        accepted = []
        current = {self.files.item(i).text() for i in range(self.files.count())}
        for value in values:
            url = QUrl(value)
            if url.isLocalFile() and regular_file(url.toLocalFile()):
                value = str(Path(url.toLocalFile()).absolute())
                self.add_files([value])
            elif (url.isValid() and url.scheme() in ("http", "https") and url.host()
                  and not any(c.isspace() or ord(c) < 32 for c in value)):
                if value not in current:
                    self.files.addItem(value)
            else:
                continue
            current.add(value)
            if value not in accepted:
                accepted.append(value)
        return accepted

    def drop_items(self, values):
        accepted = self.add_items(values)
        self.show_window()
        if not accepted:
            self.status.setText(t("请选择普通文件；文件夹请先打包。"))
            return
        targets = list(self.settings.get("DefaultDevices", []))
        if not targets:
            self.tabs.setCurrentIndex(0)
            return
        self.cancel_default_send()
        self.pending_drop = dict(values=accepted, targets=targets, dispatched=set(), sent=set())
        self.default_timer.start(12000)
        self.post({"do": "look", "on": True})
        self.dispatch_defaults()

    def dispatch_defaults(self):
        pending = self.pending_drop
        if not pending:
            return
        peers = [(peer, item.text(0), item.data(1, Qt.UserRole)) for peer, item in self.peers.items()]
        for target in pending["targets"]:
            if target in pending["dispatched"]:
                continue
            resolved, _, ambiguous = match_defaults([target], peers)
            if ambiguous:
                self.status.setText(t("默认设备存在同名冲突；请选择设备后手动发送。"))
                pending["dispatched"].add(target)
            elif resolved:
                peer = resolved[0]
                if peer not in pending["sent"]:
                    self.send_payload([self.peers[peer]], pending["values"])
                    pending["sent"].add(peer)
                pending["dispatched"].add(target)
        if len(pending["dispatched"]) == len(pending["targets"]):
            self.cancel_default_send()
        else:
            self.status.setText(t("正在查找默认设备，最多等待 12 秒…"))

    def defaults_expired(self):
        self.cancel_default_send()
        self.status.setText(t("部分默认设备不在线；文件保留在待发送列表。"))

    def cancel_default_send(self):
        self.pending_drop = None
        self.default_timer.stop()

    def apply_theme(self, key):
        self.themes.apply(key)
        image = self.themes.artwork("brandMark")
        if image is None:
            image = QPixmap(str(ROOT / "nekodrop.png"))
        self.logo.setPixmap(image.scaled(52, 52, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        for item in self.peers.values():
            item.setIcon(0, self.themes.icon(item.data(0, Qt.UserRole + 1)))
        self.centralWidget().update()

    def import_theme(self, path=None, confirm=False):
        if path is None:
            path, _ = QFileDialog.getOpenFileName(self, t("导入主题"), "", "nekodrop (*.nekotheme *.nekotheme.json)")
        if not path:
            return None
        try:
            pack = read_pack(path)
            if confirm and QMessageBox.question(self, t("导入主题"), t("安装并使用这个主题？")) != QMessageBox.Yes:
                return None
            key = self.themes.install(path)
            self.appearance = None
            self.configure({"Theme": key})
            if pack.has_templates:
                QMessageBox.information(self, t("主题兼容性"), t("颜色、图片、字体和静态样式已导入；此包中的 WPF 控件模板尚未转换为 Qt。"))
            return key
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, t("无法导入主题"), str(error))
            return None

    def show_plugins(self, path=None):
        dialog = PluginsDialog(self)
        self.dialogs.append(dialog)
        if path:
            QTimer.singleShot(0, lambda: dialog.import_file(path))
        dialog.exec()
        self.dialogs.remove(dialog)
        dialog.deleteLater()

    def show_settings(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("nekodrop 设置")
        dialog.resize(690, 700)
        if dialog.screen() is not None:
            dialog.resize(690, min(700, int(dialog.screen().availableGeometry().height() * 0.85)))
        outer = QVBoxLayout(dialog)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        content = QWidget()
        form = QFormLayout(content)
        scroll.setWidget(content)
        outer.addWidget(scroll)
        name = QLineEdit(self.settings.get("DeviceName", ""))
        folder = QLineEdit(self.settings.get("SaveFolder", ""))
        choose = QPushButton("选择…")
        choose.clicked.connect(lambda: folder.setText(QFileDialog.getExistingDirectory(dialog, t("接收文件夹"), folder.text()) or folder.text()))
        folder_row = QHBoxLayout()
        folder_row.addWidget(folder, 1)
        folder_row.addWidget(choose)
        accept_mode = QComboBox()
        for label, value in (('每次接收前询问我', 'off'), ('自动接收 Apple 联系人', 'contacts'), ('自动接收所有设备', 'everyone')):
            accept_mode.addItem(t(label), value)
        accept_mode.setCurrentIndex(max(0, accept_mode.findData(self.settings.get('AutoAcceptMode', 'off'))))
        iface = QLineEdit(self.settings.get("AwdlInterface", "awdl0"))
        identity = QLineEdit(self.settings.get("AppleIdentity", ""))
        receive = QComboBox()
        receive.addItems(["everyone", "contacts"])
        receive.setCurrentText(self.settings.get("Receive", "everyone"))
        form.addRow("设备名称", name)
        form.addRow("接收文件夹", folder_row)
        form.addRow("接收确认", accept_mode)
        always = QListWidget()
        always.setMaximumHeight(80)
        always.addItems(self.settings.get('AlwaysAccept', []))
        form.addRow('按名称和型号免确认', always)
        known_row = QHBoxLayout()
        known_name, known_model = QLineEdit(), QLineEdit()
        known_name.setPlaceholderText(t('设备名称')); known_model.setPlaceholderText(t('型号'))
        known_add, known_remove = QPushButton('添加设备'), QPushButton('移除设备')
        def add_known():
            pair = known_name.text().strip(), known_model.text().strip()
            if pair[0] and all('|' not in part and not any(ord(ch) < 32 for ch in part) for part in pair):
                value = '|'.join(pair)
                if not always.findItems(value, Qt.MatchExactly): always.addItem(value)
                known_name.clear(); known_model.clear()
        known_add.clicked.connect(add_known)
        known_remove.clicked.connect(lambda: always.takeItem(always.currentRow()))
        for widget in (known_name, known_model, known_add, known_remove): known_row.addWidget(widget)
        form.addRow('', known_row)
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
        theme_buttons = QHBoxLayout()
        import_theme = QPushButton("导入主题")
        remove_theme = QPushButton("删除主题")
        theme_folder = QPushButton("主题文件夹")

        def refresh_themes(key):
            theme.clear()
            for value, label in self.themes.choices(localizer.code):
                theme.addItem(label, value)
            theme.setCurrentIndex(max(0, theme.findData(key)))

        def import_pack():
            if (key := self.import_theme()) is not None:
                refresh_themes(key)

        def remove_pack():
            key = theme.currentData()
            if key and key not in self.themes.builtin_ids and QMessageBox.question(
                    dialog, t("删除主题"), t("删除选中的自定义主题？")) == QMessageBox.Yes:
                self.themes.remove(key)
                if self.settings.get("Theme") == key:
                    self.appearance = None
                    self.configure({"Theme": ""})
                refresh_themes("")

        def open_themes():
            themes_home().mkdir(parents=True, exist_ok=True, mode=0o700)
            self.open_folder(str(themes_home()))

        import_theme.clicked.connect(import_pack)
        remove_theme.clicked.connect(remove_pack)
        theme_folder.clicked.connect(open_themes)
        theme.currentIndexChanged.connect(lambda: remove_theme.setEnabled(
            bool(theme.currentData()) and theme.currentData() not in self.themes.builtin_ids))
        remove_theme.setEnabled(bool(theme.currentData()) and theme.currentData() not in self.themes.builtin_ids)
        for button in (import_theme, remove_theme, theme_folder):
            theme_buttons.addWidget(button)
        form.addRow("", theme_buttons)
        form.addRow("", startup)
        hotkey = QCheckBox("启用全局快捷键")
        hotkey.setChecked(self.settings.get("Hotkey", False))
        keys = QLineEdit(self.settings.get("HotkeyKeys", "Ctrl+Alt+N"))
        keys.setPlaceholderText("Ctrl+Alt+N")
        form.addRow(hotkey, keys)
        floating = QCheckBox("浮动投递窗口")
        floating.setChecked(self.settings.get("DragFloatWindow", False))
        form.addRow("", floating)
        view = QComboBox()
        view.addItem(t("列表"), "list"); view.addItem(t("雷达"), "radar")
        view.addItem(t("网格"), "grid")
        view.setCurrentIndex(max(0, view.findData(self.settings.get("DeviceView", "list"))))
        form.addRow("设备视图", view)
        finder = QCheckBox("Finder 风格布局")
        finder.setChecked(self.settings.get('FinderLook', False))
        form.addRow('', finder)
        hub = QComboBox()
        for label, value in (("自动", "auto"), ("台式电脑", "desktop"), ("笔记本电脑", "laptop")): hub.addItem(t(label), value)
        hub.setCurrentIndex(max(0, hub.findData(self.settings.get("HubIcon", "auto"))))
        form.addRow("本机图标", hub)
        speed = QCheckBox("显示传输速度")
        speed.setChecked(self.settings.get("ShowTransferSpeed", True))
        form.addRow("", speed)
        media = QComboBox()
        media.addItem(t("兼容格式（JPEG / H.264）"), "compatible")
        media.addItem(t("原始格式（HEIC / HEVC）"), "original")
        media.setCurrentIndex(max(0, media.findData(self.settings.get("MediaFormat", "compatible"))))
        form.addRow("AirDrop 媒体格式", media)
        convert = QCheckBox("接收 HEIC 后另存 JPEG 副本")
        convert.setChecked(self.settings.get('AutoConvertHeic', True))
        form.addRow('', convert)
        copy_text = QCheckBox("自动复制收到的 AirDrop 文本")
        copy_text.setChecked(self.settings.get('AutoCopyReceivedText', False))
        form.addRow('', copy_text)
        defaults = QListWidget()
        defaults.setMaximumHeight(90)
        for target in self.settings.get("DefaultDevices", []):
            defaults.addItem(target.replace("\n", " · "))
        clear_defaults = QPushButton("清除默认设备")
        clear_defaults.clicked.connect(defaults.clear)
        form.addRow("默认设备（右键设备设置）", defaults)
        form.addRow("", clear_defaults)
        hotspot = QCheckBox("允许 Quick Share 临时切换 Wi-Fi 以加速传输")
        hotspot.setChecked(self.settings.get("QuickShareHotspot", False))
        hotspot.setToolTip("可能暂时断开当前 Wi-Fi；传输结束后恢复。关闭时仍可通过蓝牙和局域网传输。")
        form.addRow("", hotspot)
        form.addRow("AWDL 接口", iface)
        apple_row = QHBoxLayout()
        apple_row.addWidget(identity, 1)
        apple_login = QPushButton("登录 Apple ID")

        def sign_in():
            self.identity_refresh.stop()
            account = AppleIdDialog(ROOT / "runtime/appleid", identity.text(), self)
            account.identity_ready.connect(self.identity_refresh.renewed)
            account.identity_ready.connect(lambda path: (identity.setText(path), self.configure({"AppleIdentity": path})))
            account.finished.connect(lambda _: self.identity_refresh.apply(self.settings))
            self.dialogs.append(account)
            try:
                account.exec()
            finally:
                account.stop()
                self.dialogs.remove(account)
                account.deleteLater()

        apple_login.clicked.connect(sign_in)
        apple_row.addWidget(apple_login)
        form.addRow("Apple 身份目录", apple_row)
        refresh_apple = QCheckBox("自动刷新 Apple 身份和联系人")
        refresh_apple.setChecked(self.settings.get("AppleRefresh", True))
        form.addRow("", refresh_apple)
        form.addRow("AirDrop 接收范围", receive)
        xiaomi = QPushButton("小米账号扫码登录")
        xiaomi.clicked.connect(lambda: self.post({"do": "xiaomi_login"}))
        pairing = QPushButton("显示小米配对二维码")
        pairing.clicked.connect(lambda: self.post({"do": "xiaomi_pairing"}))
        form.addRow(xiaomi, pairing)
        plugin_manager = QPushButton("插件与商店")
        plugin_manager.clicked.connect(lambda: self.show_plugins())
        form.addRow("", plugin_manager)
        clash = QPushButton('Clash TUN 联动')
        clash.clicked.connect(lambda: self.clash.settings(dialog))
        form.addRow('', clash)
        radio_note = QLabel("AirDrop 需要启动 AWDL 系统服务。无线接口、频道及恢复方法见 Linux 使用文档。")
        radio_note.setWordWrap(True)
        form.addRow(radio_note)
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        outer.addWidget(buttons)
        localizer.widgets(dialog)
        if dialog.exec() == QDialog.Accepted:
            try:
                if startup.isChecked() != autostart_enabled():
                    set_autostart(startup.isChecked(), ROOT / "nekodrop")
            except (OSError, ValueError) as error:
                self.status.setText(t("无法更新自启动：{0}", error))
            self.configure({"DeviceName": name.text().strip(), "SaveFolder": folder.text(),
                            "AutoAcceptMode": accept_mode.currentData(),
                            "AlwaysAccept": [always.item(i).text() for i in range(always.count())],
                            "AwdlInterface": iface.text().strip(), "AppleIdentity": identity.text().strip(), "Receive": receive.currentText(),
                            "Language": language.currentData(), "Theme": theme.currentData(),
                            "QuickShareHotspot": hotspot.isChecked(), "Hotkey": hotkey.isChecked(),
                            "HotkeyKeys": keys.text().strip(), "DragFloatWindow": floating.isChecked(),
                            "DeviceView": view.currentData(), "HubIcon": hub.currentData(), "FinderLook": finder.isChecked(),
                            "ShowTransferSpeed": speed.isChecked(), "MediaFormat": media.currentData(),
                            "AutoConvertHeic": convert.isChecked(), "AutoCopyReceivedText": copy_text.isChecked(),
                            "AppleRefresh": refresh_apple.isChecked(),
                            "DefaultDevices": self.settings.get("DefaultDevices", []) if defaults.count() else []})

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
        entry = dict(self.transfer_details.pop(event.get("id"), {}), **event)
        # Persist only terminal results, never pairing payloads or login tokens.
        return self.history.record(entry)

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
        urls = event.mimeData().urls()
        if len(urls) == 1 and urls[0].isLocalFile() and urls[0].toLocalFile().lower().endswith((".nekotheme", ".nekotheme.json")):
            self.import_theme(urls[0].toLocalFile(), confirm=True)
            event.acceptProposedAction()
            return
        if len(urls) == 1 and urls[0].isLocalFile() and urls[0].toLocalFile().lower().endswith(".nekoplugin"):
            self.show_plugins(urls[0].toLocalFile())
            event.acceptProposedAction()
            return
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
        self.identity_refresh.stop()
        self.clash.stop()
        self.media.stop()
        self.refresh.stop()
        self.cancel_default_send()
        self.shortcuts.stop()
        for dialog in list(self.dialogs):
            if hasattr(dialog, "stop"):
                dialog.stop()
        if self.drop_window is not None:
            self.drop_window.stopping = True
            self.drop_window.close()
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
    parser.add_argument("--validate-theme", type=Path, help="Validate a Theme Pack v2 without starting the desktop")
    parser.add_argument("--validate-plugin", type=Path, help="Validate a plugin without running its entry")
    parser.add_argument("--pack-plugin", type=Path, help="Create a validated plugin archive from a folder")
    parser.add_argument("--output", type=Path, help="Output .nekoplugin for --pack-plugin")
    parser.add_argument("files", nargs="*")
    args = parser.parse_args()
    os.environ["NEKODROP_BACKEND"] = str(args.backend)
    if args.validate_plugin or args.pack_plugin:
        from package import inspect_package, pack
        try:
            path = args.validate_plugin
            if args.pack_plugin:
                if not args.output:
                    parser.error("--pack-plugin needs --output")
                path = pack(args.pack_plugin, args.output)
            plugin = inspect_package(path)
            print(json.dumps(dict(id=plugin.manifest["Id"], version=plugin.manifest["Version"], sha256=plugin.sha256)))
            return 0
        except (OSError, ValueError) as error:
            print(str(error), file=sys.stderr)
            return 1
    if args.validate_theme:
        try:
            pack = read_pack(args.validate_theme)
            print(json.dumps(dict(id=pack.definition["id"], assets=len(pack.assets), fonts=len(pack.fonts),
                                  wpf_templates=pack.has_templates)))
            return 0
        except (OSError, ValueError) as error:
            print(str(error), file=sys.stderr)
            return 1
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
    QTimer.singleShot(0, lambda: window.open_items(args.files))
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
                    if command.get("do") == "prepare_update":
                        different = str(ROOT.resolve()) != str(Path(command.get("path", "")).resolve())
                        busy = any(row.cancel.isEnabled() for row in window.transfers.values())
                        busy = busy or bool(window.media.jobs) or window.identity_refresh.process.state() != QProcess.NotRunning
                        busy = busy or any((isinstance(dialog, AppleIdDialog) and dialog.process.state() != QProcess.NotRunning) or
                                           (isinstance(dialog, PluginsDialog) and (dialog.task is not None or dialog.store_process.state() != QProcess.NotRunning))
                                           for dialog in window.dialogs)
                        client.write((json.dumps(dict(ready=not busy, different=different)) + "\n").encode())
                        client.flush()
                        if not different and not busy:
                            QTimer.singleShot(100, window.shutdown)
                        client.disconnectFromServer()
                        return
                    window.open_items(command.get("files", []))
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
