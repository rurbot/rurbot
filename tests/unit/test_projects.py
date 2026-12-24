# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Project pages created only after approval, stable ids, a compact project list; the memory plugin pinned."""
import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

from rurbot import projects
from rurbot.proc import RurbotError

PLUGIN = Path(__file__).resolve().parents[2] / "src" / "rurbot" / "data" / "hermes-plugin" / "__init__.py"


def _plugin():
    spec = importlib.util.spec_from_file_location("rurbot_plugin_test", PLUGIN)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def home(tmp_path, monkeypatch):
    from rurbot import datarepo, hermes
    from rurbot import selfmanage as sm
    from rurbot import state as state_mod
    from rurbot.paths import Paths
    paths = Paths(tmp_path / ".rurbot")
    paths.hermes_home.mkdir(parents=True)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("RURBOT_HOME", str(paths.home))
    datarepo.init(paths)
    state_mod.save(paths.state_file, state_mod.load(paths.state_file))
    monkeypatch.setattr(hermes, "write_soul", lambda p, s: None)
    monkeypatch.setattr(sm, "_quick_check", lambda s: None)
    monkeypatch.setattr(sm, "_require_guard", lambda p, what: None)
    return paths


def test_project_add_creates_one_page_with_a_stable_id_and_undo_removes_it(home):
    from rurbot import datarepo
    from rurbot import selfmanage as sm
    other = home.wiki / "me" / "preferences.md"
    other.write_text(other.read_text() + "\n- unsaved line the user typed\n")  # unrelated, uncommitted
    msg = sm.project_add(home, "The Book", objective="finish the novel", next_action="rewrite chapter 3",
                         links=["~/writing/book"])
    [p] = projects.all_projects(home)
    assert p["title"] == "The Book" and p["next"] == "rewrite chapter 3" and p["id"] in msg
    page = home.data / p["page"]
    text = page.read_text()
    assert text.startswith("---\ntype: Project\nid: p-") and "- ~/writing/book" in text
    assert datarepo.current_blob(home, p["page"]) is not None  # versioned by the change
    assert subprocess.run(["git", "-C", str(home.data), "status", "--porcelain", "--", p["page"]],
                          capture_output=True, text=True).stdout == ""
    assert "unsaved line" in other.read_text()
    sm.undo(home)
    assert not page.exists() and projects.all_projects(home) == []
    assert "unsaved line" in other.read_text()


def test_project_add_refuses_a_duplicate_and_bad_input_without_a_change(home):
    from rurbot import selfmanage as sm
    sm.project_add(home, "The Book")
    before = len(sm.history(home))
    with pytest.raises(RurbotError, match="already a project"):
        sm.project_add(home, "the book")
    with pytest.raises(RurbotError, match="needs a name"):
        sm.project_add(home, "   ")
    with pytest.raises(RurbotError, match="one line"):
        sm.project_add(home, "Garden", objective="a\nb")
    assert len(sm.history(home)) == before


def test_same_slug_gets_its_own_file(home):
    a = projects.create(home, "Book")
    b = projects.create(home, "Book!")  # different title, same file name
    assert a["page"] != b["page"] and a["id"] != b["id"]


def test_id_survives_rename_and_move(home):
    made = projects.create(home, "Garden", next_action="order seeds")
    src = home.data / made["page"]
    dest = home.wiki / "projects" / "archive" / "garden-2027.md"
    dest.parent.mkdir()
    src.rename(dest)
    found = projects.find(home, made["id"])
    assert found and found["page"] == "wiki/projects/archive/garden-2027.md" and found["title"] == "Garden"


def test_pages_without_type_or_id_are_not_projects(home):
    d = home.wiki / "projects"
    (d / "notes.md").write_text("# loose notes\n")
    (d / "old.md").write_text("---\ntype: project\nstatus: active\n---\n# Old\n")
    (d / ".hidden").mkdir()
    (d / ".hidden" / "x.md").write_text("---\ntype: Project\nid: p-00000000\n---\n")
    assert projects.all_projects(home) == []


def test_plugin_lists_projects_like_rurbot_does(home):
    projects.create(home, "The Book", next_action="rewrite chapter 3")
    projects.create(home, "Garden")
    plug = _plugin()
    sec = plug.projects_section()
    mine = projects.all_projects(home)
    assert [(p["id"], p["page"]) for p in plug._projects()] == [(p["id"], p["page"]) for p in mine]
    assert "The Book (p-" in sec and "next: rewrite chapter 3" in sec and "personal memory" in sec


def test_plugin_project_list_stays_under_the_cap(home):
    for i in range(120):
        projects.create(home, f"Project number {i:03d} with a fairly long name", next_action="x" * 150)
    sec = _plugin().projects_section()
    assert len(sec) <= 4000 and "rurbot self project list" in sec


def test_no_projects_no_section(home):
    assert _plugin().projects_section() == ""


def test_guard_asks_before_a_project_is_created_and_blocks_direct_creation(home):
    plug = _plugin()
    r = plug.guard("rurbot", {"args": ["self", "project", "add", "The Book", "--objective", "finish it"]})
    assert r and r["action"] == "approve" and "project" in r["message"]
    new = home.wiki / "projects" / "garden.md"
    r = plug.guard("write_file", {"path": str(new), "content": "# Garden\n"})
    assert r and r["action"] == "block" and "rurbot self project add" in r["message"]
    made = projects.create(home, "Book")
    assert plug.guard("write_file", {"path": str(home.data / made["page"]), "content": "x"}) is None
    assert plug.guard("write_file", {"path": str(home.wiki / "people" / "ann.md"), "content": "# Ann\n"}) is None
    assert plug.guard("rurbot", {"args": ["self", "project", "list"]}) is None


def test_cli_project_add_and_list(home, capsys):
    from rurbot import cli
    assert cli.main(["self", "project", "add", "The", "Book", "--next", "rewrite chapter 3",
                     "--link", "~/book"]) == 0
    assert "created as wiki/projects/the-book.md" in capsys.readouterr().out
    assert cli.main(["self", "project", "list"]) == 0
    [p] = json.loads(capsys.readouterr().out)
    assert p["title"] == "The Book" and p["next"] == "rewrite chapter 3"


def test_status_shows_projects(home):
    from rurbot import selfmanage as sm
    projects.create(home, "Garden")
    assert [p["title"] for p in sm.status(home)["projects"]] == ["Garden"]


# ------------------------------------------------------------------ the memory plugin is held at a tested commit
def test_memory_plugin_pinned_in_bundle():
    from rurbot import bundle
    ref = bundle.load()["hermes"]["memory_plugin_ref"]
    assert len(ref) == 40 and all(c in "0123456789abcdef" for c in ref)


def _meta(paths, rec):
    f = paths.hermes_home / "plugins" / ".install-metadata.json"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps({"hindsight": rec}))


def test_install_memory_plugin_uses_ref_and_verifies(home, monkeypatch):
    from rurbot import bundle, hermes
    b = bundle.load()
    ref = b["hermes"]["memory_plugin_ref"]
    calls = []

    def fake(paths, *args, **kw):
        calls.append(args)
        if args[:2] == ("plugins", "install"):
            _meta(paths, {"pinned": True, "revision": ref})

        class R:
            stdout = "hindsight  2.0.0" if len(calls) > 1 else ""
        return R()
    monkeypatch.setattr(hermes, "hermes", fake)
    st = {"memory": {"port": 18888, "bank": "rurbot"}}
    hermes.install_memory_plugin(home, b, st)
    inst = [c for c in calls if c[:2] == ("plugins", "install")]
    assert inst and "--ref" in inst[0] and ref in inst[0] and "--force" not in inst[0]
    calls.clear()
    hermes.install_memory_plugin(home, b, st)  # already held at the ref: nothing reinstalled
    assert not [c for c in calls if c[:2] == ("plugins", "install")]


def test_unpinned_plugin_is_moved_to_the_ref_and_a_failed_pin_is_an_error(home, monkeypatch):
    from rurbot import bundle, hermes
    b = bundle.load()
    _meta(home, {"pinned": False})
    calls = []

    def fake(paths, *args, **kw):
        calls.append(args)

        class R:
            stdout = "hindsight  2.0.0"
        return R()
    monkeypatch.setattr(hermes, "hermes", fake)
    with pytest.raises(RurbotError, match="tested revision"):
        hermes.install_memory_plugin(home, b, {"memory": {"port": 18888, "bank": "rurbot"}})
    inst = [c for c in calls if c[:2] == ("plugins", "install")]
    assert inst and "--force" in inst[0]
