# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Run one command with access to only the files it was given. Linux enforces it, not a check of the text.

    python -I -S lock.py [--ro PATH]... [--rw PATH]... [--files PATH]... [--env K=V]... [--python DIR] [--sockets] [--screen] -- COMMAND ARG...

- Landlock: every file not under a --ro, --rw or --files path is refused, for the command and all it starts.
  --files is --rw for ordinary files and folders only: no links, pipes or sockets, and nothing moved in from
  another folder. rurbot itself reads and writes there, outside the lock, and must not be led elsewhere.
- No new privileges: sudo and other setuid programs can't raise rights.
- seccomp: no local (Unix) sockets, unless --sockets. Through them a command could ask systemd, Docker or the
  desktop to run something outside the lock. Internet connections work.
- --screen: sockets that have no file can be reached too. A window needs that: the X screen listens on one.

It starts nothing if any part can't be set up. Standard library only: it runs before every command."""

import ctypes
import os
import platform
import struct
import sys

MIN_ABI = 3  # Linux 6.2; older ones can't stop a file outside the lock from being emptied
CREATE_RULESET, ADD_RULE, RESTRICT_SELF = 444, 445, 446  # the same numbers on every architecture
EXECUTE, READ_FILE, READ_DIR = 1 << 0, 1 << 2, 1 << 3
READ = EXECUTE | READ_FILE | READ_DIR
# device files, sockets, pipes, symbolic links, and moving or linking between folders
NOT_PLAIN = (1 << 6) | (1 << 9) | (1 << 10) | (1 << 11) | (1 << 12) | (1 << 13)
# rights that exist for a plain file: execute, write, read, truncate, device ioctl
FILE_RIGHTS = EXECUTE | (1 << 1) | READ_FILE | (1 << 14) | (1 << 15)
# audit arch, socket(), clone-independent io_uring_setup()
ARCH = {"x86_64": (0xC000003E, 41), "aarch64": (0xC00000B7, 198)}
IO_URING_SETUP = 425

_libc = ctypes.CDLL(None, use_errno=True) if sys.platform == "linux" else None


class Prog(ctypes.Structure):  # up here: Python 3.14 loads a file of its own for this, which the lock may already refuse
    _fields_ = [("len", ctypes.c_ushort), ("filter", ctypes.c_void_p)]


def abi() -> int:
    """Landlock version of this kernel; 0 or less = not available."""
    if sys.platform != "linux" or platform.machine() not in ARCH:
        return 0
    return _libc.syscall(ctypes.c_long(CREATE_RULESET), None, ctypes.c_size_t(0), ctypes.c_uint32(1))


def _check(result: int, what: str) -> int:
    if result < 0:
        raise OSError(ctypes.get_errno(), f"{what}: {os.strerror(ctypes.get_errno())}")
    return result


def _restrict_files(ro: list[str], rw: list[str], files: list[str], screen: bool) -> None:
    version = abi()
    if version < MIN_ABI:
        raise OSError(f"this Linux kernel can't lock files (Landlock {version}, needs {MIN_ABI}: Linux 6.2 or newer)")
    everything = (1 << (16 if version >= 5 else 15)) - 1
    # no signals to programs outside the lock (2), and no abstract sockets (1) unless it opens a window
    scope = 0 if version < 6 else 2 if screen else 3
    attr = struct.pack("=QQQ", everything, 0, scope)[: 24 if version >= 6 else 8]
    ruleset = _check(_libc.syscall(ctypes.c_long(CREATE_RULESET), attr, ctypes.c_size_t(len(attr)),
                                   ctypes.c_uint32(0)), "landlock ruleset")
    for paths, rights in ((ro, READ), (rw, everything), (files, everything & ~NOT_PLAIN)):
        for path in paths:
            try:
                fd = os.open(path, os.O_PATH | os.O_CLOEXEC)
            except FileNotFoundError:
                continue  # nothing there to allow
            allowed = rights if os.path.isdir(path) else rights & FILE_RIGHTS
            rule = struct.pack("=Qi", allowed & everything, fd)
            _check(_libc.syscall(ctypes.c_long(ADD_RULE), ctypes.c_int(ruleset), ctypes.c_int(1), rule,
                                 ctypes.c_uint32(0)), f"landlock rule for {path}")
            os.close(fd)
    _check(_libc.syscall(ctypes.c_long(RESTRICT_SELF), ctypes.c_int(ruleset), ctypes.c_uint32(0)), "landlock")
    os.close(ruleset)


def _no_local_sockets() -> None:
    arch, socket_nr = ARCH[platform.machine()]
    allow, eperm, enosys = 0x7FFF0000, 0x00050000 | 1, 0x00050000 | 38
    load, jeq, jge, ret = 0x20, 0x15, 0x35, 0x06
    prog = [
        (load, 0, 0, 4),                   # architecture
        (jeq, 1, 0, arch), (ret, 0, 0, eperm),   # another one (32-bit programs) has other numbers: refuse
        (load, 0, 0, 0),                   # system call number
        (jge, 0, 1, 0x40000000), (ret, 0, 0, eperm),  # x32 calls
        (jeq, 0, 1, IO_URING_SETUP), (ret, 0, 0, enosys),  # could open sockets out of this filter's sight
        (jeq, 0, 3, socket_nr),
        (load, 0, 0, 16),                  # first argument: the address family
        (jeq, 0, 1, 1), (ret, 0, 0, eperm),      # AF_UNIX (socketpair, used between own processes, still works)
        (ret, 0, 0, allow),
    ]
    code = ctypes.create_string_buffer(b"".join(struct.pack("=HBBI", *i) for i in prog))
    _check(_libc.prctl(22, ctypes.c_ulong(2), ctypes.byref(Prog(len(prog), ctypes.addressof(code))),
                       ctypes.c_ulong(0), ctypes.c_ulong(0)), "seccomp")


def restrict(ro: list[str], rw: list[str], files: list[str], sockets: bool = False, screen: bool = False) -> None:
    """Lock this process and everything it starts, for good."""
    _check(_libc.prctl(38, ctypes.c_ulong(1), ctypes.c_ulong(0), ctypes.c_ulong(0), ctypes.c_ulong(0)),
           "no-new-privileges")
    _restrict_files(ro, rw, files, screen)
    if not sockets:
        _no_local_sockets()


def main(argv: list[str]) -> None:
    ro: list[str] = []
    rw: list[str] = []
    files: list[str] = []
    sockets, screen, i = False, False, 0
    while i < len(argv) and argv[i] != "--":
        if argv[i] == "--sockets":
            sockets, i = True, i + 1
            continue
        if argv[i] == "--screen":
            screen, i = True, i + 1
            continue
        value = argv[i + 1]
        if argv[i] == "--ro":
            ro.append(value)
        elif argv[i] == "--rw":
            rw.append(value)
        elif argv[i] == "--files":
            files.append(value)
        elif argv[i] == "--env":
            key, _, val = value.partition("=")
            os.environ[key] = val
        elif argv[i] == "--python":  # a folder every Python inside looks into, after those the command brings itself
            os.environ["PYTHONPATH"] = os.pathsep.join(filter(None, [os.environ.get("PYTHONPATH"), value]))
        else:
            raise SystemExit(f"rurbot lock: unknown option {argv[i]}")
        i += 2
    command = argv[i + 1:]
    if not command:
        raise SystemExit("rurbot lock: no command")
    try:
        restrict(ro, rw, files, sockets, screen)
    except OSError as exc:
        print(f"rurbot lock: nothing was run, the lock couldn't be set up ({exc})", file=sys.stderr)
        raise SystemExit(126) from None
    try:
        os.execvp(command[0], command)
    except OSError as exc:
        print(f"rurbot lock: {command[0]}: {exc.strerror}", file=sys.stderr)
        raise SystemExit(127) from None


if __name__ == "__main__":
    main(sys.argv[1:])
