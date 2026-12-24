# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""The lock around the assistant's commands, tested for real: every case runs a program under it and looks
at what happened on disk."""

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

LOCK = Path(__file__).resolve().parents[2] / "src/rurbot/data/hermes-plugin/lock.py"
_spec = importlib.util.spec_from_file_location("rurbot_lock", LOCK)
lock = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(lock)

pytestmark = pytest.mark.skipif(lock.abi() < lock.MIN_ABI, reason="this kernel has no Landlock 3")
SYSTEM = ["/usr", "/bin", "/lib", "/lib64", "/etc", "/proc", sys.prefix, sys.base_prefix]


@pytest.fixture
def box(tmp_path):
    for d in ("open", "read", "secret"):
        (tmp_path / d).mkdir()
        (tmp_path / d / "f.txt").write_text(d)

    def run(*cmd, extra=()):
        args = [a for p in SYSTEM for a in ("--ro", p)]
        args += ["--ro", str(tmp_path / "read"), "--rw", str(tmp_path / "open"), "--rw", "/dev/null", *extra]
        return subprocess.run([sys.executable, "-I", "-S", str(LOCK), *args, "--", *cmd], capture_output=True,
                              text=True, cwd=tmp_path / "open", timeout=30)
    run.dir = tmp_path
    return run


def test_shared_folders_work(box):
    cp = box("sh", "-c", "cat f.txt ../read/f.txt; echo new > g.txt; mkdir d; mv g.txt d/; rm f.txt")
    assert (cp.returncode, cp.stdout) == (0, "openread"), cp.stderr
    assert (box.dir / "open/d/g.txt").read_text() == "new\n" and not (box.dir / "open/f.txt").exists()


@pytest.mark.parametrize("command", [
    "cat ../secret/f.txt",
    "ls ../secret",
    "cat ../sec*/f.txt",                          # a name hidden from a text check
    "ln -s ../secret/f.txt link; cat link",
    "ln ../secret/f.txt hard && cat hard",
    "cp ../secret/f.txt .",
    "echo x > ../secret/f.txt",
    "truncate -s 0 ../secret/f.txt",
    "rm ../secret/f.txt",
    "mv ../secret/f.txt taken",
    "echo x > ../read/f.txt",
    "rm ../read/f.txt",
    "touch ../secret/new",
    "sh -c 'sh -c \"cat ../secret/f.txt\"'",
    "nohup cat ../secret/f.txt",
])
def test_everything_else_is_refused(box, command):
    cp = box("sh", "-c", command)
    assert cp.returncode != 0 and "secret" not in cp.stdout
    assert (box.dir / "secret/f.txt").read_text() == "secret" and (box.dir / "read/f.txt").read_text() == "read"
    assert sorted(p.name for p in (box.dir / "secret").iterdir()) == ["f.txt"]


def test_no_way_out_through_a_local_socket(box):
    """systemd-run, Docker and the desktop listen on Unix sockets and would run things outside the lock."""
    probe = ("import socket\n"
             "a, b = socket.socketpair(); a.send(b'x'); print('pair', b.recv(1) == b'x')\n"
             "socket.socket(socket.AF_INET).close(); print('internet ok')\n"
             "try: socket.socket(socket.AF_UNIX); print('OPEN')\n"
             "except PermissionError: print('refused')\n")
    cp = box(sys.executable, "-I", "-c", probe)
    assert cp.stdout.split("\n")[:3] == ["pair True", "internet ok", "refused"], cp.stderr
    assert "refused" not in box(sys.executable, "-I", "-c", probe, extra=["--sockets"]).stdout


def test_other_programs_secrets_and_privileges_stay_out_of_reach(box):
    env = {**os.environ, "OTHER_KEY": "outside-value"}
    other = subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE, env=env)
    try:
        cp = box("cat", f"/proc/{other.pid}/environ")
        assert cp.returncode != 0 and "outside-value" not in cp.stdout
        assert "NoNewPrivs:\t1" in box("cat", "/proc/self/status").stdout
    finally:
        other.communicate(b"\n")


def test_nothing_runs_when_the_lock_cannot_be_set_up(box, monkeypatch, capsys):
    monkeypatch.setattr(lock, "abi", lambda: 1)
    monkeypatch.setattr(lock._libc, "prctl", lambda *a: 0)
    monkeypatch.setattr(lock.os, "execvp", lambda *a: pytest.fail("the command ran without a lock"))
    with pytest.raises(SystemExit) as e:
        lock.main(["--ro", "/usr", "--", "true"])
    assert e.value.code == 126 and "nothing was run" in capsys.readouterr().err
