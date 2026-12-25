# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Corrections reach the assistant from files, wiki indexing is verified, rebuild never hides recent
memories. The memory engine is a fake."""

import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

from rurbot import datarepo, doctor, state as state_mod
from rurbot.memory import ops, wiki
from rurbot.paths import Paths
from rurbot.proc import RurbotError

PLUGIN = Path(__file__).resolve().parents[2] / "src" / "rurbot" / "data" / "hermes-plugin" / "__init__.py"


def _plugin():
    spec = importlib.util.spec_from_file_location("rurbot_plugin_test", PLUGIN)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class FakeHS:
    """Enough of Hindsight for wiki sync and rebuild: banks with memories, documents and aliases."""

    def __init__(self):
        self.banks: dict[str, dict] = {}
        self.alias: dict[str, str] = {}  # alias -> bank
        self.processed = True            # async retains land at once unless switched off
        self.fail_retain = False
        self.drop_on_restore = 0
        self.in_the_works = []         # lose this many memories in transfer_restore
        self.queue: list = []            # submitted, not processed yet

    def finish(self):
        """The engine finishes processing what was submitted."""
        for b, it in self.queue:
            self._bank(b)["docs"][it["document_id"]] = it["content"]
        self.queue.clear()

    def _bank(self, b):
        b = self.alias.get(b, b)
        return self.banks.setdefault(b, {"memories": [], "docs": {}})

    # banks + aliases
    def bank_exists(self, b):
        return b in self.banks

    def import_template(self, b, t):
        self._bank(b)
        return {}

    def aliases(self, b):
        return [a for a, t in self.alias.items() if t == b]

    def add_alias(self, b, a, primary=False):
        self.alias[a] = b

    def remove_alias(self, b, a):
        self.alias.pop(a, None)

    def delete_bank(self, b):
        self.banks.pop(b, None)

    def list_banks(self):
        return [{"bank_id": b} for b in self.banks]

    # memories + documents
    def retain(self, b, items, async_=False):
        if self.fail_retain:
            raise RurbotError("memory engine unavailable")
        for it in items:
            if self.processed:
                self._bank(b)["docs"][it["document_id"]] = it["content"]
            else:
                self.queue.append((b, it))
        return {"operation_id": "op"}

    def iter_documents(self, b, page=200, q=None):
        for d in self._bank(b)["docs"]:
            yield {"id": d}

    def delete_documents(self, b, ids, dry_run=False):
        for d in ids:
            self._bank(b)["docs"].pop(d, None)
        return {}

    def iter_memories(self, b, page=500, **f):
        yield from self._bank(b)["memories"]

    def count_memories(self, b):
        return len(self._bank(b)["memories"])

    def mental_models(self, b):
        return []

    def wait_idle(self, b, timeout=120):
        self._bank(b)["memories"] += self.in_the_works
        self.in_the_works = []
        return True

    def transfer_export(self, b, include_history=False):
        return json.dumps(self._bank(b)).encode()

    def transfer_restore(self, via, archive, target):
        data = json.loads(archive)
        if self.drop_on_restore:
            data["memories"] = data["memories"][:-self.drop_on_restore]
        self.banks[target] = data
        return {"result_metadata": {"facts_imported": len(data["memories"])}}


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    paths = Paths(tmp_path / ".rurbot")  # a real, hidden home folder: the bug only shows there
    paths.ensure()
    st = state_mod.load(paths.state_file)
    st["user"]["name"] = "Test"
    state_mod.save(paths.state_file, st)
    datarepo.init(paths, "Test")
    return paths


def test_wiki_resends_indexed_pages_absent_from_replacement_bank(home):
    st = state_mod.load(home.state_file)
    assert wiki.sync(home, st, FakeHS())["indexed"] > 0
    replacement = FakeHS()
    result = wiki.sync(home, st, replacement)
    assert result["updated"] == result["indexed"] > 0
    assert list(replacement.iter_documents(st["memory"]["bank"]))


def _st(paths):
    return state_mod.load(paths.state_file)


def _page(paths, rel, text):
    f = paths.wiki / rel
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(text, encoding="utf-8")
    return f


# ------------------------------------------------------------------------------ wiki indexing
def test_wiki_pages_are_found_under_the_hidden_home(home):
    _page(home, "projects/book.md", "Next action: chapter 3")
    (home.wiki / ".drafts").mkdir()
    _page(home, ".drafts/secret.md", "hidden inside the wiki: skipped")
    found = wiki.pages(home)
    assert "projects/book.md" in found and "me/identity.md" in found
    assert not any(r.startswith(".drafts") for r in found)


def test_sync_marks_a_page_done_only_once_memory_holds_it(home):
    hs = FakeHS()
    _page(home, "projects/book.md", "Next action: chapter 3")
    hs.processed = False  # submitted, not yet processed
    res = wiki.sync(home, _st(home), hs)
    assert res["pending"] >= 1 and res["indexed"] == 0
    hs.processed = True
    hs.finish()
    res = wiki.sync(home, _st(home), hs)  # pending pages are confirmed once memory holds them
    assert res["pending"] == 0 and "wiki:projects/book.md" in hs._bank("rurbot")["docs"]


def test_sync_failure_keeps_pages_pending(home):
    hs = FakeHS()
    hs.fail_retain = True
    _page(home, "projects/book.md", "x")
    res = wiki.sync(home, _st(home), hs)
    assert res["indexed"] == 0 and res["errors"]
    hs.fail_retain = False
    assert wiki.sync(home, _st(home), hs)["pending"] == 0


def test_an_empty_scan_never_deletes(home, monkeypatch):
    hs = FakeHS()
    _page(home, "projects/book.md", "x")
    wiki.sync(home, _st(home), hs)
    assert "wiki:projects/book.md" in hs._bank("rurbot")["docs"]
    monkeypatch.setattr(wiki, "pages", lambda p: {})  # unreadable or missing folder looks empty
    res = wiki.sync(home, _st(home), hs)
    assert res["removed"] == 0 and "wiki:projects/book.md" in hs._bank("rurbot")["docs"]


def test_a_deleted_page_is_removed_from_memory(home):
    hs = FakeHS()
    f = _page(home, "projects/book.md", "x")
    wiki.sync(home, _st(home), hs)
    f.unlink()
    assert wiki.sync(home, _st(home), hs)["removed"] == 1
    assert "wiki:projects/book.md" not in hs._bank("rurbot")["docs"]


def test_a_new_memory_generation_gets_every_page_again(home):
    hs = FakeHS()
    _page(home, "projects/book.md", "x")
    wiki.sync(home, _st(home), hs)
    st = _st(home)
    st["memory"]["generation"] += 1  # rebuilt into a new bank
    state_mod.save(home.state_file, st)
    hs.alias["rurbot"] = "rurbot-g2"
    wiki.sync(home, _st(home), hs)
    assert "wiki:projects/book.md" in hs._bank("rurbot-g2")["docs"]


# ------------------------------------------------------------------------------ files, not memory
def test_the_users_pages_reach_the_assistant_without_memory(home, monkeypatch):
    monkeypatch.setenv("RURBOT_HOME", str(home.home))
    _page(home, "me/preferences.md", "---\ntype: preferences\n---\n# Preferences\n\n- Call me Tess, not Test.\n")
    text = _plugin().canon_section()
    assert "Call me Tess, not Test." in text and "**Test**" in text
    assert "type: preferences" not in text  # front matter isn't prompt material
    assert len(text) <= 4000


def test_prompt_reads_current_rules_and_redacts_personal_pages(home, monkeypatch):
    monkeypatch.setenv("RURBOT_HOME", str(home.home))
    secret = "sk-proj-" + "x" * 32
    _page(home, "me/preferences.md", "- a note: " + secret)
    page = _page(home, "me/rules.md", "# Standing rules\n- old rule\n")
    plugin = _plugin()
    assert "old rule" in plugin.canon_section()
    page.write_text("# Standing rules\n- confirm before sending\n## groceries\n- oat milk\n")
    text = plugin.canon_section()
    assert "confirm before sending" in text and "old rule" not in text and "oat milk" not in text
    assert secret not in text and "REDACTED" in text


def test_installed_guard_uses_shared_parser_without_rurbot_on_path(home, monkeypatch):
    import sys
    from rurbot import selfmanage
    monkeypatch.setenv("RURBOT_HOME", str(home.home))
    (home.hermes_home / "config.yaml").write_text("plugins: {enabled: [rurbot]}\n")
    _page(home, "me/rules.md", "# Standing rules\n- confirm first\n## shopping\n- oat milk\n")
    selfmanage.install_guard(home)
    code = "import runpy,sys; print(runpy.run_path(sys.argv[1])['canon_section']())"
    plugin = home.hermes_home / "plugins/rurbot/__init__.py"
    out = subprocess.check_output([sys.executable, "-I", "-S", "-c", code, str(plugin)], text=True)
    assert "confirm first" in out and "oat milk" not in out


def test_long_pages_are_cut_with_a_pointer(home, monkeypatch):
    monkeypatch.setenv("RURBOT_HOME", str(home.home))
    _page(home, "me/preferences.md", "# Preferences\n\n" + "- a long preference line\n" * 400)
    text = _plugin().canon_section()
    assert len(text) <= 4000 and "wiki/me/preferences.md" in text


# ------------------------------------------------------------------------------ git keeps the user's text
def _git(paths, *a):
    return subprocess.run(["git", "-C", str(paths.data), *a], capture_output=True, text=True, check=True).stdout


def test_a_page_is_versioned_right_before_the_assistant_edits_it(home, monkeypatch):
    monkeypatch.setenv("RURBOT_HOME", str(home.home))
    f = _page(home, "projects/book.md", "my own draft, never committed\n")
    assert _plugin().guard("write_file", {"path": str(f), "content": "the assistant's version"}) is None
    assert "my own draft" in _git(home, "show", "HEAD:wiki/projects/book.md")
    assert _git(home, "status", "--porcelain", "--", "wiki/projects/book.md") == ""


def test_versioning_before_an_edit_keeps_other_work_out(home, monkeypatch):
    monkeypatch.setenv("RURBOT_HOME", str(home.home))
    f = _page(home, "projects/book.md", "draft\n")
    other = _page(home, "projects/other.md", "unrelated, staged\n")
    _git(home, "add", "--", "wiki/projects/other.md")
    _plugin().guard("patch", {"path": str(f), "old_string": "draft", "new_string": "x"})
    assert "wiki/projects/other.md" in _git(home, "diff", "--cached", "--name-only")
    assert other.read_text() == "unrelated, staged\n"


# ------------------------------------------------------------------------------ rebuild
def _live(home, hs, texts=("fact one", "fact two")):
    st = _st(home)
    gen = state_mod.bank_generation_id(st)
    hs._bank(gen)["memories"] = [{"id": str(i), "text": t, "fact_type": "world"} for i, t in enumerate(texts)]
    hs.alias[st["memory"]["bank"]] = gen
    return gen


def test_default_rebuild_keeps_memories_learned_after_the_last_snapshot(home):
    hs = FakeHS()
    gen = _live(home, hs)
    ops.snapshot(home, _st(home), hs)
    hs._bank(gen)["memories"].append({"id": "9", "text": "learned today", "fact_type": "world"})
    res = ops.rebuild(home, _st(home), hs)
    texts = {m["text"] for m in hs.iter_memories(res["bank"])}
    assert "learned today" in texts
    assert hs.alias["rurbot"] == res["bank"] and _st(home)["memory"]["generation"] == 2


def test_a_snapshot_waits_for_conversations_still_being_processed(home):
    """The facts of the last conversation arrived between the snapshot and the check, and the rebuild refused."""
    hs = FakeHS()
    _live(home, hs)
    hs.in_the_works = [{"id": "9", "text": "from the last conversation", "fact_type": "world"}]
    assert b"from the last conversation" in ops.snapshot(home, _st(home), hs).read_bytes()


def test_rebuild_that_loses_memories_switches_nothing_and_deletes_nothing(home):
    hs = FakeHS()
    gen = _live(home, hs)
    hs.drop_on_restore = 1
    with pytest.raises(RurbotError, match="verification"):
        ops.rebuild(home, _st(home), hs, prune_old=True)
    assert hs.alias["rurbot"] == gen and hs.bank_exists(gen) and _st(home)["memory"]["generation"] == 1


def test_restoring_an_older_point_needs_an_explicit_choice(home):
    hs = FakeHS()
    _live(home, hs)
    old = ops.snapshot(home, _st(home), hs)
    with pytest.raises(RurbotError, match="older"):
        ops.rebuild(home, _st(home), hs, archive=old)
    res = ops.rebuild(home, _st(home), hs, archive=old, older_point=True)
    assert res["bank"].endswith("-g2")


def test_rebuild_without_a_live_bank_or_a_chosen_snapshot_refuses(home):
    hs = FakeHS()
    with pytest.raises(RurbotError, match="choose"):
        ops.rebuild(home, _st(home), hs)


def test_two_snapshots_in_the_same_second_both_survive(home):
    hs = FakeHS()
    _live(home, hs)
    a = ops.snapshot(home, _st(home), hs)
    b = ops.snapshot(home, _st(home), hs)
    assert a != b and a.exists() and b.exists()
    assert ops.list_snapshots(home)[-1] == b


def test_repair_reconnects_the_alias_after_an_interrupted_switch(home):
    hs = FakeHS()
    _live(home, hs)
    hs._bank("rurbot-g2")["memories"] = [{"id": "1", "text": "x"}]
    hs.alias.pop("rurbot")  # interrupted between removing the old alias and adding the new one
    st = _st(home)
    st["memory"]["generation"] = 2  # state was saved, alias wasn't
    state_mod.save(home.state_file, st)
    msg = ops.repair(home, _st(home), hs)
    assert hs.alias["rurbot"] == "rurbot-g2" and "rurbot-g2" in msg


def test_repair_follows_the_alias_when_the_state_save_was_lost(home):
    hs = FakeHS()
    _live(home, hs)
    hs._bank("rurbot-g2")["memories"] = [{"id": "1", "text": "x"}]
    hs.alias["rurbot"] = "rurbot-g2"  # alias moved, generation in rurbot.toml still says 1
    ops.repair(home, _st(home), hs)
    assert _st(home)["memory"]["generation"] == 2


def test_memory_repair_command_exists():
    from rurbot import cli
    assert cli.build_parser().parse_args(["memory", "repair"]).memory_cmd == "repair"


# ------------------------------------------------------------------------------ the user's records outrank inference
def test_memory_policy_no_longer_prefers_the_latest_remark():
    t = ops.template(None)
    for key in ("observations_mission", "reflect_mission"):
        text = t["bank"][key]
        assert "most recent statement" not in text
        assert "wiki" in text and "ask" in text


def test_braces_in_the_users_identity_page_never_replace_it(home):
    mine = "---\ntype: identity\n---\n# Me\n\nMy Jinja notes use {{ name }}. Born in Ruse.\n"
    page = _page(home, "me/identity.md", mine)
    datarepo.init(home, "Test")  # install and repair
    assert page.read_text() == mine
    datarepo.update_identity(home, "Tess", [])  # rename
    text = page.read_text()
    assert "My Jinja notes use {{ name }}. Born in Ruse." in text and "**Tess**" in text


def test_pages_that_do_not_fit_are_named_to_the_assistant(home, monkeypatch):
    monkeypatch.setenv("RURBOT_HOME", str(home.home))
    _page(home, "me/preferences.md", "# Preferences\n\n" + "- a long preference line\n" * 400 + "- never email Bob\n")
    _page(home, "me/decisions.md", "# Decisions\n\n- we chose Postgres\n")
    text = _plugin().canon_section()
    note = text[:text.index("\n### ")]  # said before the pages, so no later cap can drop it
    assert "wiki/me/preferences.md (cut)" in note and "wiki/me/decisions.md (not shown)" in note
    assert "read" in note.lower() and "rules" in note
    assert len(text) <= 4000


def test_pages_that_fit_carry_no_warning(home, monkeypatch):
    monkeypatch.setenv("RURBOT_HOME", str(home.home))
    _page(home, "me/decisions.md", "# Decisions\n\n- we chose Postgres\n")
    text = _plugin().canon_section()
    assert "we chose Postgres" in text and "(not shown)" not in text and "(cut)" not in text


def test_a_page_that_is_not_utf8_does_not_break_the_prompt(home, monkeypatch):
    monkeypatch.setenv("RURBOT_HOME", str(home.home))
    (home.wiki / "me" / "preferences.md").write_bytes(b"caf\xe9\n")
    _page(home, "me/decisions.md", "- we chose Postgres\n")
    text = _plugin().canon_section()
    assert "we chose Postgres" in text and "wiki/me/preferences.md (not readable as UTF-8 text)" in text


def test_one_unreadable_page_does_not_stop_the_others_and_is_never_deleted(home):
    hs = FakeHS()
    bad = _page(home, "me/preferences.md", "fine for now")
    wiki.sync(home, _st(home), hs)
    bad.write_bytes(b"caf\xe9\n")
    _page(home, "projects/book.md", "Next action: chapter 3")
    res = wiki.sync(home, _st(home), hs)
    docs = hs._bank("rurbot")["docs"]
    assert "wiki:projects/book.md" in docs and "wiki:me/preferences.md" in docs and res["removed"] == 0
    assert any("me/preferences.md" in e for e in res["errors"])
    assert wiki.unreadable(home) == ["me/preferences.md"]


def test_doctor_names_an_unreadable_page(home):
    (home.wiki / "me" / "preferences.md").write_bytes(b"caf\xe9\n")
    check = next(c for c in doctor.checks(home, _st(home)) if c.name == "wiki pages")
    assert check.status == "warn" and "me/preferences.md" in check.detail
