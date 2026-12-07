#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""AES-GCM credentials with a random master key in the desktop Secret Service."""
import base64
import ctypes as C
import ctypes.util
import fcntl
import os
from pathlib import Path
import sys

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

MAGIC = b"NEKODROP-SECRET-SERVICE-1\n"


class Attribute(C.Structure):
    _fields_ = [("name", C.c_char_p), ("type", C.c_int)]


class Schema(C.Structure):
    _fields_ = [("name", C.c_char_p), ("flags", C.c_int), ("attributes", Attribute * 32),
                ("reserved", C.c_int), *[("reserved" + str(i), C.c_void_p) for i in range(1, 8)]]


class Error(C.Structure):
    _fields_ = [("domain", C.c_uint), ("code", C.c_int), ("message", C.c_char_p)]


class Keyring:
    def __init__(self):
        name = ctypes.util.find_library("secret-1")
        if name is None:
            raise RuntimeError("Install libsecret and a desktop Secret Service")
        self.lib = C.CDLL(name)
        self.glib = C.CDLL(ctypes.util.find_library("glib-2.0"))
        self.schema = Schema()
        self.schema.name = b"io.github.qmf9629.nekodrop.credentials"
        self.schema.attributes[0] = Attribute(b"application", 0)
        self.schema.attributes[1] = Attribute(b"purpose", 0)
        self.attributes = [b"application", b"nekodrop", b"purpose", b"appleid-master-key", None]
        self.lib.secret_password_lookup_sync.argtypes = [C.POINTER(Schema), C.c_void_p, C.POINTER(C.c_void_p)]
        self.lib.secret_password_lookup_sync.restype = C.c_void_p
        self.lib.secret_password_store_sync.argtypes = [C.POINTER(Schema), C.c_char_p, C.c_char_p, C.c_char_p,
                                                       C.c_void_p, C.POINTER(C.c_void_p)]
        self.lib.secret_password_store_sync.restype = C.c_int
        self.lib.secret_password_free.argtypes = [C.c_void_p]
        self.glib.g_error_free.argtypes = [C.c_void_p]

    def check(self, error):
        if error.value:
            message = C.cast(error, C.POINTER(Error)).contents.message.decode("utf-8", errors="replace")
            self.glib.g_error_free(error)
            raise RuntimeError("Secret Service: " + message)

    def lookup(self):
        error = C.c_void_p()
        result = self.lib.secret_password_lookup_sync(C.byref(self.schema), None, C.byref(error), *self.attributes)
        self.check(error)
        if result is None:
            return None
        try:
            key = base64.b64decode(C.string_at(result), validate=True)
            if len(key) != 32:
                raise RuntimeError("Invalid key in Secret Service")
            return key
        finally:
            self.lib.secret_password_free(result)

    def store(self, key):
        error = C.c_void_p()
        result = self.lib.secret_password_store_sync(C.byref(self.schema), b"default", b"nekodrop Apple ID credentials",
                                                     base64.b64encode(key), None, C.byref(error), *self.attributes)
        self.check(error)
        if not result:
            raise RuntimeError("Secret Service did not store the credentials key")


def master_key(create=False):
    root = Path(os.environ.get("XDG_RUNTIME_DIR", ""))
    if not root.is_absolute():
        root = Path.home() / ".cache"
    folder = root / "nekodrop"
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    flags = os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW
    with os.fdopen(os.open(folder / "keyring.lock", flags, 0o600), "rb+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        keyring = Keyring()
        key = keyring.lookup()
        if key is None and create:
            key = os.urandom(32)
            keyring.store(key)
        if key is None:
            raise RuntimeError("Credentials key is missing; unlock the original login keyring")
        return key


def protect(data, key, scope):
    nonce = os.urandom(12)
    return MAGIC + nonce + AESGCM(key).encrypt(nonce, data, scope)


def unprotect(data, key, scope):
    if not data.startswith(MAGIC) or len(data) < len(MAGIC) + 28:
        raise ValueError("This is not a protected Linux credential")
    data = data[len(MAGIC):]
    return AESGCM(key).decrypt(data[:12], data[12:], scope)


def main():
    os.umask(0o077)
    try:
        operation = sys.argv[1]
        if operation == "ensure":
            master_key(create=True)
            return 0
        if operation not in ("encrypt", "decrypt") or len(sys.argv) != 3:
            raise ValueError("Expected encrypt/decrypt and a credential path")
        data = sys.stdin.buffer.read(4 * 1024 * 1024 + 1)
        if len(data) > 4 * 1024 * 1024:
            raise ValueError("Credential is too large")
        scope = ("nekodrop Apple ID\n" + str(Path(sys.argv[2]).absolute())).encode()
        key = master_key(create=operation == "encrypt")
        result = protect(data, key, scope) if operation == "encrypt" else unprotect(data, key, scope)
        sys.stdout.buffer.write(result)
        return 0
    except Exception as error:
        print("Could not protect credentials: " + str(error), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
