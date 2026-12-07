# SPDX-License-Identifier: GPL-2.0-only
"""Linux plugin management and the shared signed module/theme store."""
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import threading
import urllib.request

from PySide6.QtCore import QProcess, QThread, Qt, QTimer, Signal, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox,
    QFileDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox,
    QPushButton, QScrollArea, QTabWidget, QTextEdit, QVBoxLayout, QWidget)

from i18n import localizer, t

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'runtime/plugins'))
from package import backend, data_home, inspect_package, install, uninstall, MAX_PACKAGE, RECEIPT
import settings as module_settings

PERMISSIONS = {
    'lan': '局域网通信', 'internet': '互联网访问', 'send-files': '读取选中的发送文件、发现局域网设备',
    'receive-files': '逐次确认后接收文件、局域网通信', 'notify': '桌面通知',
    'open-url': '逐次确认后打开网页', 'clipboard': '写入剪贴板',
}


def text(value):
    if isinstance(value, str):
        return value
    return value.get(localizer.code) or value.get(localizer.code.split('-')[0]) or value.get('en') or next(iter(value.values()), '')


class Task(QThread):
    done = Signal(object)
    error = Signal(str)

    def __init__(self, function, parent):
        super().__init__(parent)
        self.function, self.cancel = function, threading.Event()

    def run(self):
        try:
            result = self.function(self.cancel)
            if not self.cancel.is_set():
                self.done.emit(result)
        except Exception as error:
            if not self.cancel.is_set():
                self.error.emit(str(error))


class HttpsRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        if not newurl.startswith('https://'):
            raise ValueError('Store downloads must remain HTTPS')
        return super().redirect_request(request, fp, code, msg, headers, newurl)


def download(entry, folder, cancel, theme=False):
    url = entry['Download']
    if not url.startswith('https://'):
        raise ValueError('Store download must use HTTPS')
    limit = 16 * 1024 * 1024 if theme else MAX_PACKAGE
    output = folder / ('download.nekotheme' if theme else 'download.nekoplugin')
    request = urllib.request.Request(url, headers={'User-Agent': 'nekodrop-linux-store'})
    opener = urllib.request.build_opener(HttpsRedirect())
    digest, size = hashlib.sha256(), 0
    try:
        with opener.open(request, timeout=15) as source, open(output, 'xb') as destination:
            declared = source.headers.get('Content-Length')
            if declared and int(declared) > limit:
                raise ValueError('Store package too large')
            while block := source.read(1024 * 1024):
                if cancel.is_set():
                    raise InterruptedError('Cancelled')
                size += len(block)
                if size > limit:
                    raise ValueError('Store package too large')
                destination.write(block)
                digest.update(block)
        if digest.hexdigest() != entry['Sha256'].lower() or entry.get('Size', 0) and size != entry['Size']:
            raise ValueError('Store package size or SHA-256 does not match')
        return output
    except BaseException:
        output.unlink(missing_ok=True)
        raise


class PluginsDialog(QDialog):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.setWindowTitle(t('插件与商店'))
        self.resize(820, 630)
        self.enabled = set(window.settings.get('PluginsOn', []))
        self.task, self.closing = None, False
        self.downloads = tempfile.TemporaryDirectory(prefix='nekodrop-store-')
        self.store_process = QProcess(self)
        self.store_process.finished.connect(self.store_loaded)
        self.store_process.errorOccurred.connect(lambda _: self.status.setText(self.store_process.errorString()))
        layout = QVBoxLayout(self)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)
        installed = QWidget()
        body = QVBoxLayout(installed)
        self.list = QListWidget()
        self.list.currentItemChanged.connect(self.selection_changed)
        body.addWidget(self.list, 1)
        self.empty = QLabel(t('尚未安装插件。可从文件安装，或打开商店查看可用项目。'))
        self.empty.setProperty('i18n_text', '尚未安装插件。可从文件安装，或打开商店查看可用项目。')
        self.empty.setWordWrap(True)
        self.empty.setObjectName('muted')
        body.addWidget(self.empty)
        self.details = QLabel()
        self.details.setWordWrap(True)
        self.details.setTextFormat(Qt.PlainText)
        body.addWidget(self.details)
        row = QHBoxLayout()
        self.import_button = QPushButton('从文件安装')
        self.import_button.clicked.connect(lambda: self.import_file())
        self.toggle = QPushButton('启用')
        self.toggle.clicked.connect(self.toggle_selected)
        self.options = QPushButton('插件设置')
        self.options.clicked.connect(self.configure_selected)
        self.remove = QPushButton('卸载插件')
        self.remove.clicked.connect(self.remove_selected)
        self.data = QPushButton('插件数据文件夹')
        self.data.clicked.connect(self.open_data)
        for button in (self.import_button, self.toggle, self.options, self.remove, self.data):
            row.addWidget(button)
        body.addLayout(row)
        self.tabs.addTab(installed, '已安装')
        store = QWidget()
        store_layout = QVBoxLayout(store)
        source_row = QHBoxLayout()
        self.source = QLineEdit()
        self.source.setPlaceholderText('owner/repo')
        self.add_source = QPushButton('添加来源')
        self.add_source.clicked.connect(self.add_repository)
        self.refresh = QPushButton('刷新商店')
        self.refresh.clicked.connect(self.load_store)
        source_row.addWidget(self.source, 1)
        source_row.addWidget(self.add_source); source_row.addWidget(self.refresh)
        store_layout.addLayout(source_row)
        self.sources = QListWidget()
        self.sources.setMaximumHeight(85)
        self.sources.addItems(window.settings.get('StoreSources', []))
        store_layout.addWidget(self.sources)
        self.remove_source = QPushButton('移除选中来源')
        self.remove_source.clicked.connect(self.remove_repository)
        store_layout.addWidget(self.remove_source)
        self.catalog = QListWidget()
        store_layout.addWidget(self.catalog, 1)
        self.catalog.currentItemChanged.connect(self.catalog_selected)
        self.catalog_details = QLabel()
        self.catalog_details.setTextFormat(Qt.PlainText)
        self.catalog_details.setWordWrap(True)
        store_layout.addWidget(self.catalog_details)
        self.store_install = QPushButton('安装选中项目')
        self.store_install.clicked.connect(self.install_selected)
        self.store_install.setEnabled(False)
        store_layout.addWidget(self.store_install)
        self.tabs.addTab(store, '商店')
        self.status = QLabel()
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.close_button = QDialogButtonBox(QDialogButtonBox.Close)
        self.close_button.rejected.connect(self.reject)
        layout.addWidget(self.close_button)
        localizer.widgets(self)
        self.reload()

    def busy(self, value):
        self.tabs.setEnabled(not value)

    def run(self, function, completed):
        if self.task:
            return
        self.busy(True)
        self.status.setText(t('正在处理…'))
        task = self.task = Task(function, self)
        task.done.connect(completed)
        task.error.connect(lambda error: self.status.setText(error))
        def finished():
            self.task = None
            self.busy(False)
            task.deleteLater()
            if self.closing:
                self.reject()
        task.finished.connect(finished)
        task.start()

    def reload(self):
        selected = self.selected().get('Id')
        self.list.clear()
        root = data_home() / 'plugin-packages'
        for folder in sorted(root.iterdir()) if root.is_dir() else []:
            if not folder.is_dir() or folder.name.startswith('.'):
                continue
            try:
                if folder.is_symlink():
                    raise ValueError('Plugin package is a symlink')
                manifest = backend('--plugin-manifest', (folder / 'plugin.json').read_text())
                label = text(manifest['Name']) + '  ' + manifest['Version'] + ' · ' + t('已启用' if manifest['Id'] in self.enabled else '已停用')
            except Exception as error:
                manifest, label = dict(Id=folder.name, Error=str(error)), folder.name + ' · ' + str(error)[:80]
            item = QListWidgetItem(label)
            item.setData(Qt.UserRole, manifest)
            self.list.addItem(item)
            if manifest['Id'] == selected:
                self.list.setCurrentItem(item)
        if self.list.currentRow() < 0 and self.list.count():
            self.list.setCurrentRow(0)
        self.empty.setVisible(not self.list.count())
        self.selection_changed()
        self.window.post(dict(do='plugins_reload'))

    def selected(self):
        item = self.list.currentItem()
        return item.data(Qt.UserRole) if item else {}

    def selection_changed(self, *_):
        manifest = self.selected()
        valid = bool(manifest and 'Error' not in manifest)
        for button in (self.toggle, self.options, self.data):
            button.setEnabled(valid)
        self.remove.setEnabled(bool(manifest))
        self.toggle.setText(t('停用' if manifest.get('Id') in self.enabled else '启用'))
        self.details.setText(text(manifest.get('Description', {})) if valid else manifest.get('Error', ''))

    def toggle_selected(self):
        plugin_id = self.selected()['Id']
        if plugin_id in self.enabled:
            self.enabled.remove(plugin_id)
        else:
            self.enabled.add(plugin_id)
        self.window.configure({'PluginsOn': sorted(self.enabled)})
        self.reload()

    def open_data(self):
        path = data_home() / 'plugins' / self.selected()['Id']
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def confirm(self, package, reviewed=False):
        manifest = package.manifest
        permissions = manifest['Permissions'] if manifest['Api'] >= 2 else ['lan', 'internet', 'send-files', 'receive-files']
        rows = [text(manifest['Name']) + ' ' + manifest['Version'], manifest['Publisher'],
                t('已审核' if reviewed else '未审核'), manifest['Entry'],
                ', '.join(t(PERMISSIONS[p]) for p in permissions),
                ', '.join(rule['Item1'] + ':' + rule['Item2'] for rule in manifest['Firewall']),
                'SHA-256: ' + package.sha256, t('安装后默认停用，可在此页面启用。')]
        box = QMessageBox(QMessageBox.Question, t('安装插件'), '\n'.join(row for row in rows if row),
                          QMessageBox.Yes | QMessageBox.No, self)
        box.setTextFormat(Qt.PlainText)
        box.setDefaultButton(QMessageBox.No)
        return box.exec() == QMessageBox.Yes

    def import_file(self, path=None):
        if self.task:
            return
        if not path:
            path, _ = QFileDialog.getOpenFileName(self, t('从文件安装'), '', 'nekodrop (*.nekoplugin)')
        if path:
            self.run(lambda _: inspect_package(path), self.install_confirmed)

    def install_confirmed(self, package, reviewed=False, source='file'):
        if not self.confirm(package, reviewed):
            self.status.setText(t('已取消'))
            return
        self.enabled.discard(package.manifest['Id'])
        self.window.configure({'PluginsOn': sorted(self.enabled)})
        # done() precedes QThread.finished; queue the next operation after cleanup.
        QTimer.singleShot(0, lambda: self.install_when_idle(package, reviewed, source))

    def install_when_idle(self, package, reviewed, source):
        if self.task:
            QTimer.singleShot(20, lambda: self.install_when_idle(package, reviewed, source))
            return
        self.run(lambda _: install(package, reviewed, source), lambda _: self.changed('安装完成'))

    def changed(self, message):
        self.reload()
        self.status.setText(t(message))

    def remove_selected(self):
        plugin_id = self.selected()['Id']
        if QMessageBox.question(self, t('卸载插件'), t('卸载该插件？插件数据和设置会保留。'),
                                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        self.enabled.discard(plugin_id)
        self.window.configure({'PluginsOn': sorted(self.enabled)})
        self.run(lambda _: uninstall(plugin_id), lambda _: self.changed('卸载完成'))

    def configure_selected(self):
        manifest = self.selected()
        try:
            current = module_settings.load(manifest)
        except Exception as error:
            self.status.setText(str(error))
            return
        dialog = QDialog(self)
        dialog.setWindowTitle(t('插件设置'))
        dialog.resize(600, 420)
        layout = QVBoxLayout(dialog)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        content = QWidget()
        form = QFormLayout(content)
        scroll.setWidget(content); layout.addWidget(scroll, 1)
        controls = {}
        for setting in manifest['Settings']:
            key, kind = setting['Key'], setting['Type']
            if kind == 'switch':
                widget = QCheckBox()
                widget.setChecked(current[key])
                getter = widget.isChecked
            elif kind == 'number':
                widget = QDoubleSpinBox()
                widget.setRange(setting['Min'] if setting['Min'] is not None else -1e12, setting['Max'] if setting['Max'] is not None else 1e12)
                widget.setDecimals(4); widget.setValue(current[key])
                getter = widget.value
            elif kind == 'choice':
                widget = QComboBox()
                for value, labels in [(option['Item1'], option['Item2']) for option in setting['Options']]:
                    widget.addItem(text(labels), value)
                widget.setCurrentIndex(max(0, widget.findData(current[key])))
                getter = widget.currentData
            else:
                widget = QLineEdit(current[key])
                widget.setMaxLength(setting['MaxLength'])
                if kind == 'secret':
                    widget.setEchoMode(QLineEdit.Password)
                getter = widget.text
            widget.setToolTip(text(setting['Hint']))
            controls[key] = getter
            if kind == 'folder':
                row = QHBoxLayout()
                row.addWidget(widget, 1)
                browse = QPushButton(t('选择…'))
                browse.clicked.connect(lambda _, w=widget: w.setText(QFileDialog.getExistingDirectory(dialog, t('选择…'), w.text()) or w.text()))
                row.addWidget(browse); form.addRow(text(setting['Label']), row)
            else:
                form.addRow(text(setting['Label']), widget)
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(dialog.accept); buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec() == QDialog.Accepted:
            try:
                module_settings.save(manifest, {key: get() for key, get in controls.items()})
                self.window.post(dict(do='plugins_reload'))
                self.status.setText(t('设置已保存'))
            except Exception as error:
                self.status.setText(str(error))
        for widget in dialog.findChildren(QLineEdit):
            if widget.echoMode() == QLineEdit.Password:
                widget.clear()
        current.clear()
        dialog.deleteLater()

    def save_sources(self):
        self.window.configure({'StoreSources': [self.sources.item(i).text() for i in range(self.sources.count())]})

    def add_repository(self):
        value = self.source.text().strip().removeprefix('https://github.com/').rstrip('/').removesuffix('.git')
        if '..' in value or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}', value):
            self.status.setText(t('来源应为 GitHub 的 owner/repo。'))
            return
        existing = [self.sources.item(i).text().lower() for i in range(self.sources.count())]
        if value.lower() not in existing and len(existing) < 20:
            self.sources.addItem(value); self.source.clear(); self.save_sources()

    def remove_repository(self):
        if self.sources.currentRow() >= 0:
            self.sources.takeItem(self.sources.currentRow()); self.save_sources()

    def load_store(self):
        if self.store_process.state() != QProcess.NotRunning:
            return
        self.busy(True)
        self.status.setText(t('正在读取商店…'))
        self.store_process.start(str(ROOT / 'nekodrop-backend'), ['--store-list'])
        if self.store_process.waitForStarted(2000):
            sources = [self.sources.item(i).text() for i in range(self.sources.count())]
            self.store_process.write(json.dumps(sources).encode()); self.store_process.closeWriteChannel()
        else:
            self.busy(False)

    def store_loaded(self, code, *_):
        self.busy(False)
        if self.closing:
            self.reject(); return
        if code:
            self.status.setText(bytes(self.store_process.readAllStandardError()).decode(errors='replace')[:2000]); return
        try:
            catalog = json.loads(bytes(self.store_process.readAllStandardOutput()))
            self.catalog.clear()
            for theme, entries in ((False, catalog['Entries']), (True, catalog['Themes'])):
                for entry in entries:
                    manifest = entry.get('Manifest', {})
                    label = entry.get('Name') if theme else text(manifest['Name'])
                    label += ' · ' + t('主题' if theme else '插件') + ' · ' + t('已审核' if entry['Reviewed'] else '未审核')
                    item = QListWidgetItem(label); item.setData(Qt.UserRole, dict(theme=theme, entry=entry))
                    self.catalog.addItem(item)
            self.status.setText('\n'.join(catalog['Problems'])[:2000] or t('商店已更新' if self.catalog.count() else '此来源目前没有可用的插件或主题。'))
            if self.catalog.count(): self.catalog.setCurrentRow(0)
        except (ValueError, KeyError, TypeError) as error:
            self.status.setText(str(error))

    def catalog_selected(self, *_):
        item = self.catalog.currentItem()
        self.store_install.setEnabled(bool(item))
        if item:
            value = item.data(Qt.UserRole); entry = value['entry']
            manifest = entry.get('Manifest', {})
            self.catalog_details.setText('\n'.join(filter(None, [entry['Source'], text(manifest.get('Description', {})), entry.get('Author', ''), 'SHA-256: ' + entry['Sha256']])))

    def install_selected(self):
        if not self.catalog.currentItem(): return
        value = self.catalog.currentItem().data(Qt.UserRole)
        entry, theme = value['entry'], value['theme']
        folder = Path(tempfile.mkdtemp(dir=self.downloads.name))
        def fetch(cancel):
            path = download(entry, folder, cancel, theme)
            return path if theme else inspect_package(path, entry['Sha256'], entry['Manifest'])
        def complete(result):
            if theme:
                self.window.import_theme(result, confirm=True)
                self.status.setText(t('安装完成'))
            else:
                self.install_confirmed(result, entry['Reviewed'], entry['Source'])
        self.run(fetch, complete)

    def reject(self):
        if self.task:
            self.closing = True; self.task.cancel.set(); self.status.setText(t('正在取消…')); return
        if self.store_process.state() != QProcess.NotRunning:
            self.closing = True; self.store_process.kill(); return
        self.downloads.cleanup()
        super().reject()

    def closeEvent(self, event):
        event.ignore(); self.reject()
