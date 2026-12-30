# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""The app launcher works for any name and folder, and rurbot says the app opened only when it did."""
import hashlib
import json
import subprocess
import sys
import tarfile
import types
from pathlib import Path

import pytest

from rurbot import desktop, state as state_mod
from rurbot.paths import Paths


@pytest.fixture
def paths(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    p = Paths(tmp_path / "my folder" / ".rurbot")  # a space in the path, as on many real machines
    p.hermes_home.mkdir(parents=True)
    st = state_mod.load(p.state_file)
    st["agent"]["name"] = "O'Brien \"Bob\" $HOME `x`"
    state_mod.save(p.state_file, st)
    return p


@pytest.mark.linux
def test_launcher_runs_with_a_hard_name_and_path(paths, tmp_path):
    d = tmp_path / "app dir"
    d.mkdir()
    fake = desktop.app_binary(d)
    fake.write_text('#!/bin/sh\nprintf "%s|%s|%s" "$HERMES_DESKTOP_APP_NAME" "$HERMES_HOME" "$*"\n')
    fake.chmod(0o755)
    desktop._write_launcher(paths, d)
    assert subprocess.run(["sh", "-n", str(desktop.launcher(paths))]).returncode == 0
    out = subprocess.run([str(desktop.launcher(paths)), "hermes://open/abc"], capture_output=True, text=True,
                         env={"PATH": "/usr/bin:/bin", "RURBOT_DESKTOP_FLAGS": "--x"}, check=True).stdout
    assert out == f"O'Brien \"Bob\" $HOME `x`|{paths.hermes_home}|--x hermes://open/abc"


@pytest.mark.linux
def test_a_cancelled_password_prompt_opens_repair_from_the_menu(paths, tmp_path):
    """Started from the menu nobody sees an exit code: the app must not just not appear."""
    d = tmp_path / "app"
    d.mkdir()
    for f in (desktop.app_binary(d), d / "chrome-sandbox"):
        f.write_text("#!/bin/sh\necho started\n")
        f.chmod(0o755)
    desktop._write_launcher(paths, d)
    calls = tmp_path / "calls"
    rurbot = paths.bin / "rurbot"
    rurbot.write_text(f'#!/bin/sh\necho "$*" >> "{calls}"\n[ "$1" = repair ]\n')  # the password step fails
    rurbot.chmod(0o755)
    paths.logs.mkdir(parents=True, exist_ok=True)
    yes = tmp_path / "restricted"
    yes.write_text("1\n")
    f = desktop.launcher(paths)
    f.write_text(f.read_text().replace("/proc/sys/kernel/apparmor_restrict_unprivileged_userns", f'"{yes}"'))
    out = subprocess.run([str(f)], capture_output=True, text=True, env={"PATH": "/usr/bin:/bin"})
    assert out.stdout == "" and calls.read_text() == "app fix-sandbox\nrepair\n"
    calls.unlink()
    out = subprocess.run([str(f)], env={"PATH": "/usr/bin:/bin", "RURBOT_LAUNCH_QUIET": "1"})
    assert out.returncode == 1 and calls.read_text() == "app fix-sandbox\n"  # `rurbot app` says it itself


@pytest.mark.linux
def test_menu_entry_stays_one_valid_entry(paths, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    monkeypatch.setattr(desktop, "_icon", lambda d: "rurbot")
    st = state_mod.load(paths.state_file)
    st["agent"]["name"] = "O'Brien\nExec=evil"
    desktop._write_menu_entry(paths, st, tmp_path)
    entry = (tmp_path / "xdg" / "applications" / f"{desktop.ENTRY_ID}.desktop").read_text()
    assert "Name=O'Brien Exec=evil\n" in entry and entry.count("Exec=") == 2  # the name line and the real one
    assert f'Exec="{desktop.launcher(paths)}" %U' in entry  # the path has a space, so it is quoted


def _proc(code):
    return subprocess.Popen([sys.executable, "-c", f"import sys; sys.exit({code})"])


def test_ready_only_when_the_window_says_so(paths):
    log = paths.hermes_home / "logs" / "desktop.log"
    log.parent.mkdir(parents=True)
    log.write_text("old start: renderer.ready\n")
    since = desktop._log_size(paths)
    slow = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        assert desktop.wait_ready(paths, since, timeout=1.5, proc=slow) == "slow"  # an old ready line doesn't count
        with log.open("a") as f:
            f.write("boot phase renderer.ready\n")
        assert desktop.wait_ready(paths, since, timeout=5, proc=slow) == "ready"
    finally:
        slow.kill()


def test_a_start_that_exits_is_failed_unless_an_app_took_over(paths, monkeypatch):
    p = _proc(1)
    p.wait()
    assert desktop.wait_ready(paths, 0, timeout=5, proc=p) == "failed"
    p = _proc(0)
    p.wait()
    monkeypatch.setattr(desktop, "_running", lambda paths: False)
    assert desktop.wait_ready(paths, 0, timeout=5, proc=p) == "failed"
    monkeypatch.setattr(desktop, "_running", lambda paths: True)
    assert desktop.wait_ready(paths, 0, timeout=5, proc=p) == "handed"


@pytest.mark.parametrize("how,opened", [("ready", True), ("handed", True), ("slow", False), ("failed", False)])
def test_success_message_only_when_open(how, opened, capsys):
    assert desktop.say_open_result(how) is opened
    out = capsys.readouterr()
    assert ("opened the rurbot app" in out.out + out.err) is opened


def test_without_an_ai_service_install_opens_repair_not_the_app(paths, monkeypatch):
    opened = []
    monkeypatch.setattr(desktop, "current", lambda p, st: paths.home)
    monkeypatch.setattr(desktop, "has_display", lambda: True)
    monkeypatch.setattr(desktop, "linux_sandbox", lambda d: (True, ""))
    monkeypatch.setattr(desktop, "start_repair", lambda p, section="": opened.append(("repair", section)) or True)
    monkeypatch.setattr(desktop, "open_app", lambda *a, **k: opened.append(("app",)) or "ready")
    st = state_mod.load(paths.state_file)
    desktop.open_first_conversation(paths, st)
    assert opened == [("repair", "#ai")]


def test_hermes_own_provider_picker_is_skipped(paths, monkeypatch):
    from rurbot import hermes
    sent = []
    monkeypatch.setattr(hermes, "_hermes_py", lambda p, code: sent.append(code) or "ok")
    assert desktop.quiet_hermes_guidance(paths)
    assert "'hermes-onboarding-skipped-v1': '1'" in sent[0]


def _fake_app(paths, tmp_path, code):
    d = tmp_path / "app dir"
    d.mkdir(exist_ok=True)
    fake = desktop.app_binary(d)
    fake.write_text(f"#!/bin/sh\nexit {code}\n")
    fake.chmod(0o755)
    paths.bin.mkdir(parents=True, exist_ok=True)
    (paths.bin / "rurbot").write_text(f"#!/bin/sh\necho \"$*\" > {tmp_path / 'repair-called'}\n")
    (paths.bin / "rurbot").chmod(0o755)
    desktop._write_launcher(paths, d)


@pytest.mark.linux
def test_a_menu_launch_that_fails_opens_repair_and_is_remembered(paths, tmp_path):
    _fake_app(paths, tmp_path, 127)
    cp = subprocess.run([str(desktop.launcher(paths))], env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path)})
    assert (tmp_path / "repair-called").read_text().strip() == "repair"  # the person sees Repair, not nothing
    assert desktop.failed_start(paths)["code"] == 127
    _fake_app(paths, tmp_path, 0)  # a later start that works clears it
    subprocess.run([str(desktop.launcher(paths))], env={"PATH": "/usr/bin:/bin"}, check=True)
    assert desktop.failed_start(paths) is None
    assert cp.returncode == 0  # Repair took over


@pytest.mark.linux
def test_a_terminal_launch_that_fails_reports_itself_without_repair(paths, tmp_path):
    _fake_app(paths, tmp_path, 1)
    cp = subprocess.run([str(desktop.launcher(paths))], env={"PATH": "/usr/bin:/bin", "RURBOT_LAUNCH_QUIET": "1"})
    assert cp.returncode == 1 and not (tmp_path / "repair-called").exists()
    assert desktop.failed_start(paths)["code"] == 1


@pytest.mark.linux
def test_repair_entry_keeps_the_name_messages_use(paths, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    st = state_mod.load(paths.state_file)
    desktop.write_repair_entry(paths, st)
    entry = (tmp_path / "xdg" / "applications" / f"{desktop.REPAIR_ID}.desktop").read_text()
    assert "Name=rurbot Repair\n" in entry and "O'Brien" in entry  # findable by the assistant's name too


def test_a_missing_app_is_a_failure_on_a_desktop_where_one_exists(paths, monkeypatch):
    from rurbot import doctor
    monkeypatch.setattr(desktop, "current", lambda p, st: None)
    monkeypatch.setattr(desktop, "has_display", lambda: True)
    monkeypatch.setattr(desktop, "_source", lambda b, c: ("https://example.invalid/app.tar.gz", "ab"))
    st = state_mod.load(paths.state_file)
    st["hermes"]["commit"] = "a" * 40
    app = next(c for c in doctor.checks(paths, st) if c.name == "desktop app")
    assert app.status == "fail" and app.detail.startswith("desktop app missing")
    with monkeypatch.context() as m:  # `rurbot sandbox` leaves the app out: its tests must still run
        m.setenv("RURBOT_SANDBOX", "1")
        assert next(c for c in doctor.checks(paths, st) if c.name == "desktop app").status == "warn"
    monkeypatch.setattr(desktop, "_source", lambda b, c: None)  # no app for this system: chatting in a terminal
    app = next(c for c in doctor.checks(paths, st) if c.name == "desktop app")
    assert app.status == "warn"


@pytest.mark.linux
@pytest.mark.parametrize("listens", [True, False])
def test_the_app_is_asked_to_quit_never_forced(paths, monkeypatch, listens):
    """It may be asking the user whether to stop an answer it is still writing."""
    code = "import time" if listens else "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN)"
    p = subprocess.Popen([sys.executable, "-c", code + "; print('up', flush=True); time.sleep(30)"], stdout=subprocess.PIPE)
    try:
        p.stdout.readline()
        monkeypatch.setattr(desktop, "_main_pids", lambda paths: [p.pid] if p.poll() is None else [])
        assert desktop.quit_app(paths, timeout=2) is listens
        assert (p.poll() is None) is not listens
        assert desktop.quit_app(paths, timeout=0) is listens  # nothing open: nothing to do
    finally:
        p.kill()
        p.wait()


def test_the_first_conversation_starts_in_the_assistants_own_folder(tmp_path, monkeypatch):
    """Hermes works where it was started, which here is wherever the installer was: a download folder, for example."""
    from rurbot import state
    paths = Paths(tmp_path / "rb")
    paths.ensure()
    st = state.load(paths.state_file)
    st["access"]["workspace"] = str(tmp_path / "rurbot-files")
    seen = []

    def run(args, cwd=None, **kw):
        seen.append((args[1], cwd))
        return subprocess.CompletedProcess(args, 0, json.dumps({"type": "result", "session_id": "s1"}), "")
    monkeypatch.setattr(desktop.hermes, "run", run)
    assert desktop.kickoff_session(paths, st) == "s1"
    assert seen[0] == ("chat", tmp_path / "rurbot-files") and seen[0][1].is_dir()


def test_opening_the_app_on_windows_brings_the_assistants_folder_back(paths, tmp_path, monkeypatch):
    """Someone may delete it while it is empty; new chats would then work in Hermes' program folder."""
    st = state_mod.load(paths.state_file)
    st["access"]["workspace"] = str(tmp_path / "rurbot-files")
    state_mod.save(paths.state_file, st)
    monkeypatch.setattr(desktop.platform_info, "system", lambda: "windows")
    monkeypatch.setattr(desktop, "current", lambda p, s: tmp_path)
    monkeypatch.setattr(desktop.subprocess, "Popen", lambda *a, **k: None)
    desktop.launch(paths)
    assert (tmp_path / "rurbot-files").is_dir()


@pytest.mark.parametrize(("system", "size"), [("linux", "150 MB"), ("windows", "180 MB")])
def test_the_installer_says_how_large_the_app_is_on_this_system(paths, monkeypatch, capsys, system, size):
    monkeypatch.setattr(desktop.platform_info, "system", lambda: system)
    monkeypatch.setattr(desktop.hermes, "config_set", lambda *a, **k: None)
    monkeypatch.setattr(desktop, "_source", lambda b, commit: ("https://example.invalid/app.tar.gz", "0" * 64))

    def stop(*a, **k):
        raise RuntimeError("far enough")
    monkeypatch.setattr(desktop.download, "fetch", stop)
    with pytest.raises(RuntimeError, match="far enough"):
        desktop.install(paths, {}, {"hermes": {"commit": "a" * 40}})
    assert f"about {size} download" in capsys.readouterr().out


def _build(tmp_path, monkeypatch, content):
    """A downloaded app whose program holds `content`; install() is pointed at it. Returns what installs it."""
    src = tmp_path / "build" / "rurbot-desktop-x"
    src.mkdir(parents=True, exist_ok=True)
    desktop.app_binary(src).write_text(content)
    archive = tmp_path / "app.tar.gz"
    with tarfile.open(archive, "w:gz") as tf:
        tf.add(src, arcname=src.name)
    monkeypatch.setenv("RURBOT_DESKTOP_ARTIFACT", str(archive))
    monkeypatch.setenv("RURBOT_DESKTOP_SHA256", hashlib.sha256(archive.read_bytes()).hexdigest())


@pytest.fixture
def windows_app(paths, monkeypatch):
    """install() as on Windows, without menu entries; `app.open` makes its folder as immovable as an open app's."""
    app = types.SimpleNamespace(open=False, st={"hermes": {"commit": "a" * 40}})
    monkeypatch.setattr(desktop.platform_info, "system", lambda: "windows")
    monkeypatch.setattr(desktop, "_running", lambda p: app.open)
    monkeypatch.setattr(desktop.hermes, "config_set", lambda *a, **k: None)
    for name in ("_write_launcher", "_write_menu_entry", "quiet_hermes_guidance", "set_display_name"):
        monkeypatch.setattr(desktop, name, lambda *a, **k: None)
    move = Path.rename

    def rename(self, target):
        if app.open and self.parent == desktop.root(paths) and desktop.app_binary(self).exists():
            raise PermissionError(13, "Access is denied", str(self))
        return move(self, target)
    monkeypatch.setattr(Path, "rename", rename)
    return app


def test_an_open_app_on_windows_doesnt_stop_the_update(paths, tmp_path, monkeypatch, windows_app):
    text = lambda: desktop.app_binary(desktop.current(paths, windows_app.st)).read_text()  # noqa: E731
    _build(tmp_path, monkeypatch, "old")
    assert desktop.install(paths, {}, windows_app.st) and text() == "old"
    old = desktop.current(paths, windows_app.st)
    windows_app.open = True
    _build(tmp_path, monkeypatch, "new")
    assert desktop.install(paths, {}, windows_app.st) and text() == "new"
    assert desktop.app_binary(old).read_text() == "old"  # the open one still has all its files
    windows_app.open = False
    monkeypatch.setattr(desktop, "_source", lambda b, commit: ("https://example.invalid/", None))  # nothing to download
    assert desktop.install(paths, {}, windows_app.st) and text() == "new"
    assert [d for d in desktop.root(paths).iterdir() if d.is_dir()] == [desktop.current(paths, windows_app.st)]


def test_a_closed_app_keeps_its_folder_name(paths, tmp_path, monkeypatch, windows_app):
    for content in ("old", "new"):
        _build(tmp_path, monkeypatch, content)
        desktop.install(paths, {}, windows_app.st)
    assert desktop.current(paths, windows_app.st) == desktop.root(paths) / ("a" * 12)  # 0.1.0a7 looks only there
    assert desktop.app_binary(desktop.current(paths, windows_app.st)).read_text() == "new"
