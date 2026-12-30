# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Files on Windows and Linux. In a file of its own, which imports nothing of rurbot's: an update is finished by the
version from before, with its own paths, proc and state in memory while it loads the others new from the disk. What
the others need and that version lacks can't be in those three."""

from __future__ import annotations

import os
import shutil
import stat
import sys
import time
from pathlib import Path


def replace_file(new: str | Path, path: Path) -> None:
    """os.replace, also where another program is just reading the old file: Windows refuses until it has finished.
    Also moves a folder to a new name; the database's is refused for a moment after the database stopped."""
    for _ in range(100 if os.name == "nt" else 0):
        try:
            return os.replace(new, path)
        except PermissionError:
            time.sleep(0.05)
    os.replace(new, path)


def delete_folder(folder: Path) -> None:
    """Also when Git was at work in it: Windows doesn't delete the read-only files Git makes. What is in use stays."""
    def again(remove, name, _exc) -> None:
        try:
            os.chmod(name, stat.S_IWRITE)
            remove(name)
        except OSError:
            pass
    handler = again if os.name == "nt" else lambda *_: None
    target = os.path.abspath(folder)
    if os.name == "nt" and not target.startswith("\\\\"):  # Hermes' own files can have paths over Windows' 260 characters
        target = "\\\\?\\" + target
    shutil.rmtree(target, **{"onexc" if sys.version_info >= (3, 12) else "onerror": handler})


def wait_for(lock) -> None:
    """Lock an open file across programs; closing it lets go."""
    try:
        import fcntl
    except ImportError:  # Windows locks a range of bytes
        import msvcrt
        while True:
            lock.seek(0)
            try:
                return msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
            except OSError:  # it gives up after ten seconds
                pass
    fcntl.flock(lock, fcntl.LOCK_EX)
