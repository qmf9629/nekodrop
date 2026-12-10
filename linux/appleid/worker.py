#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Cancellable private-pipe supervisor for the native Apple ID login."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import queue
import re
import shutil
import signal
import subprocess
import sys
import threading
import uuid

from components import prepare

OUT = threading.Lock()


def emit(event, **values):
    with OUT:
        print(json.dumps(dict(ev=event, **values), ensure_ascii=False), flush=True)


def profiles_home():
    value = Path(os.environ.get("XDG_DATA_HOME", ""))
    return (value if value.is_absolute() else Path.home() / ".local/share") / "nekodrop/appleid"


def remember_profile(root, profile_id):
    temporary = root / (".latest-" + uuid.uuid4().hex)
    try:
        temporary.write_text(json.dumps(dict(profile=profile_id)))
        temporary.replace(root / "latest.json")
    finally:
        temporary.unlink(missing_ok=True)


def terminate_group(process):
    if process is None:
        return
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def run(action, profile_id=None):
    cancelled, requests = threading.Event(), queue.Queue()
    active = [None]

    def cancel(*_):
        cancelled.set()
        terminate_group(active[0])

    def read():
        for line in sys.stdin:
            try:
                if len(line) > 256 * 1024:
                    raise ValueError("Apple ID request is too large")
                request = json.loads(line)
                if not isinstance(request, dict):
                    raise ValueError("Expected an Apple ID command")
                if request.get("do") == "cancel":
                    cancel()
                else:
                    requests.put(request)
            except (ValueError, TypeError):
                cancel()
        cancel()

    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, cancel)
    threading.Thread(target=read, daemon=True).start()
    created, retained, profile, writer = False, False, None, None
    try:
        first = None
        if action == "login":
            while not cancelled.is_set():
                try:
                    first = requests.get(timeout=.1)
                    break
                except queue.Empty:
                    pass
            if cancelled.is_set():
                return 1
            if not isinstance(first.get("email"), str) or not isinstance(first.get("password"), str) or not first["email"].strip() or not first["password"]:
                raise ValueError("Enter an Apple ID and password")

        def progress(message):
            if cancelled.is_set():
                raise InterruptedError("Cancelled")
            emit("status", msg=message)

        libraries = prepare(progress)
        if cancelled.is_set():
            return 1
        if action == "prepare":
            emit("prepared")
            return 0
        root = profiles_home()
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        if action == "login":
            profile_id, created = uuid.uuid4().hex, True
        if not re.fullmatch(r"[a-f0-9]{32}", profile_id or ""):
            raise ValueError("Choose a managed Apple ID profile")
        profile = root / profile_id
        if profile.is_symlink() or not created and not profile.is_dir():
            raise ValueError("Apple ID profile is unavailable")
        profile.mkdir(mode=0o700, exist_ok=not created)
        writer = os.fdopen(os.open(profile / '.writer.lock', os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600), 'rb+')
        try:
            fcntl.flock(writer, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError('An Apple ID operation is already using this profile') from None
        emit("profile", id=profile_id)
        runtime = Path(__file__).resolve().parent
        env = dict(os.environ, APPLEID_OUT=str(profile), NEKODROP_ANISETTE_LIBRARIES=str(libraries), NEKODROP_PYTHON=sys.executable)
        # libsecret may ask the desktop to unlock the login keyring. Do this
        # before attempting an Apple sign-in, so a session is never kept in plain.
        if action == "login":
            check = subprocess.Popen([sys.executable, str(runtime / "secret_service.py"), "ensure"],
                                     env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL, start_new_session=True)
            active[0] = check
            while check.poll() is None and not cancelled.wait(.1):
                pass
            if cancelled.is_set():
                return 1
            if check.returncode:
                raise RuntimeError("Unlock the desktop login keyring (Secret Service) and try again")
        process = subprocess.Popen([str(runtime / "appleid"), "--json" if action == "login" else "--" + action],
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   text=True, encoding="utf-8", env=env, start_new_session=True)
        active[0] = process
        output, reader_done = queue.Queue(), threading.Event()

        def events():
            try:
                for line in process.stdout:
                    try:
                        event = json.loads(line)
                        if isinstance(event, dict):
                            output.put(event)
                    except ValueError:
                        # --refresh and --contacts use plain progress lines.
                        output.put(dict(ev="status", msg=line.strip()[:1000]))
            finally:
                reader_done.set()

        threading.Thread(target=events, daemon=True).start()
        # No native stderr is copied to a general log or a GUI text field.
        threading.Thread(target=lambda: process.stderr.read(), daemon=True).start()
        if first is not None:
            process.stdin.write(json.dumps({"email": first["email"].strip(), "password": first["password"], "model": "MacPro7,1"}) + "\n")
            process.stdin.flush()
            first.clear()
        need_code, terminal = False, False
        while process.poll() is None or not reader_done.is_set() or not output.empty():
            if cancelled.is_set():
                return 1
            try:
                event = output.get(timeout=.1)
                kind = event.get("ev")
                if kind == "need_code":
                    need_code = True
                if kind in ("done", "later"):
                    retained = terminal = True
                    remember_profile(root, profile_id)
                    # Only paths belonging to this newly created profile pass.
                    event["identity"] = str(profile / "identity") if kind == "done" else ""
                if kind in ("status", "need_code", "done", "later", "error"):
                    emit(kind, **{key: value for key, value in event.items() if key != "ev"})
            except queue.Empty:
                pass
            if need_code:
                try:
                    answer = requests.get_nowait()
                except queue.Empty:
                    continue
                code = answer.get("code", "")
                if not isinstance(code, str) or not re.fullmatch(r"[0-9]{6}", code.strip()):
                    emit("status", msg="Enter the six-digit Apple verification code")
                    continue
                process.stdin.write(json.dumps(dict(code=code.strip())) + "\n")
                process.stdin.flush()
                need_code = False
        status = process.wait()
        if status == 0 and action in ("refresh", "contacts"):
            emit("done", identity=str(profile / "identity"))
        elif not terminal and status:
            emit("reauth" if status == 2 else "error", msg="Apple sign-in must be renewed" if status == 2 else "Apple ID operation failed")
        return status
    except InterruptedError:
        return 1
    except Exception as error:
        if not cancelled.is_set():
            emit("error", msg=str(error))
        return 1
    finally:
        terminate_group(active[0])
        if active[0] is not None:
            active[0].wait(timeout=5)
        if writer is not None:
            writer.close()
        if created and not retained and profile is not None:
            if (profile / "session.plist").is_file() and not cancelled.is_set():
                # Apple can issue the encrypted session before a transient
                # certificate error. Keep it available for manual refresh.
                remember_profile(profile.parent, profile.name)
            else:
                shutil.rmtree(profile, ignore_errors=True)


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("login", "prepare", "refresh", "contacts"))
    parser.add_argument("--profile")
    args = parser.parse_args()
    raise SystemExit(run(args.action, args.profile))
