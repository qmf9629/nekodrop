#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Trusted entry in the new namespaces. Drop privileges before plugin exec."""
import ctypes as C
import errno
import json
import os
import subprocess
import sys


def confine():
    libc = C.CDLL(None, use_errno=True)
    def prctl(operation, value):
        if libc.prctl(operation, value, 0, 0, 0) < 0:
            raise OSError(C.get_errno(), 'Could not confine plugin capabilities')
    prctl(38, 1)  # PR_SET_NO_NEW_PRIVS
    # Empty the bounding set before clearing the permitted/effective sets.
    for capability in range(64):
        if libc.prctl(24, capability, 0, 0, 0) < 0 and C.get_errno() != errno.EINVAL:
            raise OSError(C.get_errno(), 'Could not drop plugin capability')
    class Header(C.Structure):
        _fields_ = [('version', C.c_uint32), ('pid', C.c_int)]
    class Data(C.Structure):
        _fields_ = [('effective', C.c_uint32), ('permitted', C.c_uint32), ('inheritable', C.c_uint32)]
    header, data = Header(0x20080522, 0), (Data * 2)()
    if libc.capset(C.byref(header), C.byref(data)) < 0:
        raise OSError(C.get_errno(), 'Could not clear plugin capabilities')
    # Deny namespace changes even if a desktop permits unprivileged userns.
    seccomp = C.CDLL('libseccomp.so.2')
    seccomp.seccomp_init.argtypes = [C.c_uint32]
    seccomp.seccomp_init.restype = C.c_void_p
    seccomp.seccomp_syscall_resolve_name.argtypes = [C.c_char_p]
    seccomp.seccomp_rule_add.argtypes = [C.c_void_p, C.c_uint32, C.c_int, C.c_uint]
    class Compare(C.Structure):
        _fields_ = [('arg', C.c_uint), ('op', C.c_int), ('mask', C.c_uint64), ('value', C.c_uint64)]
    seccomp.seccomp_rule_add_array.argtypes = [C.c_void_p, C.c_uint32, C.c_int, C.c_uint, C.POINTER(Compare)]
    seccomp.seccomp_load.argtypes = [C.c_void_p]
    seccomp.seccomp_release.argtypes = [C.c_void_p]
    context = seccomp.seccomp_init(0x7fff0000)  # SCMP_ACT_ALLOW
    if not context:
        raise RuntimeError('Could not initialize plugin syscall filter')
    try:
        for name in ('unshare', 'setns', 'mount', 'umount2', 'pivot_root', 'ptrace', 'process_vm_readv',
                     'process_vm_writev', 'bpf', 'kexec_load', 'kexec_file_load', 'reboot',
                     'init_module', 'finit_module', 'delete_module', 'open_by_handle_at'):
            number = seccomp.seccomp_syscall_resolve_name(name.encode())
            if number >= 0 and seccomp.seccomp_rule_add(context, 0x50000 | errno.EPERM, number, 0) != 0:
                raise RuntimeError('Could not add plugin syscall filter')
        clone = seccomp.seccomp_syscall_resolve_name(b'clone')
        # Namespace flags are argument zero on the supported x86_64/aarch64 ABIs.
        for flag in (0x20000, 0x2000000, 0x4000000, 0x8000000, 0x10000000, 0x20000000, 0x40000000):
            condition = Compare(0, 7, flag, flag)
            if seccomp.seccomp_rule_add_array(context, 0x50000 | errno.EPERM, clone, 1, C.byref(condition)) != 0:
                raise RuntimeError('Could not restrict plugin namespace creation')
        clone3 = seccomp.seccomp_syscall_resolve_name(b'clone3')
        # Its pointer argument cannot be inspected safely; libc falls back to clone.
        if clone3 >= 0 and seccomp.seccomp_rule_add(context, 0x50000 | errno.ENOSYS, clone3, 0) != 0:
            raise RuntimeError('Could not restrict clone3')
        # Bluetooth/vsock and other host-wide socket families do not necessarily
        # follow network namespaces. Only Unix, IP and namespace-local netlink
        # are needed by the plugin bridge. Deny unknown future families too.
        for syscall in (b'socket', b'socketpair'):
            number = seccomp.seccomp_syscall_resolve_name(syscall)
            if number < 0:
                continue
            for family in range(46):
                if family in (1, 2, 10, 16):
                    continue
                condition = Compare(0, 4, family, 0)  # SCMP_CMP_EQ
                if seccomp.seccomp_rule_add_array(context, 0x50000 | errno.EPERM, number, 1, C.byref(condition)) != 0:
                    raise RuntimeError('Could not restrict plugin socket family')
            condition = Compare(0, 5, 46, 0)  # SCMP_CMP_GE
            if seccomp.seccomp_rule_add_array(context, 0x50000 | errno.EPERM, number, 1, C.byref(condition)) != 0:
                raise RuntimeError('Could not restrict unknown socket families')
        if seccomp.seccomp_load(context) != 0:
            raise RuntimeError('Could not load plugin syscall filter')
    finally:
        seccomp.seccomp_release(context)


def main():
    os.umask(0o077)
    config = json.loads(open('/policy/config.json', encoding='utf-8').read())
    if config.get('network'):
        subprocess.run(['/usr/sbin/nft', '-f', '/policy/network.nft'], check=True, stdin=subprocess.DEVNULL)
    confine()
    # The parent cannot release this gate until slirp and all port forwards exist.
    with open('/control/go', 'rb') as ready:
        if ready.read(1) != b'1':
            raise RuntimeError('Plugin network setup did not finish')
    os.execv(config['command'][0], config['command'])


if __name__ == '__main__':
    main()
