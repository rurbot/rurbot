# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Memory substrate operations: bank lifecycle, L0 log sync, exports, snapshots, rebuild, forget."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from .. import bundle as bundle_mod
from .. import redact, state as state_mod
from ..files import replace_file
from ..hindsight import Hindsight
from ..paths import Paths
from ..proc import RurbotError, ok, step, warn

ALIAS_WAIT = 0.2
PROFILE_PAGES = ("user-profile", "active-projects")
FORGOTTEN = "[FORGOTTEN]"


def now_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _write_if_changed(path: Path, text: str) -> bool:
    if path.exists() and path.read_text(encoding="utf-8") == text:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    replace_file(tmp, path)
    return True


def template(st: dict[str, Any] | None = None) -> dict[str, Any]:
    """rurbot's bank policy. Memory pages (mental models) need a model to write them, so they are left
    out while memory has no AI service ("none", or not chosen yet) and added once it has one."""
    t = json.loads(bundle_mod.data_file("bank-template.json").read_text())
    if st is not None and not has_memory_model(st):
        t.pop("mental_models", None)
    return t


def has_memory_model(st: dict[str, Any]) -> bool:
    from .server import memory_route
    return memory_route(st)[0] is not None


# ------------------------------------------------------------------------------ bank lifecycle
def _when(ts: str) -> datetime:
    d = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def unextracted(hs: Hindsight, st: dict[str, Any]) -> list[str]:
    """Documents stored while memory had no extraction model (they hold text, not extracted facts)."""
    since = st["memory"].get("unextracted_since")
    retry = list(st["memory"].get("unextracted_ids") or [])  # what failed last time
    if not since:
        return retry
    start = _when(since)
    found = [d["id"] for d in hs.iter_documents(st["memory"]["bank"])
             if _when(d.get("updated_at") or d.get("created_at") or since) >= start]
    return found + [i for i in retry if i not in found]


def note_waiting(paths: Paths, st: dict[str, Any], hs: Hindsight) -> int:
    """Memory has a model from here on: write down exactly what still waits, so later conversations, whose facts are
    extracted as they arrive, aren't counted and sent again."""
    if st["memory"].get("unextracted_since"):
        st["memory"]["unextracted_ids"] = unextracted(hs, st)
        st["memory"].pop("unextracted_since")
        state_mod.save(paths.state_file, st)
    return len(st["memory"].get("unextracted_ids") or [])


def extract_stored(paths: Paths, st: dict[str, Any], hs: Hindsight,
                   progress: Callable[[int, int], None] | None = None) -> tuple[int, list[str]]:
    """Pull facts out of what was stored without extraction, using the memory service chosen now.

    Returns (processed, failed ids). Afterwards only the failed ones are left to try again."""
    if not has_memory_model(st):
        raise RurbotError("memory has no service for fact extraction yet; choose one with "
                          "`rurbot setup --memory-provider <id>`")
    ids = unextracted(hs, st)
    bank, failed = st["memory"]["bank"], []
    for i, doc in enumerate(ids, 1):
        try:
            hs.wait_operation(bank, hs.reprocess_document(bank, doc))
        except RurbotError:
            failed.append(doc)
        if progress:
            progress(i, len(ids))
    # memory has a model now, so anything stored from here on is extracted as it arrives: only failures remain
    cur = state_mod.load(paths.state_file)
    for m in (cur["memory"], st["memory"]):
        m.pop("unextracted_since", None)
        m.pop("unextracted_ids", None)
        if failed:
            m["unextracted_ids"] = failed
    state_mod.save(paths.state_file, cur)
    if failed:
        warn(f"{len(failed)} of {len(ids)} could not be processed; `rurbot memory extract` tries those again")
    return len(ids) - len(failed), failed


def ensure_bank(hs: Hindsight, st: dict[str, Any]) -> str:
    """Generation bank exists, carries the policy template, and answers to the stable alias."""
    alias = st["memory"]["bank"]
    gen = state_mod.bank_generation_id(st)
    res = hs.import_template(gen, template(st))
    if res.get("mental_models_created") or res.get("directives_created"):
        ok(f"memory bank {gen} created with rurbot's memory policy")
    if alias not in hs.aliases(gen):
        if hs.bank_exists(alias) and alias not in hs.aliases(gen):
            raise RurbotError(f"a real bank named {alias!r} exists and blocks the alias; run `rurbot memory repair`")
        hs.add_alias(gen, alias, primary=True)
        ok(f"memory bank {gen} answers as '{alias}'")
    return gen


def seed_identity(hs: Hindsight, st: dict[str, Any], page: Path) -> None:
    text = page.read_text(encoding="utf-8")
    hs.retain(st["memory"]["bank"], [{
        "content": text, "document_id": "wiki:me/identity.md", "update_mode": "replace",
        "context": "the user's own wiki page (authoritative canon)", "tags": ["source:wiki", "kind:identity"],
    }], async_=False)


# ------------------------------------------------------------------------------ L0: session log
def _norm_message(d: dict[str, Any]) -> dict[str, Any] | None:
    role = d.get("role")
    if role in (None, "session_meta"):
        return None
    out: dict[str, Any] = {"role": role, "ts": d.get("timestamp", "")}
    content = d.get("content")
    if isinstance(content, list):
        content = "\n".join(c.get("text", "") for c in content if isinstance(c, dict))
    if content:
        limit = 4000 if role == "tool" else 20000
        out["content"] = redact.redact(str(content))[:limit]
    calls = d.get("tool_calls") or []
    if calls:
        out["tool_calls"] = [redact.redact(
            f"{(c.get('function') or {}).get('name', c.get('name', '?'))}({str((c.get('function') or {}).get('arguments', ''))[:300]})")
            for c in calls if isinstance(c, dict)]
    return out if ("content" in out or "tool_calls" in out) else None


def sync_log(paths: Paths) -> int:
    """Copy Hermes session transcripts into data/log as redacted JSONL. Returns sessions updated."""
    src = paths.hermes_home / "sessions"
    if not src.is_dir():
        return 0
    idx_file = paths.data / ".sync-state" / "log-index.json"
    idx: dict[str, Any] = json.loads(idx_file.read_text()) if idx_file.exists() else {}
    updated = 0
    for f in sorted(src.glob("*.jsonl")):
        sig = f"{f.stat().st_size}:{int(f.stat().st_mtime)}"
        if idx.get(f.name) == sig:
            continue
        lines = []
        meta: dict[str, Any] = {}
        for raw in f.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                d = json.loads(raw)
            except ValueError:
                continue
            if not meta and d.get("role") == "session_meta":
                meta = {"platform": d.get("platform", ""), "model": d.get("model", "")}
            m = _norm_message(d)
            if m:
                lines.append(json.dumps(m, ensure_ascii=False))
        stem = f.stem  # e.g. 20260517_205824_494f9aba
        day = stem[:8] if stem[:8].isdigit() else datetime.now(timezone.utc).strftime("%Y%m%d")
        dest = paths.log / day[:4] / day[4:6] / day[6:8] / f"{stem}.jsonl"
        header = json.dumps({"session": stem, **meta}, ensure_ascii=False)
        if _write_if_changed(dest, "\n".join([header, *lines]) + "\n"):
            updated += 1
        idx[f.name] = sig
    _write_if_changed(idx_file, json.dumps(idx, indent=0, sort_keys=True))
    return updated


# ------------------------------------------------------------------------------ exports
FACT_FIELDS = ("id", "fact_type", "text", "context", "mentioned_at", "occurred_start", "occurred_end",
               "tags", "entities", "document_id", "state", "proof_count", "source_memory_ids")


def export_facts(paths: Paths, st: dict[str, Any], hs: Hindsight) -> int:
    rows = []
    for m in hs.iter_memories(st["memory"]["bank"]):
        row = {k: m.get(k) for k in FACT_FIELDS if m.get(k) not in (None, [], "")}
        row["text"] = redact.redact(row.get("text", ""))
        if row.get("context"):
            row["context"] = redact.redact(row["context"])
        rows.append(row)
    rows.sort(key=lambda r: r["id"])
    body = "".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in rows)
    _write_if_changed(paths.facts / "rurbot.jsonl", body)
    _write_if_changed(paths.facts / "README.md",
                      "# Facts\n\nEvery memory the engine holds, one JSON object per line, engine-independent.\n"
                      "Fields: id, fact_type (world/experience/observation), text, context, mentioned_at,\n"
                      "occurred_start/end, tags, entities, document_id, state, proof_count, source_memory_ids.\n")
    return len(rows)


def export_pages(paths: Paths, st: dict[str, Any], hs: Hindsight) -> int:
    bank = st["memory"]["bank"]
    n = 0
    for f in hs.pages_export(bank):
        rel = Path(f["path"])
        if rel.is_absolute() or ".." in rel.parts:
            continue
        if _write_if_changed(paths.pages / rel, redact.redact(f.get("content", ""))):
            n += 1
    models = {m["id"]: m for m in hs.mental_models(bank)}
    for mm_id, m in models.items():
        content = (m.get("content") or "").strip()
        if content:
            _write_if_changed(paths.pages / "mental-models" / f"{mm_id}.md",
                              f"# {m.get('name', mm_id)}\n\n{redact.redact(content)}\n")
    render_user_md(paths, st, models)
    return n


def render_user_md(paths: Paths, st: dict[str, Any], models: dict[str, dict[str, Any]]) -> Path:
    """L1: the working set any harness can load at session start. Never authoritative."""
    parts = ["<!-- generated by rurbot from memory pages; edit wiki/me/ instead -->", "# USER", ""]
    name = st["user"].get("name")
    if name:
        aliases = ", ".join(st["user"].get("aliases") or [])
        parts += [f"Name: {name}" + (f" (also: {aliases})" if aliases else ""), ""]
    for mm_id in PROFILE_PAGES:
        content = (models.get(mm_id, {}).get("content") or "").strip()
        if content:
            parts += [f"## {models[mm_id].get('name', mm_id)}", "", redact.redact(content), ""]
    dest = paths.profile / "USER.md"
    _write_if_changed(dest, "\n".join(parts).rstrip() + "\n")
    return dest


# ------------------------------------------------------------------------------ L3x snapshots
def snapshot(paths: Paths, st: dict[str, Any], hs: Hindsight) -> Path:
    bank = state_mod.bank_generation_id(st)
    hs.wait_idle(bank)  # so the last conversation's facts are in it; after two minutes, take what is there
    data = hs.transfer_export(bank)
    paths.snapshots.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")  # microseconds: two in one second both stay
    dest = paths.snapshots / f"rurbot-{stamp}.zip"
    fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    keep = int(st["memory"].get("snapshots_keep", 14))
    snaps = list_snapshots(paths)
    for old in snaps[:-keep] if keep > 0 else []:
        if old != dest:
            old.unlink(missing_ok=True)
    return dest


def list_snapshots(paths: Paths) -> list[Path]:
    """Oldest first (by time written; names from older versions have no microseconds)."""
    return sorted(paths.snapshots.glob("rurbot-*.zip"), key=lambda p: (p.stat().st_mtime_ns, p.name))


def _facts(hs: Hindsight, bank: str) -> Counter:
    return Counter((m.get("fact_type") or "", (m.get("text") or "").strip()) for m in hs.iter_memories(bank))


def rebuild(paths: Paths, st: dict[str, Any], hs: Hindsight, archive: Path | None = None,
            prune_old: bool = False, older_point: bool = False) -> dict[str, Any]:
    """Rebuild memory into a new generation bank (no LLM calls), verify it, then move the alias.

    Without an archive this re-indexes what memory holds *now* (a fresh snapshot of the live bank), so nothing
    learned since the last snapshot is lost. Going back to an older snapshot must be chosen explicitly
    (older_point=True). The previous bank is deleted only when asked to and the new one was checked memory by
    memory against it."""
    alias = st["memory"]["bank"]
    old_gen = state_mod.bank_generation_id(st)
    live = hs.bank_exists(old_gen)
    if archive is None:
        if not live:
            raise RurbotError(f"memory bank {old_gen} doesn't exist; choose a snapshot to restore "
                              "(`rurbot memory rebuild --archive <file>`, see ~/.rurbot/snapshots)")
        archive = snapshot(paths, st, hs)
        source_is_live = True
    else:
        if not archive.exists():
            raise RurbotError(f"no snapshot {archive}")
        if not older_point:
            raise RurbotError(f"{archive.name} is an older point: memories added since then would no longer be "
                              "recalled. Confirm that this is what you want (older_point).")
        source_is_live = False
    new_n = int(st["memory"]["generation"]) + 1
    new_gen = state_mod.bank_generation_id(st, new_n)
    while hs.bank_exists(new_gen):
        new_n += 1
        new_gen = state_mod.bank_generation_id(st, new_n)
    via = old_gen if live else None
    temp_via = None
    if via is None:
        temp_via = f"{alias}-restore-via"
        hs.import_template(temp_via, {"version": "1"})
        via = temp_via
    step(f"restoring {archive.name} into {new_gen} (re-embedding locally, no LLM calls)")
    try:
        op = hs.transfer_restore(via, archive.read_bytes(), new_gen)
        meta = op.get("result_metadata") or {}
        restored = hs.count_memories(new_gen)
        expected = (meta.get("facts_imported") or 0) + (meta.get("observations_imported") or 0)
        problem = ""
        if (expected and restored < expected) or (restored == 0 and meta.get("facts_imported") is None):
            problem = f"{restored} memories restored, expected {expected}"
        verified = False
        if not problem and source_is_live:
            missing = _facts(hs, old_gen) - _facts(hs, new_gen)
            if missing:
                problem = f"{sum(missing.values())} memories of {old_gen} are missing from {new_gen}"
            verified = not missing
        if problem:
            raise RurbotError(f"rebuild verification failed: {problem}; memory still answers from {old_gen}, "
                              f"nothing was deleted")
    finally:
        if temp_via:
            hs.delete_bank(temp_via)
    hs.import_template(new_gen, template(st))  # re-assert current policy on the restored bank
    moved = live and alias in hs.aliases(old_gen)
    if moved:
        hs.remove_alias(old_gen, alias)
    try:
        hs.add_alias(new_gen, alias, primary=True)
    except Exception:
        if moved:
            hs.add_alias(old_gen, alias, primary=True)  # memory keeps answering from the old bank
        raise
    st["memory"]["generation"] = new_n
    state_mod.save(paths.state_file, st)
    if prune_old and live:
        if verified:
            hs.delete_bank(old_gen)
        else:
            warn(f"kept the previous memory bank {old_gen}: the rebuild couldn't be compared with it memory by memory")
    ok(f"memory rebuilt: {restored} memories in {new_gen}, now answering as '{alias}'")
    return {"bank": new_gen, "memories": restored, "previous": old_gen, "archive": str(archive), "verified": verified}


def repair(paths: Paths, st: dict[str, Any], hs: Hindsight) -> str:
    """Reconnect memory after an interrupted rebuild: the alias, the generation in rurbot.toml and the bank must
    agree. Prefers the bank the alias points at, then the generation in rurbot.toml, then the newest generation
    that holds memories. Deletes nothing."""
    alias = st["memory"]["bank"]
    gens = {}
    for b in hs.list_banks():
        bid = str(b.get("bank_id") or b.get("id") or "")
        m = re.fullmatch(re.escape(alias) + r"-g(\d+)", bid)
        if m:
            gens[int(m.group(1))] = bid
    if not gens:
        raise RurbotError(f"no memory bank for {alias!r} found; restore one from a snapshot "
                          "(`rurbot memory rebuild --archive <file>`)")
    pointed = [n for n, b in gens.items() if alias in hs.aliases(b)]
    if pointed:
        n = max(pointed)
    elif int(st["memory"]["generation"]) in gens:
        n = int(st["memory"]["generation"])
    else:
        with_mem = [n for n, b in gens.items() if hs.count_memories(b)]
        n = max(with_mem or gens)
    bank = gens[n]
    for other, b in gens.items():
        if other != n and alias in hs.aliases(b):
            hs.remove_alias(b, alias)
    if alias not in hs.aliases(bank):
        hs.add_alias(bank, alias, primary=True)
    if int(st["memory"]["generation"]) != n:
        st["memory"]["generation"] = n
        state_mod.save(paths.state_file, st)
    return f"memory answers as '{alias}' from {bank} ({hs.count_memories(bank)} memories)"


# ------------------------------------------------------------------------------ forget
# Files forget never rewrites: settings (changing a word inside them can break rurbot). If a term is
# in one of them, it is reported so the user changes that setting instead.
SETTINGS_FILES = {"config.yaml", ".env", "rurbot.toml", "hindsight.env", "auth.json", "profile.yaml", "restic.pass",
                  "state.toml", "hermes-config.yaml", "hermes-env", "point.json", "self-status.json"}
TEXT_SUFFIXES = {".md", ".txt", ".json", ".jsonl", ".ndjson", ".log", ".yaml", ".yml", ".toml", ".csv", ".html",
                 ".xml", ".out", ".err", ""}
# never walked: program code, downloaded models, the memory engine's database (rebuilt instead), git internals
SKIP_DIRS = {"hermes-agent", "node_modules", ".git", "rurbot-tool", "models", "pgdata", "skins", "bin", "venv",
             ".venv", "site-packages", "changes"}
# browser storage of the desktop app: deleted as a whole when the term is anywhere inside (it is rebuilt)
CHROMIUM_STORES = {"Cache", "Code Cache", "GPUCache", "DawnCache", "DawnGraphiteCache", "DawnWebGPUCache",
                   "Service Worker", "IndexedDB", "Local Storage", "Session Storage", "blob_storage", "WebStorage",
                   "Shared Dictionary"}
CACHE_DIRS = {"cache", "audio_cache", "image_cache", "Cache"}
RESERVED = {"rurbot", "hermes", "hindsight", "forgotten"}
MAX_FILE = 256 << 20


def _terms(term: str | list[str]) -> list[str]:
    terms = [term] if isinstance(term, str) else list(term)
    return [t.strip() for t in terms if t and t.strip()]


def _has(text: str, terms: list[str]) -> bool:
    low = text.lower()
    return any(t.lower() in low for t in terms)


def _replace_ci(text: str, term: str, repl: str = FORGOTTEN) -> str:
    import re
    return re.sub(re.escape(term), repl, text, flags=re.I)


def _replace_all(text: str, terms: list[str]) -> str:
    for t in terms:
        text = _replace_ci(text, t)
    return text


def _is_sqlite(f: Path) -> bool:
    try:
        with f.open("rb") as fh:
            return fh.read(16) == b"SQLite format 3\x00"
    except OSError:
        return False


def _text_columns(con: sqlite3.Connection, table: str) -> list[str]:
    out = []
    for r in con.execute(f'PRAGMA table_info("{table}")'):
        decl = (r[2] or "").upper()
        if decl == "" or any(k in decl for k in ("TEXT", "CHAR", "CLOB", "JSON")):
            out.append(r[1])
    return out


def _sqlite(db: Path, terms: list[str], fix: bool) -> list[str]:
    """Where the terms are in a SQLite database (any capitalisation, also outside ASCII); with fix=True
    they are replaced, full-text indexes rebuilt and freed pages wiped (VACUUM, WAL truncated)."""
    hits: list[str] = []
    con = sqlite3.connect(db, timeout=30)
    con.create_function("rb_lower", 1, lambda s: s.lower() if isinstance(s, str) else None, deterministic=True)
    try:
        if fix:
            con.execute("PRAGMA secure_delete = ON")
        tables = con.execute("SELECT name, sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall()
        virtual = {n: (sql or "") for n, sql in tables if (sql or "").upper().startswith("CREATE VIRTUAL TABLE")}
        shadow = {n for n, _ in tables if any(n.startswith(v + "_") for v in virtual)}
        for name, _sql in tables:
            if name in shadow:
                continue
            if name in virtual and "content=" in virtual[name].replace(" ", "").lower():
                continue  # external-content index: rebuilt from its table below
            for col in _text_columns(con, name) if name not in virtual else \
                    [r[1] for r in con.execute(f'PRAGMA table_info("{name}")')]:
                for term in terms:
                    try:
                        rows = con.execute(f'SELECT rowid, "{col}" FROM "{name}" WHERE instr(rb_lower("{col}"), ?) > 0',
                                           (term.lower(),)).fetchall()
                    except sqlite3.OperationalError:
                        continue
                    if rows:
                        hits.append(f"{db.name}:{name}.{col}")
                    if fix:
                        for rowid, val in rows:
                            con.execute(f'UPDATE "{name}" SET "{col}" = ? WHERE rowid = ?', (_replace_ci(val, term), rowid))
        if fix and hits:
            for name, sql in virtual.items():
                if "fts" in sql.lower():
                    try:
                        con.execute(f'INSERT INTO "{name}"("{name}") VALUES(\'rebuild\')')
                    except sqlite3.DatabaseError:
                        pass
            con.commit()
            con.execute("VACUUM")
            try:
                con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except sqlite3.DatabaseError:
                pass
    finally:
        con.close()
    return sorted(set(hits))


def _roots(paths: Paths) -> list[Path]:
    """Everywhere rurbot and Hermes keep text: memory files, Hermes' home (sessions, logs, caches, databases),
    rurbot's logs and state (rollback points), the memory server's logs, the desktop app's storage."""
    return [paths.data, paths.hermes_home, paths.logs, paths.home / "state", paths.hindsight / "logs",
            paths.home / "desktop-data"]


def scan_files(paths: Paths, terms: list[str], fix: bool = False) -> tuple[list[str], list[str]]:
    """Find (and with fix=True remove) the terms in every file under _roots. Returns (changed, left):
    `left` lists places that still hold a term (settings files, or anything that couldn't be cleaned)."""
    changed: list[str] = []
    left: list[str] = []
    needles = sorted({v for t in terms for v in (t, t.lower(), t.upper(), t.title())}, key=len)
    raw_needles = [n.encode("utf-8") for n in needles]
    for root in _roots(paths):
        if not root.exists():
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            here = Path(dirpath)
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
            for d in [d for d in dirnames if d in CHROMIUM_STORES]:
                store = here / d
                if _tree_has(store, terms):
                    if fix:
                        import shutil
                        shutil.rmtree(store, ignore_errors=True)
                        changed.append(f"{store} (app storage, deleted)")
                    else:
                        left.append(str(store))
                dirnames.remove(d)
            for fn in filenames:
                f = here / fn
                try:
                    if not f.is_file() or f.is_symlink() or f.stat().st_size > MAX_FILE:
                        continue
                    if _is_sqlite(f):
                        hits = _sqlite(f, terms, fix)
                        if hits:
                            (changed if fix else left).append(f"{f} ({len(hits)} columns)")
                        continue
                    data = f.read_bytes()
                except (OSError, sqlite3.DatabaseError):
                    continue
                if not (any(n in data for n in raw_needles) or _has(data.decode("utf-8", "replace"), terms)):
                    continue
                if fn in SETTINGS_FILES or fn.endswith((".lock", ".pid")):
                    left.append(f"{f} (a settings file: change that setting instead)")
                    continue
                try:
                    text = data.decode("utf-8")
                except UnicodeDecodeError:
                    text = None
                if text is not None and (f.suffix.lower() in TEXT_SUFFIXES or fn.endswith((".log.1", ".log.2"))):
                    if fix:
                        f.write_text(_replace_all(text, terms), encoding="utf-8")
                        changed.append(str(f))
                    else:
                        left.append(str(f))
                elif any(part in CACHE_DIRS for part in f.relative_to(root).parts[:-1]):
                    if fix:
                        f.unlink(missing_ok=True)
                        changed.append(f"{f} (cached file, deleted)")
                    else:
                        left.append(str(f))
                else:
                    left.append(f"{f} (binary file)")
    return changed, left


def _tree_has(root: Path, terms: list[str]) -> bool:
    raw = [v.encode("utf-8") for t in terms for v in {t, t.lower(), t.upper(), t.title()}]
    for f in root.rglob("*"):
        try:
            if f.is_file() and f.stat().st_size <= MAX_FILE:
                data = f.read_bytes()
                if any(n in data for n in raw) or _has(data.decode("utf-8", "replace"), terms):
                    return True
        except OSError:
            continue
    return False


def find_term(paths: Paths, st: dict[str, Any], hs: Hindsight, term: str | list[str]) -> dict[str, Any]:
    terms = _terms(term)
    bank = st["memory"]["bank"]
    mems = [m for m in hs.iter_memories(bank) if _has((m.get("text") or "") + " " + (m.get("context") or ""), terms)]
    models = [m["id"] for m in hs.mental_models(bank) if _has(m.get("content") or "", terms)]
    _changed, files = scan_files(paths, terms, fix=False)
    return {"memories": mems, "mental_models": models, "files": files}


def _walk_replace(obj: Any, terms: list[str]) -> Any:
    if isinstance(obj, str):
        for t in terms:
            if t.lower() in obj.lower():
                obj = _replace_ci(obj, t)
            esc = json.dumps(t)[1:-1]
            if esc != t and esc.lower() in obj.lower():
                obj = _replace_ci(obj, esc)
        return obj
    if isinstance(obj, list):
        return [_walk_replace(v, terms) for v in obj]
    if isinstance(obj, dict):
        return {k: _walk_replace(v, terms) for k, v in obj.items()}
    return obj


def scrub_archive(data: bytes, terms: list[str]) -> bytes:
    """Remove terms from every text field of a transfer archive (no checksums in the manifest)."""
    import io
    import zipfile
    zin = zipfile.ZipFile(io.BytesIO(data))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zout:
        for info in zin.infolist():
            raw = zin.read(info)
            if info.filename.endswith(".json"):
                raw = json.dumps(_walk_replace(json.loads(raw), terms), ensure_ascii=False).encode()
            elif info.filename.endswith((".md", ".txt", ".jsonl")):
                raw = _replace_all(raw.decode("utf-8", errors="replace"), terms).encode()
            zout.writestr(info.filename, raw)
    return out.getvalue()


def _archive_has(path: Path, terms: list[str]) -> bool:
    import zipfile
    try:
        with zipfile.ZipFile(path) as z:
            return any(_has(z.read(i).decode("utf-8", "replace"), terms) for i in z.infolist())
    except (OSError, zipfile.BadZipFile):
        return False


def _rebuild_fresh(paths: Paths, st: dict[str, Any], archive: Path) -> tuple[Hindsight, dict[str, Any]]:
    """Restore the scrubbed archive into a brand-new memory database. The old database files (whose
    free space and write-ahead log can still hold deleted text) are removed only once that worked."""
    import shutil
    from . import server
    server.stop(paths)
    aside = paths.hindsight / f"pgdata.forget-{now_utc().replace(':', '')}"
    if paths.hs_pgdata.exists():
        replace_file(paths.hs_pgdata, aside)
    try:
        hs = server.ensure_running(paths, st)
        result = rebuild(paths, st, hs, archive=archive, prune_old=False, older_point=True)
    except Exception:
        server.stop(paths)
        shutil.rmtree(paths.hs_pgdata, ignore_errors=True)
        if aside.exists():
            replace_file(aside, paths.hs_pgdata)
        server.ensure_running(paths, st)
        raise
    # this database and any older one set aside by a rollback hold the forgotten text
    for old in paths.hindsight.glob("pgdata.*"):
        shutil.rmtree(old, ignore_errors=True)
    return hs, result


def _fix_rollback_points(paths: Paths, snap: Path) -> None:
    """Rollback points name a memory snapshot; the old ones are gone, so they now use the clean one."""
    if not paths.rollback.exists():
        return
    for meta in paths.rollback.glob("*/point.json"):
        try:
            d = json.loads(meta.read_text())
            d["snapshot"] = str(snap)
            meta.write_text(json.dumps(d, indent=2))
        except (OSError, ValueError):
            continue


# Forgetting is switched off: it matched words, so it couldn't tell two people called Ann apart (or Ann from
# Anna, or "Ann" inside "Annual") and could delete context the user wants to keep. A safer, record-based version
# is planned. The code below stays for that work but can't run.
FORGET_AVAILABLE = False
FORGET_OFF = ("Forgetting isn't available in this version: it matches words, so it can't tell people or things "
              "with similar names apart and could delete what you want to keep. Nothing was changed. A safer way is "
              "planned; meanwhile the assistant can correct or replace what's wrong.")


def forget(paths: Paths, st: dict[str, Any], hs: Hindsight, term: str | list[str],
           confirm: Callable[[dict[str, Any]], bool], backup_hook: Callable[[], None] | None = None) -> dict[str, Any]:
    """Forget terms everywhere rurbot and Hermes keep them on this computer.

    Files and databases are cleaned in place; the memory engine is rebuilt from a scrubbed export into a
    new database (no LLM calls) and the old database files are deleted; git history, snapshots, rollback
    points, the change log and backups follow. What the AI service already received can't be reached."""
    if not FORGET_AVAILABLE:
        raise RurbotError(FORGET_OFF)
    from .. import proc
    terms = _terms(term)
    for t in terms:
        if len(t) < 3:
            raise RurbotError("refusing to forget a term shorter than 3 characters")
        if t.lower() in RESERVED:
            raise RurbotError(f"can't forget {t!r}: rurbot's own files use that word")
    for t in terms:
        proc.mask(t)  # from here on, nothing this process logs contains it
    found = find_term(paths, st, hs, terms)
    if not confirm(found):
        return {"cancelled": True}
    # 1. the change log first (its undo records must be dropped, not rewritten)
    from .. import selfmanage
    for t in terms:
        selfmanage._scrub_changes(paths, t)
    # 2. memory engine: export -> scrub -> restore into a brand-new database
    step("rewriting the memory without the forgotten text")
    clean = scrub_archive(hs.transfer_export(state_mod.bank_generation_id(st)), terms)
    tmp = paths.snapshots / f".forget-{now_utc().replace(':', '')}.zip"
    tmp.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(clean)
    try:
        hs, result = _rebuild_fresh(paths, st, tmp)
    finally:
        tmp.unlink(missing_ok=True)
    # 3. every file and database (sessions, logs, caches, app storage, rollback points)
    changed, _left = scan_files(paths, terms, fix=True)
    # 4. git history, snapshots, rollback points
    from .. import datarepo
    if datarepo.is_repo(paths):
        datarepo.commit_all(paths, "rurbot: forget (content removed at the user's request)")
        datarepo.scrub_history(paths, terms)
    for s_ in list_snapshots(paths):
        s_.unlink()
    snap = snapshot(paths, st, hs)
    _fix_rollback_points(paths, snap)
    if backup_hook:
        backup_hook()
    return {"memories": len(found["memories"]), "pages": len(found["mental_models"]),
            "files": len(changed), "bank": result["bank"], "snapshot": str(snap)}


def verify_forgotten(paths: Paths, st: dict[str, Any], hs: Hindsight, term: str | list[str]) -> list[str]:
    """Where the terms can still be found on this computer (empty list = nowhere rurbot looks)."""
    from .. import datarepo
    terms = _terms(term)
    left = []
    bank = st["memory"]["bank"]
    live = [m for m in hs.iter_memories(bank) if _has((m.get("text") or "") + " " + (m.get("context") or ""), terms)]
    if live:
        left.append(f"{len(live)} memories in the memory engine")
    if any(_has(m.get("content") or "", terms) for m in hs.mental_models(bank)):
        left.append("memory pages")
    _c, files = scan_files(paths, terms, fix=False)
    left += files
    if datarepo.is_repo(paths) and any(datarepo.history_contains(paths, t) for t in terms):
        left.append("data repo git history")
    if any(_archive_has(s, terms) for s in list_snapshots(paths)):
        left.append("memory snapshots")
    raw = [v.encode("utf-8") for t in terms for v in {t, t.lower(), t.upper(), t.title()}]
    for f in paths.hindsight.rglob("*") if paths.hindsight.exists() else []:
        if "models" in f.parts or ".venv" in f.parts or "venv" in f.parts:
            continue
        try:
            if f.is_file() and f.stat().st_size <= MAX_FILE and any(n in f.read_bytes() for n in raw):
                left.append(f"memory database file {f.relative_to(paths.home)}")
        except OSError:
            continue
    return left


def digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:16]
