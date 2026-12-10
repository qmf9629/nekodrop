# SPDX-License-Identifier: GPL-2.0-only
"""Native file/image clipboard, previews and asynchronous JPEG copies."""
import base64
import json
import os
from pathlib import Path
import sys
import tempfile

from PySide6.QtCore import QMimeData, QObject, QProcess, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QImage, QPixmap
from PySide6.QtWidgets import QApplication, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from i18n import t

IMAGES = {'.png', '.jpg', '.jpeg', '.gif', '.bmp', '.tif', '.tiff', '.heic', '.heif', '.webp'}


class Media(QObject):
    status = Signal(str)
    converted = Signal(str, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.jobs, self.conversions, self.converting = {}, [], False
        self.stopped = False

    def run(self, action, payload, callback):
        if self.stopped or len(self.jobs) >= 8:
            callback({}); return None
        temporary = None
        if action == 'convert':
            try:
                descriptor, file = tempfile.mkstemp(prefix='.nekodrop-photo-', dir=payload.parent)
                os.close(descriptor); temporary = Path(file)
            except OSError:
                callback({}); return None
        process = QProcess(self)
        deadline = QTimer(process)
        deadline.setSingleShot(True); deadline.setInterval(30000)
        deadline.timeout.connect(process.kill)
        state = dict(buffer=bytearray(), finished=False)
        self.jobs[process] = deadline
        def read():
            state['buffer'].extend(bytes(process.readAllStandardOutput()))
            process.readAllStandardError()
            if len(state['buffer']) > 64 * 1024 * 1024: process.kill()
        def done(code=1, *_):
            if state['finished']: return
            state['finished'] = True
            deadline.stop(); read()
            try: result = json.loads(state['buffer']) if code == 0 else {}
            except (ValueError, TypeError): result = {}
            self.jobs.pop(process, None)
            if temporary is not None: temporary.unlink(missing_ok=True)
            if not self.stopped: callback(result if isinstance(result, dict) else {})
            process.deleteLater()
        process.readyReadStandardOutput.connect(read)
        process.readyReadStandardError.connect(read)
        process.finished.connect(done)
        process.errorOccurred.connect(lambda error: done() if error == QProcess.FailedToStart else None)
        if action == 'text':
            process.start(str(Path(__file__).resolve().parents[1] / 'nekodrop-backend'), ['--read-received-text'])
            process.write((json.dumps([str(p) for p in payload]) + '\n').encode())
            process.closeWriteChannel()
        else:
            process.start(sys.executable, [str(Path(__file__).with_name('media_worker.py')), action, str(payload)] +
                          ([str(temporary)] if temporary is not None else []))
        deadline.start()
        return process

    def preview(self, path, callback):
        if path.suffix.lower() not in IMAGES:
            callback(QImage()); return
        def loaded(result):
            try: image = QImage.fromData(base64.b64decode(result.get('image', ''), validate=True), 'PNG')
            except ValueError: image = QImage()
            callback(image)
        return self.run('preview', path, loaded)

    def copy(self, files):
        files = list(files)
        if not files: return
        urls = [QUrl.fromLocalFile(str(path)) for path in files]
        def put(image=None):
            mime = QMimeData()
            mime.setUrls(urls)
            if image is not None and not image.isNull(): mime.setImageData(image)
            QApplication.clipboard().setMimeData(mime)
        put()
        if len(files) == 1 and files[0].suffix.lower() in IMAGES:
            def add_image(image):
                current = QApplication.clipboard().mimeData()
                if current is not None and current.urls() == urls: put(image)
            self.preview(files[0], add_image)
        self.status.emit(t('已复制到剪贴板'))

    def copy_text(self, files):
        def loaded(result):
            if isinstance(result.get('text'), str) and result['text']:
                QApplication.clipboard().setText(result['text'])
                self.status.emit(t('已复制到剪贴板'))
        self.run('text', files, loaded)

    def convert(self, files):
        for path in files:
            if path.suffix.lower() in ('.heic', '.heif') and path not in self.conversions and len(self.conversions) < 256:
                self.conversions.append(path)
        self.next_conversion()

    def next_conversion(self):
        if self.stopped or self.converting or not self.conversions: return
        if len(self.jobs) >= 8:
            QTimer.singleShot(200, self.next_conversion); return
        path = self.conversions.pop(0)
        self.converting = True
        def completed(result):
            self.converting = False
            if result.get('path'):
                self.converted.emit(str(path), result['path'])
                self.status.emit(t('已保存 JPEG 副本：{0}', Path(result['path']).name))
            else:
                self.status.emit(t('JPEG 副本未生成，原始照片已保留：{0}', path.name))
            self.next_conversion()
        self.run('convert', path, completed)

    def stop(self):
        self.stopped = True
        self.conversions.clear()
        for process in list(self.jobs):
            process.kill(); process.waitForFinished(1000)


class FileActions(QWidget):
    def __init__(self, media, parent=None):
        super().__init__(parent)
        self.media, self.files, self.generation, self.validator, self.preview_job = media, [], 0, None, None
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.image = QLabel()
        self.image.setFixedSize(150, 100)
        self.image.setAlignment(Qt.AlignCenter)
        self.image.hide()
        layout.addWidget(self.image)
        buttons = QVBoxLayout()
        self.controls = []
        for label, method in (('打开文件', self.open_file), ('显示文件夹', self.reveal),
                              ('复制文件或图片', self.copy), ('复制文本', self.copy_text)):
            button = QPushButton(t(label)); button.setProperty('i18n_text', label)
            button.clicked.connect(method); buttons.addWidget(button)
            self.controls.append(button)
        layout.addLayout(buttons)
        self.set_files([])

    def set_files(self, files, validator=None):
        self.files = list(files); self.generation += 1
        self.validator = validator
        if self.preview_job in self.media.jobs: self.preview_job.kill()
        self.image.clear(); self.image.hide()
        for button in self.controls: button.setEnabled(bool(self.files))
        self.controls[-1].setEnabled(bool(self.files) and all(p.suffix.lower() in ('.txt', '.notesairdropdocument') for p in self.files))
        generation = self.generation
        if self.files and self.files[0].suffix.lower() in IMAGES:
            def loaded(image):
                if generation == self.generation and not image.isNull():
                    self.image.setPixmap(QPixmap.fromImage(image).scaled(150, 100, Qt.KeepAspectRatio, Qt.SmoothTransformation))
                    self.image.show()
            self.preview_job = self.media.preview(self.files[0], loaded)

    def current_files(self):
        return self.validator() if self.validator is not None else self.files

    def open_file(self):
        if files := self.current_files(): QDesktopServices.openUrl(QUrl.fromLocalFile(str(files[0])))

    def reveal(self):
        if files := self.current_files(): QDesktopServices.openUrl(QUrl.fromLocalFile(str(files[0].parent)))

    def copy(self):
        self.media.copy(self.current_files())

    def copy_text(self):
        self.media.copy_text(self.current_files())
