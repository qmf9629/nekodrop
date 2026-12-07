# SPDX-License-Identifier: GPL-2.0-only
"""Desktop controls for the opt-in Linux proxy egress link."""
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile

from PySide6.QtCore import QObject, QProcess, Signal
from PySide6.QtWidgets import (QCheckBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
                              QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton, QVBoxLayout)

from i18n import localizer, t


def data_home():
    value = os.environ.get('XDG_DATA_HOME', '')
    return (Path(value) if Path(value).is_absolute() else Path.home() / '.local/share') / 'nekodrop/clash'


def atomic(path, content):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temporary = tempfile.mkstemp(prefix='.controller-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


class ClashLink(QObject):
    status = Signal(str)

    def __init__(self, root, parent=None):
        super().__init__(parent)
        self.root = Path(root)
        self.process = QProcess(self)
        self.process.setProcessChannelMode(QProcess.SeparateChannels)
        self.process.readyReadStandardOutput.connect(self.read)
        self.process.readyReadStandardError.connect(lambda: self.process.readAllStandardError())
        self.buffer = bytearray()
        self.process.errorOccurred.connect(lambda _: self.status.emit(t('Clash 联动无法启动。')))
        self.last = ''

    def crypto(self):
        spec = importlib.util.spec_from_file_location('nekodrop_clash_crypto', self.root / 'runtime/appleid/secret_service.py')
        helper = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(helper)
        return helper

    def load(self, secret=False):
        path = data_home() / 'config.json'
        value = json.loads(path.read_text()) if path.is_file() else dict(enabled=False, socket='', core='')
        if (not isinstance(value, dict) or type(value.get('enabled')) is not bool or
            any(not isinstance(value.get(key), str) or len(value[key]) > 4096 for key in ('socket', 'core'))):
            raise ValueError('Invalid controller configuration')
        encrypted = data_home() / 'token.secrets'
        if secret and encrypted.exists():
            helper = self.crypto()
            value['secret'] = helper.unprotect(encrypted.read_bytes(), helper.master_key(), b'nekodrop clash controller').decode()
        return value

    def save(self, value):
        secret = value.pop('secret', '')
        encrypted = data_home() / 'token.secrets'
        if secret:
            helper = self.crypto()
            protected = helper.protect(secret.encode(), helper.master_key(create=True), b'nekodrop clash controller')
            atomic(encrypted, protected)
        else:
            encrypted.unlink(missing_ok=True)
        atomic(data_home() / 'config.json', json.dumps(value).encode())

    def start(self):
        try:
            if self.process.state() != QProcess.NotRunning or not self.load().get('enabled'):
                return
            value = self.load(secret=True)
            value.update(data=str(data_home()), backend=str(self.root / 'nekodrop-backend'))
            self.last, self.buffer = '', bytearray()
            self.process.start(sys.executable, ['-I', '-u', str(self.root / 'runtime/integration/clash_worker.py')])
            if not self.process.waitForStarted(1500):
                raise OSError('Could not start controller worker')
            self.process.write(json.dumps(value).encode() + b'\n')
        except Exception:
            self.status.emit(t('Clash 联动无法启动。'))

    def read(self):
        self.buffer.extend(bytes(self.process.readAllStandardOutput()))
        if len(self.buffer) > 65536:
            self.buffer.clear()
            return
        while b'\n' in self.buffer:
            line, _, self.buffer = self.buffer.partition(b'\n')
            try:
                value = json.loads(line)
                phase = self.last = value.get('phase', '')
                label = {'linked': 'Clash 已跟随网络接口：{0}', 'restored': 'Clash 已恢复原网络接口。',
                         'waiting': 'Clash 正在等待本机控制器。', 'failed': 'Clash 联动无法启动。',
                         'restore_pending': 'Clash 原接口恢复未完成，请重新连接控制器后重试。'}.get(phase)
                if label:
                    self.status.emit(t(label, value.get('interface', '')))
            except (ValueError, TypeError):
                pass

    def stop(self):
        if self.process.state() != QProcess.NotRunning:
            self.process.closeWriteChannel()
            if not self.process.waitForFinished(10000):
                self.process.kill()
                self.process.waitForFinished(1000)
            self.read()
        return not (data_home() / 'lease.json').exists()

    def settings(self, parent):
        try:
            current = self.load(secret=True)
        except Exception as error:
            QMessageBox.warning(parent, t('Clash TUN 联动'), str(error))
            return
        dialog = QDialog(parent)
        dialog.setWindowTitle('Clash TUN 联动')
        dialog.resize(650, 330)
        outer = QVBoxLayout(dialog)
        note = QLabel('通过本机 UNIX 控制器跟随物理网络接口；关闭联动或退出时恢复原设置。需要在代理中配置 external-controller-unix。')
        note.setWordWrap(True)
        outer.addWidget(note)
        form = QFormLayout()
        outer.addLayout(form)
        enabled = QCheckBox('启用 Clash TUN 联动')
        enabled.setChecked(current['enabled'])
        form.addRow('', enabled)
        socket_path = QLineEdit(current['socket'])
        form.addRow('控制器 UNIX 套接字', socket_path)
        core = QLineEdit(current['core'])
        browse = QPushButton('选择…')
        browse.clicked.connect(lambda: core.setText(QFileDialog.getOpenFileName(dialog, t('代理核心程序'), core.text())[0] or core.text()))
        row = QHBoxLayout(); row.addWidget(core); row.addWidget(browse)
        form.addRow('代理核心程序', row)
        token = QLineEdit(current.get('secret', ''))
        token.setEchoMode(QLineEdit.Password)
        token.setMaxLength(2000)
        form.addRow('控制器令牌（可选）', token)
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        outer.addWidget(buttons)

        def save():
            value = dict(enabled=enabled.isChecked(), socket=socket_path.text().strip(), core=core.text().strip(), secret=token.text())
            try:
                if value['enabled']:
                    spec = importlib.util.spec_from_file_location('nekodrop_controller_validation', self.root / 'runtime/integration/clash_worker.py')
                    helper = importlib.util.module_from_spec(spec); spec.loader.exec_module(helper)
                    helper.Controller(value['socket'], value['core'], value['secret'])
                if not self.stop():
                    raise OSError(t('Clash 原接口恢复未完成，请重新连接控制器后重试。'))
                self.save(value)
                dialog.accept()
                self.start()
            except Exception as error:
                QMessageBox.warning(dialog, t('Clash TUN 联动'), str(error))
        buttons.accepted.connect(save)
        buttons.rejected.connect(dialog.reject)
        localizer.widgets(dialog)
        try:
            dialog.exec()
        finally:
            token.clear()
            current.clear()
            dialog.deleteLater()
