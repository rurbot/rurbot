# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from rurbot import processes


@pytest.fixture(params=["here", "psutil"])
def system(request, monkeypatch):
    if request.param == "psutil":
        pytest.importorskip("psutil")
        monkeypatch.setattr(processes, "PROC", Path("/no/such/folder"))


def test_a_program_is_found_with_its_parent_until_it_ends(system):
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", "a name (x) 1"], **processes.detached())
    try:
        for _ in range(100):  # the new program's command line appears a moment after its process id
            mine = [x for x in processes.running() if x.pid == p.pid]
            if mine and mine[0].argv[-1] == "a name (x) 1":
                break
            time.sleep(0.05)
        assert mine and mine[0].argv[-1] == "a name (x) 1"
        assert mine[0].command.endswith("a name (x) 1")
        assert mine[0].parent == processes.parent(p.pid) == os.getpid()
        assert processes.alive(p.pid)
    finally:
        p.kill()
    for _ in range(100):  # ended, but nobody has waited for it yet
        if not processes.alive(p.pid):
            break
        time.sleep(0.05)
    assert not processes.alive(p.pid)
    p.wait()
    assert not processes.alive(p.pid) and not processes.alive(0) and not processes.alive(-1)


def test_looking_does_not_disturb_the_program(system):
    assert all(processes.alive(os.getpid()) for _ in range(3))
