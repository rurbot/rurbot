# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""The computer's running programs: /proc on Linux, psutil elsewhere."""

from __future__ import annotations

import os
import signal
import subprocess
from pathlib import Path
from typing import Any, NamedTuple

PROC = Path("/proc")


class Program(NamedTuple):
    pid: int
    parent: int
    argv: list[str]

    @property
    def command(self) -> str:
        return " ".join(self.argv).strip()


def _linux(pid: int) -> tuple[int, str]:
    """(parent, state letter); the name before them may hold spaces and brackets."""
    state, parent = (PROC / str(pid) / "stat").read_text(errors="replace").rsplit(") ", 1)[1].split()[:2]
    return int(parent), state


def running() -> list[Program]:
    """Every program whose command line this user may read."""
    found = []
    if PROC.is_dir():
        for d in PROC.glob("[0-9]*"):
            try:
                argv = (d / "cmdline").read_bytes().decode(errors="replace").rstrip("\0").split("\0")
                found.append(Program(int(d.name), _linux(int(d.name))[0], argv))
            except (OSError, ValueError, IndexError):
                continue
        return found
    import psutil
    for p in psutil.process_iter(["pid", "ppid", "cmdline"], ad_value=None):
        if p.info["cmdline"]:
            found.append(Program(p.info["pid"], p.info["ppid"] or 0, p.info["cmdline"]))
    return found


def parent(pid: int) -> int:
    """0 when there is none (any more)."""
    try:
        if PROC.is_dir():
            return _linux(pid)[0]
        import psutil
        return psutil.Process(pid).ppid()
    except Exception:  # noqa: BLE001  (gone, or not ours to look at)
        return 0


def started_by(pid: int) -> bool:
    """Is this program running because program `pid` started it, directly or not? (On Windows a virtual environment's
    Python is two programs, one starting the other.)"""
    p = os.getpid()
    for _ in range(64):
        p = parent(p)
        if p <= 1 or p == pid:
            break
    return p == pid > 0


def alive(pid: int) -> bool:
    """Not by "signal 0": on Windows that is Ctrl+C. A finished child that nobody waited for isn't alive."""
    if pid <= 0:
        return False
    if PROC.is_dir():
        try:
            return _linux(pid)[1] not in "ZX"
        except (OSError, ValueError, IndexError):
            return False
    import psutil
    try:
        return psutil.Process(pid).status() != psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return False
    except psutil.Error:
        return True


def end_group(pid: int) -> None:
    """End a program started with `detached()` and all it started, at once."""
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)], capture_output=True)
        return
    try:
        os.killpg(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def detached() -> dict[str, Any]:
    """Popen arguments for a program that goes on when the terminal or program that started it closes. On Windows it
    also gets a console of its own that stays hidden; without one every program it starts would flash up a window."""
    if os.name == "nt":
        return {"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}
