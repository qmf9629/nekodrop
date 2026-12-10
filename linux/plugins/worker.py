#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Plugin supervisor and selected-file/confirmed-receive broker."""
import argparse
import json
import os
from pathlib import Path
import queue
import shutil
import signal
import stat
import sys
import tempfile
import threading
import time
import uuid

from package import backend, data_home, safe_name
from sandbox import Sandbox
from settings import load

LIMIT = 1024 * 1024
TERMINAL = {'sent', 'failed', 'declined', 'cancelled'}


def emit(event):
    print(json.dumps(event, ensure_ascii=False), flush=True)


def publish(receive, folder, names, total, count):
    if not isinstance(names, list) or not names or len(names) > count or len(names) > 1000:
        raise ValueError('Unexpected received file count')
    if len(set(names)) != len(names):
        raise ValueError('Duplicate received filenames')
    for name in names:
        if safe_name(name) != name or '/' in name or name in ('.', '..'):
            raise ValueError('Received filename must be a leaf name')
    folder.mkdir(parents=True, exist_ok=True)
    source_fd = os.open(receive, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        target_fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except BaseException:
        os.close(source_fd)
        raise
    created, temporary, received = [], [], 0
    try:
        for name in names:
            descriptor = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=source_fd)
            with os.fdopen(descriptor, 'rb') as source:
                info = os.fstat(source.fileno())
                if not stat.S_ISREG(info.st_mode):
                    raise ValueError('Received item is not a regular file')
                received += info.st_size
                if received > total:
                    raise ValueError('Received files exceed the approved size')
                temp = '.nekodrop-plugin-' + uuid.uuid4().hex + '.part'
                descriptor = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=target_fd)
                temporary.append(temp)
                with os.fdopen(descriptor, 'wb') as output:
                    remaining = info.st_size
                    while remaining:
                        block = source.read(min(1024 * 1024, remaining))
                        if not block:
                            raise ValueError('Received file changed while being published')
                        output.write(block)
                        remaining -= len(block)
                suffix, stem = Path(name).suffix, Path(name).stem
                for number in range(10000):
                    destination = name if number == 0 else f'{stem} ({number}){suffix}'
                    try:
                        os.link(temp, destination, src_dir_fd=target_fd, dst_dir_fd=target_fd, follow_symlinks=False)
                        created.append(destination)
                        break
                    except FileExistsError:
                        pass
                else:
                    raise ValueError('Too many same-name received files')
        for name in names:
            os.unlink(name, dir_fd=source_fd)
        return created
    except BaseException:
        for name in created:
            os.unlink(name, dir_fd=target_fd)
        raise
    finally:
        for name in temporary:
            os.unlink(name, dir_fd=target_fd)
        os.close(source_fd); os.close(target_fd)


class Supervisor:
    def __init__(self, args):
        self.args = args
        self.manifest = backend('--plugin-manifest', (args.package / 'plugin.json').read_text())
        self.plugin_id = self.manifest['Id']
        self.permissions = set(self.manifest['Permissions']) if self.manifest['Api'] >= 2 else {'lan', 'internet', 'send-files', 'receive-files'}
        self.peer_prefix, self.request_prefix = 'plugin:' + self.plugin_id + ':', 'pluginreq:' + self.plugin_id + ':'
        self.queue = queue.Queue(maxsize=128)
        self.stopped = threading.Event()
        self.write_lock = threading.Lock()
        self.jobs, self.requests, self.peers, self.calls = {}, {}, set(), {}
        self.last_notify = 0
        self.sandbox = None

    def post(self, command):
        with self.write_lock:
            if not self.stopped.is_set() and self.sandbox and self.sandbox.process.poll() is None:
                self.sandbox.process.stdin.write(json.dumps(command, ensure_ascii=False) + '\n')
                self.sandbox.process.stdin.flush()

    def enqueue(self, channel, stream):
        while not self.stopped.is_set():
            line = stream.readline(LIMIT + 1)
            if not line:
                self.queue.put(('eof', channel))
                return
            if len(line) > LIMIT:
                self.queue.put(('fatal', 'Plugin JSON line too large'))
                return
            try:
                item = json.loads(line)
                if isinstance(item, dict):
                    self.queue.put((channel, item))
            except (ValueError, TypeError):
                if channel == 'command':
                    self.queue.put(('fatal', 'Invalid plugin command'))
                    return

    def stage_send(self, command, job):
        target = self.send / uuid.uuid4().hex
        job['folder'] = target
        try:
            files = []
            for index, name in enumerate(command.get('files', [])):
                if job['cancel'].is_set() or self.stopped.is_set():
                    return
                descriptor = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                with os.fdopen(descriptor, 'rb') as source:
                    if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                        raise ValueError('Only selected regular files can be sent')
                    leaf = Path(name).name
                    folder = target / str(index)
                    folder.mkdir(parents=True, mode=0o700)
                    with open(folder / leaf, 'xb') as output:
                        while block := source.read(1024 * 1024):
                            if job['cancel'].is_set() or self.stopped.is_set():
                                return
                            output.write(block)
                    os.chmod(folder / leaf, 0o400)
                    files.append('/send/' + target.name + '/' + str(index) + '/' + leaf)
            if not job['cancel'].is_set() and not self.stopped.is_set():
                command['files'] = files
                self.post(command)
        except (OSError, ValueError) as error:
            self.queue.put(('local_event', dict(event='send', id=command['id'], state='failed', reason=str(error))))
        finally:
            job['done'].set()
            if job['cancel'].is_set() or self.stopped.is_set():
                shutil.rmtree(target, ignore_errors=True)

    def command(self, command):
        operation = command.get('do')
        for name, prefix in (('peer', self.peer_prefix), ('id', self.request_prefix)):
            if isinstance(command.get(name), str) and command[name].startswith(prefix):
                command[name] = command[name][len(prefix):]
        if operation == 'send':
            key, files = command.get('id'), command.get('files')
            if 'send-files' not in self.permissions or not isinstance(files, list) or not files or len(files) > 1000 or not isinstance(key, str) or not key or key in self.jobs or len(self.jobs) >= 16:
                raise ValueError('Invalid or duplicate plugin send')
            if command.get('peer') not in self.peers or any(not isinstance(p, str) for p in files):
                raise ValueError('Unknown plugin peer or selected file')
            job = dict(cancel=threading.Event(), done=threading.Event())
            self.jobs[key] = job
            thread = job['thread'] = threading.Thread(target=self.stage_send, args=(command, job), daemon=True)
            thread.start()
        elif operation == 'answer':
            request = self.requests.get(command.get('id'))
            if request is not None:
                request['approved'] = command.get('accept') is True
                self.post(command)
        elif operation == 'cancel':
            if job := self.jobs.get(command.get('id')):
                job['cancel'].set()
            if request := self.requests.get(command.get('id')):
                request['approved'] = False
            self.post(command)
        elif operation == 'reply':
            if command.get('seq') in self.calls:
                self.calls.pop(command['seq'])
                self.post(command)
        elif operation == 'look':
            self.post(command)
        elif operation == 'quit':
            self.stopped.set()
        # set/config from generic protocol startup cannot override broker settings.

    def event(self, event):
        call = event.get('call')
        if call:
            permission = {'notify': 'notify', 'open_url': 'open-url', 'clipboard': 'clipboard'}.get(call)
            seq = event.get('seq')
            if type(seq) is not int or seq < 0 or seq > 2**53:
                return
            if permission not in self.permissions or len(self.calls) >= 32:
                self.post(dict(do='reply', seq=seq, ok=False, error='permission or outstanding call limit'))
                return
            if call == 'notify':
                if time.monotonic() - self.last_notify < 3:
                    self.post(dict(do='reply', seq=seq, ok=False, error='too often'))
                    return
                self.last_notify = time.monotonic()
                args = dict(title=str(event.get('title', ''))[:64], text=str(event.get('text', ''))[:256])
            elif call == 'clipboard':
                args = dict(text=str(event.get('text', ''))[:65536])
            else:
                from urllib.parse import urlparse
                url = event.get('url', '')
                if not isinstance(url, str) or len(url) > 2048 or any(c.isspace() or ord(c) < 32 for c in url) or urlparse(url).scheme not in ('http', 'https') or not urlparse(url).hostname:
                    self.post(dict(do='reply', seq=seq, ok=False, error='invalid web URL'))
                    return
                args = dict(url=url)
            self.calls[seq] = call
            emit(dict(event='plugin_call', plugin=self.plugin_id, name=self.manifest['DisplayName'], call=call, seq=seq, args=args))
            return
        kind, key = event.get('event'), event.get('id')
        if not isinstance(key, str) or not key or len(key) > 200 or any(ord(c) < 32 for c in key):
            return
        if kind in ('peer', 'peer_gone') and 'send-files' in self.permissions:
            if kind == 'peer':
                if key not in self.peers and len(self.peers) >= 256:
                    return
                self.peers.add(key)
                event = dict(event=kind, id=self.peer_prefix + key, name=str(event.get('name', ''))[:128], model=str(event.get('model', ''))[:128])
            else:
                self.peers.discard(key)
                event = dict(event=kind, id=self.peer_prefix + key)
        elif kind == 'send' and 'send-files' in self.permissions and key in self.jobs:
            state = event.get('state')
            if state not in TERMINAL | {'sending', 'asking'}:
                return
            event = {k: event[k] for k in ('event', 'id', 'state', 'done', 'total', 'reason') if k in event}
            if state in TERMINAL:
                job = self.jobs.pop(key)
                job['cancel'].set()
                if job['done'].is_set() and job.get('folder'):
                    shutil.rmtree(job['folder'], ignore_errors=True)
        elif kind in ('asked', 'incoming', 'stored', 'lost') and 'receive-files' in self.permissions:
            if kind == 'asked':
                if key in self.requests or len(self.requests) >= 128:
                    return
                files = event.get('files')
                total = event.get('total', 0)
                if not isinstance(files, list) or not files or len(files) > 1000 or type(total) not in (int, float) or not 0 <= total <= 2**53:
                    return
                if any(not isinstance(f, dict) or not isinstance(f.get('name'), str) for f in files):
                    return
                self.requests[key] = dict(approved=False, total=total, count=len(files))
                event = dict(event=kind, id=key, sender=str(event.get('sender', ''))[:128], model=str(event.get('model', ''))[:128],
                             files=[dict(name=f['name'][:240], type=str(f.get('type', ''))[:80]) for f in files], total=total, waits=True)
            elif key not in self.requests:
                return
            elif kind == 'stored':
                request = self.requests.pop(key)
                try:
                    if not request['approved']:
                        raise ValueError('Receive was not approved')
                    names = publish(self.receive, self.args.folder, event.get('names'), request['total'], request['count'])
                    event = dict(event='stored', id=key, names=names)
                except (OSError, ValueError, TypeError) as error:
                    event = dict(event='lost', id=key, reason=str(error))
            elif kind == 'lost':
                self.requests.pop(key)
                event = dict(event=kind, id=key, reason=str(event.get('reason', ''))[:1000])
            else:
                event = {k: event[k] for k in ('event', 'id', 'done', 'total') if k in event}
            event['id'] = self.request_prefix + key
        else:
            return
        # Numeric progress from an untrusted process must not crash Qt consumers.
        for name in ('done', 'total'):
            if name in event and (type(event[name]) not in (int, float) or not 0 <= event[name] <= 2**53):
                event[name] = 0
        emit(event)

    def run(self):
        data = data_home() / 'plugins' / self.plugin_id
        data.mkdir(parents=True, exist_ok=True, mode=0o700)
        config = load(self.manifest)
        folders = []
        for setting in self.manifest['Settings']:
            key = setting['Key']
            if setting['Type'] == 'folder' and config[key]:
                folders.append(Path(config[key]).resolve(strict=True))
                config[key] = '/folders/' + str(len(folders) - 1)
        with tempfile.TemporaryDirectory(prefix='nekoplugin-') as temp:
            root = Path(temp)
            self.receive, self.send = root / 'receive', root / 'send'
            self.receive.mkdir(mode=0o700); self.send.mkdir(mode=0o700)
            entry = '/plugin/' + self.manifest['Entry']
            command = ['/usr/bin/python3', '-I', '-X', 'utf8', '-u', entry] if self.manifest['EntryType'] == 'python' else [entry]
            command += self.manifest['Args'] + ['--name', self.args.name, '--folder', '/received', '--data', '/data',
                                               '--address', '10.0.2.100', '--prefix', '24']
            self.sandbox = Sandbox(root, self.manifest, self.args.package, data, self.receive, self.send, folders, command, self.args.address)
            try:
                self.post(dict(do='config', values=config))
                config.clear()
                emit(dict(event='protocol_state', running=True, detail='Plugin namespaces and network policy ready'))
                for channel, stream in (('command', sys.stdin), ('event', self.sandbox.process.stdout)):
                    threading.Thread(target=self.enqueue, args=(channel, stream), daemon=True).start()
                # Drain untrusted stderr without retaining credentials or flooding UI logs.
                def drain():
                    while self.sandbox.process.stderr.read(8192):
                        pass
                threading.Thread(target=drain, daemon=True).start()
                while not self.stopped.is_set():
                    try:
                        channel, item = self.queue.get(timeout=.1)
                    except queue.Empty:
                        if self.sandbox.process.poll() is not None:
                            break
                        continue
                    if channel in ('eof', 'fatal'):
                        if channel == 'fatal':
                            raise ValueError(item)
                        break
                    try:
                        if channel == 'command':
                            self.command(item)
                        else:
                            self.event(item)
                    except (ValueError, OSError, TypeError, KeyError) as error:
                        if channel == 'command' and item.get('do') == 'send':
                            emit(dict(event='send', id=item.get('id'), state='failed', reason=str(error)))
                        else:
                            print('Rejected plugin message: ' + str(error)[:500], file=sys.stderr, flush=True)
            finally:
                self.stopped.set()
                for job in self.jobs.values():
                    job['cancel'].set()
                self.sandbox.close()
                deadline = time.monotonic() + 2
                for job in self.jobs.values():
                    job['done'].wait(max(0, deadline - time.monotonic()))
                for key in self.requests:
                    emit(dict(event='lost', id=self.request_prefix + key, reason='Plugin stopped'))
                for key in self.jobs:
                    emit(dict(event='send', id=key, state='cancelled'))


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--package', required=True, type=Path)
    parser.add_argument('--folder', required=True, type=Path)
    parser.add_argument('--name', default='nekodrop')
    parser.add_argument('--address', default='')
    parser.add_argument('--prefix', default='24')
    args = parser.parse_args()
    worker = None
    try:
        worker = Supervisor(args)
        def stop(*_):
            worker.stopped.set()
        signal.signal(signal.SIGTERM, stop)
        signal.signal(signal.SIGINT, stop)
        worker.run()
        return 0
    except Exception as error:
        emit(dict(event='protocol_state', running=False, detail=str(error)[:2000]))
        if worker and worker.sandbox:
            worker.sandbox.close()
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
