# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Backups and restore with restic and the databases faked: honest status, what goes in, checks before a restore,
the user's own backup times, and keeping data across a reinstall."""
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import threading
import zipfile
from datetime import datetime, timedelta, timezone

import pytest

from rurbot import backup, restore, schedule, selfmanage as sm, state as state_mod
from rurbot.paths import Paths
from rurbot.proc import RurbotError


@pytest.fixture
def home(tmp_path, monkeypatch):
    from rurbot import datarepo
    monkeypatch.setenv("HOME", str(tmp_path))
    paths = Paths(tmp_path / ".rurbot")
    monkeypatch.setenv("RURBOT_HOME", str(paths.home))
    paths.hermes_home.mkdir(parents=True)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    datarepo.init(paths)
    st = state_mod.load(paths.state_file)
    st["backup"].update(repo=str(tmp_path / "drive" / "bk"), enabled=True)
    state_mod.save(paths.state_file, st)
    monkeypatch.setattr(backup, "counts", lambda p, st, db: {"memories": 4, "chat_messages": 2, "wiki_pages": 3})
    return paths


def _chat_db(paths, n=2):
    c = sqlite3.connect(paths.hermes_home / "state.db")
    c.execute("create table sessions (id text)")
    c.execute("create table messages (id integer, session_id text, content text)")
    for i in range(n):
        c.execute("insert into sessions values (?)", (f"s{i}",))
        c.execute("insert into messages values (?, ?, ?)", (i, f"s{i}", f"hello {i}"))
    c.commit()
    c.execute("pragma journal_mode=wal")
    c.close()


class FakeRestic:
    """Records the calls; `backup` also keeps a copy of the staging folder, as the real backup would hold it."""

    def __init__(self, paths):
        self.calls, self.fail, self.paths, self.kept = [], False, paths, None

    def __call__(self, paths, st, *args, check=True):
        self.calls.append(args)
        if args[0] == "backup":
            if self.fail:
                raise RurbotError("restic: repository is locked")
            self.kept = {f.name: f.read_bytes() for f in backup.staging(paths).iterdir()}
            return type("R", (), {"stdout": json.dumps({"message_type": "summary", "snapshot_id": "abcdef1234"}),
                                  "returncode": 0})()
        return type("R", (), {"stdout": "", "returncode": 0})()


def _drive(paths):
    st = state_mod.load(paths.state_file)
    d = backup.Path(st["backup"]["repo"])
    d.mkdir(parents=True)
    (d / "config").write_text("x")
    return st


@pytest.fixture
def dump_ok(monkeypatch):
    monkeypatch.setattr(backup, "dump_memory", lambda p, st, dest: dest.write_bytes(b"PGDMP fake"))


# ------------------------------------------------------------------ making a backup
def test_complete_backup_holds_both_database_copies(home, monkeypatch, dump_ok):
    st = _drive(home)
    _chat_db(home)
    fake = FakeRestic(home)
    monkeypatch.setattr(backup, "_restic", fake)
    assert backup.run_backup(home, st, "asked") == "abcdef1234"
    assert set(fake.kept) == {backup.DUMP, backup.CHATS, backup.ABOUT}
    about = json.loads(fake.kept[backup.ABOUT])
    assert about["format"] == backup.FORMAT and not about["problems"] and about["counts"]["memories"] == 4
    args = fake.calls[0]
    assert ("--tag", "complete") == args[4:6] and "asked" in args and args[-1] == str(home.home)
    assert any("newest-complete" in c and "--add" in c for c in fake.calls)
    forget = [c for c in fake.calls if c[0] == "forget"][0]
    assert "--keep-tag" in forget and "newest-complete" in forget
    saved = state_mod.load(home.state_file)["backup"]
    assert saved["last_kind"] == "complete" and saved["last_complete"] and not saved["last_error"]
    assert not backup.staging(home).exists()  # the copies live in the backup only


def test_backup_does_not_require_memory_added_after_the_dump(home, monkeypatch):
    st = _drive(home)
    fake = FakeRestic(home)
    live = {"memories": 1}

    def dump(p, st, dest):
        dest.write_bytes(b"PGDMP one record")
        live["memories"] += 1
    monkeypatch.setattr(backup, "counts", lambda *_: live.copy())
    monkeypatch.setattr(backup, "dump_memory", dump)
    monkeypatch.setattr(backup, "_restic", fake)
    backup.run_backup(home, st)
    assert json.loads(fake.kept[backup.ABOUT])["counts"]["memories"] == 1


def test_init_remembers_absolute_location(home, tmp_path, monkeypatch):
    st = _drive(home)
    home.ensure()
    monkeypatch.chdir(tmp_path)
    st["backup"]["repo"] = "drive/bk"
    monkeypatch.setattr(backup, "_restic", FakeRestic(home))
    backup.init(home, st)
    assert st["backup"]["repo"] == str(tmp_path / "drive/bk")


def test_two_backups_at_once_take_turns(home, monkeypatch):
    """A nightly and a "back up now" share the staging folder: the second waits, neither loses its copies."""
    _drive(home)
    _chat_db(home)
    inside, release, uploads, dumps = threading.Event(), threading.Event(), [], []

    def dump(p, st, dest):
        dumps.append(1)
        dest.write_bytes(b"PGDMP fake")
    monkeypatch.setattr(backup, "dump_memory", dump)

    class Slow(FakeRestic):
        def __call__(self, paths, st, *args, check=True):
            if args[0] == "backup":
                inside.set()
                release.wait(10)
                uploads.append({f.name for f in backup.staging(paths).iterdir()})
            return super().__call__(paths, st, *args, check=check)
    monkeypatch.setattr(backup, "_restic", Slow(home))
    errors = []

    def go():
        try:
            backup.run_backup(home, state_mod.load(home.state_file))
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)
    first, second = threading.Thread(target=go), threading.Thread(target=go)
    first.start()
    assert inside.wait(10)
    second.start()
    second.join(1)  # long enough to clear the staging folder, if nothing made it wait
    started_while_first_uploads = len(dumps) - 1
    release.set()
    first.join(20)
    second.join(20)
    assert started_while_first_uploads == 0  # the second didn't touch the staging folder
    assert not errors and uploads == [{backup.DUMP, backup.CHATS, backup.ABOUT}] * 2


def test_a_copy_that_vanished_is_never_tagged_complete(home, monkeypatch, dump_ok):
    st = _drive(home)
    _chat_db(home)

    def vanish(p, st, dest):
        dest.write_bytes(b"PGDMP")
        dest.unlink()
        (backup.staging(p) / backup.CHATS).unlink()
    monkeypatch.setattr(backup, "dump_memory", vanish)
    fake = FakeRestic(home)
    monkeypatch.setattr(backup, "_restic", fake)
    backup.run_backup(home, st)
    assert ("--tag", "partial") == fake.calls[0][4:6]
    problems = " | ".join(json.loads(fake.kept[backup.ABOUT])["problems"])
    assert "memory database not copied" in problems and "chat database not copied" in problems


def test_a_failed_dump_leaves_no_half_file_in_the_backup(home, monkeypatch):
    st = _drive(home)

    def half(p, st, dest):
        dest.write_bytes(b"PGDMP half")
        raise RurbotError("pg_dump was stopped")
    monkeypatch.setattr(backup, "dump_memory", half)
    fake = FakeRestic(home)
    monkeypatch.setattr(backup, "_restic", fake)
    backup.run_backup(home, st)
    assert backup.DUMP not in fake.kept


def test_memory_down_makes_a_labelled_partial_backup(home, monkeypatch):
    st = _drive(home)

    def down(p, st, dest):
        raise RurbotError("the memory server didn't start")
    monkeypatch.setattr(backup, "dump_memory", down)
    fake = FakeRestic(home)
    monkeypatch.setattr(backup, "_restic", fake)
    backup.run_backup(home, st)
    about = json.loads(fake.kept[backup.ABOUT])
    assert any("memory database not copied" in p for p in about["problems"])
    assert ("--tag", "partial") == fake.calls[0][4:6]
    assert not any("--add" in c for c in fake.calls)  # a partial backup never becomes the kept complete one
    saved = state_mod.load(home.state_file)["backup"]
    assert saved["last_kind"] == "partial" and "last_complete" not in saved


def test_unfinished_recovery_is_never_a_complete_backup(home, monkeypatch, dump_ok):
    st = _drive(home)
    st["memory"]["recovery_needed"] = "a restore did not finish"
    fake = FakeRestic(home)
    monkeypatch.setattr(backup, "_restic", fake)
    backup.run_backup(home, st)
    assert ("--tag", "partial") == fake.calls[0][4:6]


def test_backup_leaves_out_programs_and_live_databases_but_keeps_keys(home, monkeypatch, dump_ok):
    st = _drive(home)
    fake = FakeRestic(home)
    monkeypatch.setattr(backup, "_restic", fake)
    backup.run_backup(home, st)
    excluded = [a for i, a in enumerate(fake.calls[0]) if i and fake.calls[0][i - 1] == "--exclude"]
    for skip in ("hermes/hermes-agent", "hindsight/venv", "hindsight/pgdata", "hermes/state.db"):
        assert str(home.home / skip) in excluded
    assert "*.lock" in excluded
    for kept in ("hermes/.env", "hermes/auth.json", "secrets", "hindsight/chatgpt", "hindsight/hindsight.env"):
        assert not any(kept == s or kept.startswith(s + "/") for s in backup.SKIP)


def test_backup_keeps_the_browsers_sign_ins_but_not_its_caches_and_locks():
    """A copied SingletonLock names the old computer: after a restore the browser would refuse to start."""
    from fnmatch import fnmatch
    left_out = lambda p: any(fnmatch(p, s) or fnmatch(p, s + "/*") for s in backup.SKIP)  # noqa: E731
    for kept in ("Default/Cookies", "Default/Login Data", "Default/Preferences", "Default/IndexedDB/x", "Local State"):
        assert not left_out("browser/" + kept), kept
    for skip in ("SingletonLock", "SingletonSocket", "DevToolsActivePort", "lockfile", "Default/Cache/Cache_Data/x",
                 "Default/Code Cache/x", "Default/GPUCache/x", "Default/Service Worker/CacheStorage/x",
                 "component_crx_cache/x", "hermes-chromium.log"):
        assert left_out("browser/" + skip), skip


def test_backup_leaves_out_what_can_be_downloaded_again(home, monkeypatch, dump_ok):
    fake = FakeRestic(home)
    monkeypatch.setattr(backup, "_restic", fake)
    backup.run_backup(home, _drive(home))
    for folder in ("desktop", "packs/*/*.log", "packs/*/models", "packs/*/npm", "desktop-data/*Cache*"):
        assert str(home.home / folder) in fake.calls[0]


def test_a_file_in_use_makes_a_labelled_partial_backup(home, monkeypatch, dump_ok):
    """Windows doesn't let a file be read that another program keeps for itself."""
    st, busy = _drive(home), str(home.home / "data" / "open [1].md")
    left_out = busy.replace("[", "?")  # restic takes what it leaves out for a pattern

    class Busy(FakeRestic):
        def __call__(self, paths, st, *args, check=True):
            cp = super().__call__(paths, st, *args, check=check)
            if args[0] == "backup" and left_out not in args:
                cp.returncode = 3
                cp.stderr = json.dumps({"message_type": "error", "error": {"message": "in use"}, "during": "archival",
                                        "item": busy})
            return cp
    fake = Busy(home)
    monkeypatch.setattr(backup, "_restic", fake)
    backup.run_backup(home, st)
    assert [c[0] for c in fake.calls][:3] == ["backup", "forget", "backup"] and fake.calls[1][1] == "abcdef1234"
    said = json.loads(fake.kept[backup.ABOUT])["problems"][0]
    assert "partial" in fake.calls[2] and "open [1].md" in said and "not allowed to be read" in said
    saved = state_mod.load(home.state_file)["backup"]
    assert saved["last_kind"] == "partial" and "open [1].md" in saved["last_omissions"][0]


def test_missing_drive_fails_and_is_recorded(home, monkeypatch, dump_ok):
    st = state_mod.load(home.state_file)
    monkeypatch.setattr(backup, "_restic", FakeRestic(home))
    with pytest.raises(RurbotError, match="drive connected"):
        backup.run_backup(home, st)
    saved = state_mod.load(home.state_file)["backup"]
    assert saved["last_attempt"] and "drive" in saved["last_error"] and not saved.get("last_success")


def test_failed_backup_keeps_last_success(home, monkeypatch, dump_ok):
    st = _drive(home)
    fake = FakeRestic(home)
    monkeypatch.setattr(backup, "_restic", fake)
    backup.run_backup(home, st)
    first = state_mod.load(home.state_file)["backup"]["last_success"]
    fake.fail = True
    with pytest.raises(RurbotError):
        backup.run_backup(home, state_mod.load(home.state_file))
    saved = state_mod.load(home.state_file)["backup"]
    assert saved["last_success"] == first and "locked" in saved["last_error"]


def test_hermes_db_copy_is_consistent_and_counted(home):
    _chat_db(home, 3)
    info = backup.copy_hermes_db(home, home.home / "copy.db")
    assert info["copied"] and info["sessions"] == 3 and info["messages"] == 3
    assert sqlite3.connect(home.home / "copy.db").execute("select count(*) from messages").fetchone()[0] == 3


def test_init_refuses_an_unplugged_drive(home, monkeypatch):
    st = state_mod.load(home.state_file)
    st["backup"]["repo"] = str(home.home.parent / "media" / "usb" / "rurbot")
    monkeypatch.setattr(backup, "_restic", FakeRestic(home))
    with pytest.raises(RurbotError, match="drive connected"):
        backup.init(home, st)
    assert not (home.home.parent / "media").exists()


def test_repair_does_not_create_new_repository_on_missing_drive(home, monkeypatch):
    home.ensure()
    st = _drive(home)
    st["backup"]["last_success"] = "2026-12-20"
    state_mod.save(home.state_file, st)
    d = backup.Path(st["backup"]["repo"])
    shutil.rmtree(d)
    monkeypatch.setattr(backup, "_restic", FakeRestic(home))
    with pytest.raises(RurbotError, match="drive connected"):
        backup.init(home, st)
    assert not d.exists()


def test_recovery_key_file_names_the_right_command(home):
    st = state_mod.load(home.state_file)
    home.secrets.mkdir(parents=True, exist_ok=True)
    backup.write_password(home, "k3y")
    text = backup._write_recovery(home, st).read_text()
    assert "rurbot restore --from" in text and "k3y" in text


def test_restoring_the_first_backup_is_not_a_failed_install(home, monkeypatch):
    """The first backup can't know that it succeeded. Restore runs the install, which must not fail over that."""
    from rurbot import doctor
    st = state_mod.load(home.state_file)
    st["backup"]["enabled"] = True
    _drive(home)
    monkeypatch.setenv("RURBOT_RESTORING", "1")
    assert next(c for c in doctor.checks(home, st) if c.name == "backup").status == "warn"


def test_doctor_backup_status_is_honest(home):
    from rurbot import doctor
    st = state_mod.load(home.state_file)

    def status(st):
        return next(c for c in doctor.checks(home, st) if c.name == "backup")
    st["backup"]["enabled"] = False
    assert "UNPROTECTED" in status(st).detail
    st["backup"]["enabled"] = True
    assert status(st).status == "fail" and "drive" in status(st).detail
    _drive(home)
    assert status(st).status == "fail" and "no backup has succeeded" in status(st).detail
    st["backup"].update(last_success=(datetime.now(timezone.utc) - timedelta(days=5)).isoformat(),
                        last_kind="partial", last_omissions=["memory database not copied"], key_saved=True)
    c = status(st)
    assert c.status == "warn" and "5 days old" in c.detail and "partial" in c.detail
    assert "own disk" in c.detail  # the test folder is on the same disk as the home


def test_untested_destination_is_labelled():
    assert backup.tested_kind("/media/usb/rurbot") == "" and "untested" in backup.tested_kind("sftp:me@nas:/bk")
    assert "untested" in backup.tested_kind("s3:s3.amazonaws.com/bucket")


# ------------------------------------------------------------------ backups the user asks for
def test_backup_time_is_validated():
    st = {"backup": {}}
    sm._set_backup_time(st, "7:05")
    assert st["backup"]["time"] == "07:05"
    for bad in ("25:00", "noon", "12:60"):
        with pytest.raises(RurbotError, match="HH:MM"):
            sm._set_backup_time(st, bad)


def test_daily_job_follows_backup_time(home):
    assert (schedule.job_spec(home).hour, schedule.job_spec(home).minute) == (3, 30)
    st = state_mod.load(home.state_file)
    st["backup"]["time"] = "22:30"
    state_mod.save(home.state_file, st)
    assert (schedule.job_spec(home).hour, schedule.job_spec(home).minute) == (22, 30)


def test_backup_now_needs_a_location(home, capsys):
    from rurbot import cli
    st = state_mod.load(home.state_file)
    st["backup"]["enabled"] = False
    state_mod.save(home.state_file, st)
    assert cli.main(["backup", "now"]) == 1  # main reports errors instead of raising
    out = capsys.readouterr()
    assert "aren't set up" in out.err + out.out


def test_the_assistant_may_back_up_without_asking():
    import importlib.util
    from pathlib import Path
    import rurbot
    f = Path(rurbot.__file__).parent / "data" / "hermes-plugin" / "__init__.py"
    spec = importlib.util.spec_from_file_location("plug", f)
    plug = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(plug)
    assert plug.guard("rurbot", {"args": ["backup", "now"]}) is None
    assert plug.guard("rurbot", {"args": ["self", "set", "backup.time", "22:30"]}) is None


# ------------------------------------------------------------------ restore: everything is checked first
def _staged(tmp_path, home, monkeypatch, about=None, dump=b"PGDMP fake", chats=True):
    """A backup's files as restic would unpack them: <staged>/home/tess/.rurbot/..."""
    old = tmp_path / "staged" / "home" / "tess" / ".rurbot"
    (old / "data" / "wiki" / "me").mkdir(parents=True)
    (old / "data" / "wiki" / "me" / "preferences.md").write_text("- Call me Tess\n")
    shutil.copy2(home.state_file, old / "rurbot.toml")
    now = old / "state" / "now"
    now.mkdir(parents=True)
    (now / backup.DUMP).write_bytes(dump)
    if chats:
        c = sqlite3.connect(now / backup.CHATS)
        c.execute("create table messages (id integer)")
        c.commit()
        c.close()
    (now / backup.ABOUT).write_text(json.dumps(about or {"format": backup.FORMAT, "created": "2026-12-23T10:00",
                                                         "problems": [], "counts": {"memories": 4}}))
    checker, code = tmp_path / "pg_restore.cmd", 0 if dump.startswith(b"PGDMP") else 1
    checker.write_text(f"@exit /b {code}\n" if os.name == "nt" else f"#!/bin/sh\nexit {code}\n")
    checker.chmod(0o755)
    monkeypatch.setattr(backup, "pg_bin", lambda tool: str(checker))
    return tmp_path / "staged"


def test_unsupported_format_refused_even_for_partial(tmp_path, home, monkeypatch):
    staged = _staged(tmp_path, home, monkeypatch, about={"format": "rurbot-backup-99"})
    with pytest.raises(RurbotError, match="format"):
        restore._check(staged, partial=True)


def test_restore_check_accepts_a_good_backup(tmp_path, home, monkeypatch):
    old, now_dir, about = restore._check(_staged(tmp_path, home, monkeypatch))
    assert old.name == ".rurbot" and now_dir.name == "now" and about["counts"]["memories"] == 4


@pytest.mark.parametrize("kind,match", [("partial", "incomplete"), ("dump", "memory copy .* damaged"),
                                        ("chats", "chat copy .* damaged")])
def test_restore_check_refuses_bad_backups(tmp_path, home, monkeypatch, kind, match):
    about = {"format": backup.FORMAT, "created": "x", "problems": ["memory database not copied"]} \
        if kind == "partial" else None
    staged = _staged(tmp_path, home, monkeypatch, about=about, dump=b"broken" if kind == "dump" else b"PGDMP fake")
    if kind == "chats":
        f = next(staged.rglob(backup.CHATS))
        f.write_bytes(b"not a database at all" * 50)
    with pytest.raises((RurbotError, sqlite3.DatabaseError), match=match if kind != "chats" else None):
        restore._check(staged)


def test_old_format_backup_gets_a_clear_message(tmp_path):
    old = tmp_path / "staged" / "home" / "tess" / ".rurbot"
    (old / "state" / "backup").mkdir(parents=True)
    (old / "state" / "backup" / "backup-manifest.json").write_text("{}")
    with pytest.raises(RurbotError, match="earlier rurbot"):
        restore._check(tmp_path / "staged")


def test_restore_refuses_without_changing_anything_on_a_wrong_key(home, monkeypatch):
    marker = home.wiki / "me" / "preferences.md"
    before = marker.read_text()

    def wrong_key(*a, **kw):
        raise RurbotError("that key doesn't open the backups at /x; check it and try again")
    monkeypatch.setattr(backup, "extract", wrong_key)
    monkeypatch.setattr(restore, "_hermes_running", lambda p: False)
    with pytest.raises(RurbotError, match="key doesn't open"):
        restore.restore(home, "/x", "bad key")
    assert marker.read_text() == before and not list(home.home.glob("before-restore-*"))
    assert not (home.home / "restore").exists()


def test_restore_that_fails_after_moving_files_is_flagged(tmp_path, home, monkeypatch):
    src = _staged(tmp_path, home, monkeypatch)
    monkeypatch.setattr(backup, "extract", lambda p, st, target, *a, **k: shutil.copytree(src, target,
                                                                                            dirs_exist_ok=True))
    monkeypatch.setattr(restore, "_hermes_running", lambda p: False)

    def boom(*a, **k):
        raise RurbotError("memory engine down")
    monkeypatch.setattr(restore, "_put_in_place", boom)
    monkeypatch.setattr(restore, "_load_memory", lambda *a: None)
    with pytest.raises(RurbotError, match="engine down"):
        restore.restore(home, "/media/usb/bk", "key")
    note = state_mod.load(home.state_file)["memory"]["recovery_needed"]
    assert "rurbot restore --from /media/usb/bk" in note and "before-restore-" in note
    assert list(home.home.glob("before-restore-*"))  # this install's files were kept, not deleted


def test_restore_keeps_program_folders_and_moves_replaced_files_aside(tmp_path):
    src, dest, aside = tmp_path / "src", tmp_path / "dest", tmp_path / "aside"
    (src / "sessions").mkdir(parents=True)
    (src / "sessions" / "a.jsonl").write_text("old chat")
    (src / ".env").write_text("KEY=from-backup")
    (dest / "hermes-agent").mkdir(parents=True)
    (dest / "hermes-agent" / "run.py").write_text("program")
    (dest / ".env").write_text("KEY=fresh-install")
    restore._merge(src, dest, aside)
    assert (dest / "hermes-agent" / "run.py").read_text() == "program"
    assert (dest / ".env").read_text() == "KEY=from-backup" and (aside / ".env").read_text() == "KEY=fresh-install"
    assert (dest / "sessions" / "a.jsonl").exists()


# ------------------------------------------------------------------ keep-data uninstall and reinstall
def _snapshot(paths):
    paths.snapshots.mkdir(parents=True, exist_ok=True)
    f = paths.snapshots / "rurbot-20261223T080000000000Z.zip"
    with zipfile.ZipFile(f, "w") as z:
        z.writestr("manifest.json", json.dumps({"source_bank_id": "rurbot-g1"}))
    return f


def test_keep_data_uninstall_keeps_chats_and_reinstall_reattaches(home):
    _chat_db(home)
    (home.hermes_home / "sessions").mkdir()
    restore.keep_chats(home, "rurbot-20261223T080000000000Z.zip")
    assert not (home.hermes_home / "state.db").exists()
    assert (restore.kept_dir(home) / "hermes" / "state.db").exists()
    assert restore.reattach_chats(home)
    assert (home.hermes_home / "state.db").exists() and (home.hermes_home / "sessions").is_dir()


def test_reinstall_brings_back_the_final_snapshot_only(home, monkeypatch):
    from rurbot.memory import ops
    calls = []
    monkeypatch.setattr(ops, "rebuild", lambda p, st, hs, archive=None, older_point=False, **kw:
                        calls.append((archive.name, older_point)) or {"memories": 3})

    class HS:
        def bank_exists(self, b):
            return True

        def count_memories(self, b):
            return 0
    st = state_mod.load(home.state_file)
    snap = _snapshot(home)
    restore.kept_dir(home).mkdir()
    (restore.kept_dir(home) / "uninstall.json").write_text(json.dumps({"final_snapshot": snap.name}))
    assert "taken at uninstall" in restore.reconnect_memory(home, st, HS())
    assert calls == [(snap.name, True)]
    calls.clear()  # without the uninstall's record an older snapshot needs the user's choice
    assert "waiting for the user's choice" in restore.reconnect_memory(home, st, HS())
    assert calls == []


def test_restore_refuses_only_for_what_a_person_uses(home, monkeypatch):
    from rurbot import desktop
    from rurbot.processes import Program
    hermes = f"{home.hermes_home}{os.sep}"
    gw = Program(101, 1, [f"{hermes}tools/python/bin/python3", "-m", "hermes_cli.main", "gateway", "run", "--quiet"])
    chat = Program(102, 50, [f"{hermes}tools/python/bin/python3", f"{hermes}hermes-agent/hermes", "chat"])
    # what Hermes leaves running after the assistant used its browser or another program
    watcher = Program(103, 101, ["/bin/sh", f"{hermes}hermes-agent/hermes_cli/process_supervisor.sh", "101"])
    browser = Program(104, 1, [f"{hermes}tools/chromium-1/chrome", f"--user-data-dir={hermes}cache/browser"])
    tool = Program(106, 105, [f"{hermes}tools/python/bin/python3", f"{hermes}hermes-agent/tools/kernel.py"])
    shell = Program(105, 101, ["bash"])
    daemon = Program(107, 1, [f"{hermes}tools/python/bin/python3", "-m", "browser_harness.daemon"])
    monkeypatch.setattr(desktop, "_running", lambda p: False)

    def refused(*running):
        monkeypatch.setattr(restore.processes, "running", lambda: list(running))
        return restore._hermes_running(home)
    assert refused(gw) is False  # the background service alone doesn't block a restore
    assert refused(gw, watcher, browser, shell, tool, daemon) is False  # nor do its helpers
    assert refused(gw, watcher, chat) is True  # a chat in a terminal does
    assert refused(chat) is True
    monkeypatch.setattr(desktop, "_running", lambda p: True)
    assert refused() is True  # and so does the app's window


def test_background_service_is_stopped_before_anything_moves(home, monkeypatch):
    from rurbot import hermes
    procs = [(101, f"python3 -m hermes_cli.main gateway run {home.hermes_home}/")]
    calls = []

    def stop(paths, *args, **kw):
        calls.append(args)
        procs.clear()  # Hermes' own stop worked
        return type("R", (), {"returncode": 0, "stdout": ""})()
    monkeypatch.setattr(restore, "_hermes_processes", lambda p: list(procs))
    monkeypatch.setattr(hermes, "hermes", stop)
    restore._stop_background(home)
    assert calls == [("gateway", "stop")]


def test_a_background_service_that_ends_by_itself_is_no_problem(home, monkeypatch):
    from rurbot import hermes
    procs = [(101, f"python3 -m hermes_cli.main gateway run {home.hermes_home}/")]

    def kill(pid, sig):
        procs.clear()  # it ended just now, with the program that started it
        raise ProcessLookupError(pid)
    ticks = iter(range(0, 1000, 15))
    monkeypatch.setattr("time.monotonic", lambda: next(ticks))
    monkeypatch.setattr("time.sleep", lambda s: None)
    monkeypatch.setattr(restore, "_hermes_processes", lambda p: list(procs))
    monkeypatch.setattr(hermes, "hermes", lambda *a, **k: None)
    monkeypatch.setattr("os.kill", kill)
    restore._stop_background(home)


def test_a_command_the_assistant_runs_knows_it_is_inside_the_gateway(home, monkeypatch):
    import os
    gateway = f"python3 -m hermes_cli.main gateway run {home.hermes_home}/"
    monkeypatch.setattr(restore, "_hermes_processes", lambda p: [(os.getppid(), gateway)])
    assert restore.inside_background(home) is True
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    monkeypatch.setattr(restore, "_hermes_processes", lambda p: [(other.pid, gateway)])
    assert restore.inside_background(home) is False
    other.kill()
    other.wait()


# ------------------------------------------------------------------ restoring a partial backup
PARTIAL = {"format": backup.FORMAT, "created": "2026-12-23T10:00",
           "problems": ["memory database not copied (down)", "chat database not copied (locked)"],
           "counts": {"memories": 40, "wiki_pages": 1}}


def _restorable(tmp_path, home, monkeypatch, about=None, dump=b"PGDMP fake", chats=True, pg=lambda cmd: 0):
    """A whole restore with restic, Postgres and `rurbot install` faked. Returns the list of commands run."""
    from rurbot.memory import server
    staged = _staged(tmp_path, home, monkeypatch, about=about, dump=dump, chats=chats)
    ran = []

    def run(cmd, **kw):
        ran.append([str(c) for c in cmd])
        return subprocess.CompletedProcess(cmd, pg(ran[-1]), "", "pg_restore: error: COPY failed")
    monkeypatch.setattr(backup, "extract", lambda p, st, target, *a, **k: shutil.copytree(staged, target, dirs_exist_ok=True))
    monkeypatch.setattr(restore, "_hermes_running", lambda p: False)
    monkeypatch.setattr(restore, "_stop_background", lambda p: None)
    monkeypatch.setattr(restore, "_pg_start_alone", lambda p: "postgresql://hindsight@127.0.0.1:1/hindsight")
    monkeypatch.setattr(restore, "_pg_stop_alone", lambda p: None)
    monkeypatch.setattr(restore.subprocess, "run", run)
    monkeypatch.setattr(backup, "pg_bin", lambda tool: tool)
    monkeypatch.setattr(server, "stop", lambda p: None)
    _chat_db(home, 2)
    return ran


@pytest.mark.parametrize("local_spend", [0, 15])
def test_restore_keeps_local_grants_and_higher_spend(tmp_path, home, monkeypatch, local_spend):
    from rurbot import spending
    c = spending.core()
    st = state_mod.load(home.state_file)
    st["access"]["folders"] = ["edit - /old"]
    st["network"]["allow_lan"] = True
    st["model"].update(provider="deepseek", model="test")
    st["spending"].update(monthly_limit=10, unlimited_for="old", memory_route="deepseek/test")
    state_mod.save(home.state_file, st)
    ran = _restorable(tmp_path, home, monkeypatch)
    old = next((tmp_path / "staged").rglob("rurbot.toml")).parent
    c.add(old, 10, "chat")
    c.add(home.home, local_spend, "chat")
    st["access"]["folders"] = []
    st["network"]["allow_lan"] = False
    state_mod.save(home.state_file, st)
    restore.restore(home, "/x", "k")
    saved = state_mod.load(home.state_file)
    from rurbot import hermes
    assert not saved["access"]["folders"] and not saved["network"]["allow_lan"]
    assert hermes.desired_settings(saved)["security.allow_private_urls"] is False
    assert not saved["spending"]["unlimited_for"] and spending.memory_paused(saved)
    assert c.read(home.home)["usd"] == max(10, local_spend)
    assert c.why_not(home.home, saved, "test", True, False, "deepseek/test")
    assert any(cmd[1:4] == ["-m", "rurbot", "install"] for cmd in ran)


def test_restore_does_not_claim_missing_gateway_is_installed(tmp_path, home, monkeypatch):
    _restorable(tmp_path, home, monkeypatch)
    old = next((tmp_path / "staged").rglob("rurbot.toml"))
    saved = state_mod.load(old)
    saved["packs"]["installed"] = ["model-gateway"]
    saved["model_gateway"] = {"enabled": True}
    saved["model"]["provider"] = "deepseek"
    state_mod.save(old, saved)
    restore.restore(home, "/x", "k")
    st = state_mod.load(home.state_file)
    assert "model-gateway" not in st["packs"]["installed"]
    assert not st.get("model_gateway", {}).get("enabled")
    assert not st["model"]["provider"]  # don't silently go direct


def test_restore_leaves_out_what_was_running_at_the_time_of_the_backup(tmp_path, home, monkeypatch):
    """Brought back, Hermes' note that its background service runs can keep the real one from starting."""
    _restorable(tmp_path, home, monkeypatch)
    old = next((tmp_path / "staged").rglob("rurbot.toml")).parent / "hermes"
    for folder in (old, old / "profiles" / "work", old / "skills" / "mine"):
        folder.mkdir(parents=True, exist_ok=True)
        for name in ("gateway.pid", "gateway_state.json", "processes.json", "SOUL.md"):
            (folder / name).write_text("from the backup")
    (home.hermes_home / "gateway_state.json").write_text("stopped")
    restore.restore(home, "/x", "k")
    here = home.hermes_home
    assert (here / "gateway_state.json").read_text() == "stopped"
    assert not (here / "gateway.pid").exists() and not (here / "processes.json").exists()
    assert [f.name for f in (here / "profiles" / "work").iterdir()] == ["SOUL.md"]
    assert (here / "SOUL.md").exists() and len(list((here / "skills" / "mine").iterdir())) == 4  # a person's files


def test_partial_backup_is_refused_with_what_is_missing(tmp_path, home, monkeypatch):
    ran = _restorable(tmp_path, home, monkeypatch, about=PARTIAL)
    with pytest.raises(RurbotError) as err:
        restore.restore(home, "/x", "k")
    said = str(err.value)
    assert "memory database" in said and "chat history" in said and "--partial" in said
    assert "Nothing was changed" in said and not ran and not list(home.home.glob("before-restore-*"))


def test_partial_restore_keeps_this_computers_memory_and_chats(tmp_path, home, monkeypatch, capsys):
    ran = _restorable(tmp_path, home, monkeypatch, about=PARTIAL, dump=b"PGDMP half a copy")
    st = state_mod.load(home.state_file)
    st["memory"]["generation"] = 7  # this computer's memory bank
    state_mod.save(home.state_file, st)
    result = restore.restore(home, "/x", "k", partial=True)
    assert "Call me Tess" in (home.wiki / "me" / "preferences.md").read_text()  # what the backup holds
    assert not any("pg_restore" in c[0] for c in ran)
    db = sqlite3.connect(home.hermes_home / "state.db")
    assert db.execute("select count(*) from messages").fetchone()[0] == 2  # this computer's chats
    assert state_mod.load(home.state_file)["memory"]["generation"] == 7
    assert result["counts"]["memories"] == 4  # not checked against the 40 that aren't in the backup
    out = capsys.readouterr()
    assert "memory database" in out.out + out.err


def test_voice_doesnt_run_while_its_files_are_replaced(tmp_path, home, monkeypatch):
    from types import SimpleNamespace
    _restorable(tmp_path, home, monkeypatch, about=PARTIAL)
    did, move = [], shutil.move
    monkeypatch.setattr(restore, "ServiceManager", lambda p: SimpleNamespace(
        is_running=lambda n: n == "voice", stop=lambda n: did.append(f"stop {n}"),
        start=lambda n: did.append(f"start {n}")))
    monkeypatch.setattr(restore.shutil, "move", lambda *a: did.append("replace") or move(*a))
    restore.restore(home, "/usb", "key", partial=True)
    assert did[0] == "stop voice" and "replace" in did[1:did.index("start voice")]


def test_a_backup_wrongly_marked_complete_can_be_restored_as_partial(tmp_path, home, monkeypatch):
    about = {"format": backup.FORMAT, "created": "2026-12-23T10:00", "problems": [], "counts": {"chat_messages": 9}}
    _restorable(tmp_path, home, monkeypatch, about=about, chats=False)
    next((tmp_path / "staged").rglob(backup.DUMP)).unlink()
    with pytest.raises(RurbotError, match="incomplete"):
        restore.restore(home, "/x", "k")
    restore.restore(home, "/x", "k", partial=True)


def test_replaced_chats_are_kept_aside(tmp_path, home, monkeypatch):
    _restorable(tmp_path, home, monkeypatch)
    aside = backup.Path(restore.restore(home, "/x", "k")["aside"])
    db = sqlite3.connect(aside / "hermes-state.db")
    assert db.execute("select count(*) from messages").fetchone()[0] == 2


def test_repair_and_terminal_pass_the_partial_choice(home, monkeypatch):
    from rurbot import cli, panel
    assert panel.command("restore", "/usb", {"partial": "1"}) == ["restore", "--from", "/usb", "--partial"]
    assert panel.command("restore", "/usb") == ["restore", "--from", "/usb"]
    with pytest.raises(RurbotError):
        panel.command("restore", "/usb", {"partial": "yes please"})
    seen = []
    monkeypatch.setattr(restore, "restore", lambda p, loc, key, snap, partial=False: seen.append(partial) or
                        {"aside": "a"})
    monkeypatch.setattr("sys.stdin", io.StringIO("k\n"))
    cli.main(["restore", "--from", "/usb", "--key-stdin", "--partial"])
    assert seen == [True]


# ------------------------------------------------------------------ a failed memory load keeps the previous data
def test_any_load_error_fails_the_restore_and_changes_nothing(tmp_path, home, monkeypatch):
    """pg_restore's exit code 1 also means "some rows didn't load": it is never accepted."""
    ran = _restorable(tmp_path, home, monkeypatch, pg=lambda cmd: 1 if "--exit-on-error" in cmd else 0)
    (home.wiki / "me" / "preferences.md").write_text("- mine\n")
    with pytest.raises(RurbotError, match="loading the memory copy failed.*Nothing was changed"):
        restore.restore(home, "/x", "k")
    assert (home.wiki / "me" / "preferences.md").read_text() == "- mine\n"
    assert not list(home.home.glob("before-restore-*")) and not (home.home / "restore").exists()
    assert not any("rename" in " ".join(c) for c in ran)  # the memory database in use wasn't touched


def test_memory_is_loaded_aside_and_swapped_in_only_when_whole(tmp_path, home, monkeypatch):
    ran = _restorable(tmp_path, home, monkeypatch)
    restore.restore(home, "/x", "k")
    load = next(i for i, c in enumerate(ran) if "--exit-on-error" in c)
    swap = next(i for i, c in enumerate(ran) if any("rename" in a for a in c))
    target = ran[load][ran[load].index("-d") + 1]
    assert load < swap and target.endswith("/hindsight_loading") and "--clean" not in ran[load]
    assert "alter database hindsight rename to hindsight_before_restore" in ran[swap]  # previous data is kept
    assert not restore._unfinished(home).exists()


def test_repeating_an_unfinished_restore_keeps_the_memory_from_before_it(tmp_path, home, monkeypatch):
    ran = _restorable(tmp_path, home, monkeypatch)
    restore._unfinished(home).parent.mkdir(parents=True, exist_ok=True)
    restore._unfinished(home).touch()  # the last one stopped after its swap
    restore.restore(home, "/x", "k")
    assert not any("hindsight_before_restore" in a for c in ran for a in c)
    assert any("alter database hindsight rename to hindsight_unfinished_restore" in a for c in ran for a in c)


def _quiet_uninstall(monkeypatch):
    from rurbot import desktop, schedule, uninstall

    class Mgr:
        def __init__(self, p):
            pass

        def uninstall(self, name):
            pass
    monkeypatch.setattr(uninstall, "ServiceManager", Mgr)
    monkeypatch.setattr(uninstall, "stop_leftover_processes", lambda p: 0)
    monkeypatch.setattr(schedule, "remove", lambda p: None)
    monkeypatch.setattr(desktop, "remove", lambda p: None)
    monkeypatch.setattr(desktop, "remove_legacy_apparmor", lambda: None)
    monkeypatch.setattr("builtins.input", lambda prompt="": "uninstall")
    return uninstall


def test_keep_data_does_not_claim_deleted_services_still_work(home, monkeypatch):
    from rurbot.memory import server
    monkeypatch.setattr(server, "client", lambda *a, **k: type("Offline", (), {"health": lambda self: False})())
    uninstall = _quiet_uninstall(monkeypatch)
    st = state_mod.load(home.state_file)
    st["model"].update(provider="opencode-go", last_answer="2026-01-01T00:00:00+00:00")
    st["memory"]["llm_provider"] = "deepseek"
    st["packs"]["installed"] = ["model-gateway"]
    st["model_gateway"] = {"enabled": True}
    state_mod.save(home.state_file, st)
    assert uninstall.run(home, keep_data=True) == 0
    saved = state_mod.load(home.state_file)
    assert not saved["model"]["provider"] and not saved["model"].get("last_answer")
    assert saved["memory"]["llm_provider"] == "none"
    assert not saved["packs"]["installed"] and not saved.get("model_gateway", {}).get("enabled")
    assert home.wiki.exists()


def test_delete_everything_leaves_no_rurbot_data_and_names_the_recovery_key(home, monkeypatch, capsys):
    uninstall = _quiet_uninstall(monkeypatch)
    for d in ("before-restore-20261224T000000Z/hermes", "restore/20261224T000000Z",
              "memory-database-kept-20261224T000000Z"):
        (home.home / d).mkdir(parents=True)
        (home.home / d / "file").write_text("private")
    home.secrets.mkdir(parents=True, exist_ok=True)
    backup.write_password(home, "k3y")
    backup._write_recovery(home, state_mod.load(home.state_file))
    uninstall.run(home, keep_data=False)
    assert not home.home.exists()
    assert backup.recovery_file().read_text().count("k3y") == 1  # not deleted: the backups need it
    out = capsys.readouterr().out
    assert str(backup.recovery_file()) in out and "only way" in out and "bk" in out


def test_delete_everything_writes_an_unsaved_key_out_before_removing_it(home, monkeypatch, capsys):
    uninstall = _quiet_uninstall(monkeypatch)
    home.secrets.mkdir(parents=True, exist_ok=True)
    backup.write_password(home, "k3y")  # never confirmed as saved, and the key file is gone
    uninstall.run(home, keep_data=False)
    assert "k3y" in backup.recovery_file().read_text()
    assert str(backup.recovery_file()) in capsys.readouterr().out
