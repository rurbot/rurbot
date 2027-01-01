# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""The installer never looks stuck: a live line with the percentage, what it does and a clock, in a terminal only."""
import ast
import inspect
import io
import re
import subprocess
import sys
import time
from collections import namedtuple
from pathlib import Path

import pytest

from rurbot import install, proc, progress
from rurbot.paths import Paths
from rurbot.proc import RurbotError

INSTALLERS = Path(__file__).resolve().parents[2] / "install"
MB = 1 << 20


class Terminal(io.StringIO):
    """Keeps what a person would see: \\r goes back to the start of the line and the next text writes over it."""

    def __init__(self):
        super().__init__()
        self.rows, self.col, self.seen = [""], 0, []

    def isatty(self):
        return True

    def write(self, text):
        for ch in text:
            if ch == "\n":
                self.rows.append("")
                self.col = 0
            elif ch == "\r":
                self.col = 0
            else:
                row = self.rows[-1].ljust(self.col)
                self.rows[-1] = row[:self.col] + ch + row[self.col + 1:]
                self.col += 1
        self.seen.append(self.rows[-1].rstrip())
        return len(text)

    def screen(self):
        return [r.rstrip() for r in self.rows]


@pytest.fixture
def disk(monkeypatch):
    """A disk whose free space the test sets."""
    now = {"free": 50_000 * MB}
    usage = namedtuple("usage", "total used free")
    monkeypatch.setattr(progress.shutil, "disk_usage", lambda p: usage(0, 0, now["free"]))
    monkeypatch.setattr(progress, "EVERY", 0.01)
    return now


@pytest.fixture
def paths(tmp_path):
    (tmp_path / ".rurbot").mkdir()
    return Paths(tmp_path / ".rurbot")


def terminal(monkeypatch):
    t = Terminal()
    monkeypatch.setattr("sys.stdout", t)
    monkeypatch.setattr("sys.stderr", t)
    return t


def percents(t):
    return [int(r.split("%")[0].split()[-1]) for r in t.seen if "%" in r]


def test_the_line_says_how_far_what_and_how_long():
    text = progress.line(46, "Installing the assistant", 192, 80)
    assert "46%" in text and "Installing the assistant" in text and "3:12" in text
    assert text.count("█") == 9 and text.count("░") == 11


@pytest.mark.parametrize("width", [20, 40, 60, 80, 200])
def test_the_line_never_wraps(width):  # a wrapped line can't be wiped
    assert len(progress.line(100, "Downloading the memory models", 36_000, width)) < width


def test_the_percentage_follows_the_files_that_arrive_and_never_goes_back(monkeypatch, disk, paths):
    t = terminal(monkeypatch)
    start, size = progress.STEPS["assistant"]
    with progress.step(paths, "assistant", "Installing the assistant"):
        for used in (0, size / 2, size / 4, size * 3):  # a temporary file is deleted; then more than expected arrives
            disk["free"] = (50_000 - used) * MB
            time.sleep(0.05)
    p = percents(t)
    end = min(s for s, _ in progress.STEPS.values() if s > start)
    assert p[0] == start and p == sorted(p) and len(set(p)) >= 3
    assert p[-1] < end  # only the next step may say that this one is finished


def test_messages_stay_whole_and_the_line_goes_away(monkeypatch, disk, paths):
    t = terminal(monkeypatch)
    with progress.step(paths, "engine", "Downloading the memory engine"):
        time.sleep(0.03)
        proc.step("one")
        time.sleep(0.03)
        proc.warn("two")
        time.sleep(0.03)
    proc.ok("three")
    assert t.screen() == ["→ one", "⚠ two", "✓ three", ""]
    assert any("Downloading the memory engine" in r for r in t.seen)


def test_an_error_wipes_the_line_and_goes_on(monkeypatch, disk, paths):
    t = terminal(monkeypatch)
    with pytest.raises(RurbotError, match="no internet"), progress.step(paths, "engine", "Downloading the memory engine"):
        time.sleep(0.03)
        raise RurbotError("no internet")
    proc.say("after")
    assert t.screen() == ["after", ""]


def test_without_a_terminal_everything_is_as_before(capsys, disk, paths):  # Repair, logs, updates, scripts
    with progress.step(paths, "engine", "Downloading the memory engine"):
        proc.step("one")
        time.sleep(0.03)
    assert capsys.readouterr().out == "→ one\n"


def test_the_log_says_what_each_step_really_added(disk, paths, monkeypatch):
    monkeypatch.setattr(proc, "_LOG", paths.home / "install.log")
    with progress.step(paths, "models", "Downloading the memory models"):
        disk["free"] -= 812 * MB
    assert "models added 812 MB" in (paths.home / "install.log").read_text()


def test_the_installation_uses_every_step_in_its_order():
    used = [n.args[1].value for n in ast.walk(ast.parse(inspect.getsource(install.run_install)))
            if isinstance(n, ast.Call) and ast.unparse(n.func) == "progress.step"]
    assert sorted(used, key=lambda s: progress.STEPS[s][0]) == list(progress.STEPS) and len(used) == len(set(used))
    starts = [s for s, _ in progress.STEPS.values()]
    assert starts == sorted(set(starts)) and starts[0] == 0 and starts[-1] < 100


def test_no_question_is_asked_while_the_line_is_shown():
    """Connecting to the AI service can ask for a sign-in or a key: a line drawn over that would hide it."""
    tree = ast.parse(inspect.getsource(install.run_install))
    for block in (n for n in ast.walk(tree) if isinstance(n, ast.With)):
        text = ast.unparse(block)
        assert not any(w in text for w in ("run_setup", "choose_interactively", "read_key", "advanced_questions"))


needs_bash = pytest.mark.skipif(sys.platform == "win32", reason="the Linux installer")


def bash(call, **kw):
    """install.sh's own functions, without its last line, which starts the installation."""
    text = (INSTALLERS / "install.sh").read_text().rstrip().rsplit("\n", 1)
    assert text[1] == 'main "$@"'
    return subprocess.run(["bash", "-c", text[0] + "\n" + call], capture_output=True, text=True, timeout=20, **kw)


@needs_bash
def test_the_first_downloads_show_a_clock_too():
    out = bash("busy 'getting uv' sleep 1.2").stdout
    assert out == "→ getting uv\n"  # no terminal: one plain line
    cp = subprocess.run(["script", "-qec", "bash -c " + "'" + 'eval "$(sed \\$d "$0")"; busy "getting uv" sleep 2.2' + "' "
                         + str(INSTALLERS / "install.sh"), "/dev/null"], capture_output=True, text=True, timeout=20)
    assert "→ getting uv  0:01" in cp.stdout and cp.stdout.rstrip(" \r\n").endswith("0:02"), repr(cp.stdout)


@needs_bash
def test_the_first_downloads_still_report_a_failure():
    assert bash("busy 'getting uv' false || echo failed").stdout == "→ getting uv\nfailed\n"
    assert bash("set -e; busy 'getting uv' false; echo went on").returncode == 1


def test_the_windows_installer_shows_a_clock_for_its_downloads():
    text = (INSTALLERS / "install.ps1").read_text()
    for slow in (r"Get-Verified \$GitUrl", r'Get-Verified "https://github.com/astral-sh/uv', "uv tool install"):
        assert re.search(r'Show-Busy "[^"]+" \{\n +' + slow, text), slow


def test_the_line_goes_on_slowly_while_an_installer_works_without_new_files(monkeypatch, disk, paths):
    """Hermes on Windows unpacks and deletes for 7 minutes after its last download, and the disk gets no fuller."""
    monkeypatch.setattr(progress, "QUIET", 0.1)
    t = terminal(monkeypatch)
    with progress.step(paths, "assistant", "Installing the assistant"):
        disk["free"] -= progress.STEPS["assistant"][1] / 2 * MB
        time.sleep(0.03)
        half = percents(t)[-1]
        time.sleep(0.2)
        later = percents(t)[-1]
        disk["free"] += 500 * MB  # temporary files go away
        time.sleep(0.03)
    p = percents(t)
    assert later >= half + 5 and p == sorted(p) and p[-1] < progress.STEPS["settings"][0]


def test_a_slow_download_is_not_taken_for_a_standstill():
    assert progress._part(50, 100, quiet=10) - progress._part(50, 100) < 0.03  # 5 MB in 10 seconds: 4 Mbit/s
    assert progress._part(87, 100, quiet=420) - progress._part(87, 100) > 0.15  # Hermes on Windows, as measured
