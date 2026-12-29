# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""The lock around the assistant's commands, tested for real: every case runs a program under it and looks
at what happened on disk."""

import importlib.util
import os
import shutil
import socket
import subprocess
import sys
from pathlib import Path

import pytest

if sys.platform != "linux":
    pytest.skip("the lock is a part of Linux", allow_module_level=True)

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


@pytest.mark.parametrize("python", [sys.executable, "python3.14"])
def test_the_lock_needs_no_file_of_python_once_it_is_closed(python, tmp_path):
    """rurbot's own git gets no access to Python's files, and Hermes starts it with its own, newer Python."""
    if not shutil.which(python):
        pytest.skip("this Python is not installed here")
    system = [a for p in ("/usr/bin", "/bin", "/lib", "/lib64", "/usr/lib/x86_64-linux-gnu", "/etc") for a in ("--ro", p)]
    done = subprocess.run([python, "-I", "-S", str(LOCK), *system, "--", "/bin/echo", "ran"], capture_output=True, text=True)
    assert done.stdout.strip() == "ran", done.stderr


def test_nothing_runs_when_the_lock_cannot_be_set_up(box, monkeypatch, capsys):
    monkeypatch.setattr(lock, "abi", lambda: 1)
    monkeypatch.setattr(lock._libc, "prctl", lambda *a: 0)
    monkeypatch.setattr(lock.os, "execvp", lambda *a: pytest.fail("the command ran without a lock"))
    with pytest.raises(SystemExit) as e:
        lock.main(["--ro", "/usr", "--", "true"])
    assert e.value.code == 126 and "nothing was run" in capsys.readouterr().err


# ---------------------------------------------------------------- the browser's own sandbox
USERNS = """
import ctypes, os
libc = ctypes.CDLL(None, use_errno=True)
uid = os.getuid()
if libc.unshare(0x10000000):
    print("no user namespaces here")
else:
    try:
        open("/proc/self/setgroups", "w").write("deny")
        open("/proc/self/uid_map", "w").write(f"{uid} {uid} 1")
        print("sandbox ready")
    except PermissionError:
        print("sandbox refused")
"""


def test_a_browser_can_set_up_its_own_sandbox_inside_the_lock(box):
    outside = subprocess.run([sys.executable, "-c", USERNS], capture_output=True, text=True).stdout.strip()
    if outside != "sandbox ready":
        pytest.skip("this computer doesn't let programs make their own sandbox")
    assert box(sys.executable, "-c", USERNS).stdout.strip() == "sandbox refused"  # commands: as before
    assert box(sys.executable, "-c", USERNS, extra=("--rw", "/proc")).stdout.strip() == "sandbox ready"


def test_the_browsers_access_to_proc_does_not_reach_other_programs(box):
    code = f"open('/proc/{os.getpid()}/mem', 'r+b')"
    assert "PermissionError" in box(sys.executable, "-c", code, extra=("--rw", "/proc")).stderr
    assert "PermissionError" in box(sys.executable, "-c", f"open('/proc/{os.getpid()}/environ').read()",
                                    extra=("--rw", "/proc")).stderr


def test_only_the_browser_itself_gets_proc(tmp_path, monkeypatch):
    import types
    f = LOCK.with_name("box.py")
    spec = importlib.util.spec_from_file_location("rurbot_box", f)
    boxmod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(boxmod)
    monkeypatch.setenv("RURBOT_HOME", str(tmp_path))
    monkeypatch.setattr(boxmod, "workspace", lambda home: tmp_path / "ws")
    ran = {}
    launcher = types.SimpleNamespace(__file__="/hermes/browser/launcher.py", _spawn=lambda argv, env, d: ran.update(browser=argv),
                                     _has_display=lambda env: False)
    cli = types.SimpleNamespace(__file__="/hermes/tools/browser_use_cli.py", CREATED_TARGETS_ENV="X", _run_cli_killing_process_group=lambda cmd, *a: ran.update(helper=cmd))
    monkeypatch.setitem(sys.modules, "browser", types.SimpleNamespace(launcher=launcher))
    monkeypatch.setitem(sys.modules, "tools", types.SimpleNamespace(browser_use_cli=cli))
    boxmod.lock_browser()
    launcher._spawn(["chrome"], {}, tmp_path / "profile")
    dirs = {"BH_RUNTIME_DIR": str(tmp_path / "cfg" / "runtime"), "BH_TMP_DIR": str(tmp_path / "cfg" / "tmp")}
    cli._run_cli_killing_process_group(["helper"], "", dirs, 1)
    assert all(Path(d).is_dir() for d in dirs.values())  # inside the lock the helper can't create them on first use
    writable = {k: [v[i + 1] for i, a in enumerate(v) if a == "--rw"] for k, v in ran.items()}
    assert "/proc" in writable["browser"] and "/proc" not in writable["helper"]
    readable = [ran["helper"][i + 1] for i, a in enumerate(ran["helper"]) if a == "--ro"]
    assert "/hermes/browser" in readable and "/hermes/tools" in readable  # Hermes' own part of the helper
    assert "/proc" not in [a for i, a in enumerate(boxmod.prefix(tmp_path)) if boxmod.prefix(tmp_path)[i - 1] == "--rw"]


ABSTRACT = """
import os, socket, sys
s = socket.socket(socket.AF_UNIX)
try: s.connect(chr(0) + sys.argv[1]); print('screen reached')
except PermissionError: print('screen refused')
try: os.kill(int(sys.argv[2]), 0); print('signal sent')
except PermissionError: print('signal refused')
"""


@pytest.mark.skipif(lock.abi() < 6, reason="before Linux 6.12 the lock can't refuse these at all")
def test_only_a_visible_browser_reaches_the_screen(box):
    """The screen listens on a socket without a file. With --screen it can be reached, but still no other program
    can be stopped."""
    name = f"rurbot-test-{os.getpid()}"
    with socket.socket(socket.AF_UNIX) as screen:
        screen.bind("\0" + name)
        screen.listen()
        cmd = (sys.executable, "-I", "-c", ABSTRACT, name, str(os.getpid()))
        assert box(*cmd, extra=["--sockets"]).stdout.split("\n")[:2] == ["screen refused", "signal refused"]
        assert box(*cmd, extra=["--sockets", "--screen"]).stdout.split("\n")[:2] == ["screen reached", "signal refused"]


@pytest.fixture
def started(tmp_path, monkeypatch):
    """Starts Hermes' browser through rurbot's lock; gives back what would have been run, and with which variables."""
    import types
    spec = importlib.util.spec_from_file_location("rurbot_box", LOCK.with_name("box.py"))
    boxmod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(boxmod)
    monkeypatch.setenv("RURBOT_HOME", str(tmp_path))
    monkeypatch.setattr(boxmod, "workspace", lambda home: tmp_path / "ws")
    ran = []
    launcher = types.SimpleNamespace(__file__="/hermes/browser/launcher.py", _spawn=lambda argv, env, d: ran.append((argv, env)),
                                     _has_display=lambda env: bool(env.get("DISPLAY") or env.get("WAYLAND_DISPLAY")))
    cli = types.SimpleNamespace(__file__="/hermes/tools/browser_use_cli.py", CREATED_TARGETS_ENV="X",
                                _run_cli_killing_process_group=lambda *a: None)
    monkeypatch.setitem(sys.modules, "browser", types.SimpleNamespace(launcher=launcher))
    monkeypatch.setitem(sys.modules, "tools", types.SimpleNamespace(browser_use_cli=cli))
    boxmod.lock_browser()

    def start(env, *flags):
        launcher._spawn(["chrome", *flags, "about:blank"], env, tmp_path / "profile")
        argv, got = ran.pop()
        split = argv.index("--")
        return argv[:split], argv[split + 1:], got
    start.box, start.launcher = boxmod, launcher
    return start


def test_a_visible_browser_may_use_the_screen(started, tmp_path):
    key = tmp_path / "xauth"
    key.write_text("k")
    with socket.socket(socket.AF_UNIX) as screen:
        screen.bind(str(tmp_path / "X7"))
        screen.listen()
        started.box.X11 = str(tmp_path / "X")
        before, argv, env = started({"DISPLAY": ":7.0", "XAUTHORITY": str(key)})
    assert "--screen" in before and before[before.index(str(key)) - 1] == "--ro"
    assert "--headless=new" not in argv and env["XAUTHORITY"] == str(key)


def test_the_screens_key_is_found_in_the_users_home(started, tmp_path, monkeypatch):
    """Inside the lock HOME is the assistant's own folder, so the browser wouldn't look in the right place."""
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".Xauthority").write_text("k")
    with socket.socket(socket.AF_UNIX) as screen:
        screen.bind(str(tmp_path / "X7"))
        screen.listen()
        started.box.X11 = str(tmp_path / "X")
        before, _, env = started({"DISPLAY": ":7"})
    assert env["XAUTHORITY"] == str(tmp_path / ".Xauthority") and env["XAUTHORITY"] in before


def test_a_browser_without_a_reachable_screen_runs_hidden(started, tmp_path):
    """rurbot's service outlives the desktop session; its old screen is gone then, and browsing must go on."""
    started.box.X11 = str(tmp_path / "X")
    for env in ({"DISPLAY": ":7"}, {"WAYLAND_DISPLAY": "wayland-0", "XDG_RUNTIME_DIR": str(tmp_path)}):
        before, argv, _ = started(env)
        assert "--screen" not in before and argv == ["chrome", "--headless=new", "about:blank"]
    before, argv, _ = started({"DISPLAY": ":7"}, "--headless=new")  # Hermes chose hidden itself
    assert "--screen" not in before and argv.count("--headless=new") == 1


def test_a_service_from_before_the_login_finds_the_screen(started, tmp_path, monkeypatch):
    """The always-on service starts before the person logs in, and outlives the session. Desktops tell systemd their screen."""
    tools = tmp_path / "bin"
    tools.mkdir()
    (tools / "systemctl").write_text("#!/bin/sh\necho HOME=/x\necho DISPLAY=:7\necho XAUTHORITY=/dev/null\necho 'LS=a=b'\n")
    (tools / "systemctl").chmod(0o755)
    monkeypatch.setenv("PATH", f"{tools}:{os.environ['PATH']}")
    started.box.X11 = str(tmp_path / "X")
    with socket.socket(socket.AF_UNIX) as screen:
        screen.bind(str(tmp_path / "X7"))
        screen.listen()
        for env in ({}, {"DISPLAY": ":3", "XAUTHORITY": "/gone"}):
            assert started.launcher._has_display(env)  # Hermes asks this before it decides, with the variables it then uses
            assert env == {"DISPLAY": ":7", "XAUTHORITY": "/dev/null"}
    (tools / "systemctl").write_text("#!/bin/sh\nexit 1\n")
    assert not started.launcher._has_display({})


def test_a_wayland_screen_counts(started, tmp_path):
    with socket.socket(socket.AF_UNIX) as screen:
        screen.bind(str(tmp_path / "wayland-0"))
        screen.listen()
        before, argv, _ = started({"WAYLAND_DISPLAY": "wayland-0", "XDG_RUNTIME_DIR": str(tmp_path)})
    assert "--screen" in before and "--headless=new" not in argv
