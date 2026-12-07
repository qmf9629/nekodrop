#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Opt-in Mihomo UNIX controller, verified peer executable and restorable lease."""
import fcntl
import http.client
import json
import os
from pathlib import Path
import re
import select
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import time

LIMIT = 1024 * 1024


def atomic(path, value):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temporary = tempfile.mkstemp(prefix='.lease-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as output:
            json.dump(value, output)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


class Controller:
    def __init__(self, endpoint, core, secret=''):
        if not isinstance(endpoint, str) or not Path(endpoint).is_absolute() or len(os.fsencode(endpoint)) > 107:
            raise ValueError('Use an absolute local UNIX controller socket path')
        if not isinstance(core, str) or not Path(core).is_absolute():
            raise ValueError('Choose the proxy core executable')
        self.endpoint, self.core = endpoint, Path(core).resolve(strict=True)
        if not stat.S_ISREG(self.core.stat().st_mode) or not os.access(self.core, os.X_OK):
            raise ValueError('Proxy core is not an executable file')
        if not isinstance(secret, str) or len(secret) > 2000 or any(ord(ch) <= 32 or ord(ch) >= 127 for ch in secret):
            raise ValueError('Invalid controller token')
        self.secret = secret
        self.identity = dict(socket=endpoint, core=str(self.core))

    def request(self, method, body=None):
        connection = http.client.HTTPConnection('localhost', timeout=2)
        stream = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        stream.settimeout(2)
        try:
            stream.connect(self.endpoint)
            pid, uid, _ = struct.unpack('3i', stream.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
            # Authenticate the actual accepted connection before sending a token.
            # An endpoint basename alone cannot establish which core serves it.
            if uid not in (os.getuid(), 0) or not os.path.samefile('/proc/' + str(pid) + '/exe', self.core):
                raise PermissionError('UNIX controller peer does not match the chosen proxy core')
            connection.sock = stream
            headers = {'Content-Type': 'application/json', 'Connection': 'close'}
            if self.secret:
                headers['Authorization'] = 'Bearer ' + self.secret
            payload = json.dumps(body).encode() if body is not None else None
            connection.request(method, '/configs', body=payload, headers=headers)
            response = connection.getresponse()
            content = response.read(LIMIT + 1)
            if len(content) > LIMIT:
                raise ValueError('Controller response is too large')
            if response.status not in (200, 204):
                raise OSError('Controller returned HTTP ' + str(response.status))
            return json.loads(content) if content else {}
        finally:
            connection.close()
            stream.close()

    def get(self):
        value = self.request('GET').get('interface-name')
        if not isinstance(value, str) or len(value) > 128 or any(ord(ch) < 32 for ch in value):
            raise ValueError('Controller does not expose a valid interface-name')
        return value

    def put(self, value):
        self.request('PATCH', {'interface-name': value})
        if self.get() != value:
            raise OSError('Controller did not confirm the selected interface')


class Link:
    def __init__(self, controller, path):
        self.controller, self.path = controller, Path(path)
        self.lease = None
        if self.path.exists():
            if self.path.is_symlink() or self.path.stat().st_size > 4096:
                raise ValueError('Invalid proxy interface lease')
            value = json.loads(self.path.read_text())
            if (not isinstance(value, dict) or value.get('controller') != controller.identity or
                not all(isinstance(value.get(key), str) and len(value[key]) <= 128 for key in ('previous', 'applied'))):
                raise ValueError('Restore the existing controller lease before choosing another controller')
            self.lease = value

    def reconcile(self, target):
        if target is not None and not re.fullmatch(r'[a-zA-Z0-9_.:-]{1,15}', target):
            raise ValueError('Invalid Linux network interface name')
        if target is None and self.lease is None:
            return 'idle', ''
        actual = self.controller.get()
        if target is None:
            if self.lease is not None and actual == self.lease['applied']:
                self.controller.put(self.lease['previous'])
                actual = self.lease['previous']
            self.path.unlink(missing_ok=True)
            self.lease = None
            return 'restored', actual
        if actual != target:
            previous = self.lease['previous'] if self.lease is not None and actual == self.lease['applied'] else actual
            # Persist the return path before issuing PATCH, including a crash
            # between the successful PATCH and its response.
            lease = dict(controller=self.controller.identity, previous=previous, applied=target)
            atomic(self.path, lease)
            self.lease = lease
            self.controller.put(target)
        return 'linked', target


def target(backend):
    result = subprocess.run([str(backend), '--network-info'], capture_output=True, text=True, timeout=3, check=True)
    info = json.loads(result.stdout)
    return info.get('name') if info.get('physical') is True and info.get('default_route') is True else None


def main():
    os.umask(0o077)
    command = sys.stdin.buffer.readline(16385)
    if len(command) > 16384:
        raise ValueError('Controller configuration is too large')
    config = json.loads(command)
    controller = Controller(config['socket'], config['core'], config.get('secret', ''))
    folder = Path(config['data'])
    if not folder.is_absolute():
        raise ValueError('Invalid controller data folder')
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    with os.fdopen(os.open(folder / 'watch.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600), 'w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        link = Link(controller, folder / 'lease.json')
        previous = None
        exit_code = 0

        def report(phase, name=''):
            nonlocal previous
            value = dict(event='clash_status', phase=phase, interface=name)
            if value != previous:
                print(json.dumps(value), flush=True)
                previous = value

        try:
            while True:
                try:
                    report(*link.reconcile(target(config['backend'])))
                except Exception as error:
                    # Never log controller bodies, paths, request headers or tokens.
                    report('waiting', type(error).__name__)
                if select.select([sys.stdin.buffer], [], [], 2)[0]:
                    break  # EOF or quit: no additional setting can change the controller.
        finally:
            try:
                report(*link.reconcile(None))
            except Exception as error:
                report('restore_pending', type(error).__name__)
                exit_code = 1
    return exit_code


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except Exception as error:
        print(json.dumps(dict(event='clash_status', phase='failed', interface=type(error).__name__)), flush=True)
        raise SystemExit(1)
