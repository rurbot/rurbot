# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""The live line of `rurbot install` in a terminal: how far the whole installation is, what it does now, and a clock.

How far a slow step is shows in the free disk space, which shrinks while its files arrive. So nothing here has to know how
Hermes or Hindsight install themselves. It also opens no folder: on Windows that could keep an installer from renaming it."""

from __future__ import annotations

import math
import os
import shutil
import sys
import threading
import time
from contextlib import contextmanager

from . import proc
from .paths import Paths

# Where each step starts, in percent of the whole installation, and about how many MB it adds to the disk. Measured with a new
# installation at 40 Mbit/s. `install.log` says what each step really added and how long it took ("progress: ...").
STEPS = {
    "tools": (0, 80),
    "engine": (2, 1320),
    "models": (20, 840),
    "assistant": (38, 3000 if os.name == "nt" else 3250),
    "settings": (84, 360),
    "app": (92, 480),
    "finish": (97, 0),
}
EVERY = 0.5  # seconds
QUIET = 300  # seconds: how slowly the line goes on while no new files arrive
_begin = time.monotonic()


def line(percent: int, label: str, seconds: float, width: int) -> str:
    done = percent * 20 // 100
    clock = f"  {int(seconds) // 60}:{int(seconds) % 60:02d}"
    text = f"  {'█' * done}{'░' * (20 - done)} {percent:3d}%  {label}"
    if len(text + clock) >= width:
        text = f"  {percent}%  {label}"[:max(0, width - 1 - len(clock))]
    return text + clock


def _part(added: float, size: float, quiet: float = 0) -> float:
    """How much of a step is done, from 0 to just under 1. The last files are many small ones and take much longer than their
    size says, so they get more than their share. The real size differs a little each time: near the end it only slows down.
    An installer can also work for minutes without new files (`quiet` seconds): then it goes on with time, ever slower."""
    x = max(0.0, added / size) if size else 0.0
    part = x * 0.7 / 0.85 if x < 0.85 else 1 - 0.3 * math.exp((0.85 - x) / 0.1)
    return 1 - (1 - part) * math.exp(-quiet / QUIET)


class _Line:
    def __init__(self, text):
        self.text, self.shown, self.lock, self.end = text, 0, threading.Lock(), threading.Event()

    def _wipe(self) -> None:
        sys.stdout.write("\r" + " " * self.shown + "\r")
        self.shown = 0

    def _draw(self) -> None:
        text = self.text()
        sys.stdout.write("\r" + text + " " * (self.shown - len(text)))
        sys.stdout.flush()
        self.shown = max(self.shown, len(text))

    def print(self, *args, **kw) -> None:
        """Stands in for print() in `proc`: the message takes the line's place, and the line goes on below it."""
        with self.lock:
            self._wipe()
            sys.stdout.flush()
            print(*args, **kw)
            self._draw()

    def run(self) -> None:
        while not self.end.is_set():
            with self.lock:
                self._draw()
            self.end.wait(EVERY)
        self._wipe()
        sys.stdout.flush()


@contextmanager
def step(paths: Paths, name: str, label: str):
    """Show the line while the block runs. Never around a question: the line would be drawn over it."""
    start, size = STEPS[name]
    after = min((s for s, _ in STEPS.values() if s > start), default=100)
    began, free, most = time.monotonic(), shutil.disk_usage(paths.home).free, 0.0
    mark, since, shown = 0.0, began, start

    def added() -> float:
        nonlocal most  # other programs and deleted temporary files give space back: never go backwards
        most = max(most, (free - shutil.disk_usage(paths.home).free) / (1 << 20))
        return most

    def text() -> str:
        nonlocal mark, since, shown
        now = time.monotonic()
        if added() > mark + 5:
            mark, since = most, now
        shown = max(shown, start + int((after - start) * _part(most, size, now - since)))
        return line(shown, label, now - _begin, shutil.get_terminal_size().columns)

    live = _Line(text) if sys.stdout.isatty() and not proc.json_mode() else None
    if live:
        thread = threading.Thread(target=live.run, daemon=True)
        thread.start()
        proc.out = live.print
    try:
        yield
    finally:
        if live:
            proc.out = print
            live.end.set()
            thread.join()
        proc.log(f"progress: {name} added {added():.0f} MB in {time.monotonic() - began:.0f} s")
