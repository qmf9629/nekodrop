# SPDX-License-Identifier: GPL-2.0-only
"""Actual native HEIC decoding, exclusive JPEG publication and shared text parsing."""
import base64
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from PIL import Image
import pillow_heif

ROOT = Path(__file__).resolve().parents[2] / 'dist/nekodrop'


class MediaFiles(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory(prefix='nekodrop-media-')
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)

    def worker(self, action, file):
        return subprocess.run([sys.executable, str(ROOT / 'frontend/media_worker.py'), action, str(file)],
                              capture_output=True, text=True, timeout=30)

    def test_heic_jpeg_and_preview_keep_original_and_never_overwrite(self):
        source = self.root / 'photo.heic'
        image = Image.new('RGB', (24, 16), '#d02040')
        pillow_heif.from_pillow(image).save(source, quality=100)
        original = source.read_bytes()
        existing = source.with_suffix('.jpg')
        existing.write_bytes(b'keep existing content')
        for index in (1, 2):
            result = self.worker('convert', source)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            converted = Path(json.loads(result.stdout)['path'])
            self.assertEqual(converted.name, f'photo ({index}).jpg')
            self.assertEqual(converted.stat().st_mode & 0o777, 0o600)
            with Image.open(converted) as decoded:
                self.assertEqual(decoded.size, (24, 16))
                self.assertGreater(decoded.getpixel((10, 10))[0], 180)
        self.assertEqual(source.read_bytes(), original)
        self.assertEqual(existing.read_bytes(), b'keep existing content')
        result = self.worker('preview', source)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        data = base64.b64decode(json.loads(result.stdout)['image'])
        with Image.open(BytesIO(data)) as decoded: self.assertEqual(decoded.size, (24, 16))
        self.assertEqual(list(self.root.glob('.nekodrop-photo-*')), [])

    def test_decoder_refuses_symlinks_fifos_oversize_and_malformed_inputs(self):
        valid = self.root / 'image.png'
        Image.new('RGB', (8, 8), 'blue').save(valid)
        link = self.root / 'link.png'; link.symlink_to(valid)
        fifo = self.root / 'fifo.png'; os.mkfifo(fifo)
        large = self.root / 'huge.heic'
        with large.open('wb') as output: output.truncate(64 * 1024 * 1024 + 1)
        invalid = self.root / 'invalid.heic'; invalid.write_bytes(b'not a picture')
        for file in (link, fifo, large, invalid):
            with self.subTest(file=file.name):
                result = self.worker('preview', file)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('error', json.loads(result.stdout))
        self.assertEqual(list(self.root.glob('*.jpg')), [])

    def text(self, paths):
        result = subprocess.run([str(ROOT / 'nekodrop-backend'), '--read-received-text'],
                                input=json.dumps([str(p) for p in paths]) + '\n',
                                text=True, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)['text']

    def test_shared_text_and_notes_parser_rejects_partial_or_binary_batches(self):
        plain = self.root / 'hello.txt'; plain.write_text('你好 Linux')
        note = self.root / 'note.notesairdropdocument'
        payload = 'Note body'.encode()
        message = bytes([18, len(payload)]) + payload
        for _ in range(4): message = bytes([10, len(message)]) + message
        note.write_bytes(message)
        self.assertEqual(self.text([plain, note]), '你好 Linux\n\nNote body')
        note.write_bytes(b'bad protobuf')
        self.assertIsNone(self.text([plain, note]))
        plain.write_bytes(b'\xff\x00binary')
        self.assertIsNone(self.text([plain]))
        link = self.root / 'link.txt'; link.symlink_to(plain)
        self.assertIsNone(self.text([link]))


if __name__ == '__main__':
    unittest.main()
