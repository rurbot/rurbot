# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""`rurbot restore`: bring a lost computer's assistant back from its encrypted backup into this install.

1. The backup is unpacked into a staging folder and checked (its description, the memory copy, the chat copy).
   Nothing in this install changes when the key is wrong or the backup is damaged. An incomplete (partial) backup
   is refused with what is missing; only when the user asks for it (`partial`) is what it holds brought back, and
   this computer keeps its own copy of the missing parts.
2. This install's own files are moved aside (kept, not deleted) and the backup's put in place, including the
   AI-service keys and sign-ins.
3. The memory copy is loaded into a new database on this computer (before anything is replaced) and swapped in
   only when it loaded without any error.
4. `rurbot install` adapts everything to this computer (other username and paths, services, plugins); then the
   memories, chats and wiki pages are counted against the backup.
A restore that stops after step 1 is flagged so `rurbot doctor` reports it and it can be run again.

Also here: keeping chats and memory across an uninstall that keeps the user's data, and reconnecting them."""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import backup, processes, windows
from . import state as state_mod
from .files import delete_folder
from .paths import Paths
from .proc import RurbotError, ok, step, warn
from .service import ServiceManager

OLD_FORMAT = ("this backup was made by an earlier rurbot (before December 2026), whose backup format this version no "
              "longer reads. If the old computer still works, make a new backup there with `rurbot backup now`.")


def _hermes_processes(paths: Paths) -> list[tuple[int, str]]:
    """(pid, command line) of this install's Hermes processes (not the app's window helpers, not this one)."""
    home = str(paths.hermes_home) + os.sep
    return [(p.pid, p.command) for p in processes.running()
            if p.pid != os.getpid() and home in p.command and "hermes" in p.command and "--type=" not in p.command]


def _background(cmd: str) -> bool:
    """Hermes' gateway: a background service the app starts and keeps after its window closes."""
    return " gateway run" in cmd


def inside_background(paths: Paths) -> bool:
    """This program was started by the gateway: the assistant runs it, for a chat."""
    gateways = {p for p, c in _hermes_processes(paths) if _background(c)}
    pid = os.getpid()
    for _ in range(64):  # Windows gives process ids out again, so a chain of parents could go round in circles
        if pid <= 1 or pid in gateways:
            break
        pid = processes.parent(pid)
    return pid in gateways


def replaces_hermes(paths: Paths, commit: str) -> bool:
    """Will Hermes' files become another version's? A gateway that goes on over them mixes both and stops answering, so it
    has to end. A chat's own update can't do that (it runs inside the gateway): refused before anything changes."""
    from . import hermes
    if hermes.installed_commit(paths) in ("", commit):
        return False
    if inside_background(paths):
        raise RurbotError("this version brings another Hermes, the program that answers in this chat, so it can't be "
                          "installed from a chat. Open rurbot Repair (in the computer's menu) and choose it there")
    return True


def _hermes_running(paths: Paths) -> bool:
    """Something the person is using: the app's window, or a chat in a terminal. A chat is Hermes' own Python; its
    browser and other helpers can stay after it, and what the background service started is no chat either."""
    from . import desktop
    if desktop._running(paths):
        return True
    programs = {p.pid: p for p in processes.running()}
    found = dict(_hermes_processes(paths))
    gateways = {pid for pid, cmd in found.items() if _background(cmd)}
    for pid in found.keys() & programs.keys():
        p, seen = programs[pid], set()
        if not Path(p.argv[0]).name.lower().startswith("python") or "browser_harness.daemon" in p.argv:
            continue
        while p and p.pid not in gateways | seen:
            seen.add(p.pid)
            p = programs.get(p.parent)
        if not p or p.pid not in gateways:
            return True
    return False


def _stop_background(paths: Paths) -> None:
    """Stop Hermes' background gateway (Hermes' own command, then by process id). The app starts it again."""
    import signal
    import time
    if not any(_background(c) for _p, c in _hermes_processes(paths)):
        return
    step("stopping Hermes' background service (the app starts it again)")
    from . import hermes
    hermes.hermes(paths, "gateway", "stop", check=False, timeout=60)
    end = time.monotonic() + 20
    while time.monotonic() < end and any(_background(c) for _p, c in _hermes_processes(paths)):
        time.sleep(1)
    for pid, cmd in _hermes_processes(paths):
        if _background(cmd):
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:  # it ended by itself; what still runs is checked below
                pass
    time.sleep(2)
    if any(_background(c) for _p, c in _hermes_processes(paths)):
        raise RurbotError("Hermes' background service didn't stop; restart the computer and try again")


# Hermes' notes about what was running at the time of the backup. Brought back, they can keep its service from starting.
RUNNING_THEN = ("gateway.pid", "gateway_state.json", "processes.json")
PARTS = {"memory database": "the memory database (what rurbot remembers)", "chat database": "the chat history"}


def _missing(about: dict[str, Any]) -> set[str]:
    return {part for part in PARTS for p in about.get("problems") or [] if p.startswith(f"{part} not copied")}


def _lacks(about: dict[str, Any]) -> str:
    missing = _missing(about)
    other = [p for p in about["problems"] if not any(p.startswith(f"{m} not copied") for m in missing)]
    return "; ".join([PARTS[p] for p in PARTS if p in missing] + other)


def _check(staged: Path, partial: bool = False) -> tuple[Path, Path, dict[str, Any]]:
    """(old rurbot folder, folder with the copies, the backup's description). Raises before anything changes."""
    found = sorted(staged.rglob(backup.ABOUT))
    if not found:
        raise RurbotError(OLD_FORMAT if list(staged.rglob("backup-manifest.json")) or list(staged.rglob("rurbot.toml"))
                          else "this backup doesn't contain a rurbot installation")
    now_dir = found[0].parent                # <old home>/state/now/about-this-backup.json
    old = now_dir.parent.parent
    about = json.loads(found[0].read_text())
    if about.get("format") != backup.FORMAT:
        raise RurbotError("unsupported backup format; nothing was changed. Check the version of rurbot first")
    about["problems"] = list(about.get("problems") or [])
    # a backup can be labelled complete and still lack a copy (an earlier rurbot could do that)
    for part, name, wanted in (("memory database", backup.DUMP, True),
                               ("chat database", backup.CHATS, "chat_messages" in (about.get("counts") or {}))):
        if wanted and part not in _missing(about) and not (now_dir / name).is_file():
            about["problems"].append(f"{part} not copied (it isn't in the backup)")
    if about["problems"] and not partial:
        raise RurbotError(f"this backup is incomplete. Missing: {_lacks(about)}. Nothing was changed. To bring back "
                          "what it does hold (this computer keeps its own copy of what is missing), tick \"Bring back "
                          "an incomplete backup\" in rurbot Repair, or add --partial to `rurbot restore`.")
    if not (old / "rurbot.toml").exists() or not (old / "data" / "wiki").is_dir():
        raise RurbotError("this backup has no settings or no memory folder; it can't be restored")
    missing = _missing(about)
    if "memory database" not in missing and subprocess.run(
            [backup.pg_bin("pg_restore"), "--list", str(windows.plain(now_dir / backup.DUMP))], capture_output=True).returncode:
        raise RurbotError("the memory copy in this backup is damaged")
    if "chat database" not in missing and (now_dir / backup.CHATS).exists():
        con = sqlite3.connect(f"file:{now_dir / backup.CHATS}?mode=ro", uri=True)
        try:
            if con.execute("pragma integrity_check").fetchone()[0] != "ok":
                raise RurbotError("the chat copy in this backup is damaged")
        finally:
            con.close()
    return old, now_dir, about


def restore(paths: Paths, location: str, key: str, snapshot: str = "latest",
            partial: bool = False) -> dict[str, Any]:
    if not paths.state_file.exists():
        raise RurbotError("install rurbot first, then restore into it")
    with backup.locked(paths):  # a backup that is due now waits until the restore has finished
        return _restore(paths, location, key, snapshot, partial)


def _restore(paths: Paths, location: str, key: str, snapshot: str, partial: bool) -> dict[str, Any]:
    if _hermes_running(paths):
        raise RurbotError("close the rurbot app and chats first (the chat history is replaced)")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    staged = paths.home / "restore" / stamp
    staged.mkdir(parents=True)
    os.chmod(staged.parent, 0o700)
    st = state_mod.load(paths.state_file)
    step(f"reading the backup at {location}")
    try:
        backup.extract(paths, st, staged, snapshot, location=location, key=key)
        old, now_dir, about = _check(staged, partial)
    except Exception:
        delete_folder(staged.parent)
        raise
    # nothing in this install was changed up to here
    if about["problems"]:
        warn(f"this backup is incomplete; bringing back what it holds. Missing: {_lacks(about)}")
    try:
        _stop_background(paths)
        if "memory database" not in _missing(about):
            _load_memory(paths, now_dir / backup.DUMP)
    except Exception:
        delete_folder(staged.parent)
        raise
    aside = paths.home / f"before-restore-{stamp}"
    aside.mkdir(mode=0o700)
    step(f"putting the backup in place (this install's files are kept in {aside})")
    try:
        result = _put_in_place(paths, old, now_dir, about, aside, location, key)
    except Exception as exc:
        cur = state_mod.load(paths.state_file)
        cur["memory"]["recovery_needed"] = (f"a restore from {location} did not finish ({str(exc)[:200]}); run "
                                            f"`rurbot restore --from {location}` again. This install's previous "
                                            f"files are in {aside}")
        state_mod.save(paths.state_file, cur)
        raise
    delete_folder(staged.parent)
    return result


def _local_policy(paths: Paths, old: Path, local: dict[str, Any]) -> None:
    """Restore knowledge, not old grants. Prepare the settings before they can become live."""
    from . import spending
    st = state_mod.load(old / "rurbot.toml")
    for key in ("access", "network", "upgrades"):
        st[key] = local[key]
    st["upgrades"].update(candidate={}, pending="")
    st["rurbot"]["source"] = local["rurbot"].get("source", "")
    missing = set(st["packs"]["installed"]) - set(local["packs"]["installed"])
    if missing:
        warn("These packs need reinstalling here: " + ", ".join(sorted(missing)))
        st["packs"]["installed"] = [p for p in st["packs"]["installed"] if p not in missing]
        if "model-gateway" in missing and st.get("model_gateway", {}).get("enabled"):
            st.pop("model_gateway")
            st["model"]["provider"] = ""  # never silently switch from the gateway to a direct connection
            warn("Choose the AI service again in Repair before chatting.")
    c = spending.core()
    saved = c.read(old)
    # Restoring on top of a newer profile must not refund spending. Don't add the same month's bills twice.
    with c._ledger(paths.home) as ledger:
        if saved["usd"] > ledger["usd"]:
            ledger.update(saved)
        used = ledger["usd"]
    limit = min(c.limit(st), c.limit(local))
    budget = st["spending"]
    budget.update(monthly_limit=limit, unlimited_for="")
    if budget.get("memory_route") and used >= limit:
        budget["memory_paused"] = c.month()
    state_mod.save(old / "rurbot.toml", st)


@contextmanager
def _packs_stopped(paths: Paths):
    """The packs' own programs don't run while their files are replaced; Windows wouldn't let those files be moved."""
    mgr = ServiceManager(paths)
    names = [n for n in ("voice", "model-gateway") if mgr.is_running(n)]
    for name in names:
        mgr.stop(name)
    try:
        yield
    finally:
        for name in names:
            try:
                mgr.start(name)
            except RurbotError as exc:
                warn(f"{name} didn't start again: {exc}")


def _put_in_place(paths: Paths, old: Path, now_dir: Path, about: dict[str, Any], aside: Path, location: str,
                  key: str) -> dict[str, Any]:
    from .memory import server
    server.stop(paths)
    missing = _missing(about)
    local = state_mod.load(paths.state_file)
    _local_policy(paths, old, local)
    for folder in (old / "hermes", *(old / "hermes" / "profiles").glob("*")):
        for name in RUNNING_THEN:
            (folder / name).unlink(missing_ok=True)
    with _packs_stopped(paths):
        for item in sorted(old.iterdir()):
            if item.name == "state":
                continue
            dest = paths.home / item.name
            if dest.exists() and item.is_dir() and item.name in ("hermes", "hindsight", "packs"):
                _merge(item, dest, aside / item.name)  # program folders stay, the data inside is replaced
                continue
            if dest.exists():
                shutil.move(str(dest), str(aside / item.name))
            shutil.move(str(item), str(dest))
    if (old / "state" / "changes").is_dir():  # the change history (undo stays possible where files are unchanged)
        dest = paths.home / "state" / "changes"
        if dest.exists():
            shutil.move(str(dest), str(aside / "state-changes"))
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(old / "state" / "changes"), str(dest))
    if "chat database" not in missing and (now_dir / backup.CHATS).exists():
        for f in ("state.db", "state.db-wal", "state.db-shm"):
            if (paths.hermes_home / f).exists():
                shutil.move(str(paths.hermes_home / f), str(aside / f"hermes-{f}"))
        shutil.copy2(now_dir / backup.CHATS, paths.hermes_home / "state.db")
        os.chmod(paths.hermes_home / "state.db", 0o600)
    if "memory database" not in missing:
        _use_loaded_memory(paths)
    backup.write_password(paths, key)  # later backups continue into the same backup location
    st = state_mod.load(paths.state_file)  # the backup's settings; install writes this computer's paths
    backup.set_location(st, location)
    st["backup"]["key_saved"] = True
    if "memory database" in missing:  # this computer's memory stays, so keep pointing at it
        st["memory"].update({k: local["memory"][k] for k in ("bank", "generation")})
    state_mod.save(paths.state_file, st)
    step("adapting it to this computer")
    step("keeping this computer's folder and network permissions; confirm a monthly limit in Repair "
         "before using metered services on a new computer")
    # install must not make its own backup: this restore holds the backup lock, and nothing is checked yet
    subprocess.run([sys.executable, "-m", "rurbot", "install", "--non-interactive", "--no-open"], check=True,
                   env={**os.environ, "RURBOT_RESTORING": "1"})
    st = state_mod.load(paths.state_file)
    got = backup.counts(paths, st, paths.hermes_home / "state.db")
    want = dict(about.get("counts") or {})
    for part, key_ in (("memory database", "memories"), ("chat database", "chat_messages")):
        if part in missing:  # that part is this computer's own: nothing to compare with
            want.pop(key_, None)
    short = [k for k in want if got.get(k, 0) < want[k]]
    if short:
        raise RurbotError("after the restore fewer items are here than in the backup: "
                          + ", ".join(f"{k} {got.get(k, 0)}/{want[k]}" for k in short))
    st["memory"].pop("recovery_needed", None)
    state_mod.save(paths.state_file, st)
    _unfinished(paths).unlink(missing_ok=True)
    ok(f"restored from the backup of {about['created'][:16]}: " + ", ".join(f"{v} {k}" for k, v in got.items()))
    try:
        backup._run_backup(paths, st, "restored")  # the lock is already held
    except Exception as exc:  # noqa: BLE001  (doctor reports it; the nightly job tries again)
        warn(f"the backup after the restore failed: {exc}")
    return {"about": about, "counts": got, "aside": str(aside)}


def _merge(src: Path, dest: Path, aside: Path) -> None:
    """Put the backup's files into a folder that also holds programs (which the backup skipped)."""
    for f in sorted(src.rglob("*")):
        if f.is_dir():
            continue
        rel = f.relative_to(src)
        target = dest / rel
        if target.exists():
            (aside / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(target), str(aside / rel))
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(f), str(target))


def _load_memory(paths: Paths, dump: Path) -> None:
    """Load the memory copy into a new database next to the one in use. Any error at all fails the restore: an
    empty database needs no clean-up first, so nothing pg_restore reports here is harmless."""
    from .memory import server
    server.stop(paths)
    step("loading the memory copy")
    url = _pg_start_alone(paths)
    try:
        _psql(paths, url, "drop database if exists hindsight_loading")
        _psql(paths, url, "create database hindsight_loading")
        cp = subprocess.run([backup.pg_bin("pg_restore"), "--exit-on-error", "--no-owner", "--no-acl", "-d",
                             url.rsplit("/", 1)[0] + "/hindsight_loading", str(windows.plain(dump))], env=backup.pg_env(paths),
                            capture_output=True, text=True, errors="replace")
        if cp.returncode != 0:
            raise RurbotError("loading the memory copy failed. Nothing was changed. " + cp.stderr[-400:])
    finally:
        _pg_stop_alone(paths)


def _unfinished(paths: Paths) -> Path:
    return paths.hs_pgdata / "rurbot.restoring"


def _use_loaded_memory(paths: Paths) -> None:
    """Swap the loaded database in. The previous one stays as hindsight_before_restore until the next restore. If the
    last restore stopped half way, that is still the memory from before it: then it stays, and what the
    unfinished restore loaded is put aside instead."""
    keep = "hindsight_unfinished_restore" if _unfinished(paths).exists() else "hindsight_before_restore"
    url = _pg_start_alone(paths)
    try:
        _psql(paths, url, f"drop database if exists {keep}")
        _psql(paths, url, f"alter database hindsight rename to {keep}",
              "alter database hindsight_loading rename to hindsight")  # both or neither
        _unfinished(paths).parent.mkdir(parents=True, exist_ok=True)
        _unfinished(paths).touch()
    finally:
        _pg_stop_alone(paths)


def _psql(paths: Paths, url: str, *statements: str) -> None:
    """Run SQL from the maintenance database; several statements run as one transaction."""
    args = [backup.pg_bin("psql"), "-q", "-v", "ON_ERROR_STOP=1", "-d", url.rsplit("/", 1)[0] + "/postgres"]
    args += ["--single-transaction"] if len(statements) > 1 else []
    for sql in statements:
        args += ["-c", sql]
    cp = subprocess.run(args, env=backup.pg_env(paths), capture_output=True, text=True, errors="replace")
    if cp.returncode != 0:
        raise RurbotError("the memory database refused a change: " + cp.stderr[-300:])


def _pg_start_alone(paths: Paths) -> str:
    """Start only the memory database (no memory server) so the copy can be loaded into it."""
    from .memory import server
    code = (f"import os, pg0; i = pg0.Pg0(name={server.pg0_instance(paths)!r}, username='hindsight', "
            f"password=os.environ['PGPASSWORD'], database='hindsight', data_dir={windows.plain(paths.hs_pgdata).as_posix()!r}).start(); "
            "print(i.port)")
    cp = subprocess.run([str(server.venv_python(paths)), "-c", code], env=backup.pg_env(paths),
                        capture_output=True, text=True, errors="replace")
    if cp.returncode != 0:
        raise RurbotError("could not start the memory database: " + cp.stderr[-300:])
    return f"postgresql://hindsight@127.0.0.1:{cp.stdout.strip().splitlines()[-1]}/hindsight"


def _pg_stop_alone(paths: Paths) -> None:
    from .memory import server
    subprocess.run([str(server.venv_python(paths)), "-c", f"import pg0; pg0.stop({server.pg0_instance(paths)!r})"],
                   capture_output=True)


# ------------------------------------------------------------------------------ keep-data uninstall and reinstall
def kept_dir(paths: Paths) -> Path:
    return paths.home / "kept"


def keep_chats(paths: Paths, final_snapshot: str | None) -> None:
    """Uninstall that keeps the user's data: Hermes' chat history leaves with Hermes' folder otherwise."""
    k = kept_dir(paths)
    (k / "hermes").mkdir(parents=True, exist_ok=True)
    os.chmod(k, 0o700)
    for name in ("state.db", "state.db-wal", "state.db-shm", "sessions"):
        src = paths.hermes_home / name
        if src.exists():
            shutil.move(str(src), str(k / "hermes" / name))
    (k / "uninstall.json").write_text(json.dumps({"final_snapshot": final_snapshot,
                                                  "at": datetime.now(timezone.utc).isoformat()}))


def reattach_chats(paths: Paths) -> bool:
    k = kept_dir(paths) / "hermes"
    if not k.is_dir() or (paths.hermes_home / "state.db").exists():
        return False
    for f in k.iterdir():
        shutil.move(str(f), str(paths.hermes_home / f.name))
    k.rmdir()
    ok("chat history from before the reinstall is back")
    return True


def reattach_database(paths: Paths) -> bool:
    """Reinstall after an uninstall that kept the memory database because the memory server didn't answer: put it
    back before anything creates a new one. Its password is inside it."""
    kept = sorted(paths.home.glob("memory-database-kept-*"))
    if not kept or (paths.hs_pgdata / "PG_VERSION").exists():
        return False
    if paths.hs_pgdata.exists():
        paths.hs_pgdata.rmdir()  # only an empty one: anything else in it is left alone and reported
    kept[-1].rename(paths.hs_pgdata)
    ok("the memory database kept at uninstall is back")
    return True


def reconnect_memory(paths: Paths, st: dict[str, Any], hs) -> str:
    """Reinstall over kept data: an empty memory bank next to kept snapshots means the memory database went with
    the uninstall. Bring back the final snapshot the uninstall took; anything else needs the user's choice."""
    from .memory import ops
    bank = state_mod.bank_generation_id(st)
    if hs.bank_exists(bank) and hs.count_memories(bank) > 0:
        return "memory is connected"
    snaps = ops.list_snapshots(paths)
    if not snaps:
        return "no earlier memory found"
    rec_f = kept_dir(paths) / "uninstall.json"
    rec = json.loads(rec_f.read_text()) if rec_f.exists() else {}
    final = rec.get("final_snapshot")
    if final and (paths.snapshots / final).exists() and paths.snapshots / final == snaps[-1]:
        ops.rebuild(paths, st, hs, archive=paths.snapshots / final, older_point=True)
        rec_f.unlink()
        return f"memory brought back from the snapshot taken at uninstall ({final})"
    warn(f"memory is empty, but snapshots from before are kept (newest: {snaps[-1].name}). Bring one back with "
         f"`rurbot memory rebuild --archive {snaps[-1]}` (it says what it would restore first).")
    return "memory empty; an earlier snapshot is waiting for the user's choice"
