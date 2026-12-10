# SPDX-License-Identifier: GPL-2.0-only
"""Validated module settings, with secrets encrypted using desktop Secret Service."""
import importlib.util
import json
import math
import os
from pathlib import Path
import uuid

from package import data_home


def values(manifest, supplied):
    result = {}
    for setting in manifest['Settings']:
        key, kind = setting['Key'], setting['Type']
        value = supplied.get(key, setting['Default'])
        if kind == 'switch':
            valid = isinstance(value, bool)
        elif kind == 'number':
            valid = type(value) in (int, float) and math.isfinite(value) and (setting['Min'] is None or value >= setting['Min']) and (setting['Max'] is None or value <= setting['Max'])
        elif kind == 'choice':
            valid = isinstance(value, str) and value in [option['Item1'] for option in setting['Options']]
        else:
            valid = isinstance(value, str) and len(value) <= setting['MaxLength'] and '\x00' not in value
            if valid and kind == 'folder' and value:
                valid = Path(value).is_absolute() and Path(value).is_dir()
        if not valid:
            raise ValueError('Invalid plugin setting: ' + key)
        result[key] = value
    return result


def crypto():
    file = Path(__file__).resolve().parent.parent / 'appleid/secret_service.py'
    spec = importlib.util.spec_from_file_location('nekodrop_plugin_crypto', file)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def scope(plugin_id):
    return ('nekodrop plugin settings\n' + plugin_id).encode()


def load(manifest):
    root = data_home() / 'module-settings'
    path = root / (manifest['Id'] + '.json')
    current = json.loads(path.read_text()) if path.is_file() else {}
    protected = root / (manifest['Id'] + '.secrets')
    if protected.is_file():
        helper = crypto()
        current.update(json.loads(helper.unprotect(protected.read_bytes(), helper.master_key(), scope(manifest['Id']))))
    return values(manifest, current)


def atomic(path, content):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temp = path.with_name('.settings-' + uuid.uuid4().hex)
    try:
        with open(temp, 'xb') as output:
            os.chmod(temp, 0o600)
            output.write(content)
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def save(manifest, supplied):
    current = values(manifest, supplied)
    secrets = {setting['Key']: current.pop(setting['Key']) for setting in manifest['Settings'] if setting['Type'] == 'secret'}
    root = data_home() / 'module-settings'
    # Obtain the key before touching either stored file. A locked keyring fails closed.
    if secrets:
        helper = crypto()
        protected = helper.protect(json.dumps(secrets).encode(), helper.master_key(create=True), scope(manifest['Id']))
        atomic(root / (manifest['Id'] + '.secrets'), protected)
    atomic(root / (manifest['Id'] + '.json'), json.dumps(current).encode())
