#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Fail builds with unresolved native helper libraries before packaging."""
from pathlib import Path
import subprocess
import sys

root = Path(sys.argv[1] if len(sys.argv) > 1 else 'dist/nekodrop').resolve()
for name in ('nekodrop-backend', 'owl', 'runtime/appleid/appleid',
             'runtime/appleid/anisette-linux', 'runtime/plugins/slirp4netns'):
    binary = root / name
    result = subprocess.run(['ldd', str(binary)], text=True, capture_output=True)
    if result.returncode or 'not found' in result.stdout:
        raise SystemExit('Unresolved native runtime: ' + name + '\n' + result.stdout + result.stderr)
    if name.endswith('anisette-linux') and any(lib in result.stdout for lib in ('libphobos', 'libdruntime')):
        raise SystemExit('The ADI helper must contain the D runtime: ' + result.stdout)
print('PASS native runtime dependencies and statically included D runtime')
