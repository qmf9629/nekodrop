#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Bounded photo decoding in a short-lived process; originals are kept."""
import base64
from io import BytesIO
import json
import os
from pathlib import Path
import resource
import stat
import sys
import tempfile
import warnings

MAX_INPUT = 64 * 1024 * 1024
MAX_PIXELS = 32 * 1024 * 1024


def photo(path):
    from PIL import Image, ImageOps
    import pillow_heif
    Image.MAX_IMAGE_PIXELS = MAX_PIXELS
    warnings.simplefilter('error', Image.DecompressionBombWarning)
    pillow_heif.register_heif_opener(thumbnails=False)
    descriptor = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, 'rb') as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= MAX_INPUT:
            raise ValueError('Photo is not a regular file or exceeds 64 MiB')
        with Image.open(source) as image:
            if image.width * image.height > MAX_PIXELS:
                raise ValueError('Photo exceeds the decoded image limit')
            return ImageOps.exif_transpose(image).convert('RGB')


def convert(path, staging=None):
    if path.suffix.lower() not in ('.heic', '.heif'):
        raise ValueError('Only HEIC/HEIF photos need a JPEG copy')
    image = photo(path)
    if staging is None:
        descriptor, name = tempfile.mkstemp(prefix='.nekodrop-photo-', dir=path.parent)
    else:
        if staging.parent != path.parent or not staging.name.startswith('.nekodrop-photo-'):
            raise ValueError('Invalid JPEG staging file')
        name = staging
        descriptor = os.open(staging, os.O_WRONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK)
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, 'wb') as output:
            image.save(output, format='JPEG', quality=95)
            output.flush(); os.fsync(output.fileno())
        for index in range(10000):
            target = path.with_name(path.stem[:180] + (f' ({index})' if index else '') + '.jpg')
            try:
                os.link(temporary, target)
                return dict(path=str(target))
            except FileExistsError:
                continue
        raise ValueError('No available name for the JPEG copy')
    finally:
        temporary.unlink(missing_ok=True)


def main():
    os.umask(0o077)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_CPU, (20, 20))
    resource.setrlimit(resource.RLIMIT_AS, (1024 * 1024 * 1024,) * 2)
    resource.setrlimit(resource.RLIMIT_FSIZE, (128 * 1024 * 1024,) * 2)
    try:
        action, file, *extra = sys.argv[1:]
        path = Path(file)
        if not path.is_absolute(): raise ValueError('Use an absolute photo path')
        if action == 'convert':
            result = convert(path, Path(extra[0]) if extra else None)
        elif action == 'preview':
            image = photo(path)
            image.thumbnail((384, 256))
            output = BytesIO()
            image.save(output, format='PNG')
            result = dict(image=base64.b64encode(output.getvalue()).decode('ascii'))
        else:
            raise ValueError('Unknown photo operation')
        print(json.dumps(result))
        return 0
    except Exception as error:
        print(json.dumps(dict(error=str(error)[:500])))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
