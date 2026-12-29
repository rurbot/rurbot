# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Encrypted, deduplicated backups with restic (local folder, SFTP, S3, B2, rest-server, ...).

A backup is the rurbot folder as it is, minus programs and caches, plus two safe copies of the databases that are
in use. Nothing is stopped, so the user can ask for a backup in the middle of a chat:
- memory (Hindsight's embedded Postgres): `pg_dump`, Postgres' own consistent copy of a running database;
- chats (Hermes' SQLite): SQLite's own backup copy.
Everything else is ordinary files, including AI-service keys and sign-ins (the backup is
encrypted, so a restore brings them back). `restore.py` puts a backup in place on another computer.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import sqlite3
import subprocess
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path, PurePath, PurePosixPath, PureWindowsPath
from typing import Any

from . import redact, windows
from .paths import Paths
from .proc import RurbotError, ok, run, warn

WINDOWS = os.name == "nt"
ABOUT = "about-this-backup.json"
DUMP = "memory.pgdump"
CHATS = "hermes-state.db"
FORMAT = "rurbot-backup-2"

# Programs, caches and things `rurbot install` recreates; relative to the rurbot folder.
SKIP = ["bin", "cache", "logs", "run", "restore", "snapshots", "state/backup", "state/rollback", "before-restore-*",
        "kept", "hermes/hermes-agent", "hermes/tools", "hermes/installs", "hermes/cache", "hermes/logs",
        "hermes/telemetry", "hermes/plugins", "hermes/state.db", "hermes/state.db-wal", "hermes/state.db-shm",
        "hermes/runtime", "hermes/audio_cache", "hermes/image_cache",
        "hindsight/venv", "hindsight/models", "hindsight/pgdata", "hindsight/logs", "packs/*/venv", "packs/*/*.log",
        "packs/*/models", "packs/*/langs", "packs/*/npm", "desktop",
        "desktop-data/*Cache*", "desktop-data/Partitions/*/*Cache*", "desktop-data/Network",
        "desktop-data/Partitions/*/Network", "desktop-data/lockfile",
        # the assistant's browser: sign-ins are kept. Singleton* names this computer and would block another one's browser
        "browser/*Cache*", "browser/*_cache", "browser/*.log", "browser/Default/*Cache*",
        "browser/Default/Service Worker/CacheStorage", "browser/Singleton*", "browser/DevToolsActivePort", "browser/lockfile"]
# lock files belong to running programs; a copied one can look like an unfinished update
SKIP_ANYWHERE = ["*.lock", "LOCK"]


# ------------------------------------------------------------------------------ key and location
def password_file(paths: Paths) -> Path:
    return paths.secrets / "restic.pass"


def write_password(paths: Paths, key: str) -> None:
    pf = password_file(paths)
    pf.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(pf, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(key.strip())


def recovery_file() -> Path:
    """The one place the backup key is shown to the user: a file in their home folder. The assistant only
    names the file, so the key never passes through the AI service or the conversation."""
    return Path.home() / "rurbot-backup-recovery-key.txt"


def _write_recovery(paths: Paths, st: dict[str, Any]) -> Path:
    f = recovery_file()
    key = password_file(paths).read_text().strip()
    fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write("rurbot backup recovery key\n==========================\n\n"
                 f"{key}\n\n"
                 f"Backups are kept at: {st['backup'].get('repo')}\n\n"
                 "Without this key the backups can't be opened, also not by rurbot. Save it somewhere that\n"
                 "isn't this computer: a password manager, or print it. Then tell rurbot you saved it, and\n"
                 "this file is deleted.\n\n"
                 "To restore on a new computer: install rurbot, open \"rurbot Repair\" from the menu (it opens by\n"
                 "itself after installing), choose \"Bring back from a backup\", give the place above and this key.\n"
                 "In a terminal the same is:\n"
                 f"  rurbot restore --from \"{st['backup'].get('repo')}\"\n")
    return f


def key_saved(paths: Paths, st: dict[str, Any]) -> None:
    recovery_file().unlink(missing_ok=True)
    st["backup"]["key_saved"] = True


def _env(paths: Paths, st: dict[str, Any]) -> dict[str, str]:
    repo = st["backup"]["repo"]
    if not repo:
        raise RurbotError("no backup location configured; run `rurbot backup init <location>`")
    return {"RESTIC_REPOSITORY": repo, "RESTIC_PASSWORD_FILE": str(password_file(paths)), **_cache_env(paths)}


def _cache_env(paths: Paths) -> dict[str, str]:
    """restic's local cache of the backups stays in rurbot's folder, so uninstalling removes it."""
    return {"RESTIC_CACHE_DIR": str(paths.home / "cache" / "restic")}


def _restic(paths: Paths, st: dict[str, Any], *args: str, check: bool = True):
    return run([str(paths.tool("restic")), *args], env=_env(paths, st), capture=True, check=check, timeout=7200)


def _status(paths: Paths, st: dict[str, Any], **kv: Any) -> None:
    from . import state as state_mod
    cur = state_mod.load(paths.state_file)
    cur["backup"].update(kv)
    state_mod.save(paths.state_file, cur)
    st["backup"].update(kv)


def _local(repo: str) -> bool:
    return not str(repo).startswith(("sftp:", "s3:", "b2:", "rest:", "rclone:", "azure:", "gs:", "swift:"))


def set_location(st: dict[str, Any], repo: str) -> None:
    if repo and _local(repo):
        repo = str(Path(repo).expanduser().absolute())
    b = st["backup"]
    if b.get("repo") != repo:
        for key in list(b):
            if key.startswith("last_"):
                del b[key]  # success at the old destination says nothing about this one
    b.update(repo=repo, enabled=True)


def location_problem(st: dict[str, Any]) -> str:
    """A local backup folder that isn't there (an unplugged drive) is a problem, not a new empty backup."""
    repo = st["backup"].get("repo") or ""
    if repo and _local(repo) and not (Path(repo).expanduser() / "config").exists():
        return f"the backup folder {repo} isn't there (is the drive connected?)"
    return ""


def same_disk(paths: Paths, st: dict[str, Any]) -> bool:
    repo = st["backup"].get("repo") or ""
    if not repo or not _local(repo):
        return False
    try:
        return os.stat(Path(repo).expanduser()).st_dev == os.stat(paths.home).st_dev
    except OSError:
        return False


def tested_kind(repo: str) -> str:
    return "" if _local(repo) else "untested in this alpha (tested: a folder or a USB drive)"


def init(paths: Paths, st: dict[str, Any]) -> None:
    repo = st["backup"]["repo"]
    if _local(repo):
        folder = Path(repo).expanduser().absolute()
        st["backup"]["repo"] = str(folder)
        missing = location_problem(st)
        if st["backup"].get("last_success") and missing:
            raise RurbotError(missing)
        if not folder.parent.exists():
            raise RurbotError(f"{folder.parent} doesn't exist (is the drive connected?)")
    pf = password_file(paths)
    if not pf.exists():
        fd = os.open(pf, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(secrets.token_urlsafe(32))
        st["backup"]["key_saved"] = False
    if not st["backup"].get("key_saved"):
        _write_recovery(paths, st)
        warn(f"backup recovery key written to {recovery_file()}: save it somewhere other than this computer")
    if _local(repo):
        Path(repo).expanduser().mkdir(exist_ok=True)
    cp = _restic(paths, st, "cat", "config", check=False)
    if cp.returncode != 0:
        _restic(paths, st, "init")
        ok(f"backup repository created at {repo}")
    else:
        ok(f"backup repository ready at {repo}")


# ------------------------------------------------------------------------------ the databases in use
def staging(paths: Paths) -> Path:
    """Where the two database copies and the description are made; inside the folder that is backed up."""
    return paths.home / "state" / "now"


def pg_bin(tool: str) -> str:
    found = sorted(Path.home().glob(f".pg0/installation/*/bin/{tool}{'.exe' if os.name == 'nt' else ''}"))
    if not found:
        raise RurbotError(f"Postgres' {tool} was not found (it comes with the memory engine)")
    return str(windows.plain(found[-1]))


def pg_env(paths: Paths) -> dict[str, str]:
    from .memory import dbpass
    return {**os.environ, "PGPASSWORD": dbpass.current(paths)}


def _pg_url(paths: Paths) -> str:
    from .memory import server
    code = f"import pg0; i = pg0.info({server.pg0_instance(paths)!r}); print(i.port if i.running else '')"
    port = subprocess.run([str(server.venv_python(paths)), "-c", code], capture_output=True, text=True, errors="replace").stdout.strip()
    if not port:
        raise RurbotError("the memory database is not running")
    return f"postgresql://hindsight@127.0.0.1:{port}/hindsight"


def dump_memory(paths: Paths, st: dict[str, Any], dest: Path) -> None:
    """Postgres' own consistent copy of the memory database, taken while it is in use."""
    subprocess.run([pg_bin("pg_dump"), "-Fc", "-d", _pg_url(paths), "-f", str(windows.plain(dest))], env=pg_env(paths), check=True,
                   capture_output=True, text=True, errors="replace")
    os.chmod(dest, 0o600)


def copy_hermes_db(paths: Paths, dest: Path) -> dict[str, Any]:
    """A consistent copy of Hermes' chat database while Hermes may be using it (SQLite's own backup)."""
    src = paths.hermes_home / "state.db"
    if not src.exists():
        return {"copied": False, "why": "Hermes has no chat database yet"}
    tmp = dest.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)
    s = sqlite3.connect(f"file:{src}?mode=ro", uri=True, timeout=60)
    try:
        d = sqlite3.connect(tmp)
        try:
            s.backup(d)
            sessions = d.execute("select count(*) from sessions").fetchone()[0]
            messages = d.execute("select count(*) from messages").fetchone()[0]
        finally:
            d.close()
    finally:
        s.close()
    os.chmod(tmp, 0o600)
    os.replace(tmp, dest)
    return {"copied": True, "sessions": sessions, "messages": messages}


def counts(paths: Paths, st: dict[str, Any], db: Path | None) -> dict[str, int]:
    """What a restore must bring back at least: memories, chat messages, wiki pages."""
    from .memory import server
    server.ensure_running(paths, st, timeout=120)
    out = {"memories": server.client(paths, st, timeout=30).count_memories(st["memory"]["bank"])}
    if db and db.exists():
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        try:
            out["chat_messages"] = con.execute("select count(*) from messages").fetchone()[0]
        finally:
            con.close()
    out["wiki_pages"] = sum(1 for _ in paths.wiki.rglob("*.md")) if paths.wiki.exists() else 0
    return out


# ------------------------------------------------------------------------------ making a backup
def _json(line: str) -> dict[str, Any]:
    try:
        v = json.loads(line)
        return v if isinstance(v, dict) else {}
    except ValueError:
        return {}


@contextmanager
def locked(paths: Paths):
    """One backup or restore at a time, across processes: backups share the staging folder, and one made in the
    middle of a restore would capture a half-restored folder."""
    from .selfmanage import _FileLock
    lock = paths.home / "state" / "backup.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    with _FileLock(lock):
        yield


def run_backup(paths: Paths, st: dict[str, Any], why: str = "nightly") -> str:
    """A request made while another backup or a restore runs waits for it."""
    from . import state as state_mod
    with locked(paths):
        # a restore we waited for may have changed the settings: take those over, keeping this caller's own changes
        state_mod.save(paths.state_file, st)
        return _run_backup(paths, st, why)


def _run_backup(paths: Paths, st: dict[str, Any], why: str) -> str:
    """One backup while everything keeps running. Records the attempt, and success only once restic finished;
    a backup missing one of the database copies is labelled partial. Returns the backup's id."""
    from . import __version__
    now = datetime.now(timezone.utc).isoformat()
    _status(paths, st, last_attempt=now)
    d = staging(paths)
    shutil.rmtree(d, ignore_errors=True)
    d.mkdir(parents=True, mode=0o700)
    problems: list[str] = []
    try:
        where = location_problem(st)
        if where:
            raise RurbotError(where)
        if st["memory"].get("recovery_needed"):  # never let an unfinished restore or rollback count as complete
            problems.append("memory needs recovery: " + st["memory"]["recovery_needed"][:200])
        try:
            chats = copy_hermes_db(paths, d / CHATS)
        except sqlite3.Error as exc:
            chats = {"copied": False, "why": str(exc)[:200]}
        if not chats.get("copied") and (paths.hermes_home / "state.db").exists():
            problems.append(f"chat database not copied ({chats.get('why')})")
        try:
            # A lower bound, sampled BEFORE pg_dump: later additions belong to the next backup.
            have = counts(paths, st, d / CHATS)
        except Exception as exc:  # noqa: BLE001 — files still go into the backup
            have = {}
            problems.append(f"memory could not be counted ({str(exc)[:120]})")
        try:
            dump_memory(paths, st, d / DUMP)
        except (OSError, subprocess.CalledProcessError, RurbotError) as exc:
            (d / DUMP).unlink(missing_ok=True)  # never upload half a copy
            problems.append(f"memory database not copied ({str(getattr(exc, 'stderr', '') or exc)[-200:]})")
        # "complete" only if the copies are really there at upload time
        expected = [("memory database", DUMP, True), ("chat database", CHATS, (paths.hermes_home / "state.db").exists())]
        for what, name, wanted in expected:
            if wanted and not (d / name).is_file() and not any(p.startswith(f"{what} not copied") for p in problems):
                problems.append(f"{what} not copied (the copy is missing)")
        skip = [str(paths.home / s) for s in SKIP] + SKIP_ANYWHERE
        for again in (True, False):
            about = {"format": FORMAT, "created": now, "why": why, "rurbot": __version__,
                     "hindsight": st["hindsight"].get("version", ""), "hermes_commit": st["hermes"].get("commit", ""),
                     "home": str(paths.home), "problems": problems, "counts": have}
            (d / ABOUT).write_text(json.dumps(about, indent=2))
            kind = "partial" if problems else "complete"
            args = ["backup", "--json", "--tag", "rurbot", "--tag", kind, "--tag", why]
            for s in skip:
                args += ["--exclude", s]
            cp = _restic(paths, st, *args, str(paths.home), check=False)
            snap = next((j.get("snapshot_id", "") for j in map(_json, cp.stdout.splitlines())
                         if j.get("message_type") == "summary"), "")
            if cp.returncode == 0:
                break
            said = f"{cp.stdout}\n{cp.stderr}"
            unread = [j["item"] for j in map(_json, said.splitlines()) if j.get("message_type") == "error" and j.get("item")]
            if cp.returncode != 3 or not again or not unread:
                raise RurbotError(f"the backup tool failed ({cp.returncode}): {redact.redact(said[-600:])}")
            # some files couldn't be read (Windows keeps files in use to their program): that backup calls itself
            # complete, so another one takes its place, which names what is missing
            if snap:
                _restic(paths, st, "forget", snap, check=False)
            skip += [re.sub(r"[\[*?]", "?", f) for f in unread]  # restic takes them for patterns
            problems.append("not copied (in use by another program, or not allowed to be read): "
                            + ", ".join(Path(f).name for f in unread[:5])
                            + (f" and {len(unread) - 5} more" if len(unread) > 5 else ""))
        if not snap:
            raise RurbotError("the backup tool didn't report a finished backup")
    except Exception as exc:
        _status(paths, st, last_error=f"{now[:16]}: {str(exc)[:300]}")
        raise
    finally:
        shutil.rmtree(d, ignore_errors=True)  # the copies live in the backup, not on this disk
    done: dict[str, Any] = {"last_success": now, "last_snapshot": snap[:8], "last_kind": kind,
                            "last_omissions": problems, "last_error": ""}
    if kind == "complete":
        done["last_complete"] = now
        _restic(paths, st, "tag", "--remove", "newest-complete", "--tag", "newest-complete", check=False)
        _restic(paths, st, "tag", "--add", "newest-complete", snap, check=False)
        # tagging gives a restic snapshot a new id: report the one the backup list shows
        cp = _restic(paths, st, "snapshots", "--json", "--tag", "newest-complete", "latest", check=False)
        latest = json.loads(cp.stdout or "[]") if cp.returncode == 0 else []
        if latest:
            snap = latest[-1].get("id", snap)
            done["last_snapshot"] = snap[:8]
    _status(paths, st, **done)
    # retention; the newest complete backup always stays, also after a run of partial ones
    _restic(paths, st, "forget", "--tag", "rurbot", "--keep-daily", "14", "--keep-weekly", "8",
            "--keep-monthly", "24", "--keep-tag", "newest-complete", "--prune", check=False)
    (ok if kind == "complete" else warn)(f"backup {snap[:8]} {kind}" + (f": {'; '.join(problems)}" if problems else ""))
    return snap


def first_backup(paths: Paths, st: dict[str, Any]) -> dict[str, Any]:
    """Right after a backup location is set: back up, and read the result back."""
    run_backup(paths, st, "first")
    return verify_latest(paths, st)


def inside(path: PurePath) -> str:
    """How restic names this path in a backup: C:\\Users is /C/Users."""
    return "/" + path.as_posix().replace(":", "", 1).lstrip("/") if path.drive else path.as_posix()


def verify_latest(paths: Paths, st: dict[str, Any]) -> dict[str, Any]:
    """Read back what the newest backup says about itself and let restic check the repository."""
    snaps = list_snapshots(paths, st)
    if not snaps:
        raise RurbotError("there is no backup to check yet")
    sid = snaps[-1]["short_id"]
    cp = _restic(paths, st, "dump", sid, inside(staging(paths) / ABOUT), check=False)
    if cp.returncode != 0:
        raise RurbotError(f"backup {sid} was made by an earlier rurbot; make a new one with `rurbot backup now`")
    about = json.loads(cp.stdout)
    _restic(paths, st, "check")
    return {"snapshot": sid, "complete": not about.get("problems"), "omissions": about.get("problems", [])}


def list_snapshots(paths: Paths, st: dict[str, Any]) -> list[dict[str, Any]]:
    return json.loads(_restic(paths, st, "snapshots", "--json").stdout or "[]")


def extract(paths: Paths, st: dict[str, Any], target: Path, snapshot: str = "latest",
            location: str | None = None, key: str | None = None) -> Path:
    """Unpack a backup's files into target (nothing else). On a new computer give the location and the key.
    "latest" is the newest complete backup; only if there is none, the newest of any kind."""
    import tempfile
    target.mkdir(parents=True, exist_ok=True)
    repo = location or st["backup"].get("repo")
    if not repo:
        raise RurbotError("where are the backups? give --from <folder or restic URL>")
    pf = password_file(paths)
    tmp = None
    if key or not pf.exists():
        if not key:
            raise RurbotError("this computer doesn't have the backup key; type the recovery key when asked")
        fd, tmp = tempfile.mkstemp(prefix="rurbot-key-")
        with os.fdopen(fd, "w") as fh:
            fh.write(key.strip())
        pf = Path(tmp)
    try:
        env = {"RESTIC_REPOSITORY": repo, "RESTIC_PASSWORD_FILE": str(pf), **_cache_env(paths)}
        which = [snapshot]
        if snapshot == "latest":
            cp = run([str(paths.tool("restic")), "snapshots", "--json", "--tag", "complete", "latest"], env=env,
                     capture=True, check=False, timeout=600)
            if cp.returncode == 0 and json.loads(cp.stdout or "[]"):
                which = ["latest", "--tag", "complete"]
            else:
                warn("this backup location has no complete backup; using the newest partial one")
        if WINDOWS:
            # without the folders above rurbot's own: their rights would come along, and only administrators may set
            # those, so the restore would fail
            cp = run([str(paths.tool("restic")), "snapshots", "--json", *which], env=env, capture=True, timeout=600)
            snap = max(json.loads(cp.stdout or "[]"), key=lambda s: s.get("time", ""), default=None)
            if not snap:
                raise RurbotError(f"there is no backup {snapshot} at {repo}")
            home = snap["paths"][0]
            which = [f"{snap['id']}:{inside(PureWindowsPath(home) if home[1:2] == ':' else PurePosixPath(home))}"]
        run([str(paths.tool("restic")), "restore", *which, "--target", str(target)], env=env, capture=True,
            timeout=7200)
    except RurbotError as exc:
        if "wrong password" in str(exc):
            raise RurbotError("that key doesn't open the backups at " + repo + "; check it and try again") from None
        raise
    finally:
        if tmp:
            os.unlink(tmp)
    return target
