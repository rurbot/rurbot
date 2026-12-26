# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Only the approved candidate is installed, success is checked on what runs, rollback never brings back older
memories, rollback points keep their own snapshot, automatic rollback can be switched off."""
import json
import re
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest

from rurbot import __version__
from rurbot import state as state_mod
from rurbot import upgrade
from rurbot.paths import Paths
from rurbot.proc import RurbotError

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
    monkeypatch.setattr(upgrade, "_uv", lambda: "true")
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
