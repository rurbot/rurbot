# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""`rurbot self …`: how the agent manages itself so the user never has to.

Every change is a transaction: restore point -> change -> quick check -> automatic revert on failure ->
entry in the change log. `rurbot self undo` reverses the last change (or a named one).

Approval is not done here: rurbot's Hermes plugin (installed by `install_guard`) sends the risky
commands to Hermes' own approval prompt, which the model can't answer for the user."""

from __future__ import annotations

import copy
import hashlib
import json
import re
import os
import shutil
import subprocess
import sys
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from . import bundle as bundle_mod, datarepo, hermes, processes, runner, state as state_mod, windows
from .files import wait_for
from .memory import server
from .paths import Paths
from .proc import RurbotError, ok, say, warn
from .standing import bullets as _bullets, section as _section

UPGRADE_POLICIES = ("ask", "notify")  # upgrades are never installed without the user's yes
PACK_HINTS = {  # main use -> packs that serve it
    "research": ["search", "browser"], "browsing": ["browser"], "coding": ["coding"],
    "sysadmin": ["sysadmin"], "servers": ["sysadmin"], "voice": ["voice"], "computer": ["computer-use"],
}


# ------------------------------------------------------------------------------ change log + transactions
def _changes_dir(paths: Paths) -> Path:
    return paths.home / "state" / "changes"


def _log_file(paths: Paths) -> Path:
    return _changes_dir(paths) / "log.jsonl"


def _lock_file(paths: Paths) -> Path:
    return _changes_dir(paths) / ".lock"


def _config_files(paths: Paths) -> list[Path]:
    """Settings files a change may touch besides rurbot.toml (which is reverted key by key instead)."""
    return [paths.hermes_home / "config.yaml", paths.hermes_home / ".env", paths.hermes_home / "SOUL.md", paths.hs_env]


def _append_log(paths: Paths, entry: dict[str, Any]) -> None:
    _changes_dir(paths).mkdir(parents=True, exist_ok=True)
    line = (json.dumps(entry, ensure_ascii=False) + "\n").encode("utf-8")
    with _log_file(paths).open("a+b") as f:
        if f.seek(0, os.SEEK_END):  # a crash left half a line: end it, so this entry stays on its own
            f.seek(-1, os.SEEK_END)
            if f.read(1) != b"\n":
                line = b"\n" + line
        f.write(line)


def history(paths: Paths) -> list[dict[str, Any]]:
    f = _log_file(paths)
    if not f.exists():
        return []
    out = []
    for line in f.read_bytes().split(b"\n"):
        try:
            entry = json.loads(line)
        except ValueError:  # empty, or damaged by a crash: the other changes stay usable
            continue
        if isinstance(entry, dict) and "id" in entry:
            out.append(entry)
    return out


def _new_id() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")[:-3]


_DEPTH = 0  # a change is running in this process


@contextmanager
def _locked(paths: Paths):
    """One change at a time, across processes (the assistant, a background pack install, the nightly job)."""
    lock = _lock_file(paths)
    lock.parent.mkdir(parents=True, exist_ok=True)
    with _FileLock(lock):
        yield


class _FileLock:
    def __init__(self, path: Path):
        self.path = path

    def __enter__(self):
        self.f = self.path.open("a+")
        wait_for(self.f)
        return self

    def __exit__(self, *exc):
        self.f.close()


@dataclass
class _Tx:
    """What one change may touch, as it was before: rurbot.toml (as a dict), other settings files (bytes, kept in
    memory only, since they hold keys) and the data repo's files (blob ids; the contents are in git's object store)."""
    cid: str
    summary: str
    st_before: dict[str, Any]
    cfg_before: dict[Path, bytes | None]
    data_before: dict[str, str] | None
    head_before: str = ""
    st: dict[str, Any] | None = None
    writes: dict[Path, list] | None = None  # settings files this change wrote (runner.tracking)
    keys: dict[str, dict[str, Any]] | None = None  # settings keys it set (hermes.recording)

    def journal(self, paths: Paths) -> Path:
        return _changes_dir(paths) / self.cid / "journal.json"


def _settings_prints(paths: Paths) -> dict[str, str]:
    """Settings file -> fingerprint (never its contents: they hold keys)."""
    return {str(f): datarepo.blob_id(f.read_bytes()) if f.exists() else ""
            for f in [paths.state_file, *_config_files(paths)]}


def _begin(paths: Paths, cid: str, summary: str, undo: dict[str, Any] | None = None) -> _Tx:
    data = None
    if datarepo.is_repo(paths):
        datarepo.keep_preimages(paths)
        data = datarepo.fingerprint(paths)
        datarepo.store_missing(paths, data)
    tx = _Tx(cid, summary, copy.deepcopy(state_mod.load(paths.state_file)),
             {f: (f.read_bytes() if f.exists() else None) for f in _config_files(paths)}, data)
    if data is not None:
        tx.head_before = datarepo.head(paths)
    j = tx.journal(paths)
    j.parent.mkdir(parents=True, exist_ok=True)
    # the inverse goes in too: if this process dies, the next change can take back a half-installed pack
    j.write_text(json.dumps({"id": cid, "summary": summary, "data": data or {}, "undo": undo or {},
                             "settings": _settings_prints(paths)},
                            ensure_ascii=False))
    return tx


def _end(paths: Paths, tx: _Tx) -> None:
    shutil.rmtree(tx.journal(paths).parent, ignore_errors=True)


def _changed_files(paths: Paths, tx: _Tx) -> dict[str, list[str | None]]:
    """Data files this change touched: relative path -> [blob before, blob after] (None = no file)."""
    if tx.data_before is None:
        return {}
    files = {}
    for path, writes in (tx.writes or {}).items():
        if not path.is_relative_to(paths.data):
            continue
        rel = path.relative_to(paths.data).as_posix()
        if writes[0][0] == writes[-1][1]:
            continue  # includes ignored local files preserved when a skill is replaced
        before = tx.data_before.get(rel)
        last = writes[-1][1]
        after = datarepo.blob_id(last) if last is not None else None
        if before != after:
            files[rel] = [before, after]
    return files


def _unchanged(paths: Paths, files: dict) -> None:
    changed = [r for r, (_b, after) in files.items() if datarepo.current_blob(paths, r) != after]
    if changed:
        raise RurbotError("these files were changed since, so continuing would overwrite that: " + ", ".join(changed)
                          + ". Say what you'd like changed instead.")


def _recover_interrupted(paths: Paths) -> None:
    """A change whose process died leaves its journal behind. Say which files it may have half-changed; don't
    guess what to put back (the user may have edited them since)."""
    root = _changes_dir(paths)
    if not root.exists():
        return
    for j in sorted(root.glob("*/journal.json")):
        try:
            info = json.loads(j.read_text(encoding="utf-8"))
        except ValueError:
            info = {"id": j.parent.name, "summary": "?", "data": {}}
        before = info.get("data") or {}
        now = datarepo.fingerprint(paths) if datarepo.is_repo(paths) else {}
        files = sorted(r for r in set(before) | set(now) if before and before.get(r) != now.get(r))
        took_back = _take_back_pack(paths, (info.get("undo") or {}).get("pack_remove"))
        then, today = info.get("settings"), _settings_prints(paths)  # after the pack was taken back
        settings = sorted(Path(f).name for f, was in (then or {}).items() if today.get(f, "") != was)
        _append_log(paths, {"id": info.get("id", j.parent.name), "ts": str(info.get("id", ""))[:15],
                            "summary": info.get("summary", "?"), "kind": "interrupted", "status": "interrupted",
                            "files": files, "previous": {r: before.get(r) for r in files}, "settings": settings})
        warn(f"an earlier change ({info.get('summary', '?')}) was interrupted"
             + (f"; these files may be half-changed: {', '.join(files)}" if files else "; no memory files were touched")
             + (f". {took_back}" if took_back else "")
             + (f". Check these settings files that differ from before: {', '.join(settings)} (`rurbot doctor`)."
                if settings else ". Its settings files are as before." if then is not None
                else ". Settings files may also need a look (`rurbot doctor`)."))
        shutil.rmtree(j.parent, ignore_errors=True)


def _take_back_pack(paths: Paths, name: str | None) -> str:
    """A pack install that died halfway: its own removal takes away what it did, and the settings it recorded
    as it went go back (keeping any the user changed since). Returns what to tell the user ('' = nothing to do)."""
    if not name:
        return ""
    from . import packs
    try:
        packs.remove(paths, state_mod.load(paths.state_file), name, quiet=True)
    except Exception as exc:  # noqa: BLE001 - say what's left instead of failing the new change
        return f"The half-installed {name} pack couldn't be taken away fully ({exc}); ask to remove the {name} pack"
    return f"The half-installed {name} pack was taken away again and the settings it changed were put back"


def _only_ours(before: bytes | None, writes: list, cur: bytes | None) -> bool:
    """The file holds exactly what this change wrote: nobody else saved it before, between or after its writes."""
    for start, end in writes:
        if start != before:
            return False
        before = end
    return cur == before


def _put_back_config(paths: Paths, keys: dict[str, dict[str, Any]]) -> bool:
    """Each setting this change set goes back, unless it was changed again. False: something couldn't be."""
    done = True
    for key, rec in keys.items():
        if rec.get("env") or rec["old"] == rec["new"]:
            continue
        now = hermes.get_key(hermes.read_config(paths), key)
        if now == rec["old"]:
            continue
        if now != rec["new"]:
            done = False
            continue
        if rec["old"] is None:
            hermes.config_unset(paths, key)
        else:
            hermes.config_set(paths, key, rec["old"])
        done = done and hermes.get_key(hermes.read_config(paths), key) == rec["old"]
    return done


def _put_back_env(paths: Paths, keys: dict[str, dict[str, Any]]) -> bool:
    f = paths.hermes_home / ".env"
    cur = runner.read_env_file(f)
    done, dirty = True, False
    for name, rec in keys.items():
        if not rec.get("env"):
            continue
        key = name[4:]
        old = rec["keep"] if rec["was_set"] else None
        if cur.get(key) == old:
            continue
        if key not in cur or hashlib.sha256(cur[key].encode()).hexdigest() != rec["new_sha"]:
            done = False  # changed again since: that value stays
            continue
        if old is None:
            cur.pop(key)
        else:
            cur[key] = old
        dirty = True
    if dirty:
        runner.write_env_file(f, cur)
    return done


def _put_back(paths: Paths, tx: _Tx) -> list[str]:
    """Undo what this change did, and only that. Returns what couldn't be put back (empty = all of it)."""
    left: list[str] = []
    # rurbot.toml: only the keys this change set; anything another process saved meanwhile stays
    if tx.st is not None:
        before = state_mod.leaves(tx.st_before)
        keys = sorted(state_mod.own_changes(tx.st))
        if keys:
            cur = state_mod.load(paths.state_file)
            for k in keys:
                _put(cur, k, before.get(k, _MISSING))
            state_mod.save(paths.state_file, cur)
            now = state_mod.leaves(state_mod.load(paths.state_file))
            left += [f"rurbot.toml:{k}" for k in keys if now.get(k, _MISSING) != before.get(k, _MISSING)]
    soul = paths.hermes_home / "SOUL.md"
    redo_soul = False
    for f, data in tx.cfg_before.items():
        cur = f.read_bytes() if f.exists() else None
        writes = (tx.writes or {}).get(f)
        if cur == data or not writes:  # not written by this change: what someone else saved there stays
            continue
        try:
            if _only_ours(data, writes, cur):
                if data is None:
                    f.unlink()
                else:
                    f.write_bytes(data)
            elif f == soul:
                redo_soul = True  # after the rules are back: only rurbot's own section is rewritten
            elif f == paths.hermes_home / "config.yaml":
                if not _put_back_config(paths, tx.keys or {}):
                    left.append(f.name)
            elif f == paths.hermes_home / ".env":
                if not _put_back_env(paths, tx.keys or {}):
                    left.append(f.name)
            else:
                left.append(f.name)
        except Exception:  # noqa: BLE001  (say so instead of stopping half way)
            left.append(f.name)
    files = _changed_files(paths, tx)
    restored = []
    for rel, (before, after) in files.items():
        try:
            if datarepo.current_blob(paths, rel) == after:
                datarepo.put_file(paths, rel, before)
                restored.append(rel)
            if datarepo.current_blob(paths, rel) != before:
                left.append(rel)
        except Exception:  # noqa: BLE001
            left.append(rel)
    if redo_soul:
        try:
            hermes.write_soul(paths, state_mod.load(paths.state_file))
        except Exception:  # noqa: BLE001
            left.append(soul.name)
    if restored and datarepo.head(paths) != tx.head_before:  # it was committed
        try:
            datarepo.commit_paths(paths, f"rurbot self: put back ({tx.summary} failed)", restored)
        except Exception as exc:  # noqa: BLE001
            warn(f"the files were put back but not versioned: {exc}")
    return left


class NotPutBack(RurbotError):
    """A change failed and some of it could not be undone: nothing else should be tried on top of it."""


def change(paths: Paths, summary: str, fn: Callable[[dict[str, Any]], None], *, kind: str = "settings",
           undo: dict[str, Any] | None = None, check: Callable[[dict[str, Any]], None] | None = None) -> str:
    """Run one change as a transaction and log it. Returns the change id.

    A change owns what it touched: the rurbot.toml keys it set, the settings files it rewrote and the memory files
    it changed. If it fails, exactly those are put back (and checked); other work in the same files' folders,
    staged or not, stays as it was. Undo later reverses only this change, and refuses when its files changed since."""
    global _DEPTH
    if _DEPTH:
        raise RurbotError(f"'{summary}' was started inside another change; nothing was done")
    with _locked(paths):
        _DEPTH += 1
        tx = None
        try:
            _recover_interrupted(paths)
            cid = _new_id()
            tx = _begin(paths, cid, summary, undo)
            hs_before = tx.cfg_before.get(paths.hs_env)
            st = state_mod.load(paths.state_file)
            tx.st = st
            with runner.tracking() as tx.writes, hermes.recording() as tx.keys:
                try:
                    fn(st)
                    state_mod.save(paths.state_file, st)
                    files = _changed_files(paths, tx)
                    if files:
                        _unchanged(paths, files)
                        datarepo.commit_paths(paths, f"rurbot self: {summary}", list(files))
                    (check or _quick_check)(st)
                except Exception as exc:
                    hs_changed = (paths.hs_env.read_bytes() if paths.hs_env.exists() else None) != hs_before
                    # a pack that didn't make it: its own removal takes away its files first (venvs, downloads)
                    took_back = _take_back_pack(paths, (undo or {}).get("pack_remove"))
                    left = _put_back(paths, tx)
                    if took_back and "couldn't" in took_back:
                        left.append(f"the {undo['pack_remove']} pack's files (ask to remove the pack)")
                    if (undo or {}).get("setting"):
                        _follow_setting(paths, undo["setting"])
                    if hs_changed:
                        try:
                            server.ensure_running(paths, state_mod.load(paths.state_file), restart=True)
                        except Exception as rexc:  # noqa: BLE001
                            left.append(f"memory server restart ({rexc})")
                    _append_log(paths, {"id": cid, "ts": cid[:15], "summary": summary, "kind": kind,
                                        "status": "partly reverted" if left else "reverted", "error": str(exc)[:300],
                                        **({"left": left} if left else {})})
                    if left:
                        raise NotPutBack(f"couldn't {summary} ({exc}). Some of it could not be put back: "
                                          f"{', '.join(left)}. Nothing else was touched; `rurbot doctor` shows what to do."
                                          ) from exc
                    raise RurbotError(f"couldn't {summary}; everything it changed was put back ({exc})") from exc
            entry = {"id": cid, "ts": cid[:15], "summary": summary, "kind": kind, "status": "done", "undo": undo or {}}
            if files:
                entry["files"] = files
            _append_log(paths, entry)
        finally:
            _DEPTH -= 1
            if tx is not None:
                _end(paths, tx)
    ok(summary + f"  (undo: rurbot self undo {cid})")
    return cid


def _quick_check(st: dict[str, Any]) -> None:
    paths = Paths.default()
    hermes.read_config(paths)  # config must still parse


NOT_UNDOABLE = ("undo", "forget", "migration", "interrupted")


def _active(paths: Paths) -> list[dict[str, Any]]:
    """Done changes that can still be undone, oldest first."""
    log = history(paths)
    undone = {e.get("undoes") for e in log if e.get("kind") == "undo"}
    return [e for e in log if e.get("status") == "done" and e.get("kind") not in NOT_UNDOABLE
            and not str(e.get("kind", "")).startswith("undo") and e["id"] not in undone]


def _undo_files(paths: Paths, target: dict[str, Any], summary: str, soul: bool) -> None:
    files = target.get("files") or {}
    missing = [r for r, (before, _a) in files.items() if before and not datarepo.has_blob(paths, before)]
    if missing:
        raise RurbotError("the earlier version of " + ", ".join(missing) + " is no longer stored, so this can't be undone")

    def fn(st):
        _unchanged(paths, files)
        for rel, (before, _after) in files.items():
            with runner.writing(paths.data / rel):
                datarepo.put_file(paths, rel, before)
        if soul:
            hermes.write_soul(paths, st)
    change(paths, summary, fn, kind="undo-files")


def undo(paths: Paths, cid: str | None = None) -> str:
    log = history(paths)
    if cid and any(e["id"] == cid and e.get("kind") == "forget" for e in log):
        raise RurbotError("forgetting can't be undone (that is the point of it)")
    done = _active(paths)
    if not done:
        raise RurbotError("nothing to undo")
    target = next((e for e in done if e["id"] == cid), None) if cid else done[-1]
    if target is None:
        raise RurbotError(f"no change {cid} to undo (see `rurbot self log`)")
    action = target.get("undo") or {}
    if target.get("undo_lost") or not action:
        raise RurbotError("this change can't be undone any more (it mentioned something that was forgotten, or "
                          "it was made by an older rurbot); say what you'd like changed instead")
    later = [e for e in done if e["id"] > target["id"]]
    summary = f"undo: {target['summary']}"
    if action.get("setting"):
        key = action["setting"]
        clash = [e for e in later if (e.get("undo") or {}).get("setting") == key]
        if clash:
            raise RurbotError(f"{key} was changed again later; undo that first: " + ", ".join(e["id"] for e in clash))
        old = action.get("old") or {}
        if not old:
            raise RurbotError("this change was made by an older rurbot and can't be undone; say what you'd like instead")

        def fn(st):
            _unchanged(paths, target.get("files") or {})
            for dotted, value in old.items():
                _put(st, dotted, value)
            state_mod.save(paths.state_file, st)
            _apply_side_effects(paths, key, st)
        change(paths, summary, fn, kind="undo-setting", undo={"setting": key, "old": _get_many(paths, key)})
    elif action.get("files"):
        _undo_files(paths, target, summary, soul=bool(action.get("soul")))
    elif "rule_remove" in action or "rule_add" in action:  # entries written by an older rurbot
        def fn(st):
            if "rule_remove" in action:
                _rules_remove(paths, action["rule_remove"])
            else:
                _rules_insert(paths, action["rule_add"], int(action.get("position", 10_000)))
            hermes.write_soul(paths, st)
        change(paths, summary, fn, kind="undo-rule")
    elif action.get("pack_remove"):
        from . import packs
        packs.remove(paths, state_mod.load(paths.state_file), action["pack_remove"])
    elif action.get("pack_add"):
        from . import packs
        packs.install(paths, state_mod.load(paths.state_file), action["pack_add"])
    elif action.get("rollback"):
        from . import upgrade
        point = action["rollback"]
        pts = upgrade.list_points(paths)
        if not pts or point != pts[-1].name or any(e.get("kind") == "update" for e in later):
            raise RurbotError("this change has no matching latest rollback point; use Repair to review updates")
        if upgrade.rollback(paths, state_mod.load(paths.state_file), point):
            raise RurbotError("rollback checks failed; use Repair before trying again")
    elif "backup" in action:
        def fn(st):
            st["backup"].update(action["backup"])
        change(paths, summary, fn, kind="undo-backup", check=lambda st: None)
    elif "onboarding_done" in action:
        def fn(st):
            st.setdefault("onboarding", {})["done"] = action["onboarding_done"]
        change(paths, summary, fn, kind="undo-onboarding")
    elif action.get("revert_data"):
        # older entries undid a whole commit range, which also reverted other work made in between
        raise RurbotError("this change was made by an older rurbot and can't be undone safely; "
                          "say what you'd like changed instead")
    else:
        raise RurbotError("rurbot doesn't know how to undo this change")
    _append_log(paths, {"id": _new_id(), "summary": summary, "kind": "undo", "status": "done",
                        "undoes": target["id"]})
    return f"undone: {target['summary']}"


# ------------------------------------------------------------------------------ settings
def _set_user_name(st, v):
    st["user"]["name"] = v
    st["user"]["name_from"] = "user"


def _set_aliases(st, v):
    st["user"]["aliases"] = [a.strip() for a in v.split(",") if a.strip()]


def _set_uses(st, v):
    st["user"]["uses"] = [a.strip() for a in v.split(",") if a.strip()]


def _set_agent_name(st, v):
    st.setdefault("agent", {})["name"] = v


def _set_policy(st, v):
    if v == "auto":
        raise RurbotError("upgrades aren't installed automatically: with 'ask' rurbot asks once when one is ready, "
                          "with 'notify' it only mentions it")
    if v not in UPGRADE_POLICIES:
        raise RurbotError(f"upgrade policy must be one of {', '.join(UPGRADE_POLICIES)}")
    st.setdefault("upgrades", {})["policy"] = v


def _set_auto_rollback(st, v):
    st.setdefault("upgrades", {})["auto_rollback"] = _bool(v)


def _set_backup_time(st, v):
    m = re.fullmatch(r"([01]?\d|2[0-3])[:.]([0-5]\d)", str(v).strip())
    if not m:
        raise RurbotError("give the daily backup time as HH:MM, for example 22:30")
    st.setdefault("backup", {})["time"] = f"{int(m.group(1)):02d}:{m.group(2)}"


def _set_lan(st, v):
    st.setdefault("network", {})["allow_lan"] = _bool(v)


def _set_model(st, v):
    st["model"]["model"] = v


def _set_memory_model(st, v):
    if server.chosen_route(st)[0] is None:
        raise RurbotError("memory has no AI service, so a model alone changes nothing. Choose the service first: in rurbot "
                          "Repair under \"Memory uses\", or with `rurbot setup --memory-provider <id>`")
    st["memory"]["llm_model"] = v


def _set_limit(st, v):
    from . import spending
    st["spending"]["monthly_limit"] = spending.parse_limit(v)


def _set_reranker(st, v):
    v = str(v).strip().lower()
    if v not in ("auto", "onnx", "rrf"):
        raise RurbotError("use auto, onnx (the re-ranking model) or rrf (plain rank fusion, fast on small machines)")
    st["memory"]["reranker"] = v


def _set_voice(st, v):
    st.setdefault("voice", {})["voice"] = v


def _set_tz(st, v):
    st["user"]["timezone"] = v


def _set_lang(st, v):
    st["user"]["language"] = v


def _bool(v: str) -> bool:
    if str(v).lower() in ("1", "true", "yes", "on"):
        return True
    if str(v).lower() in ("0", "false", "no", "off"):
        return False
    raise RurbotError("use yes or no")


SETTINGS: dict[str, tuple[str, Callable]] = {
    "user.name": ("what rurbot calls you", _set_user_name),
    "user.aliases": ("other names for you (comma separated)", _set_aliases),
    "user.uses": ("what you mainly use rurbot for (comma separated)", _set_uses),
    "user.timezone": ("your time zone", _set_tz),
    "user.language": ("the language rurbot speaks", _set_lang),
    "agent.name": ("the assistant's name", _set_agent_name),
    "upgrades.policy": ("how upgrades are handled: ask or notify", _set_policy),
    "upgrades.auto_rollback": ("go back automatically when an upgrade fails its checks (yes/no)",
                               _set_auto_rollback),
    "network.allow_lan": ("whether web tools may reach your home network (yes/no)", _set_lan),
    "backup.time": ("when the daily maintenance and backup run (HH:MM, this computer's time)", _set_backup_time),
    "model.model": ("the model used, within your current AI service", _set_model),
    "memory.model": ("the model memory uses to pull out facts", _set_memory_model),
    "memory.reranker": ("how memory orders what it finds: auto, onnx or rrf (auto skips the slow model on "
                        "2 cores or fewer)", _set_reranker),
    "voice.voice": ("the speaking voice (voice pack)", _set_voice),
    "spending.monthly_limit": ("the most pay-per-use AI services may cost per month, in US dollars", _set_limit),
}


# where each setting lives in rurbot.toml (what an undo puts back)
SETTING_PATHS = {
    "user.name": ("user.name", "user.name_from"), "user.aliases": ("user.aliases",), "user.uses": ("user.uses",),
    "user.timezone": ("user.timezone",), "user.language": ("user.language",), "agent.name": ("agent.name",),
    "upgrades.policy": ("upgrades.policy",), "upgrades.auto_rollback": ("upgrades.auto_rollback",),
    "network.allow_lan": ("network.allow_lan",), "backup.time": ("backup.time",),
    "model.model": ("model.model",), "memory.model": ("memory.llm_model",), "voice.voice": ("voice.voice",),
    "memory.reranker": ("memory.reranker",), "spending.monthly_limit": ("spending.monthly_limit",),
}
_MISSING = {"__missing__": True}


def _get(st: dict[str, Any], dotted: str) -> Any:
    cur: Any = st
    for part in dotted.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return _MISSING
        cur = cur[part]
    return cur


def _put(st: dict[str, Any], dotted: str, value: Any) -> None:
    *parents, last = dotted.split(".")
    cur = st
    for part in parents:
        cur = cur.setdefault(part, {})
    if value == _MISSING:
        cur.pop(last, None)
    else:
        cur[last] = value


def _get_many(paths: Paths, key: str) -> dict[str, Any]:
    st = state_mod.load(paths.state_file)
    return {d: _get(st, d) for d in SETTING_PATHS[key]}


def _reschedule(paths: Paths) -> None:
    from . import schedule
    if schedule.installed(paths):
        schedule.install(paths)


def _follow_setting(paths: Paths, key: str | None) -> None:
    """After an automatic revert: what the settings files don't hold follows the setting again
    (the assistant's name in the app's profile, launcher, menu entry and the theme)."""
    if key == "backup.time":
        _reschedule(paths)
        return
    if key == "memory.reranker":
        st = state_mod.load(paths.state_file)
        if server.configure(paths, st):
            server.ensure_running(paths, st, restart=True)
        return
    if key != "agent.name":
        return
    from . import brand, desktop
    st = state_mod.load(paths.state_file)
    try:
        desktop.rename(paths, st)
        brand.write_skin(paths, st)
    except Exception as exc:  # noqa: BLE001  (the restore itself succeeded; say what didn't follow)
        warn(f"the app or theme may still show the old name ({exc}); `rurbot self set agent.name` fixes it")


def _apply_side_effects(paths: Paths, key: str, st: dict[str, Any]) -> None:
    if key in ("user.name", "user.aliases"):
        _write_identity(paths, st)
    if key in ("user.name", "agent.name", "user.uses", "user.language"):
        hermes.write_soul(paths, st)
    if key == "agent.name":
        from . import brand, desktop
        desktop.rename(paths, st)
        brand.write_skin(paths, st)
    if key == "network.allow_lan":
        hermes.config_set(paths, "security.allow_private_urls", st["network"]["allow_lan"])
    if key in ("model.model", "memory.model"):
        from . import spending
        spending.refresh(paths, st)
    if key == "spending.monthly_limit":
        from . import spending
        spending.check_memory(paths)  # memory may go on, or has to stop
    if key == "model.model":
        hermes.config_set(paths, "model.default", st["model"]["model"])
        from .setup import _refresh_dependents
        _refresh_dependents(paths, st)
    if key in ("memory.model", "memory.reranker"):
        if server.configure(paths, st):
            server.ensure_running(paths, st, restart=True)
    if key == "memory.model":
        why = server.llm_problem(paths, st)
        if why:
            raise RurbotError(f"memory can't use the model {st['memory']['llm_model']!r}: {why}")
    if key == "backup.time":
        _reschedule(paths)
    if key == "voice.voice":
        if "voice" not in st.get("packs", {}).get("installed", []):
            raise RurbotError("the voice pack isn't installed yet (`rurbot self pack add voice`)")
        hermes.config_set(paths, "tts.openai.voice", st["voice"]["voice"])
    if key == "user.timezone":
        hermes.config_set(paths, "timezone", st["user"]["timezone"])


def _write_identity(paths: Paths, st: dict[str, Any]) -> None:
    with runner.writing(datarepo.own(paths, paths.wiki / "me" / "identity.md")):
        datarepo.update_identity(paths, st["user"]["name"], st["user"].get("aliases", []))


def set_setting(paths: Paths, key: str, value: str) -> str:
    if key not in SETTINGS:
        raise RurbotError(f"unknown setting {key!r}; one of: {', '.join(SETTINGS)}")
    label, setter = SETTINGS[key]

    if key == "network.allow_lan":
        _require_guard(paths, "change home-network access")

    def fn(st):
        setter(st, value)
        state_mod.save(paths.state_file, st)
        _apply_side_effects(paths, key, st)
    return change(paths, f"set {label} to {value!r}", fn, undo={"setting": key, "old": _get_many(paths, key)})


# ------------------------------------------------------------------------------ rules
def rules_file(paths: Paths) -> Path:
    return datarepo.own(paths, paths.wiki / "me" / "rules.md")


def rules(paths: Paths) -> list[str]:
    lines = _rule_lines(paths)
    return [lines[i][2:].strip() for i in _bullets(lines)]


RULES_HEADER = ("---\ntype: rules\nauthority: user\n---\n# Standing rules\n\n"
                "The user's own rules for the assistant. They override anything the assistant inferred.\n\n")


def _rule_lines(paths: Paths) -> list[str]:
    f = rules_file(paths)
    return f.read_text(encoding="utf-8").splitlines(keepends=True) if f.exists() else []


def _save_rule_lines(paths: Paths, lines: list[str]) -> None:
    f = rules_file(paths)
    f.parent.mkdir(parents=True, exist_ok=True)
    with runner.writing(f):
        f.write_text("".join(lines), encoding="utf-8")


def _rules_add(paths: Paths, text: str) -> None:
    """Add one rule line after the last rule; the rest of the page (prose, front matter) stays as it is."""
    lines = _rule_lines(paths)
    if not lines:
        _save_rule_lines(paths, [RULES_HEADER, f"- {text}\n"])
        return
    bullets = _bullets(lines)
    placeholder = next((i for i in bullets if lines[i].strip() == "- (none yet)"), None)
    if placeholder is not None:
        lines[placeholder] = f"- {text}\n"
    elif bullets:
        last = bullets[-1]
        if not lines[last].endswith("\n"):
            lines[last] += "\n"
        lines.insert(last + 1, f"- {text}\n")
    else:  # at the end of the section, set off by blank lines
        section = _section(lines)
        at = section.stop
        while at > section.start and not lines[at - 1].strip():
            at -= 1
        if at and not lines[at - 1].endswith("\n"):
            lines[at - 1] += "\n"
        new = ["\n", f"- {text}\n"] if at and lines[at - 1].strip() else [f"- {text}\n"]
        if at == section.stop and at < len(lines):
            new.append("\n")
        lines[at:at] = new
    _save_rule_lines(paths, lines)


def _rules_insert(paths: Paths, text: str, position: int) -> None:
    lines = _rule_lines(paths)
    bullets = [i for i in _bullets(lines) if lines[i].strip() != "- (none yet)"]
    if position < len(bullets):
        lines.insert(bullets[position], f"- {text}\n")
        _save_rule_lines(paths, lines)
    else:
        _rules_add(paths, text)


def _rules_remove(paths: Paths, text: str) -> None:
    """Remove the one line holding this rule."""
    lines = _rule_lines(paths)
    for i in _bullets(lines):
        if lines[i][2:].strip() == text:
            del lines[i]
            _save_rule_lines(paths, lines)
            return


def add_rule(paths: Paths, text: str) -> str:
    text = " ".join(text.split())
    if not text:
        raise RurbotError("the rule is empty")

    return change(paths, f"add the rule {text!r}", lambda _: _rules_add(paths, text), kind="rule", undo={"files": True})


def remove_rule(paths: Paths, number: int) -> str:
    items = [r for r in rules(paths) if r != "(none yet)"]
    if not 1 <= number <= len(items):
        raise RurbotError(f"there is no rule {number}")
    gone = items[number - 1]

    return change(paths, f"remove the rule {gone!r}", lambda _: _rules_remove(paths, gone), kind="rule", undo={"files": True})


# ------------------------------------------------------------------------------ projects
def project_add(paths: Paths, title: str, objective: str = "", next_action: str = "",
                links: list[str] | None = None) -> str:
    """Create one project page (the guard asks the user first). Undo removes the page again."""
    from . import projects
    projects.new_page(paths, title, objective, next_action, links)  # refuse before starting a change
    made: dict[str, str] = {}

    def fn(st):
        made.update(projects.create(paths, title, objective, next_action, links))
    cid = change(paths, f"start the project {' '.join(title.split())!r}", fn, kind="project", undo={"files": True})
    return f"project {made['title']!r} created as {made['page']} (id {made['id']}); change {cid}"


# ------------------------------------------------------------------------------ packs
def pack_add(paths: Paths, names: list[str], background: bool = False) -> str:
    from . import packs
    st = state_mod.load(paths.state_file)
    todo = [n for n in names if n not in packs.installed(st)]
    if not todo:
        return "already installed: " + ", ".join(names)
    if background:
        busy = _status_notes(paths).get("packs_installing") or {}
        if busy.get("pid") and processes.alive(int(busy["pid"])):
            return (f"{', '.join(busy.get('names', []))} is still installing in the background; "
                    "add more packs when it's done (`rurbot self status` shows it)")
        log = paths.logs / f"packs-{_new_id()}.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        cmd = [sys.executable, "-m", "rurbot", "self", "pack", "add", *todo]
        with log.open("ab") as out:
            child = subprocess.Popen(cmd, stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                     env=dict(os.environ), **processes.detached())
        _status_note(paths, "packs_installing", {"names": todo, "log": str(log), "pid": child.pid,
                                                 "started": datetime.now(timezone.utc).isoformat()})
        return (f"installing {', '.join(todo)} in the background (a few minutes); "
                "`rurbot self status` shows when it's done")
    # what a pack needs is added first, as its own change: a later failure takes back only the pack that failed
    order: list[str] = []

    def need(n: str) -> None:
        for dep in getattr(packs.load(n), "REQUIRES", []):
            if dep not in packs.installed(st):
                need(dep)
        if n not in order:
            order.append(n)
    out_lines: list[str] = []
    failed: dict[str, str] = {}
    reason = ""
    try:
        for n in todo:
            need(n)
        for n in order:
            lacking = next((d for d in getattr(packs.load(n), "REQUIRES", []) if d in failed), None)
            if lacking:
                failed[n] = f"it needs the {lacking} pack"
                continue

            def fn(st, n=n):
                if n in packs.installed(st):  # another request added it while this one waited its turn
                    return
                if not packs.install(paths, st, n):
                    detail = st["packs"].get("last_check") or "no detail"
                    raise RurbotError(f"pack {n} did not pass its check: {detail}")
            try:
                change(paths, f"add the {n} pack", fn, kind="pack", undo={"pack_remove": n}, check=lambda st: None)
            except NotPutBack:
                raise
            except RurbotError as exc:  # the others don't depend on it
                failed[n] = str(exc)
                continue
            out_lines.append(n)
        if failed:
            raise RurbotError((f"installed: {', '.join(out_lines)}. " if out_lines else "") + "Not installed: "
                              + "; ".join(f"{n}: {why}" for n, why in failed.items()))
    except BaseException as exc:
        reason = str(exc) or type(exc).__name__
        raise
    finally:
        # however it ends, its "installing" note goes and the outcome stays for `self status`
        if (_status_notes(paths).get("packs_installing") or {}).get("pid") in (None, os.getpid()):
            _status_note(paths, "packs_installing", None)
        _status_note(paths, "packs_last", {"names": todo, "ok": not reason, "installed": out_lines,
                                           "failed": {n: why[:300] for n, why in failed.items()},
                                           "reason": reason[:300], "at": datetime.now(timezone.utc).isoformat()})
    return "installed: " + ", ".join(out_lines)


def pack_remove(paths: Paths, name: str) -> str:
    from . import packs
    _require_guard(paths, "remove a pack")

    def fn(st):
        packs.remove(paths, st, name)
    change(paths, f"remove the {name} pack", fn, kind="pack", undo={"pack_add": name}, check=lambda st: None)
    return f"removed {name}"


def _status_notes(paths: Paths) -> dict[str, Any]:
    f = paths.home / "state" / "self-status.json"
    try:
        return json.loads(f.read_text()) if f.exists() else {}
    except ValueError:
        return {}


def _status_note(paths: Paths, key: str, value: Any) -> None:
    f = paths.home / "state" / "self-status.json"
    cur = json.loads(f.read_text()) if f.exists() else {}
    if value is None:
        cur.pop(key, None)
    else:
        cur[key] = value
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(cur, indent=2))


# ------------------------------------------------------------------------------ skills, updates, backup
def skill_accept(paths: Paths, name: str, contents: str = "") -> str:
    from . import skills
    _require_guard(paths, "turn on a skill")
    recs = skills.find_learned(paths, name)
    if recs is not None:
        names = skills.learned_names(recs)

        def loadable(st):
            for n in names:
                skills.loadable(paths, n)
        change(paths, f"turn on what the assistant learned ({', '.join(names) or 'a skill less'})",
               lambda st: skills.turn_on_learned(paths, recs), kind="skill", undo={"files": True}, check=loadable)
        folders = [str(f.parent) for f in paths.skills.rglob("SKILL.md") if f.parent.name in names]
        return "done; it works from the next chat on" + (f". Its files are in {', '.join(folders)}" if folders else "")

    def fn(st):
        skills.accept(paths, st, name, confirm=False, contents=contents)
    change(paths, f"accept the skill {name}", fn, kind="skill", undo={"files": True},
           check=lambda st: skills.loadable(paths, name))
    return f"skill {name} is active"


def update(paths: Paths, apply_it: bool, commit: str = "") -> str:
    from . import upgrade
    if apply_it:
        _require_guard(paths, "install an upgrade")
    st = state_mod.load(paths.state_file)
    if not apply_it:
        return upgrade.check(paths, st, st["rurbot"].get("source") or None)
    cand = (st.get("upgrades") or {}).get("candidate") or {}
    if not cand:
        raise RurbotError("there is no checked update to install: run `rurbot self update check`, tell the user what "
                          "would change, and install only after they agree")
    if not commit or commit != cand.get("commit"):
        raise RurbotError("check again and approve exactly that version with `rurbot self update apply --commit <commit>`")
    rc = upgrade.apply(paths, st, cand["source"], expect=cand)
    if rc == 1:
        raise RurbotError("the upgrade failed; " + ("it was rolled back and checked"
                          if (st.get("upgrades") or {}).get("auto_rollback", True) else
                          "automatic rollback is off, so the user must run `rurbot update rollback` in a terminal"))
    if rc != 0:
        raise RurbotError("the upgrade failed and the rollback did not finish; tell the user to run "
                          "`rurbot update rollback` in a terminal or reinstall. Their memory files are untouched")
    point = upgrade.list_points(paths)[-1]
    _append_log(paths, {"id": _new_id(), "summary": f"upgrade rurbot to {cand['version']}", "kind": "update",
                        "status": "done", "undo": {"rollback": point.name}})
    return "upgraded; `rurbot self undo` goes back to the previous version"


def _scrub_changes(paths: Paths, term: str) -> int:
    """The term must not survive in the change log or a leftover restore point: log entries that mention
    it are redacted and lose their undo (the undo would put the forgotten text back). Returns how many."""
    import re
    rx = re.compile(re.escape(term), re.IGNORECASE)
    n = 0
    root = _changes_dir(paths)
    if not root.exists():
        return 0
    for d in root.iterdir():  # restore points normally only exist while a change runs
        if d.is_dir() and any(rx.search(p.read_bytes().decode("utf-8", "replace")) for p in d.iterdir() if p.is_file()):
            shutil.rmtree(d, ignore_errors=True)
    log = _log_file(paths)
    if log.exists():
        out = []
        for line in log.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.strip() and rx.search(line):
                try:
                    e = json.loads(line)
                except ValueError:
                    n += 1
                    continue  # a damaged line holding the term is dropped
                e = json.loads(rx.sub("[forgotten]", json.dumps({k: v for k, v in e.items() if k != "undo"},
                                                                 ensure_ascii=False)))
                e["undo"], e["undo_lost"] = None, True
                line = json.dumps(e, ensure_ascii=False)
                n += 1
            out.append(line)
        log.write_text("\n".join(out) + ("\n" if out else ""), encoding="utf-8")
    return n


def forget(paths: Paths, term: str) -> dict[str, Any]:
    """Switched off: matching words can't tell people or things apart, so it could delete the wrong context."""
    from .memory import ops
    raise RurbotError(ops.FORGET_OFF)


def backup_set(paths: Paths, repo: str) -> str:
    if ":" in repo.split("/")[0]:  # sftp:, s3:, rest:... another computer or service
        _require_guard(paths, "send backups to another computer or service")
    before = {k: state_mod.load(paths.state_file)["backup"].get(k) for k in ("repo", "enabled")}

    def fn(st):
        if not repo.strip():
            raise RurbotError("say where the backups should go (a folder or USB drive)")
        from . import backup
        backup.set_location(st, repo)
        backup.init(paths, st)
    change(paths, f"back up encrypted copies to {repo}", fn, kind="backup", check=lambda st: None,
           undo={"backup": before})
    from . import backup
    try:
        v = backup.first_backup(paths, state_mod.load(paths.state_file))
        first = (f"The first backup ({v['snapshot']}) was made and checked"
                 + ("." if v["complete"] else ", but it is partial: " + "; ".join(v["omissions"]) + "."))
    except Exception as exc:  # noqa: BLE001  (the location stays set; tonight's run tries again)
        first = f"The first backup failed ({str(exc)[:200]}); tonight's run tries again."
    notes = [first]
    if backup.same_disk(paths, state_mod.load(paths.state_file)):
        notes.append("That folder is on this computer's own disk, so it doesn't protect against losing the computer; "
                     "suggest a USB drive or another computer.")
    if backup.tested_kind(repo):
        notes.append("That kind of location is " + backup.tested_kind(repo) + ".")
    extra = " " + " ".join(notes)
    from .backup import recovery_file
    if recovery_file().exists():
        return (f"backups go to {repo} every night. Tell the user: the recovery key is in the file "
                f"{recovery_file().name} in their home folder; without it the backups can't be opened if this "
                "computer is lost, so they should save it in a password manager or print it, then tell you "
                "(run `rurbot self backup key-saved`, which deletes the file). Never read that file yourself."
                + extra)
    return f"backups go to {repo} every night (the recovery key was saved before)." + extra


def backup_key_saved(paths: Paths) -> str:
    from . import backup

    def fn(st):
        backup.key_saved(paths, st)
    change(paths, "note that the backup recovery key is saved", fn, kind="backup-key", check=lambda st: None)
    return "the recovery key file was deleted"


# ------------------------------------------------------------------------------ onboarding + status
def onboarding_done(paths: Paths) -> str:
    def fn(st):
        st.setdefault("onboarding", {})["done"] = True
        st["onboarding"]["finished_at"] = datetime.now(timezone.utc).isoformat()
    change(paths, "finish the first-conversation setup", fn, kind="onboarding", undo={"onboarding_done": False})
    return "setup finished"


def _memory_desc(st: dict[str, Any]) -> str:
    from .memory.server import memory_route
    p, model, _ = memory_route(st)
    if p is None:
        return "none: conversations are kept, facts are extracted once memory has a model (`rurbot setup`)"
    return f"{p.label}, {model}"


def _spending(paths: Paths, st: dict[str, Any]) -> str:
    from . import spending
    return spending.summary(paths, st)[1]


def status(paths: Paths) -> dict[str, Any]:
    from . import packs
    st = state_mod.load(paths.state_file)
    note_f = paths.home / "state" / "self-status.json"
    notes = json.loads(note_f.read_text()) if note_f.exists() else {}
    busy = notes.get("packs_installing") or {}
    if busy.get("pid") and not processes.alive(int(busy["pid"])):
        # the background install ended without saying how (killed, computer off): it didn't finish
        notes.pop("packs_installing")
        notes["packs_last"] = {"names": busy.get("names", []), "ok": False, "installed": [],
                               "reason": f"the install stopped before it finished; details in {busy.get('log', 'the log')}",
                               "at": datetime.now(timezone.utc).isoformat()}
        _status_note(paths, "packs_installing", None)
        _status_note(paths, "packs_last", notes["packs_last"])
    hist = [e for e in history(paths) if e.get("status") == "done"][-5:]
    return {
        "onboarding_done": bool(st.get("onboarding", {}).get("done")),
        "user": {k: st["user"].get(k) for k in ("name", "aliases", "uses", "timezone", "language")},
        "agent_name": st.get("agent", {}).get("name", "rurbot"),
        "ai_service": {"provider": st["model"].get("provider"), "model": st["model"].get("model")},
        "memory_model": _memory_desc(st),
        "spending": _spending(paths, st),
        "upgrades_policy": st.get("upgrades", {}).get("policy", "ask"),
        "packs_installed": packs.installed(st),
        "packs_available": [n for n in packs.MODULES if n not in packs.installed(st)],
        "backup": st["backup"].get("repo") or None,
        "rules": [r for r in rules(paths) if r != "(none yet)"],
        "projects": [{k: p[k] for k in ("id", "title", "status", "page")} for p in _projects(paths)],
        "recent_changes": [{"id": e["id"], "summary": e["summary"]} for e in hist],
        **notes,
    }


def _projects(paths: Paths) -> list[dict[str, str]]:
    from . import projects
    return projects.all_projects(paths)


# ------------------------------------------------------------------------------ shared folders
def folder_share(paths: Paths, folder: str, read_only: bool = False, days: int | None = None) -> str:
    from . import access
    _require_guard(paths, "share a folder")
    said: list[str] = []
    p = access.check_folder(paths, folder)
    change(paths, f"share the folder {p}", lambda st: said.append(access.share(paths, st, folder, read_only, days)),
           kind="access", check=lambda st: None)  # no undo: `folder remove` is the way back
    return said[0]


def folder_remove(paths: Paths, folder: str) -> str:
    from . import access
    said: list[str] = []
    change(paths, f"stop sharing the folder {folder}", lambda st: said.append(access.remove(st, folder)),
           kind="access", check=lambda st: None)  # no undo: giving access is always asked for
    return said[0]


# ------------------------------------------------------------------------------ the Hermes plugin
PLUGIN = "rurbot"


def install_guard(paths: Paths) -> None:
    """Install rurbot's Hermes plugin: approval guard + standing instructions (+ first-run guide)."""
    src = bundle_mod.data_file("hermes-plugin")
    dest = paths.hermes_home / "plugins" / PLUGIN
    if dest.exists():
        shutil.rmtree(dest)
    # the app's page goes to the app's own plugin folder as a standalone plugin, which the app turns on (the
    # desktop half of a combined package would ship switched off); its backend stays in the agent plugin
    shutil.copytree(src, dest, ignore=shutil.ignore_patterns("desktop", "__pycache__"))
    for module in ("redact.py", "standing.py"):
        shutil.copy2(Path(__file__).with_name(module), dest / module)
    page = paths.hermes_home / "desktop-plugins" / PLUGIN
    if page.exists():
        shutil.rmtree(page)
    page.mkdir(parents=True)
    shutil.copy2(src / "desktop" / "plugin.js", page / "plugin.js")
    cfg = hermes.read_config(paths)
    enabled = hermes.get_key(cfg, "plugins.enabled") or []
    if PLUGIN not in enabled:
        hermes.hermes(paths, "plugins", "enable", PLUGIN, check=False)
        cfg = hermes.read_config(paths)
        if PLUGIN not in (hermes.get_key(cfg, "plugins.enabled") or []):
            hermes.config_set(paths, "plugins.enabled", list(enabled) + [PLUGIN])
    _write_shim(paths)
    ok("approval guard and first-conversation guide installed")


def _write_shim(paths: Paths) -> None:
    """`rurbot` on the agent's PATH (rurbot's bin dir comes first there), whatever started Hermes."""
    paths.bin.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        # a real program, so it is found from every shell: the small starter uv made for this rurbot
        starter, shim = Path(sys.executable).with_name("rurbot.exe"), paths.tool("rurbot")
        if not starter.exists() or (shim.exists() and shim.read_bytes() == starter.read_bytes()):
            return
        shutil.copy2(starter, windows.set_aside(shim))
        return
    shim = paths.bin / "rurbot"
    shim.write_text(f"#!/bin/sh\nexec '{sys.executable}' -m rurbot \"$@\"\n")
    shim.chmod(0o755)


def guard_installed(paths: Paths) -> tuple[bool, str]:
    dest = paths.hermes_home / "plugins" / PLUGIN / "__init__.py"
    enabled = hermes.get_key(hermes.read_config(paths), "plugins.enabled") or []
    if not dest.exists():
        return False, "plugin files missing"
    if PLUGIN not in enabled:
        return False, "plugin not enabled"
    # enabled isn't loaded: ask Hermes itself (a plugin that raises in register() is skipped with a warning)
    code = ("import json\nfrom hermes_cli import plugins\n"
            "m = plugins._ensure_plugins_discovered()\n"
            "secs = [s.id for s in plugins.render_system_prompt_sections({})]\n"
            "hooks = list((getattr(m, '_hooks', None) or {}).get('pre_tool_call', []))\n"
            "blocks = 0\n"
            "for h in hooks:\n"
            "    try:\n"
            "        r = h(tool_name='terminal', args={'command': 'hermes plugins disable rurbot'})\n"
            "    except Exception:\n"
            "        r = None\n"
            "    blocks += isinstance(r, dict) and r.get('action') == 'block'\n"
            "limit = len((getattr(m, '_middleware', None) or {}).get('llm_execution', []))\n"
            "print(json.dumps({'sections': secs, 'hooks': len(hooks), 'blocks': int(blocks), 'limit': limit}))")
    out = hermes._hermes_py(paths, code)
    if not out:
        return False, "couldn't ask Hermes whether the guard is loaded"
    try:
        info = json.loads(out)
    except ValueError:
        return False, "Hermes gave an unreadable answer about the guard"
    if "rurbot.self" not in info.get("sections", []):
        return False, "enabled but Hermes didn't load it (see hermes/logs/errors.log)"
    if not info.get("blocks"):
        return False, "loaded, but it didn't block a test command"
    if not info.get("limit"):
        return False, "loaded, but Hermes doesn't use its spending limit"
    return True, "loaded and blocking"


def _require_guard(paths: Paths, what: str) -> None:
    """Sensitive changes rely on the approval prompt; without a working guard nobody asked the user."""
    good, detail = guard_installed(paths)
    if not good:
        raise RurbotError(f"can't {what}: rurbot couldn't confirm its approval guard works ({detail}). "
                          "Nothing was changed; `rurbot doctor` shows how to fix it.")


def migrate_legacy(paths: Paths) -> None:
    """Older installs: automatic upgrades now ask first; memory's "same service as chat" becomes an explicit choice,
    so switching the chat service later can't move memory processing along with it."""
    if not paths.state_file.exists():
        return
    st0 = state_mod.load(paths.state_file)
    mem, mdl = st0.get("memory", {}), st0.get("model", {})
    if not mem.get("llm_provider") and mdl.get("provider"):
        from . import providers
        try:
            allowed = not providers.route_problem(providers.get(mdl["provider"]), "memory")
        except KeyError:
            allowed = False

        def pin(st):
            m, c = st["memory"], st["model"]
            if allowed:
                m.update(llm_provider=c["provider"], llm_model=m.get("llm_model") or c.get("model", ""),
                         llm_base_url=m.get("llm_base_url") or c.get("base_url", ""))
            else:
                m["llm_provider"] = "none"
        change(paths, "keep memory on its own service choice (" + (mdl["provider"] if allowed else "none") + ")",
               pin, kind="migration", check=lambda st: None)
    st1 = state_mod.load(paths.state_file)
    from .memory.server import memory_route
    if memory_route(st1)[0] is None and not st1.get("memory", {}).get("unextracted_since"):
        def mark(st):  # everything stored so far may lack extracted facts (`rurbot memory extract` processes it)
            st["memory"]["unextracted_since"] = "1970-01-01T00:00:00+00:00"
        change(paths, "note that memory was stored without fact extraction", mark, kind="migration",
               check=lambda st: None)
    if state_mod.load(paths.state_file).get("upgrades", {}).get("policy") != "auto":
        return

    def fn(st):
        st.setdefault("upgrades", {})["policy"] = "ask"
    change(paths, "ask before installing upgrades (automatic installs were switched off)", fn, kind="migration",
           check=lambda st: None)


__all__ = ["change", "undo", "set_setting", "add_rule", "remove_rule", "pack_add", "pack_remove", "skill_accept",
           "update", "backup_set", "onboarding_done", "status", "install_guard", "warn", "say"]
