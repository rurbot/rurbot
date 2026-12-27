# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""`rurbot doctor`: fast checks that the install matches the bundle and the security policy."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Any, Callable

from . import bundle as bundle_mod
from . import datarepo, hermes, platform_info, schedule
from .memory import ops, server, wiki
from .paths import Paths
from .proc import say


@dataclass
class Check:
    name: str
    status: str  # ok | warn | fail
    detail: str = ""


def _perm_ok(p) -> bool:
    return os.name == "nt" or (p.exists() and (p.stat().st_mode & 0o077) == 0)


def private_files() -> str:
    return "0600" if os.name != "nt" else "in your user folder, which Windows keeps from other ordinary accounts"


def last_answer(paths, st):
    """When the current AI service last really answered: setup's test, or a chat reply after the switch."""
    import sqlite3
    from datetime import datetime, timezone

    def when(ts):
        try:
            d = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
        except ValueError:
            return None
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    m = st["model"]
    best = when(m["last_answer"]) if m.get("last_answer") else None
    since = when(m["changed_at"]) if m.get("changed_at") else None
    db = paths.hermes_home / "state.db"
    if db.exists():
        try:
            con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=2)
            try:
                cols = {r[1] for r in con.execute("PRAGMA table_info(messages)")}
                failed = " AND coalesce(display_kind, '') != 'failed_turn'" if "display_kind" in cols else ""
                row = con.execute("SELECT max(timestamp) FROM messages WHERE role = 'assistant' "
                                  "AND coalesce(content, '') != '' "
                                  "AND coalesce(finish_reason, '') NOT IN ('error', 'length_error')"
                                  + failed).fetchone()
            finally:
                con.close()
            if row and row[0]:
                chat = datetime.fromtimestamp(float(row[0]), timezone.utc)
                if (since is None or chat >= since) and (best is None or chat > best):
                    best = chat
        except (sqlite3.Error, ValueError):
            pass
    return best


def last_failure(paths, st):
    """(when, plain reason) of a failed reply newer than the last real answer, or None.
    Hermes keeps a failed turn as an assistant row with display_kind 'failed_turn' and the error in its metadata."""
    import json
    import sqlite3
    from datetime import datetime, timezone
    db = paths.hermes_home / "state.db"
    if not db.exists():
        return None
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=2)
        try:
            if "display_kind" not in {r[1] for r in con.execute("PRAGMA table_info(messages)")}:
                return None
            row = con.execute("SELECT timestamp, display_metadata FROM messages WHERE role = 'assistant' "
                              "AND display_kind = 'failed_turn' ORDER BY timestamp DESC LIMIT 1").fetchone()
        finally:
            con.close()
    except (sqlite3.Error, ValueError):
        return None
    if not row or not row[0]:
        return None
    when = datetime.fromtimestamp(float(row[0]), timezone.utc)
    last = last_answer(paths, st)
    since = st["model"].get("changed_at")
    if (last is not None and last >= when) or (since and when < datetime.fromisoformat(since.replace("Z", "+00:00"))):
        return None
    try:
        meta = json.loads(row[1] or "{}")
    except ValueError:
        meta = {}
    layer = ((meta.get("error_surface") or {}).get("layer") or "") if isinstance(meta, dict) else ""
    err = " ".join(str(meta.get("error", "") if isinstance(meta, dict) else "").split())[:120]
    if layer == "auth":
        return when, "the AI service rejected the key at the last message"
    return when, "the last message got no answer" + (f" ({err})" if err else "")


def checks(paths: Paths, st: dict[str, Any]) -> list[Check]:
    b = bundle_mod.load()
    out: list[Check] = []

    def add(name: str, fn: Callable[[], tuple[str, str]]):
        try:
            status, detail = fn()
        except Exception as exc:  # a broken check is a failed check
            status, detail = "fail", str(exc)[:300]
        out.append(Check(name, status, detail))

    add("platform", lambda: ("ok", platform_info.supported()[1]) if platform_info.supported()[0]
        else ("fail", platform_info.supported()[1]))
    add("installed state", lambda: ("ok", f"bundle {st['rurbot']['bundle']}") if paths.state_file.exists()
        else ("fail", "rurbot.toml missing — run `rurbot install`"))
    add("tools", lambda: ("ok", "gitleaks, restic") if all(paths.tool(t).exists() for t in ("gitleaks", "restic"))
        else ("fail", "gitleaks or restic missing"))

    def memory_server():
        v = server.installed_version(paths)
        if v != b["hindsight"]["version"]:
            return "fail", f"Hindsight {v or 'missing'}, bundle wants {b['hindsight']['version']}"
        hs = server.client(paths, st, timeout=20)
        if not hs.health():
            return "fail", "memory server not responding (try `rurbot memory start`)"
        return "ok", f"Hindsight {v} on 127.0.0.1:{st['memory']['port']}"
    add("memory server", memory_server)

    def bank():
        hs = server.client(paths, st, timeout=20)
        from . import state as sm
        gen = sm.bank_generation_id(st)
        if st["memory"]["bank"] not in hs.aliases(gen):
            return "fail", f"alias {st['memory']['bank']!r} not on {gen}"
        mms = {m["id"] for m in hs.mental_models(gen)}
        want = {m["id"] for m in ops.template(st).get("mental_models", [])}
        if not want <= mms:
            return "fail", f"missing memory pages {sorted(want - mms)}"
        cfg = hs.bank_config(gen)
        md = json.dumps(cfg).replace(" ", "")
        if '"memory_defense":{"enabled":true' not in md and '"enabled":true' not in md:
            return "warn", "could not confirm Memory Defense is enabled"
        return "ok", f"{gen} as '{st['memory']['bank']}', {hs.count_memories(gen)} memories"
    add("memory bank", bank)

    add("hermes", lambda: ("ok", f"{b['hermes']['tag']} ({hermes.installed_commit(paths)[:10]})")
        if hermes.installed_commit(paths) == b["hermes"]["commit"]
        else ("fail", f"Hermes commit {hermes.installed_commit(paths)[:10] or 'missing'} != bundle {b['hermes']['commit'][:10]}"))

    def policy():
        d = hermes.drift(paths, st)
        return ("ok", "security policy in force") if not d else ("fail", "; ".join(d))
    add("security policy", policy)

    def plugin():
        f = paths.hermes_home / "hindsight" / "config.json"
        if not f.exists():
            return "fail", "Hindsight plugin config missing"
        cfg = json.loads(f.read_text())
        if cfg.get("api_url") != f"http://127.0.0.1:{st['memory']['port']}" or cfg.get("mode") != "local_external":
            return "fail", "plugin points at the wrong memory server"
        from . import runner
        if not runner.read_env_file(paths.hermes_home / ".env").get("HINDSIGHT_API_KEY"):
            return "fail", "memory API key missing from Hermes .env"
        held = hermes.plugin_revision(paths, b["hermes"]["memory_plugin"])
        if held != b["hermes"]["memory_plugin_ref"]:
            return "fail", (f"memory plugin not at the tested revision ({(held or 'unpinned')[:10]}); "
                            "run `rurbot install`")
        return "ok", f"Hermes → memory server (local_external, authenticated; plugin {held[:8]})"
    add("memory plugin", plugin)

    def ai_service():
        if not st["model"].get("provider"):
            return "warn", "not chosen yet — run `rurbot setup`"
        from .memory.server import memory_route
        mp, mmodel, _ = memory_route(st)
        mem = "no fact extraction yet" if mp is None else f"memory: {mp.label} {mmodel}"
        name = f"{st['model']['provider']} {st['model']['model']}; {mem}"
        failed = last_failure(paths, st)
        if failed:
            return "fail", f"{name} — {failed[1]}; change the key or the service in rurbot Repair"
        last = last_answer(paths, st)
        if last is None:
            return "warn", f"{name} — not seen answering yet (setup's test was skipped and no chat since)"
        from datetime import datetime, timezone
        days = (datetime.now(timezone.utc) - last).days
        if days > 14:
            return "warn", f"{name} — last answered {days} days ago; say hello to check it still works"
        return "ok", f"{name}; last answered {'today' if days == 0 else f'{days} days ago'}"
    add("AI service", ai_service)

    def guard():
        from . import selfmanage
        good, detail = selfmanage.guard_installed(paths)
        return ("ok", "approval guard " + detail) if good else ("fail", f"approval guard: {detail} (run `rurbot install`)")
    add("approval guard", guard)

    def money():
        from . import spending
        return spending.summary(paths, st)
    add("spending", money)

    def shared_folders():
        from . import access
        good, detail = access.works(paths, st)
        return ("ok" if good else "fail" if access.on(st) else "warn"), detail
    add("what the assistant can reach", shared_folders)

    def app():
        from . import desktop
        d = desktop.current(paths, st)
        if d is None:
            if desktop.has_display() and desktop._source(b, st["hermes"]["commit"]) is not None:
                # a desktop, and an app exists for this system: people expect the window, not a terminal
                return "fail", "desktop app missing; repairing the installation puts it back"
            return "warn", "desktop app not installed (chat with `rurbot`)"
        failed = desktop.failed_start(paths)
        if failed:
            return "fail", (f"didn't start when last opened (exit {failed['code']}, {failed['at']}); "
                            "repairing the installation puts a checked copy back")
        good, kind = desktop.linux_sandbox(d)
        return ("ok", "installed") if good else ("warn", "installed, but it needs your computer password once before it can open: "
                                                            "open it and type the password (or run `rurbot app fix-sandbox`)")
    add("desktop app", app)

    add("secret files", lambda: ("ok", private_files()) if all(_perm_ok(p) for p in (paths.hs_env, paths.hermes_home / ".env"))
        else ("fail", "env files readable by others — run `rurbot install` to fix"))

    def repo():
        if not datarepo.is_repo(paths):
            return "fail", "data repo missing"
        if not (paths.data / ".git" / "hooks" / "pre-commit").exists():
            return "fail", "gitleaks pre-commit hook missing"
        return ("ok", "clean") if datarepo.is_clean(paths) else ("warn", "uncommitted changes (nightly commits them)")
    add("memory repository", repo)

    def pages():
        bad = wiki.unreadable(paths)
        return ("warn", "can't be read as UTF-8 text (save again as UTF-8): " + ", ".join(bad)) if bad \
            else ("ok", "readable")
    add("wiki pages", pages)

    add("schedule", lambda: ("ok", "nightly job installed") if schedule.installed(paths)
        else ("warn", "nightly job not scheduled"))
    add("snapshots", lambda: ("ok", f"{len(ops.list_snapshots(paths))} kept") if ops.list_snapshots(paths)
        else ("warn", "no memory snapshot yet (first one is taken by the nightly job)"))
    if st["memory"].get("recovery_needed"):
        add("memory recovery", lambda: ("fail", st["memory"]["recovery_needed"]))

    def backup_check():
        from datetime import datetime, timezone
        from . import backup
        bk = st["backup"]
        if not bk.get("enabled"):
            return "warn", "UNPROTECTED: no encrypted backup configured (`rurbot backup init <location>`)"
        if os.environ.get("RURBOT_RESTORING"):  # it makes a new one itself, after its own checks
            return "warn", "the restore under way makes a new backup at the end"
        repo = bk["repo"]
        where = backup.location_problem(st)
        if where:
            return "fail", where
        if not bk.get("last_success"):
            return "fail", f"{repo}: no backup has succeeded yet" + (f" (last error: {bk['last_error']})"
                                                                     if bk.get("last_error") else "")
        age = datetime.now(timezone.utc) - datetime.fromisoformat(bk["last_success"])
        notes = []
        if age.days >= 3:
            notes.append(f"the last successful backup is {age.days} days old")
        if bk.get("last_kind") == "partial":
            notes.append("the last backup is partial: " + "; ".join(bk.get("last_omissions") or []))
        if bk.get("last_error"):
            notes.append(f"last error: {bk['last_error']}")
        if backup.same_disk(paths, st):
            notes.append("it is on this computer's own disk, so it doesn't protect against losing the computer")
        if backup.tested_kind(repo):
            notes.append(backup.tested_kind(repo))
        if not bk.get("key_saved"):
            notes.append("the recovery key isn't confirmed saved: see ~/rurbot-backup-recovery-key.txt, then "
                         "`rurbot backup key-saved`")
        last = f"{repo}, last backup {bk['last_success'][:16].replace('T', ' ')} UTC"
        return ("warn", last + "; " + "; ".join(notes)) if notes else ("ok", last + " (complete)")
    add("backup", backup_check)
    enc = platform_info.disk_encryption_status()
    out.append(Check("disk encryption", "ok" if enc == "on" else "warn",
                     {"on": "on", "off": "off — memory is stored unencrypted at rest",
                      "unknown": "could not determine"}[enc]))
    return out


def report(paths: Paths, st: dict[str, Any]) -> int:
    res = checks(paths, st)
    icon = {"ok": "✓", "warn": "⚠", "fail": "✗"}
    say("")
    for c in res:
        say(f"{icon[c.status]} {c.name:<18} {c.detail}")
    fails = sum(1 for c in res if c.status == "fail")
    say(f"\n{len(res) - fails}/{len(res)} checks passed" + (f", {fails} failed" if fails else ""))
    return fails
