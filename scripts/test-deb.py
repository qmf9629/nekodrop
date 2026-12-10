#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Check a real .deb payload and run the relocated app without root installation."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('package', type=Path)
    args = parser.parse_args()
    package = args.package.resolve(strict=True)
    with package.open('rb') as stream: digest = hashlib.file_digest(stream, 'sha256').hexdigest()
    assert package.with_suffix('.deb.sha256').read_text().split()[0] == digest
    assert subprocess.check_output(['dpkg-deb', '-f', str(package), 'Package'], text=True).strip() == 'nekodrop'
    with tempfile.TemporaryDirectory(prefix='nekodrop-deb-check-') as temporary:
        root = Path(temporary)
        subprocess.run(['dpkg-deb', '-x', str(package), str(root / 'payload')], check=True)
        app = root / 'payload/usr/lib/nekodrop'
        info = json.loads((app / 'package-info.json').read_text())
        assert info['format'] == 'deb' and info['distribution'] == 'ubuntu24.04' and info['python'] == '3.12'
        assert (root / 'payload/usr/bin/nekodrop').resolve() == app / 'nekodrop'
        (root / 'run').mkdir(mode=0o700)
        (root / 'config/nekodrop').mkdir(parents=True)
        (root / 'config/nekodrop/settings.json').write_text(json.dumps(dict(
            DeviceName='Debian package fixture', SaveFolder=str(root / 'received'), AirDropOn=False)))
        env = dict(os.environ, XDG_CONFIG_HOME=str(root / 'config'), XDG_DATA_HOME=str(root / 'data'),
                   XDG_RUNTIME_DIR=str(root / 'run'), QT_QPA_PLATFORM='offscreen')
        for argument in ('--selftest', '--smoke-test', '--doctor'):
            subprocess.run([str(app / 'nekodrop'), argument], check=True, env=env, timeout=40)
    print('PASS Debian payload checksum, relocated Python/Qt/backend, protocols and non-root doctor')


if __name__ == '__main__':
    main()
