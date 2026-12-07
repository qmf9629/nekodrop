# SPDX-License-Identifier: GPL-2.0-only
"""Rootless bwrap namespaces, capability drop, nft egress and slirp NAT."""
import ctypes.util
import ipaddress
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent


def network_info():
    addresses = json.loads(subprocess.check_output(['ip', '-j', '-4', 'addr'], timeout=5))
    hosts, subnets = [], []
    for interface in addresses:
        for addr in interface.get('addr_info', []):
            if addr.get('family') == 'inet':
                hosts.append(str(ipaddress.IPv4Address(addr['local'])))
                if addr.get('scope') == 'global' and interface.get('operstate') == 'UP':
                    subnets.append(str(ipaddress.ip_network(addr['local'] + '/' + str(addr['prefixlen']), strict=False)))
    return sorted(set(hosts)), sorted(set(subnets))


def network_policy(permissions, hosts, subnets):
    lan = bool(set(permissions) & {'lan', 'send-files', 'receive-files'})
    internet = 'internet' in permissions
    inbound = 'ip saddr { ' + ', '.join(subnets) + ' } accept' if lan and subnets else ''
    lines = ['table inet nekodrop {',
             'chain input { type filter hook input priority 0; policy drop;',
             'iifname lo accept', 'ct state established,related accept',
             # slirp preserves remote IPv4 source addresses for forwarded ports.
             inbound, '}',
             'chain output { type filter hook output priority 0; policy drop;',
             'oifname lo accept', 'ct state established,related accept']
    if hosts:
        lines.append('ip daddr { ' + ', '.join(hosts) + ' } reject')
    lines.append('ip daddr { 0.0.0.0/8, 10.0.2.0/24, 127.0.0.0/8, 169.254.0.0/16 } reject')
    if lan and subnets:
        lines.append('ip daddr { ' + ', '.join(subnets) + ' } accept')
    if internet:
        lines += ['ip daddr { 10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16, 224.0.0.0/4, 240.0.0.0/4 } reject', 'meta nfproto ipv4 accept']
    return '\n'.join(line for line in lines if line) + '\n}\n}\n'


def requirements():
    missing = [name for name in ('bwrap', 'ip', 'nft') if not shutil.which(name)]
    if not ctypes.util.find_library('seccomp'):
        missing.append('libseccomp')
    return missing


class Sandbox:
    def __init__(self, root, manifest, package, data, receive, send, folders, command, address=''):
        self.root, self.manifest = Path(root), manifest
        self.process = self.network = None
        self.api = self.root / 'slirp.sock'
        self.exit_fd = self.info_fd = None
        self.networked = bool(set(manifest['Permissions']) & {'lan', 'internet', 'send-files', 'receive-files'}) or manifest['Api'] == 1
        permissions = manifest['Permissions'] if manifest['Api'] >= 2 else ['lan', 'internet']
        missing = requirements()
        if missing:
            raise RuntimeError('Install plugin sandbox dependencies: ' + ', '.join(missing))
        slirp = Path(os.environ.get('NEKODROP_RUNTIME', HERE.parent)) / 'plugins/slirp4netns'
        if not slirp.is_file():
            located = shutil.which('slirp4netns')
            slirp = Path(located) if located else slirp
        if self.networked and not slirp.is_file():
            raise RuntimeError('slirp4netns is required for plugin network isolation')
        policy = self.root / 'policy'
        policy.mkdir(mode=0o700)
        hosts, subnets = network_info()
        (policy / 'network.nft').write_text(network_policy(permissions, hosts, subnets))
        (policy / 'config.json').write_text(json.dumps(dict(network=self.networked, command=command)))
        control = self.root / 'control'
        control.mkdir(mode=0o700)
        os.mkfifo(control / 'go', 0o600)
        self.control = control
        args = [shutil.which('bwrap'), '--die-with-parent', '--new-session', '--unshare-all', '--unshare-user',
                '--uid', '0', '--gid', '0', '--cap-drop', 'ALL', '--cap-add', 'CAP_SETPCAP', '--cap-add', 'CAP_NET_ADMIN',
                '--clearenv', '--setenv', 'PATH', '/usr/bin:/bin', '--setenv', 'HOME', '/home/plugin',
                '--setenv', 'LANG', 'C.UTF-8', '--setenv', 'PYTHONIOENCODING', 'utf-8',
                '--ro-bind', '/usr', '/usr', '--proc', '/proc', '--dev', '/dev',
                '--tmpfs', '/tmp', '--dir', '/home/plugin', '--dir', '/etc', '--dir', '/run',
                '--ro-bind', str(package), '/plugin', '--ro-bind', str(policy), '/policy',
                '--ro-bind', str(HERE / 'network_setup.py'), '/setup.py',
                '--ro-bind', str(control), '/control', '--bind', str(data), '/data',
                '--ro-bind', str(send), '/send', '--chdir', '/plugin']
        for name in ('bin', 'sbin', 'lib', 'lib64'):
            path = Path('/') / name
            if path.is_symlink():
                args += ['--symlink', os.readlink(path), '/' + name]
            elif path.is_dir():
                args += ['--ro-bind', str(path), str(path)]
        for name in ('ld.so.cache', 'nsswitch.conf', 'ssl/certs'):
            path = Path('/etc') / name
            if path.exists():
                args += ['--ro-bind', str(path), str(path)]
        resolver = policy / 'resolv.conf'
        resolver.write_text('nameserver 9.9.9.9\nnameserver 1.1.1.1\n' if 'internet' in permissions else '')
        args += ['--ro-bind', str(resolver), '/etc/resolv.conf']
        if manifest['Api'] == 1 or 'receive-files' in permissions:
            args += ['--bind', str(receive), '/received']
        else:
            args += ['--tmpfs', '/received', '--remount-ro', '/received']
        for index, folder in enumerate(folders):
            args += ['--bind', str(folder), '/folders/' + str(index)]
        if self.networked:
            args += ['--cap-add', 'CAP_NET_RAW']
        read_info, write_info = os.pipe()
        self.info_fd = read_info
        args += ['--info-fd', str(write_info), '/usr/bin/python3', '-I', '-S', '/setup.py']
        try:
            self.process = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                            text=True, encoding='utf-8', pass_fds=(write_info,), start_new_session=True)
        finally:
            os.close(write_info)
        # bwrap writes the child PID before the trusted child blocks at /control/go.
        import select
        if not select.select([read_info], [], [], 8)[0]:
            self.close()
            raise RuntimeError('Plugin sandbox did not initialize')
        with os.fdopen(read_info) as info:
            self.info_fd = None
            raw = info.read()
        if not raw.strip():
            detail = self.process.stderr.read()[:2000]
            self.close()
            raise RuntimeError('Could not create plugin sandbox: ' + detail)
        try:
            details = json.loads(raw)
        except ValueError:
            self.close()
            raise RuntimeError('Invalid sandbox startup response') from None
        if not details.get('child-pid'):
            detail = self.process.stderr.read()[:2000]
            self.close()
            raise RuntimeError('Could not create plugin sandbox: ' + detail)
        try:
            if self.networked:
                ready_r, ready_w = os.pipe()
                exit_r, self.exit_fd = os.pipe()
                args = [str(slirp), '--configure', '--disable-host-loopback', '--disable-dns',
                        '--enable-sandbox', '--enable-seccomp', '--api-socket', str(self.api),
                        '--ready-fd', str(ready_w), '--exit-fd', str(exit_r), str(details['child-pid']), 'tap0']
                try:
                    self.network = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                                    pass_fds=(ready_w, exit_r), start_new_session=True)
                finally:
                    os.close(ready_w); os.close(exit_r)
                try:
                    if not select.select([ready_r], [], [], 10)[0] or os.read(ready_r, 1) != b'1':
                        try:
                            _, error = self.network.communicate(timeout=2)
                        except subprocess.TimeoutExpired:
                            error = b'network helper did not become ready'
                        raise RuntimeError('Could not initialize isolated plugin network: ' + error.decode(errors='replace')[:2000])
                finally:
                    os.close(ready_r)
                rules = manifest.get('Firewall', [])
                ports = 0
                for rule in rules:
                    bounds = [int(x) for x in rule['Item2'].split('-')]
                    for port in range(bounds[0], bounds[-1] + 1):
                        ports += 1
                        if ports > 128:
                            raise RuntimeError('Plugin requests more than 128 forwarded ports')
                        if not address or address not in hosts:
                            raise RuntimeError('Plugin inbound ports need an active LAN address')
                        self.forward(rule['Item1'], address, port)
            # Nonblocking open also detects a trusted setup failure without hanging.
            deadline = time.monotonic() + 8
            while True:
                if self.process.poll() is not None:
                    raise RuntimeError('Plugin setup failed: ' + self.process.stderr.read()[:2000])
                try:
                    gate = os.open(control / 'go', os.O_WRONLY | os.O_NONBLOCK)
                    with os.fdopen(gate, 'wb') as ready:
                        ready.write(b'1')
                    break
                except OSError as error:
                    if error.errno != 6 or time.monotonic() > deadline:
                        raise
                    time.sleep(.03)
        except BaseException:
            self.close()
            raise

    def forward(self, protocol, address, port):
        with socket.socket(socket.AF_UNIX) as connection:
            connection.settimeout(5)
            connection.connect(str(self.api))
            request = dict(execute='add_hostfwd', arguments=dict(proto=protocol, host_addr=address, host_port=port, guest_addr='10.0.2.100', guest_port=port))
            connection.sendall(json.dumps(request).encode())
            connection.shutdown(socket.SHUT_WR)
            result = json.loads(connection.recv(65536))
            if 'error' in result:
                raise RuntimeError('Plugin port unavailable: ' + str(result['error']))

    def close(self):
        for attr in ('info_fd', 'exit_fd'):
            value = getattr(self, attr, None)
            if value is not None:
                os.close(value)
                setattr(self, attr, None)
        for process in (self.process, self.network):
            if process is not None:
                if process.poll() is None:
                    try:
                        os.killpg(process.pid, 9)
                    except ProcessLookupError:
                        pass
                process.wait(timeout=5)
                for stream in (process.stdin, process.stdout, process.stderr):
                    if stream is not None and not stream.closed:
                        stream.close()
