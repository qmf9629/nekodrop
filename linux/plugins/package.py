# SPDX-License-Identifier: GPL-2.0-only
"""Bounded, per-user plugin packages; validation never imports plugin code."""
from dataclasses import dataclass
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import stat
import subprocess
import tempfile
import uuid
import zipfile

MAX_PACKAGE = 512 * 1024 * 1024
MAX_EXPANDED = 2 * 1024 * 1024 * 1024
RECEIPT = '.nekodrop-receipt.json'


def data_home():
    value = Path(os.environ.get('XDG_DATA_HOME', ''))
    return (value if value.is_absolute() else Path.home() / '.local/share') / 'nekodrop'


def backend_path():
    return Path(os.environ.get('NEKODROP_BACKEND', Path(__file__).resolve().parents[2] / 'nekodrop-backend'))


def backend(command, value):
    reply = subprocess.run([str(backend_path()), command], input=value, text=True,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=90)
    if reply.returncode:
        raise ValueError(reply.stderr.strip()[:1000] or 'Plugin validation failed')
    return json.loads(reply.stdout)


def safe_name(value):
    if not isinstance(value, str) or not value or len(value) > 240 or '\\' in value or ':' in value:
        raise ValueError('Invalid package path')
    name = PurePosixPath(value)
    if name.is_absolute() or any(part in ('', '.', '..') for part in value.rstrip('/').split('/')):
        raise ValueError('Package path escapes its folder')
    return str(name)


@dataclass
class Package:
    raw: bytes
    manifest: dict
    sha256: str
    files: dict


def inspect_package(path, expected=None, expected_manifest=None):
    with open(path, 'rb') as source:
        raw = source.read(MAX_PACKAGE + 1)
    if len(raw) > MAX_PACKAGE:
        raise ValueError('Plugin package exceeds 512 MiB')
    digest = hashlib.sha256(raw).hexdigest()
    if expected and digest != expected.lower():
        raise ValueError('Plugin SHA-256 does not match the catalog')
    files, names, expanded = {}, set(), 0
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        if len(archive.infolist()) > 20000:
            raise ValueError('Too many plugin files')
        for item in archive.infolist():
            name = safe_name(item.filename)
            mode = item.external_attr >> 16
            if item.flag_bits & 1 or stat.S_ISLNK(mode) or stat.S_IFMT(mode) not in (0, stat.S_IFREG, stat.S_IFDIR):
                raise ValueError('Only ordinary files and directories are allowed')
            if name.casefold() in names or name.casefold() == RECEIPT.casefold():
                raise ValueError('Duplicate or reserved plugin path')
            names.add(name.casefold())
            if item.is_dir():
                continue
            expanded += item.file_size
            if item.file_size > MAX_PACKAGE or expanded > MAX_EXPANDED:
                raise ValueError('Plugin expands too large')
            files[name] = item
        if 'plugin.json' not in files or files['plugin.json'].file_size > 256 * 1024:
            raise ValueError('Missing or oversized plugin.json')
        text = archive.read(files['plugin.json']).decode('utf-8-sig')
        manifest = backend('--plugin-manifest', text)
        if expected_manifest is not None and manifest != expected_manifest:
            raise ValueError('Package manifest does not match the selected catalog entry')
        entry = manifest['Entry']
        if entry not in files:
            raise ValueError('Plugin entry is missing')
        if manifest['EntryType'] == 'exe':
            with archive.open(files[entry]) as source:
                if source.read(4) != b'\x7fELF':
                    raise ValueError('Native Linux plugin entry must be ELF')
    file_names = {p.casefold() for p in files}
    for name in files:
        parents = list(PurePosixPath(name).parents)[:-1]
        if any(str(parent).casefold() in file_names for parent in parents):
            raise ValueError('A plugin file is also a directory')
    return Package(raw, manifest, digest, files)


def install(package, reviewed=False, source='file'):
    root = data_home() / 'plugin-packages'
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    target = root / package.manifest['Id']
    if target.is_symlink():
        raise ValueError('Plugin target is a symbolic link')
    stage = Path(tempfile.mkdtemp(prefix='.install-', dir=root))
    old = root / ('.old-' + uuid.uuid4().hex)
    try:
        with zipfile.ZipFile(io.BytesIO(package.raw)) as archive:
            for name, item in package.files.items():
                output = stage / name
                output.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                with archive.open(item) as content, open(output, 'xb') as destination:
                    os.chmod(output, 0o700 if name == package.manifest['Entry'] else 0o600)
                    shutil.copyfileobj(content, destination, 1024 * 1024)
        (stage / RECEIPT).write_text(json.dumps(dict(sha256=package.sha256, reviewed=bool(reviewed), source=source)), encoding='utf-8')
        os.chmod(stage / RECEIPT, 0o600)
        if target.exists():
            target.rename(old)
        try:
            stage.rename(target)
        except BaseException:
            if old.exists():
                old.rename(target)
            raise
        shutil.rmtree(old, ignore_errors=True)
        return package.manifest['Id']
    finally:
        shutil.rmtree(stage, ignore_errors=True)


def uninstall(plugin_id):
    if not isinstance(plugin_id, str) or safe_name(plugin_id) != plugin_id or '/' in plugin_id:
        raise ValueError('Invalid plugin id')
    target = data_home() / 'plugin-packages' / plugin_id
    if target.is_symlink():
        raise ValueError('Plugin target is a symbolic link')
    if target.is_dir():
        removed = target.with_name('.remove-' + uuid.uuid4().hex)
        target.rename(removed)
        shutil.rmtree(removed)


def pack(folder, output):
    folder, output = Path(folder).resolve(), Path(output).absolute()
    backend('--plugin-manifest', (folder / 'plugin.json').read_text())
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=output.parent, suffix='.nekoplugin', delete=False) as temp:
        temporary = Path(temp.name)
    try:
        with zipfile.ZipFile(temporary, 'w', zipfile.ZIP_DEFLATED) as archive:
            for item in sorted(folder.rglob('*')):
                relative = item.relative_to(folder)
                if any(part in ('.git', '__pycache__') for part in relative.parts):
                    continue
                if item.is_symlink():
                    raise ValueError('Plugin folder contains a symbolic link')
                if item.is_file():
                    if item.resolve() in (output, temporary.resolve()):
                        continue
                    archive.write(item, relative.as_posix())
        inspect_package(temporary)
        os.chmod(temporary, 0o600)
        temporary.replace(output)
        return output
    finally:
        temporary.unlink(missing_ok=True)
