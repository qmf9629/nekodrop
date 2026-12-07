# SPDX-License-Identifier: GPL-2.0-only
"""Bounded terminal transfer history with explicit local file actions."""
from datetime import datetime
import json
import os
from pathlib import Path
import stat
import tempfile

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QFileDialog, QHBoxLayout, QHeaderView, QLineEdit, QMessageBox,
                              QPushButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from i18n import t
from media import FileActions, Media

FIELDS = {'time', 'event', 'state', 'protocol', 'id', 'sender', 'peer_name', 'names', 'files', 'urls', 'folder', 'reason', 'total', 'done'}
MAX_RECORD = 256 * 1024
MAX_HISTORY = 4 * 1024 * 1024


def safe_entry(entry):
    if not isinstance(entry, dict): return None
    result = {}
    for key in FIELDS & entry.keys():
        value = entry[key]
        if key in ('files', 'names', 'urls'):
            if isinstance(value, list): result[key] = [str(v)[:4096] for v in value[:1000] if isinstance(v, str)]
        elif key in ('total', 'done'):
            if type(value) in (int, float) and 0 <= value <= 2**53: result[key] = value
        elif isinstance(value, str): result[key] = value[:4096]
    if result.get('event') not in ('stored', 'send', 'lost'): return None
    # Bound UTF-8 bytes too, including long file lists and JSON escapes.
    while len(encode(result)) > MAX_RECORD:
        lists = [key for key in ('files', 'names', 'urls') if result.get(key)]
        if not lists:
            result = {key: value[:1024] if isinstance(value, str) else value for key, value in result.items()}
            break
        for key in lists: result[key] = result[key][:len(result[key]) // 2]
    return result


def encode(entry):
    return (json.dumps(entry, ensure_ascii=False) + '\n').encode('utf-8', errors='backslashreplace')


class HistoryStore:
    def __init__(self, path):
        self.path, self.entries = Path(path), []
        try:
            with self.path.open('rb') as source:
                size = source.seek(0, 2)
                source.seek(max(0, size - MAX_HISTORY))
                if size > MAX_HISTORY: source.readline()
                for line in source:
                    if len(line) > MAX_RECORD: continue
                    try:
                        if value := safe_entry(json.loads(line)): self.entries.append(value)
                    except (ValueError, TypeError): pass
            self.entries = self.entries[-1000:]
        except OSError:
            pass

    def add(self, event):
        value = safe_entry(dict(event, time=datetime.now().astimezone().isoformat(timespec='seconds')))
        if value is not None:
            self.entries = (self.entries + [value])[-1000:]
            self.save()
        return value

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        descriptor, temp = tempfile.mkstemp(prefix='.history-', dir=self.path.parent)
        try:
            retained, blocks, total = [], [], 0
            for entry in reversed(self.entries[-1000:]):
                block = encode(entry)
                if total + len(block) > MAX_HISTORY: break
                retained.append(entry); blocks.append(block); total += len(block)
            with os.fdopen(descriptor, 'wb') as output:
                output.writelines(reversed(blocks))
            self.entries = list(reversed(retained))
            Path(temp).replace(self.path)
        finally:
            Path(temp).unlink(missing_ok=True)


def paths(entry):
    if entry.get('event') == 'stored':
        folder = Path(entry.get('folder', ''))
        if not folder.is_absolute(): return []
        result = []
        for name in entry.get('names', []):
            if not name or Path(name).name != name or '\\' in name: continue
            path = folder / name
            try:
                if path.resolve().is_relative_to(folder.resolve()) and stat.S_ISREG(path.stat().st_mode): result.append(path)
            except OSError: pass
        return result
    result = []
    for file in entry.get('files', []):
        path = Path(file)
        try:
            if path.is_absolute() and stat.S_ISREG(path.stat().st_mode): result.append(path)
        except OSError: pass
    return result


class HistoryView(QWidget):
    def __init__(self, path, parent=None, media=None):
        super().__init__(parent)
        self.store = HistoryStore(path)
        self.media = media or Media(self)
        layout = QVBoxLayout(self)
        self.search = QLineEdit()
        self.search.setPlaceholderText(t('搜索历史'))
        self.search.textChanged.connect(self.filter)
        layout.addWidget(self.search)
        self.table = QTreeWidget()
        self.table.setRootIsDecorated(False)
        self.table.setHeaderLabels([t('时间'), t('设备'), t('协议'), t('结果'), t('文件')])
        self.table.header().setSectionResizeMode(4, QHeaderView.Stretch)
        self.table.setColumnWidth(0, 180)
        layout.addWidget(self.table, 1)
        self.actions = FileActions(self.media)
        layout.addWidget(self.actions)
        self.table.currentItemChanged.connect(lambda *_: self.actions.set_files(paths(self.selected()), lambda: paths(self.selected())))
        buttons = QHBoxLayout()
        for label, callback in (('导出历史', self.export), ('清除历史', self.clear)):
            button = QPushButton(t(label)); button.setProperty('i18n_text', label)
            button.clicked.connect(callback); buttons.addWidget(button)
        layout.addLayout(buttons)
        self.reload()

    def reload(self):
        self.table.clear()
        results = {'stored': '已保存', 'sent': '发送完成', 'failed': '失败', 'declined': '已拒绝', 'cancelled': '已取消', 'lost': '传输中断'}
        for entry in reversed(self.store.entries):
            names = entry.get('names') or [Path(file).name for file in entry.get('files', [])] or entry.get('urls', [])
            item = QTreeWidgetItem([entry.get('time', ''), entry.get('sender', entry.get('peer_name', '')),
                                   entry.get('protocol', ''), t(results.get(entry.get('state') or entry.get('event'), '')), '、'.join(names)])
            item.setData(0, Qt.UserRole, entry)
            item.setToolTip(4, '\n'.join(names) + ('\n' + entry['reason'] if entry.get('reason') else ''))
            self.table.addTopLevelItem(item)
        self.filter()

    def record(self, event):
        value = self.store.add(event)
        self.reload()
        return value

    def converted(self, source, destination):
        source, destination = Path(source), Path(destination)
        for entry in reversed(self.store.entries):
            if entry.get('event') == 'stored' and entry.get('folder') == str(source.parent) and source.name in entry.get('names', []):
                entry['names'].append(destination.name)
                self.store.save(); self.reload()
                break

    def filter(self):
        query = self.search.text().casefold()
        for index in range(self.table.topLevelItemCount()):
            item = self.table.topLevelItem(index)
            item.setHidden(query not in ' '.join(item.text(column) for column in range(5)).casefold())

    def selected(self):
        item = self.table.currentItem()
        return item.data(0, Qt.UserRole) if item else {}

    def open_file(self):
        if files := paths(self.selected()): QDesktopServices.openUrl(QUrl.fromLocalFile(str(files[0])))

    def reveal(self):
        if files := paths(self.selected()): QDesktopServices.openUrl(QUrl.fromLocalFile(str(files[0].parent)))

    def export(self):
        file, _ = QFileDialog.getSaveFileName(self, t('导出历史'), 'nekodrop-history.json', 'JSON (*.json)')
        if file:
            with open(file, 'w', encoding='utf-8') as output:
                os.chmod(file, 0o600)
                json.dump(self.store.entries, output, ensure_ascii=False, indent=2)

    def clear(self):
        if QMessageBox.question(self, t('清除历史'), t('仅清除传输记录，保留文件？'),
                                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes:
            self.store.entries = []; self.store.save(); self.reload()
