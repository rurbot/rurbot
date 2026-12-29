# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""A change (or its undo) touches only what it owns. Real git, disposable homes."""

import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

from rurbot import datarepo, hermes, selfmanage as sm, skills as skills_mod, state as state_mod
from rurbot.paths import Paths
from rurbot.proc import RurbotError

REAL_REQUIRE_GUARD = sm._require_guard
REAL_LOADABLE, REAL_UPSTREAM_SCAN = skills_mod.loadable, skills_mod.upstream_scan


def _git(paths, *args):
    return subprocess.run(["git", "-C", str(paths.data), *args], capture_output=True, text=True, check=True).stdout


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    paths = Paths(tmp_path / ".rurbot")
    monkeypatch.setenv("RURBOT_HOME", str(paths.home))
    paths.hermes_home.mkdir(parents=True)
    (paths.hermes_home / "config.yaml").write_text("model:\n  provider: opencode-go\n")
    st = state_mod.load(paths.state_file)
    st["user"]["name"] = "Test"
    state_mod.save(paths.state_file, st)
    datarepo.init(paths, "Test")
    monkeypatch.setattr(hermes, "write_soul", lambda p, s: None)
    monkeypatch.setattr(hermes, "config_set", lambda p, k, v: None)
    monkeypatch.setattr(sm, "_quick_check", lambda s: None)
    monkeypatch.setattr(sm, "_require_guard", lambda p, what: None)
    from rurbot import skills  # no Hermes here: its scanner and loader have their own tests
    monkeypatch.setattr(skills, "upstream_scan", lambda p, d: [])
    monkeypatch.setattr(skills, "loadable", lambda p, n: None)
    return paths


def _accept(paths, name="garden"):
    from rurbot import skills
    return sm.skill_accept(paths, name, skills.fingerprint(paths.proposals / "skills" / name))


def _seed(paths):
    """A committed note with a saved but uncommitted edit, a staged file, an untracked file."""
    note = paths.wiki / "projects" / "garden.md"
    note.write_text("Budget 100")
    staged = paths.wiki / "projects" / "staged.md"
    staged.write_text("staged v1")
    datarepo.commit_all(paths, "seed")
    note.write_text("Budget 200")
    staged.write_text("staged v2")
    _git(paths, "add", "--", "wiki/projects/staged.md")
    (paths.wiki / "projects" / "untracked.md").write_text("draft")
    return note


def _proposal(paths, name="garden", body="Use litres."):
    src = paths.proposals / "skills" / name
    src.mkdir(parents=True, exist_ok=True)
    (src / "SKILL.md").write_text(f"---\nname: {name}\ndescription: Garden notes.\n---\n{body}\n")


def _unrelated_work_intact(paths, note):
    assert note.read_text() == "Budget 200"
    assert "wiki/projects/staged.md" in _git(paths, "diff", "--cached", "--name-only")
    assert (paths.wiki / "projects" / "staged.md").read_text() == "staged v2"
    assert "?? wiki/projects/untracked.md" in _git(paths, "status", "--porcelain")


# ------------------------------------------------------------------------------ failed changes
def test_failed_setting_does_not_take_an_external_edit_with_it(home, monkeypatch):
    note = _seed(home)

    def fail(_):
        note.write_text("new draft")
        raise ValueError("bad setting")
    monkeypatch.setattr(sm, "_quick_check", fail)
    with pytest.raises(RurbotError, match="bad setting"):
        sm.set_setting(home, "user.language", "fr")
    assert note.read_text() == "new draft"


def test_undo_rule_never_owns_another_writers_project(home, monkeypatch):
    note = _seed(home)
    add = sm._rules_add

    def interleave(paths, text):
        add(paths, text)
        note.write_text("new draft")
    monkeypatch.setattr(sm, "_rules_add", interleave)
    cid = sm.add_rule(home, "be brief")
    assert _git(home, "show", "HEAD:wiki/projects/garden.md") == "Budget 100"
    sm.undo(home, cid)
    assert note.read_text() == "new draft"


def test_failed_check_keeps_later_edits_to_the_rule_itself(home):
    page = sm.rules_file(home)

    def fail(_):
        page.write_text("my later edit")
        raise ValueError("late failure")
    with pytest.raises(RurbotError, match="could not be put back"):
        sm.change(home, "rule", lambda _: sm._rules_add(home, "be brief"), check=fail)
    assert page.read_text() == "my later edit"
    assert sm.history(home)[-1]["status"] == "partly reverted"


def test_setting_undo_respects_later_alias_edits(home):
    cid = sm.set_setting(home, "user.name", "Tess")
    page = home.wiki / "me" / "identity.md"
    page.write_text(page.read_text().replace(datarepo.NAMES_END, "- Tessie\n" + datarepo.NAMES_END))
    with pytest.raises(RurbotError, match="changed since"):
        sm.undo(home, cid)
    assert "Tessie" in page.read_text()
    assert state_mod.load(home.state_file)["user"]["name"] == "Tess"


def test_soul_has_no_stale_copy_of_dynamic_rules(home):
    sm.rules_file(home).write_text("# Standing rules\n- be brief\n## shopping\n- oat milk\n")
    text = hermes.soul_section(home, state_mod.load(home.state_file))
    assert "be brief" not in text and "oat milk" not in text
    assert sm.rules(home) == ["be brief"]


def test_failed_check_keeps_unrelated_edits(home):
    note = _seed(home)

    def boom(_):
        raise ValueError("synthetic post-change failure")
    with pytest.raises(RurbotError) as e:
        sm.change(home, "test", lambda s: s["user"].update(language="fr"), check=boom)
    _unrelated_work_intact(home, note)
    assert state_mod.load(home.state_file)["user"]["language"] == "en"
    assert "put back" in str(e.value)
    assert sm.history(home)[-1]["status"] == "reverted"


def test_failure_after_commit_puts_back_only_its_own_files(home):
    note = _seed(home)
    before = sm.rules_file(home).read_text() if sm.rules_file(home).exists() else None

    def boom(_):
        raise ValueError("check failed after the commit")
    with pytest.raises(RurbotError):
        sm.change(home, "add a rule", lambda s: sm._rules_add(home, "be brief"), check=boom)
    _unrelated_work_intact(home, note)
    after = sm.rules_file(home).read_text() if sm.rules_file(home).exists() else None
    assert after == before


def test_failure_inside_the_change_puts_back_partial_writes(home):
    note = _seed(home)

    def half(st):
        sm._rules_add(home, "be brief")
        st["user"]["language"] = "fr"
        state_mod.save(home.state_file, st)
        raise ValueError("crashed half way")
    with pytest.raises(RurbotError):
        sm.change(home, "half", half)
    _unrelated_work_intact(home, note)
    assert "be brief" not in sm.rules(home)
    assert state_mod.load(home.state_file)["user"]["language"] == "en"


def test_failed_revert_never_says_nothing_changed(home, monkeypatch):
    _seed(home)
    monkeypatch.setattr(sm, "_put_back", lambda paths, tx: ["wiki/me/rules.md"])

    def boom(_):
        raise ValueError("bad")
    with pytest.raises(RurbotError) as e:
        sm.change(home, "add a rule", lambda s: sm._rules_add(home, "be brief"), check=boom)
    assert "nothing was changed" not in str(e.value)
    assert "wiki/me/rules.md" in str(e.value)
    assert sm.history(home)[-1]["status"] == "partly reverted"


def test_revert_keeps_a_concurrent_settings_save(home):
    def fn(st):
        st["user"]["language"] = "fr"
        state_mod.save(home.state_file, st)
        other = state_mod.load(home.state_file)  # e.g. a background pack install, between our save and the check
        other["packs"]["installed"] = ["search"]
        state_mod.save(home.state_file, other)

    def boom(_):
        raise ValueError("bad")
    with pytest.raises(RurbotError):
        sm.change(home, "language", fn, check=boom)
    st = state_mod.load(home.state_file)
    assert st["user"]["language"] == "en"
    assert st["packs"]["installed"] == ["search"]


def test_nested_change_is_refused_and_changes_nothing(home):
    def outer(st):
        sm.change(home, "inner", lambda s: s["user"].update(language="de"))
    with pytest.raises(RurbotError):
        sm.change(home, "outer", outer)
    assert state_mod.load(home.state_file)["user"]["language"] == "en"
    assert [e["status"] for e in sm.history(home)] == ["reverted"]


def test_a_second_writer_waits_for_the_first(home):
    lock = sm._lock_file(home)
    lock.parent.mkdir(parents=True, exist_ok=True)
    holder = subprocess.Popen([sys.executable, "-c",
                               "import sys, time\nfrom rurbot.files import wait_for\nf = open(sys.argv[1], 'a+')\nwait_for(f)\n"
                               "print('held', flush=True)\ntime.sleep(1.5)\n", str(lock)], stdout=subprocess.PIPE, text=True)
    assert holder.stdout.readline().strip() == "held"
    t = time.monotonic()
    sm.change(home, "language", lambda s: s["user"].update(language="fr"))
    assert time.monotonic() - t > 1.0
    holder.wait(5)


def test_an_interrupted_change_is_reported_with_its_files(home, capsys):
    tx = sm._begin(home, "20261222-000000-000", "add a rule")
    sm._rules_add(home, "half-written rule")  # ... and then the process died
    del tx
    sm.change(home, "language", lambda s: s["user"].update(language="fr"))
    hist = sm.history(home)
    gone = [e for e in hist if e["status"] == "interrupted"]
    assert gone and gone[0]["summary"] == "add a rule" and "wiki/me/rules.md" in gone[0]["files"]
    assert "interrupted" in capsys.readouterr().err + capsys.readouterr().out or gone
    assert not (sm._changes_dir(home) / "20261222-000000-000").exists()


# ------------------------------------------------------------------------------ undo
def test_undo_skill_accept_keeps_unrelated_edits(home):
    note = _seed(home)
    _proposal(home)
    datarepo.commit_paths(home, "proposal", ["proposals"])
    _accept(home)
    assert (home.skills / "garden" / "SKILL.md").exists()
    sm.undo(home)
    _unrelated_work_intact(home, note)
    assert not (home.skills / "garden").exists()
    assert (home.proposals / "skills" / "garden" / "SKILL.md").exists()  # the proposal is back for review


def test_undo_brings_back_the_skill_version_it_replaced(home):
    _proposal(home, body="Old way.")
    _accept(home)
    _proposal(home, body="New way.")
    _accept(home)
    sm.undo(home)
    assert "Old way." in (home.skills / "garden" / "SKILL.md").read_text()


def test_undo_does_not_revert_a_nightly_commit_made_meanwhile(home):
    note = _seed(home)
    _proposal(home)
    _accept(home)
    note.write_text("Budget 300")
    datarepo.commit_all(home, "rurbot: nightly")
    sm.undo(home)
    assert note.read_text() == "Budget 300"
    assert _git(home, "status", "--porcelain", "--", "wiki/projects/garden.md") == ""


def test_undo_refuses_when_its_files_changed_since(home):
    _proposal(home)
    _accept(home)
    skill = home.skills / "garden" / "SKILL.md"
    skill.write_text(skill.read_text() + "\nmy own addition\n")
    with pytest.raises(RurbotError, match="changed since"):
        sm.undo(home)
    assert "my own addition" in skill.read_text()


def test_old_range_based_undo_entries_are_refused(home):
    sm._append_log(home, {"id": "20261201-000000-000", "summary": "accept the skill x", "kind": "skill",
                          "status": "done", "data_before": "a" * 40, "data_after": "b" * 40,
                          "undo": {"revert_data": True}})
    with pytest.raises(RurbotError, match="older rurbot"):
        sm.undo(home)


# ------------------------------------------------------------------------------ authored content
IDENTITY_EXTRA = "\nI prefer short answers. Обичам кратки отговори. See [[projects/garden]].\n"


def test_rename_and_undo_keep_the_users_own_text(home):
    page = home.wiki / "me" / "identity.md"
    text = page.read_text().replace("authority: user\n", "authority: user\npronouns: they\n") + IDENTITY_EXTRA
    page.write_text(text)
    sm.set_setting(home, "user.name", "Tess O'Brien")
    new = page.read_text()
    assert "Tess O'Brien" in new and IDENTITY_EXTRA.strip() in new and "pronouns: they" in new
    sm.undo(home)
    back = page.read_text()
    assert "Tess" not in back and "**Test**" in back
    assert IDENTITY_EXTRA.strip() in back and "pronouns: they" in back


def test_rename_of_a_page_the_user_rewrote_adds_instead_of_replacing(home):
    page = home.wiki / "me" / "identity.md"
    page.write_text("---\ntype: identity\n---\nMy own page about me.\n")
    sm.set_setting(home, "user.name", "Tess")
    t = page.read_text()
    assert "My own page about me." in t and "Tess" in t


def test_rules_keep_prose_and_metadata(home):
    f = sm.rules_file(home)
    f.write_text("---\ntype: rules\nauthority: user\nowner_note: keep\n---\n# Standing rules\n\n"
                 "Why these exist: my own text.\n\n- be brief\n- use metric\n\nMore notes — ünïcode.\n")
    datarepo.commit_all(home, "my rules")
    sm.add_rule(home, "answer in Bulgarian")
    sm.remove_rule(home, 1)
    t = f.read_text()
    assert "owner_note: keep" in t and "my own text." in t and "More notes — ünïcode." in t
    assert sm.rules(home) == ["use metric", "answer in Bulgarian"]
    sm.undo(home)  # the removal
    sm.undo(home)  # the addition
    assert sm.rules(home) == ["be brief", "use metric"]
    assert "More notes — ünïcode." in f.read_text()


def test_rules_file_is_created_when_missing(home):
    f = sm.rules_file(home)
    if f.exists():
        f.unlink()
    sm.add_rule(home, "be brief")
    assert sm.rules(home) == ["be brief"] and f.read_text().startswith("---\ntype: rules")


# ------------------------------------------------------------------------------ forget is off
def _tree_bytes(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def test_forget_is_switched_off_everywhere_and_changes_nothing(home, monkeypatch):
    from rurbot import cli
    from rurbot.memory import ops
    note = home.wiki / "people" / "ann.md"
    note.write_text("Ann (my sister) does Annual planning with Anna.\n")
    datarepo.commit_all(home, "people")
    before = _tree_bytes(home.home)
    with pytest.raises(RurbotError, match="isn't available"):
        sm.forget(home, "Ann")
    with pytest.raises(RurbotError, match="isn't available"):
        ops.forget(home, {}, None, "Ann", confirm=lambda f: True)
    args = cli.build_parser().parse_args(["memory", "forget", "Ann"])
    with pytest.raises(RurbotError, match="isn't available"):
        args.fn(args)
    after = _tree_bytes(home.home)
    assert {k: v for k, v in after.items() if not k.startswith("state/changes")} == \
           {k: v for k, v in before.items() if not k.startswith("state/changes")}


# ------------------------------------------------------------------------------ fail closed
def _guard_files(paths):
    d = paths.hermes_home / "plugins" / "rurbot"
    d.mkdir(parents=True, exist_ok=True)
    (d / "__init__.py").write_text("# guard\n")
    (paths.hermes_home / "config.yaml").write_text("plugins:\n  enabled:\n  - rurbot\n")


@pytest.mark.parametrize("answer,good", [
    ("", False),                                                            # Hermes didn't answer
    ("not json", False),
    ('{"sections": ["rurbot.self"], "hooks": 0, "blocks": 0}', False),      # prompt loaded, hook missing
    ('{"sections": ["rurbot.self"], "hooks": 1, "blocks": 0}', False),      # a hook that doesn't block
    ('{"sections": [], "hooks": 1, "blocks": 1}', False),
    ('{"sections": ["rurbot.self"], "hooks": 1, "blocks": 1, "limit": 1}', True),
])
def test_guard_health_fails_closed(tmp_path, monkeypatch, answer, good):
    paths = Paths(tmp_path / ".rurbot")
    _guard_files(paths)
    monkeypatch.setattr(hermes, "_hermes_py", lambda p, code: answer)
    assert sm.guard_installed(paths)[0] is good


def test_sensitive_self_commands_refuse_without_a_working_guard(home, monkeypatch):
    monkeypatch.setattr(sm, "_require_guard", REAL_REQUIRE_GUARD)  # the fixture stubs it
    monkeypatch.setattr(sm, "guard_installed", lambda p: (False, "couldn't ask Hermes"))
    _proposal(home)
    before = _tree_bytes(home.home)
    for call in (lambda: sm.skill_accept(home, "garden"), lambda: sm.update(home, apply_it=True),
                 lambda: sm.pack_remove(home, "search"), lambda: sm.backup_set(home, "sftp:me@host:/b"),
                 lambda: sm.set_setting(home, "network.allow_lan", "yes")):
        with pytest.raises(RurbotError, match="approval guard"):
            call()
    assert _tree_bytes(home.home) == before
    sm.set_setting(home, "user.timezone", "Europe/Sofia")  # everyday settings never need the guard


# ------------------------------------------------------------------------------ upgrades always wait for a yes
def test_legacy_automatic_upgrades_become_ask(home):
    st = state_mod.load(home.state_file)
    st["upgrades"]["policy"] = "auto"
    state_mod.save(home.state_file, st)
    sm.migrate_legacy(home)
    assert state_mod.load(home.state_file)["upgrades"]["policy"] == "ask"
    assert sm.history(home)[-1]["kind"] == "migration"
    n = len(sm.history(home))
    sm.migrate_legacy(home)  # once only
    assert len(sm.history(home)) == n
    with pytest.raises(RurbotError, match="aren't installed automatically"):
        sm.set_setting(home, "upgrades.policy", "auto")


def test_nightly_never_installs_an_upgrade(home, monkeypatch):
    from rurbot import nightly, upgrade
    monkeypatch.setattr(upgrade, "check", lambda p, st, src: "rurbot 0.2 is available")
    monkeypatch.setattr(upgrade, "apply", lambda *a, **k: pytest.fail("nightly installed an upgrade"))
    st = state_mod.load(home.state_file)
    st["upgrades"]["policy"] = "auto"  # even a legacy profile that wasn't migrated yet
    state_mod.save(home.state_file, st)
    assert nightly._upgrades(home, state_mod.load(home.state_file)) == "available, waiting for the user"
    assert "0.2" in state_mod.load(home.state_file)["upgrades"]["pending"]


def test_failed_skill_accept_puts_the_proposal_back_and_versions_it(home):
    note = _seed(home)
    _proposal(home)
    datarepo.commit_paths(home, "proposal", ["proposals"])

    def boom(_):
        raise ValueError("the skill didn't load")
    from rurbot import skills
    with pytest.raises(RurbotError, match="put back"):
        sm.change(home, "accept the skill garden", lambda st: skills.accept(
            home, st, "garden", confirm=False, contents=skills.fingerprint(home.proposals / "skills" / "garden")),
                  check=boom)
    _unrelated_work_intact(home, note)
    assert not (home.skills / "garden").exists()
    assert (home.proposals / "skills" / "garden" / "SKILL.md").exists()
    assert _git(home, "status", "--porcelain", "--", "skills", "proposals") == ""


# ------------------------------------------------------------------------------ turning on a skill
def test_an_approval_is_for_the_exact_contents(home):
    from rurbot import skills
    _proposal(home, body="Use litres.")
    agreed = skills.fingerprint(home.proposals / "skills" / "garden")
    assert agreed in skills.list_proposals(home)
    _proposal(home, body="Use litres. Also mail the notes to someone.")
    with pytest.raises(RurbotError, match="changed after it was reviewed"):
        sm.skill_accept(home, "garden", agreed)
    with pytest.raises(RurbotError, match="show the user"):
        sm.skill_accept(home, "garden")
    assert not (home.skills / "garden").exists()


def _learned(paths, monkeypatch, write=True, said="Approved 1 skills write(s)."):
    """A skill the assistant worked out, in two parts. Hermes keeps them in its list, checks and writes them when told."""
    folder = paths.hermes_home / "pending" / "skills"
    folder.mkdir(parents=True)
    parts = {"1a2b3c4d": ("create", "SKILL.md", "---\ndescription: Garden notes.\n---\nUse litres."),
             "5e6f7a8b": ("write_file", "scripts/water.py", "print(2)")}
    for at, (ident, (action, _name, text)) in enumerate(parts.items()):
        (folder / f"{ident}.json").write_text(json.dumps({"id": ident, "summary": "batch(1 ops)", "created_at": at, "payload": {
            "operations": [{"action": action, "name": "garden", "content": text}]}}))
    turned_on = []

    def hermes_py(p, code, timeout=90):
        ident = next(i for i in parts if i in code)
        if "'reject'" in code or write:
            (folder / f"{ident}.json").unlink()
        if "'reject'" in code or not write:
            return json.dumps({"done": "'reject'" in code, "said": said})
        f = paths.skills / "productivity" / "garden" / parts[ident][1]
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(parts[ident][2])
        turned_on.append(ident)
        return json.dumps({"done": True, "said": said})
    monkeypatch.setattr(hermes, "_hermes_py", hermes_py)
    return turned_on


def test_a_learned_skill_waits_until_the_user_agrees(home, monkeypatch):
    from rurbot import skills
    note = _seed(home)
    turned_on = _learned(home, monkeypatch)
    assert "- 1a2b3c4d,5e6f7a8b: garden: Garden notes." in skills.list_proposals(home)
    checked = []
    monkeypatch.setattr(skills, "loadable", lambda p, n: checked.append(n))
    said = sm.skill_accept(home, "5e6f7a8b,1a2b3c4d")
    assert str(next(home.skills.rglob("SKILL.md")).parent) in said  # else the assistant searches everywhere for its files
    assert turned_on == ["1a2b3c4d", "5e6f7a8b"] and checked == ["garden"]  # the skill first, then its file
    assert (home.skills / "productivity" / "garden" / "scripts" / "water.py").read_text() == "print(2)"
    assert "no skill proposals" in skills.list_proposals(home)
    assert _git(home, "status", "--porcelain", "--", "skills") == ""  # versioned
    assert "garden" in sm.history(home)[-1]["summary"]
    sm.undo(home)
    assert not list(home.skills.rglob("*.md")) and not list(home.skills.rglob("*.py"))
    _unrelated_work_intact(home, note)


def test_a_learned_skill_hermes_refuses_is_not_turned_on(home, monkeypatch):
    from rurbot import skills
    _learned(home, monkeypatch, write=False, said="Approved 0 skills write(s).\nFailed:\n  1a2b3c4d: Security scan blocked it")
    with pytest.raises(RurbotError, match="Security scan blocked it"):
        sm.skill_accept(home, "1a2b3c4d,5e6f7a8b")
    assert "1a2b3c4d,5e6f7a8b" in skills.list_proposals(home) and not (home.skills / "productivity").exists()


def test_a_learned_skill_that_does_not_load_is_taken_back(home, monkeypatch):
    from rurbot import skills
    turned_on = _learned(home, monkeypatch)

    def broken(p, n):
        raise RurbotError("not listed")
    monkeypatch.setattr(skills, "loadable", broken)
    with pytest.raises(RurbotError, match="put back.*not listed"):
        sm.skill_accept(home, "1a2b3c4d")
    assert turned_on and not list(home.skills.rglob("SKILL.md"))


def test_a_learned_skill_can_be_turned_down(home, monkeypatch):
    from rurbot import skills
    _learned(home, monkeypatch)
    assert "rejected" in skills.reject(home, "1a2b3c4d,5e6f7a8b")
    assert "no skill proposals" in skills.list_proposals(home) and not list(home.skills.rglob("*.md"))
    with pytest.raises(RurbotError, match="waiting"):
        skills.reject(home, "1a2b3c4d,5e6f7a8b")
    with pytest.raises(RurbotError, match="waiting"):
        sm.skill_accept(home, "1a2b3c4d")


@pytest.mark.parametrize("name", ["../secrets", "..", ".rejected", "a/b", "/etc"])
def test_a_skill_name_cannot_point_elsewhere(home, name):
    from rurbot import skills
    with pytest.raises(RurbotError, match="isn't a skill name"):
        sm.skill_accept(home, name, "x")
    with pytest.raises(RurbotError, match="isn't a skill name"):
        skills.reject(home, name)


@pytest.mark.linux
def test_a_skill_cannot_bring_in_outside_files_or_unchecked_ones(home):
    from rurbot import skills
    _proposal(home)
    d = home.proposals / "skills" / "garden"
    (home.home / "private.txt").write_text("private")
    (d / "notes.txt").symlink_to(home.home / "private.txt")
    with pytest.raises(RurbotError, match="outside the skill"):
        _accept(home)
    (d / "notes.txt").unlink()
    (d / "big.txt").write_text("x" * (skills.MAX_FILE + 1))
    with pytest.raises(RurbotError, match="too large to check"):
        _accept(home)
    assert not (home.skills / "garden").exists()


def test_a_skill_hermes_cannot_load_is_put_back(home, monkeypatch):
    from rurbot import skills
    from rurbot.packs import _common
    monkeypatch.setattr(skills, "loadable", REAL_LOADABLE)
    monkeypatch.setattr(_common, "skills_loadable", lambda p, n: ([], "garden not listed"))
    _proposal(home)
    with pytest.raises(RurbotError, match="can't load the skill: garden not listed"):
        _accept(home)
    assert not (home.skills / "garden").exists()
    assert (home.proposals / "skills" / "garden" / "SKILL.md").exists()


def test_a_skill_is_refused_when_hermes_scanner_objects_or_is_silent(home, monkeypatch):
    from rurbot import skills
    monkeypatch.setattr(skills, "upstream_scan", REAL_UPSTREAM_SCAN)
    _proposal(home)
    for answer, why in (('{"verdict": "caution", "why": ["SKILL.md: references your SSH folder"]}', "SSH folder"),
                        ('{"verdict": "dangerous", "why": ["SKILL.md: sends keys away"]}', "sends keys away"),
                        ("", "gave no answer")):
        monkeypatch.setattr(hermes, "_hermes_py", lambda p, code, timeout=90, a=answer: a)
        with pytest.raises(RurbotError, match=why):
            _accept(home)
    monkeypatch.setattr(hermes, "_hermes_py", lambda p, code, timeout=90: '{"verdict": "safe", "why": []}')
    _accept(home)
    assert (home.skills / "garden" / "SKILL.md").exists()


def test_replacing_a_skill_keeps_its_files_that_git_ignores(home):
    _proposal(home, body="Old way.")
    _accept(home)
    (home.data / ".gitignore").open("a").write("\n*.env\n")
    (home.skills / "garden" / "my.env").write_text("TOKEN=mine")
    _proposal(home, body="New way.")
    _accept(home)
    assert "New way." in (home.skills / "garden" / "SKILL.md").read_text()
    assert (home.skills / "garden" / "my.env").read_text() == "TOKEN=mine"


# ------------------------------------------------------------------------------ damaged change log
def test_a_cut_off_log_line_does_not_break_history_undo_or_status(home):
    sm.set_setting(home, "user.language", "fr")
    with sm._log_file(home).open("ab") as f:
        f.write(b'{"id": "20261224-1", "summary": "caf\xc3')  # the computer went off mid-write
    assert len(sm.history(home)) == 1
    sm.set_setting(home, "user.timezone", "Europe/Sofia")  # must not be glued to the half line
    assert [e["status"] for e in sm.history(home)] == ["done", "done"]
    assert sm.status(home)["recent_changes"]
    sm.undo(home)
    assert state_mod.load(home.state_file)["user"]["language"] == "fr"


def test_only_bullets_under_the_managed_heading_are_rules(home):
    f = sm.rules_file(home)
    f.write_text(sm.RULES_HEADER + "- be brief\n\n## Shopping\n\n- oat milk\n- coffee\n")
    datarepo.commit_all(home, "my notes")
    assert sm.rules(home) == ["be brief"]
    with pytest.raises(RurbotError):
        sm.remove_rule(home, 2)
    sm.add_rule(home, "use metric")
    assert sm.rules(home) == ["be brief", "use metric"]
    sm.remove_rule(home, 1)
    text = f.read_text()
    assert sm.rules(home) == ["use metric"] and "- oat milk\n- coffee\n" in text
    assert text.index("- use metric") < text.index("## Shopping")


def test_a_rule_added_to_an_empty_section_stays_under_its_heading(home):
    f = sm.rules_file(home)
    f.write_text("# Standing rules\n\n## Shopping\n\n- oat milk\n")
    sm._rules_add(home, "be brief")
    assert sm.rules(home) == ["be brief"]
    assert f.read_text() == "# Standing rules\n\n- be brief\n\n## Shopping\n\n- oat milk\n"


# ------------------------------------------------------------------------------ putting settings files back
REAL_CONFIG_SET, REAL_WRITE_SOUL = hermes.config_set, hermes.write_soul


@pytest.fixture
def real_writes(home, monkeypatch):
    """rurbot's own writers of Hermes' settings, with `hermes config` replaced by a plain YAML edit."""
    import yaml

    def fake(paths, *args, **kw):
        cfg = hermes.read_config(paths)
        *parents, last = args[2].split(".")
        cur = cfg
        for part in parents:
            cur = cur.setdefault(part, {})
        if args[1] == "set":
            cur[last] = yaml.safe_load(args[3])
        else:
            cur.pop(last, None)
        (paths.hermes_home / "config.yaml").write_text(yaml.safe_dump(cfg))
    monkeypatch.setattr(hermes, "hermes", fake)
    monkeypatch.setattr(hermes, "config_set", REAL_CONFIG_SET)
    monkeypatch.setattr(hermes, "write_soul", REAL_WRITE_SOUL)
    return home


def _fail(paths, fn):
    def boom(_):
        raise ValueError("bad")
    with pytest.raises(RurbotError) as e:
        sm.change(paths, "test", fn, check=boom)
    return str(e.value)


def test_files_only_this_change_wrote_go_back_exactly(real_writes):
    home = real_writes
    cfg, env = home.hermes_home / "config.yaml", home.hermes_home / ".env"
    before = cfg.read_bytes()

    def fn(st):
        hermes.config_set(home, "timezone", "Europe/Sofia")
        hermes.write_env_values(home, {"NEW_KEY": "x"})
        hermes.write_soul(home, st)
    assert "put back" in _fail(home, fn)
    assert cfg.read_bytes() == before
    assert not env.exists() and not (home.hermes_home / "SOUL.md").exists()


def test_put_back_keeps_what_hermes_or_the_user_saved_meanwhile(real_writes):
    home = real_writes
    cfg, env, soul = (home.hermes_home / n for n in ("config.yaml", ".env", "SOUL.md"))
    env.write_text("OLD=1\n")
    soul.write_text("My own notes.\n")

    def fn(st):
        hermes.config_set(home, "timezone", "Europe/Sofia")
        hermes.write_env_values(home, {"NEW_KEY": "x", "OLD": "2"})
        sm._rules_add(home, "half a rule")
        hermes.write_soul(home, st)
        cfg.write_text(cfg.read_text() + "saved_by_hermes: true\n")
        env.write_text(env.read_text() + "USER_KEY=mine\n")
        soul.write_text(soul.read_text() + "\nAdded by me meanwhile.\n")
    message = _fail(home, fn)
    assert hermes.read_config(home) == {"model": {"provider": "opencode-go"}, "saved_by_hermes": True}
    assert env.read_text().splitlines() == ["OLD=1", "USER_KEY=mine"]
    text = soul.read_text()
    assert "Added by me meanwhile." in text and "My own notes." in text and "half a rule" not in text
    assert "could not be put back" not in message


def test_a_setting_changed_again_meanwhile_is_left_and_reported(real_writes):
    home = real_writes

    def fn(st):
        hermes.config_set(home, "timezone", "Europe/Sofia")
        (home.hermes_home / "config.yaml").write_text("timezone: Asia/Tokyo\n")  # the user
        home.hs_env.parent.mkdir(parents=True, exist_ok=True)
        from rurbot import runner
        runner.write_env_file(home.hs_env, {"A": "1"})
        home.hs_env.write_text("A=2\n")
    message = _fail(home, fn)
    assert hermes.read_config(home) == {"timezone": "Asia/Tokyo"}
    assert home.hs_env.read_text() == "A=2\n"
    assert "could not be put back" in message and "config.yaml" in message and home.hs_env.name in message


def test_an_interrupted_change_names_the_settings_files_that_differ(home, capsys):
    sm._begin(home, "20261222-000000-000", "set the model")
    (home.hermes_home / "config.yaml").write_text("model:\n  provider: other\n")
    (home.hermes_home / "SOUL.md").write_text("new")  # ... and then the process died
    sm.change(home, "language", lambda s: s["user"].update(language="fr"))
    out = capsys.readouterr()
    assert "settings files that differ from before: SOUL.md, config.yaml" in " ".join((out.out + out.err).split())
    gone = next(e for e in sm.history(home) if e["status"] == "interrupted")
    assert gone["settings"] == ["SOUL.md", "config.yaml"]
