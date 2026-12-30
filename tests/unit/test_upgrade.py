# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Only the approved candidate is installed, success is checked on what runs, rollback never brings back older
memories, rollback points keep their own snapshot, automatic rollback can be switched off."""
import json
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from rurbot import __version__
from rurbot import state as state_mod
from rurbot import upgrade
from rurbot.paths import Paths
from rurbot.proc import RurbotError, run

REPO = Path(__file__).resolve().parents[2]


def _bump(version: str, by: int = 1) -> str:
    """`version` with its trailing number raised by `by` (0.1.0a2 -> 0.1.0a3). Used to build a synthetic
    update target that is always newer than the installed version, so these tests keep working across releases."""
    m = re.search(r"\d+$", version)
    assert m, f"version has no trailing number: {version}"
    return version[:m.start()] + str(int(m.group()) + by)


def _source(tmp_path, version=None, git=True):
    version = version or _bump(__version__)
    src = tmp_path / f"src-{version}"
    (src / "src" / "rurbot" / "data").mkdir(parents=True)
    shutil.copy2(REPO / "src" / "rurbot" / "data" / "bundle.toml", src / "src" / "rurbot" / "data" / "bundle.toml")
    (src / "pyproject.toml").write_text(f'[project]\nname = "rurbot"\nversion = "{version}"\n')
    if git:
        env = {"GIT_CONFIG_NOSYSTEM": "1", "HOME": str(tmp_path), "PATH": "/usr/bin:/bin"}
        for args in (["init", "-q"], ["add", "-A"],
                     ["-c", "user.name=t", "-c", "user.email=t@e", "commit", "-qm", "v"]):
            subprocess.run(["git", "-C", str(src), *args], check=True, env=env)
    return src


@pytest.fixture
def home(tmp_path):
    paths = Paths(tmp_path / ".rurbot")
    paths.hermes_home.mkdir(parents=True)
    st = state_mod.load(paths.state_file)
    state_mod.save(paths.state_file, st)
    return paths


def test_check_remembers_the_exact_candidate(tmp_path, home):
    src = _source(tmp_path)
    st = state_mod.load(home.state_file)
    msg = upgrade.check(home, st, str(src))
    cand = state_mod.load(home.state_file)["upgrades"]["candidate"]
    assert cand["version"] == _bump(__version__) and len(cand["commit"]) == 40 and cand["commit"][:12] in msg


def test_apply_refuses_when_the_candidate_changed(tmp_path, home, monkeypatch):
    src = _source(tmp_path)
    st = state_mod.load(home.state_file)
    upgrade.check(home, st, str(src))
    approved = dict(state_mod.load(home.state_file)["upgrades"]["candidate"])
    (src / "pyproject.toml").write_text(f'[project]\nname = "rurbot"\nversion = "{_bump(__version__, 2)}"\n')
    made = []
    monkeypatch.setattr(upgrade, "make_point", lambda *a, **k: made.append(1))
    with pytest.raises(RurbotError, match="changed since it was approved"):
        upgrade.apply(home, st, str(src), expect=approved)
    assert not made  # nothing started: no rollback point, nothing installed


def test_upgrade_verification_works_on_minimal_desktop_path(monkeypatch):
    from rurbot import __version__
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    assert upgrade._program_version() == __version__


def test_assistant_update_needs_a_checked_candidate(home, monkeypatch):
    from rurbot import selfmanage as sm
    monkeypatch.setattr(sm, "_require_guard", lambda p, what: None)
    with pytest.raises(RurbotError, match="no checked update"):
        sm.update(home, apply_it=True)


def _nothing_installed(cmd, **kw):
    return subprocess.CompletedProcess(cmd, 0, "", "") if "tool" in cmd else run(cmd, **kw)


@pytest.mark.parametrize("used_by", ["the app", "a chat", ""])
def test_an_update_says_when_the_old_version_is_still_in_use(tmp_path, home, monkeypatch, capsys, used_by):
    from rurbot import desktop, restore
    src = _source(tmp_path)
    st = state_mod.load(home.state_file)
    upgrade.check(home, st, str(src))
    point = home.rollback / "20261226T000000Z"
    point.mkdir(parents=True)
    (point / "point.json").write_text("{}")
    monkeypatch.setattr(upgrade, "make_point", lambda *a: point)
    monkeypatch.setattr(upgrade, "run", _nothing_installed)
    monkeypatch.setattr(upgrade, "_rurbot_cli", lambda *a, **k: 0)
    monkeypatch.setattr(upgrade, "_verify_running", lambda *a, **k: [])
    monkeypatch.setattr(desktop, "_running", lambda p: used_by == "the app")
    monkeypatch.setattr(restore, "inside_background", lambda p: used_by == "a chat")
    assert upgrade.apply(home, st, str(src), expect=st["upgrades"]["candidate"]) == 0
    assert ('"Restart rurbot" in rurbot Repair' in capsys.readouterr().out) is bool(used_by)


def test_apply_rejects_dirty_code_even_when_version_matches(tmp_path, home, monkeypatch):
    src = _source(tmp_path)
    st = state_mod.load(home.state_file)
    upgrade.check(home, st, str(src))
    (src / "src/rurbot/unreviewed.py").write_text("# new")
    monkeypatch.setattr(upgrade, "make_point", lambda *_: pytest.fail("must refuse before checkpoint"))
    with pytest.raises(RurbotError, match="changed since"):
        upgrade.apply(home, st, str(src), expect=st["upgrades"]["candidate"])


def test_no_unchecked_or_mismatched_updates(tmp_path, home, monkeypatch):
    from rurbot import selfmanage as sm
    monkeypatch.setattr(sm, "_require_guard", lambda *_: None)
    monkeypatch.setattr(upgrade, "make_point", lambda *_: pytest.fail("no approval"))
    st = state_mod.load(home.state_file)
    src = str(_source(tmp_path))
    with pytest.raises(RurbotError, match="check"):
        upgrade.apply(home, st, src)
    upgrade.check(home, st, src)
    with pytest.raises(RurbotError, match="commit"):
        sm.update(home, True)
    with pytest.raises(RurbotError, match="commit"):
        sm.update(home, True, "0" * 40)


def test_terminal_apply_uses_the_checked_source_and_commit(tmp_path, home, monkeypatch):
    from rurbot import cli
    monkeypatch.setenv("RURBOT_HOME", str(home.home))
    monkeypatch.setattr(cli, "_require_tty", lambda _: None)
    src = str(_source(tmp_path))
    st = state_mod.load(home.state_file)
    upgrade.check(home, st, src)
    candidate = st["upgrades"]["candidate"]
    called = []
    monkeypatch.setattr(upgrade, "apply", lambda p, st, source=None, expect=None: called.append((source, expect)) or 0)
    monkeypatch.setattr(cli, "_typed_confirm", lambda *a: True)
    assert cli.main(["update", "apply"]) == 0
    assert called == [(src, candidate)]


def test_update_undo_never_guesses_a_rollback_point(home, monkeypatch):
    from rurbot import selfmanage as sm
    rolled = []
    monkeypatch.setattr(upgrade, "rollback", lambda p, st, point=None: rolled.append(point) or 0)
    for i, point in enumerate([True, "older", "newer"]):
        sm._append_log(home, {"id": str(i), "kind": "update", "summary": "upgrade", "status": "done",
                              "undo": {"rollback": point}})
    for cid in ("0", "1"):
        with pytest.raises(RurbotError, match="rollback"):
            sm.undo(home, cid)
    assert not rolled
    pt = home.rollback / "newer"
    pt.mkdir(parents=True)
    (pt / "point.json").write_text("{}")
    sm.undo(home, "2")
    assert rolled == ["newer"]


def _bundle():
    from rurbot import bundle
    return bundle.load()


def test_verify_running_catches_wrong_versions_guard_and_lost_memory(home, monkeypatch):
    from rurbot import hermes, selfmanage
    from rurbot.memory import server
    b = _bundle()
    monkeypatch.setattr(hermes, "installed_commit", lambda p: "0" * 40)
    monkeypatch.setattr(server, "installed_version", lambda p: "0.0.1")
    monkeypatch.setattr(selfmanage, "guard_installed", lambda p: (False, "not loaded"))

    class HS:
        def count_memories(self, b):
            return 3
    monkeypatch.setattr(server, "ensure_running", lambda *a, **k: HS())
    monkeypatch.setattr(upgrade, "_program_version", lambda: "0.1.0a1")
    problems = " | ".join(upgrade._verify_running(home, b, memories_before=10, version="0.1.0a2"))
    assert "reports 0.1.0a1, expected 0.1.0a2" in problems and "Hermes is at" in problems and "memory engine is 0.0.1" in problems
    assert "approval guard" in problems and "3 memories, 10 before" in problems
    monkeypatch.setattr(hermes, "installed_commit", lambda p: b["hermes"]["commit"])
    monkeypatch.setattr(server, "installed_version", lambda p: b["hindsight"]["version"])
    monkeypatch.setattr(selfmanage, "guard_installed", lambda p: (True, "loaded"))
    assert upgrade._verify_running(home, b, memories_before=3, version="0.1.0a1") == []


def test_failure_with_auto_rollback_off_gives_the_manual_path(home, monkeypatch):
    st = state_mod.load(home.state_file)
    st["upgrades"]["auto_rollback"] = False
    state_mod.save(home.state_file, st)
    called = []
    monkeypatch.setattr(upgrade, "rollback", lambda *a, **k: called.append(1) or 0)
    pt = home.rollback / "20261223T000000Z"
    assert upgrade._after_failure(home, pt, RurbotError("boom")) == 1
    assert not called


def test_failed_rollback_is_reported_not_raised(home, monkeypatch):
    def broken(*a, **k):
        raise RurbotError("could not reinstall")
    monkeypatch.setattr(upgrade, "rollback", broken)
    assert upgrade._after_failure(home, home.rollback / "x", RurbotError("boom")) == 2


def test_rollback_point_keeps_its_own_snapshot(home, monkeypatch):
    from rurbot import hermes
    from rurbot.memory import ops, server
    home.snapshots.mkdir(parents=True)

    def snap(paths, st, hs):
        f = paths.snapshots / f"rurbot-{len(list(paths.snapshots.iterdir()))}.zip"
        with zipfile.ZipFile(f, "w") as z:
            z.writestr("manifest.json", "{}")
        return f

    class HS:
        def count_memories(self, b):
            return 5
    monkeypatch.setattr(ops, "snapshot", snap)
    monkeypatch.setattr(server, "ensure_running", lambda *a, **k: HS())
    monkeypatch.setattr(server, "installed_version", lambda p: "1.3.3")
    monkeypatch.setattr(hermes, "installed_commit", lambda p: "a" * 40)
    monkeypatch.setattr(upgrade, "_tool_env_dir", lambda: None)
    pt = upgrade.make_point(home, state_mod.load(home.state_file), "test")
    meta = json.loads((pt / "point.json").read_text())
    assert Path(meta["snapshot"]) == pt / "memory-snapshot.zip" and meta["memories"] == 5
    for f in home.snapshots.iterdir():  # newer snapshots rotate the shared folder
        f.unlink()
    assert (pt / "memory-snapshot.zip").exists()


def test_rollback_never_restores_the_older_snapshot(home, monkeypatch):
    """The memory engine changed and today's memory can't be carried back: stop, don't restore the older point."""
    from rurbot import hermes
    from rurbot.memory import ops, server
    from rurbot import service
    pt = home.rollback / "20261223T000000Z"
    pt.mkdir(parents=True)
    shutil.copy2(home.state_file, pt / "state.toml")
    (pt / "memory-snapshot.zip").write_bytes(b"older")
    (pt / "point.json").write_text(json.dumps({"rurbot": "0.1.0a1", "bundle": "b", "hermes_commit": "a" * 40,
                                               "hindsight": "1.3.3", "snapshot": str(pt / "memory-snapshot.zip"),
                                               "memories": 5}))
    rebuilt = []

    class HS:
        def count_memories(self, b):
            return 7
    versions = iter(["1.4.0", "1.3.3", "1.3.3", "1.3.3"])
    monkeypatch.setattr(server, "installed_version", lambda p: next(versions, "1.3.3"))
    monkeypatch.setattr(server, "ensure_running", lambda *a, **k: HS())
    monkeypatch.setattr(server, "stop", lambda p: None)
    monkeypatch.setattr(hermes, "installed_commit", lambda p: "a" * 40)
    monkeypatch.setattr(ops, "snapshot", lambda *a, **k: (_ for _ in ()).throw(RurbotError("export failed")))
    monkeypatch.setattr(ops, "rebuild", lambda *a, **k: rebuilt.append(k.get("archive")))
    monkeypatch.setattr(upgrade, "_tool_env_dir", lambda: None)
    monkeypatch.setattr(upgrade, "_rurbot_cli", lambda *a, **k: 0)
    monkeypatch.setattr(service, "ServiceManager", lambda p: type("M", (), {"start": lambda self, n: None})())
    with pytest.raises(RurbotError, match="couldn't be carried back"):
        upgrade.rollback(home, state_mod.load(home.state_file), pt.name)
    assert rebuilt == []  # the older snapshot was not restored
    assert "update apply" in state_mod.load(home.state_file)["memory"]["recovery_needed"]


@pytest.mark.parametrize("memories_after,own_copy_left", [(7, False), (3, True)])
def test_rollback_only_removes_the_database_copy_it_made(home, monkeypatch, memories_after, own_copy_left):
    """A copy an earlier failed rollback kept may be the only one left of that memory."""
    from rurbot import hermes
    from rurbot.memory import ops, server
    pt = home.rollback / "20261223T000000Z"
    pt.mkdir(parents=True)
    shutil.copy2(home.state_file, pt / "state.toml")
    (pt / "point.json").write_text(json.dumps({"rurbot": "0.1.0a1", "bundle": "b", "hermes_commit": "a" * 40,
                                               "hindsight": "1.3.3", "memories": 5}))
    earlier = home.hindsight / "pgdata.rolled-back-20261201T000000Z"
    earlier.mkdir(parents=True)
    home.hs_pgdata.mkdir(parents=True)
    counts = iter([7, memories_after])

    class HS:
        def count_memories(self, b):
            return next(counts)
    versions = iter(["1.4.0"])
    monkeypatch.setattr(server, "installed_version", lambda p: next(versions, "1.3.3"))
    monkeypatch.setattr(server, "ensure_running", lambda *a, **k: HS())
    monkeypatch.setattr(server, "stop", lambda p: None)
    monkeypatch.setattr(hermes, "installed_commit", lambda p: "a" * 40)
    monkeypatch.setattr(ops, "snapshot", lambda *a, **k: pt / "fresh.zip")
    monkeypatch.setattr(ops, "rebuild", lambda *a, **k: None)
    monkeypatch.setattr(upgrade, "_tool_env_dir", lambda: None)
    monkeypatch.setattr(upgrade, "_rurbot_cli", lambda *a, **k: 0)
    upgrade.rollback(home, state_mod.load(home.state_file), pt.name)
    assert earlier.exists()
    mine = [p for p in home.hindsight.glob("pgdata.rolled-back-*") if p != earlier]
    assert bool(mine) is own_copy_left


def test_windows_moves_the_running_program_out_of_the_way(tmp_path, monkeypatch):
    tool = tmp_path / "tools" / "rurbot"
    (tool / "Scripts").mkdir(parents=True)
    (tool / "Scripts" / "python.exe").write_text("running")
    command = tmp_path / ".local" / "bin" / "rurbot.exe"
    command.parent.mkdir(parents=True)
    command.write_text("running")
    monkeypatch.setattr(upgrade.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(upgrade, "_tool_dir", lambda: tool.parent)
    monkeypatch.setattr(upgrade.sys, "platform", "linux")
    upgrade._set_program_aside()
    assert tool.exists() and command.exists()  # elsewhere files in use can be replaced
    monkeypatch.setattr(upgrade.sys, "platform", "win32")
    upgrade._set_program_aside()
    assert not tool.exists() and not command.exists()
    aside = next((tmp_path / "rurbot-old-program").iterdir())  # on the same drive, or it couldn't be moved
    assert (aside / "rurbot" / "Scripts" / "python.exe").read_text() == "running" and (aside / "rurbot.exe").exists()
    upgrade._set_program_aside()  # nothing there any more: a rollback after a failed update
    assert not aside.exists()


def test_the_program_from_before_comes_back_when_the_new_one_cannot_be_installed(tmp_path, monkeypatch):
    """On Windows it was moved away first; without it there would be no `rurbot` to go back with."""
    monkeypatch.setattr(upgrade.sys, "platform", "win32")
    monkeypatch.setenv("HOME", str(tmp_path))
    tools = tmp_path / "uv" / "tools"
    monkeypatch.setattr(upgrade, "_tool_dir", lambda: tools)
    (tools / "rurbot").mkdir(parents=True)
    (tools / "rurbot" / "old").touch()
    command = tmp_path / ".local" / "bin" / "rurbot.exe"
    command.parent.mkdir(parents=True)
    command.write_text("old")

    def fail(cmd, **kw):
        (tools / "rurbot").mkdir()  # half of the new one
        raise RurbotError("no internet")
    monkeypatch.setattr(upgrade, "run", fail)
    monkeypatch.setattr(upgrade, "_uv", lambda: "uv")
    with pytest.raises(RurbotError, match="no internet"):
        upgrade._install_program(tmp_path / "src")
    assert (tools / "rurbot" / "old").exists() and command.read_text() == "old"


# An update is finished by the version from before: it has its own paths, proc and state in memory and loads other
# modules new from the disk. So those can ask these three only for what 0.1.0a5 and 0.1.0a6 have; new helpers go into
# files.py. A name can join this list once nobody updates from a version without it.
IN_EVERY_VERSION = {
    "paths": {"Paths", "rurbot_home"},
    "proc": {"RurbotError", "event", "json_mode", "log", "mask", "ok", "phase", "run", "say", "scrub", "set_json", "set_log",
             "set_phases", "step", "warn"},
    "state": {"DEFAULTS", "bank_generation_id", "leaves", "load", "merge3", "own_changes", "save"}}


def test_the_version_before_can_finish_its_update():
    import ast
    for f in (REPO / "src" / "rurbot").rglob("*.py"):
        for node in ast.walk(ast.parse(f.read_text())):
            if isinstance(node, ast.ImportFrom) and node.level and node.module in IN_EVERY_VERSION:
                assert {n.name for n in node.names} <= IN_EVERY_VERSION[node.module], f"{f.name}:{node.lineno}"


UPDATE_UNTIL_THE_FILES_CHANGE = """
import sys
from pathlib import Path
from rurbot import paths, state, upgrade
home, point, src = map(Path, sys.argv[1:])


def install(_src):
    print(*(m for m in sys.modules if m.startswith("rurbot.")))
    sys.exit()


upgrade.make_point, upgrade._install_program = lambda *a: point, install
p = paths.Paths(home)
st = state.load(p.state_file)
upgrade.apply(p, st, str(src), st["upgrades"]["candidate"])
"""


def test_an_update_loads_all_it_needs_before_the_files_change(tmp_path, home):
    src = _source(tmp_path)
    upgrade.check(home, state_mod.load(home.state_file), str(src))
    (tmp_path / "point.json").write_text("{}")
    cp = subprocess.run([sys.executable, "-c", UPDATE_UNTIL_THE_FILES_CHANGE, home.home, tmp_path, src],
                        capture_output=True, text=True)
    assert {f"rurbot.{m}" for m in ("desktop", "restore", "backup", "hermes", "selfmanage", "memory.server",
                                    "memory.ops")} <= set(cp.stdout.splitlines()[-1].split()), cp.stderr


@pytest.mark.parametrize(("system", "automatic", "refused"), [("windows", False, True), ("windows", True, False),
                                                              ("linux", False, False)])
def test_going_back_on_windows_needs_the_app_closed(home, monkeypatch, system, automatic, refused):
    """0.1.0a7 can't replace an open app there. A failed update still goes back by itself: it left the app alone."""
    from rurbot import desktop
    pt = home.rollback / "20261228T000000Z"
    pt.mkdir(parents=True)
    (pt / "point.json").write_text("not reached when refused")
    monkeypatch.setattr(upgrade.platform_info, "system", lambda: system)
    monkeypatch.setattr(desktop, "_running", lambda p: True)
    with pytest.raises(RurbotError if refused else ValueError, match="Close the app" if refused else None):
        upgrade.rollback(home, state_mod.load(home.state_file), pt.name, automatic=automatic)


@pytest.mark.parametrize("have,stops", [("1.3.3", True), ("1.4.1", False), ("", False)])
def test_the_memory_server_stops_before_its_program_is_replaced(home, monkeypatch, have, stops):
    """Windows refuses to replace a running program, so the update failed. Linux replaces it, and the old engine
    went on running over the new files."""
    from rurbot.memory import server
    did, now = [], [have]
    if have:
        server.venv_python(home).parent.mkdir(parents=True)
        server.venv_python(home).touch()

    def run(cmd, **kw):
        did.append("install" if "install" in cmd else "venv")
        if "install" in cmd:
            now[0] = "1.4.1"
    monkeypatch.setattr(server, "installed_version", lambda p: now[0])
    monkeypatch.setattr(server, "uv_bin", lambda: "uv")
    monkeypatch.setattr(server, "run", run)
    monkeypatch.setattr(server.windows, "python_finds_runtime", lambda *a: None)
    monkeypatch.setattr(server, "stop", lambda p: did.append("stop"))
    server.install(home, {"hindsight": {"version": "1.4.1", "python": "3.12", "package": "hindsight-api-slim"}})
    assert did == (["stop", "install"] if stops else [] if have else ["venv", "install"])


OLD, NEW = "a" * 40, "b" * 40


@pytest.mark.parametrize("have,inside,answer", [(OLD, False, True), (NEW, False, False), ("", True, False), (NEW, True, False),
                                                (OLD, True, "refused")])
def test_a_chat_cannot_replace_the_hermes_it_runs_on(home, monkeypatch, have, inside, answer):
    from rurbot import hermes, restore
    monkeypatch.setattr(hermes, "installed_commit", lambda p: have)
    monkeypatch.setattr(restore, "inside_background", lambda p: inside)
    if answer == "refused":
        with pytest.raises(RurbotError, match="rurbot Repair"):
            restore.replaces_hermes(home, NEW)
    else:
        assert restore.replaces_hermes(home, NEW) is answer


def test_an_update_from_a_chat_stops_before_anything_changes(tmp_path, home, monkeypatch):
    """Also when the version before 0.1.0a10 carries it out: that one starts the new version's `rurbot install`."""
    from rurbot import hermes, install, restore
    monkeypatch.setattr(hermes, "installed_commit", lambda p: OLD)
    monkeypatch.setattr(restore, "inside_background", lambda p: True)
    monkeypatch.setattr(upgrade, "make_point", lambda *a: pytest.fail("a rollback point was made"))
    monkeypatch.setattr(upgrade, "_install_program", lambda s: pytest.fail("the program was replaced"))
    src = _source(tmp_path)
    st = state_mod.load(home.state_file)
    upgrade.check(home, st, str(src))
    with pytest.raises(RurbotError, match="can't be installed from a chat"):
        upgrade.apply(home, st, str(src), expect=st["upgrades"]["candidate"])
    monkeypatch.setattr(install.Paths, "default", staticmethod(lambda: home))
    monkeypatch.setattr(install, "preflight", lambda p: None)
    monkeypatch.setattr(install, "install_tools", lambda *a: pytest.fail("the installation went on"))
    with pytest.raises(RurbotError, match="can't be installed from a chat"):
        install.run_install(install.Options(non_interactive=True))


@pytest.mark.linux  # Windows refuses to go back while the app is open
@pytest.mark.parametrize("before,replaced", [(NEW, True), (OLD, False)])
def test_going_back_to_another_hermes_ends_the_gateway_too(home, monkeypatch, before, replaced):
    from rurbot import desktop, hermes, panel, restore
    from rurbot.memory import server
    pt = home.rollback / "20261229T000000Z"
    pt.mkdir(parents=True)
    shutil.copy2(home.state_file, pt / "state.toml")
    (pt / "point.json").write_text(json.dumps({"rurbot": "0.1.0a9", "bundle": "b", "hermes_commit": OLD, "hindsight": "1"}))
    now, told = [before], []
    monkeypatch.setattr(hermes, "installed_commit", lambda p: now[0])
    monkeypatch.setattr(restore, "inside_background", lambda p: False)
    monkeypatch.setattr(desktop, "_running", lambda p: True)
    monkeypatch.setattr(server, "installed_version", lambda p: "1")
    monkeypatch.setattr(server, "ensure_running", lambda *a, **k: type("H", (), {"count_memories": lambda s, b: 1})())
    monkeypatch.setattr(upgrade, "_tool_env_dir", lambda: None)
    monkeypatch.setattr(upgrade, "_rurbot_cli", lambda *a, **k: now.__setitem__(0, OLD) or 0)
    monkeypatch.setattr(panel, "after_update", lambda p, st, replaced=False: told.append(replaced))
    assert upgrade.rollback(home, state_mod.load(home.state_file), pt.name) == 0
    assert told == ([True] if replaced else [])


@pytest.fixture
def just_stopped(monkeypatch):
    """Windows for a moment after a database stopped: its folder can't be moved, because something still reads in it."""
    import os
    from pathlib import Path
    from types import SimpleNamespace
    from rurbot import files
    refused = []

    def busy(src, dst):
        if "pgdata" in str(src) and len(refused) < 3:
            refused.append(str(src))
            raise PermissionError(13, "in use", str(src))
        os.replace(src, dst)
    monkeypatch.setattr(files, "os", SimpleNamespace(name="nt", replace=busy))
    monkeypatch.setattr(Path, "rename", busy)
    return refused


def test_going_back_waits_until_windows_lets_go_of_the_database(home, monkeypatch, just_stopped):
    """It gave up at once and left rurbot half back: the old program, the new Hermes, and no memory server."""
    from rurbot import hermes
    from rurbot.memory import ops, server
    pt = home.rollback / "20261229T000000Z"
    pt.mkdir(parents=True)
    shutil.copy2(home.state_file, pt / "state.toml")
    (pt / "point.json").write_text(json.dumps({"rurbot": "0.1.0a9", "bundle": "b", "hermes_commit": OLD, "hindsight": "1.3.3"}))
    home.hs_pgdata.mkdir(parents=True)
    versions = iter(["1.4.1"])
    monkeypatch.setattr(server, "installed_version", lambda p: next(versions, "1.3.3"))
    monkeypatch.setattr(server, "ensure_running", lambda *a, **k: type("H", (), {"count_memories": lambda s, b: 1})())
    monkeypatch.setattr(server, "stop", lambda p: None)
    monkeypatch.setattr(hermes, "installed_commit", lambda p: OLD)
    monkeypatch.setattr(ops, "snapshot", lambda *a, **k: pt / "fresh.zip")
    monkeypatch.setattr(ops, "rebuild", lambda *a, **k: None)
    monkeypatch.setattr(upgrade, "_tool_env_dir", lambda: None)
    monkeypatch.setattr(upgrade, "_rurbot_cli", lambda *a, **k: 0)
    assert upgrade.rollback(home, state_mod.load(home.state_file), pt.name) == 0
    assert len(just_stopped) == 3 and not home.hs_pgdata.exists()


@pytest.mark.parametrize("works", [True, False])
def test_forgetting_waits_for_it_too(home, monkeypatch, just_stopped, works):
    from rurbot.memory import ops, server
    home.hs_pgdata.mkdir(parents=True)
    (home.hs_pgdata / "old").write_text("x")
    monkeypatch.setattr(server, "stop", lambda p: just_stopped.clear())  # each stop: refused again for a moment
    monkeypatch.setattr(server, "ensure_running", lambda *a, **k: None)
    monkeypatch.setattr(ops, "rebuild", lambda *a, **k: {} if works else (_ for _ in ()).throw(RurbotError("no")))
    if works:
        ops._rebuild_fresh(home, {}, home.home / "a.zip")
    else:
        with pytest.raises(RurbotError, match="no"):
            ops._rebuild_fresh(home, {}, home.home / "a.zip")
        assert (home.hs_pgdata / "old").exists()  # the memories from before are back in place
    assert len(just_stopped) == 3


def test_a_trial_installation_takes_its_helpers_with_it(tmp_path, monkeypatch):
    """Hermes' gateway goes on for a while. On Windows its open files kept the folder there, with a copy of the AI key."""
    import subprocess
    import sys
    from rurbot import schedule, service, upgrade
    home = tmp_path / "rurbot-sandbox-x"
    (home / "hermes").mkdir(parents=True)
    helper = home / "hermes" / "helper.py"
    helper.write_text("import time; time.sleep(60)")
    monkeypatch.setattr(service.ServiceManager, "uninstall", lambda self, name: None)
    monkeypatch.setattr(schedule, "remove", lambda paths: None)
    monkeypatch.setenv("HOME", str(tmp_path))
    program = subprocess.Popen([sys.executable, helper.as_posix()])
    try:
        upgrade._destroy_sandbox(home)
        assert program.wait(5) is not None and not home.exists()
    finally:
        program.kill()
