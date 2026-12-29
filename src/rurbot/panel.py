# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""What the graphical surfaces show and do: the rurbot page in the app, the `/rurbot` chat command and the
Repair page all read `overview()` and start the same fixed list of actions. Nothing here needs the AI.

Every action runs as a background job: `rurbot panel run <action>` started detached, its output in a log, its
outcome in a small status file, so a page can close or reload without losing track of it. One job at a time.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import processes
from . import state as state_mod
from .files import replace_file
from .paths import Paths
from .proc import RurbotError, ok, step, warn

# action id -> (plain label, where it may start, rurbot command). "app": safe while the app is open; "repair":
# replaces programs or data the running app uses, so only from the Repair page with the app closed.
ACTIONS: dict[str, tuple[str, str, list[str]]] = {
    "check": ("Check everything", "app", ["doctor"]),
    "backup": ("Back up now", "app", ["backup", "now"]),
    "memory-start": ("Start memory", "app", ["memory", "start"]),
    "snapshot": ("Save a memory snapshot", "app", ["memory", "snapshot"]),
    "update-check": ("Look for an update", "app", ["update", "check"]),
    "undo": ("Undo this change", "app", ["self", "undo"]),
    "limit": ("Change the monthly limit", "repair", ["self", "set", "spending.monthly_limit"]),
    "restart": ("Restart rurbot", "repair", ["panel", "_restart"]),
    "repair": ("Repair the installation", "repair", ["install", "--non-interactive", "--no-open"]),
    "update-apply": ("Install the update", "repair", ["update", "apply"]),
    "rollback": ("Go back to before the last update", "repair", ["update", "rollback"]),
    "restore": ("Bring back from a backup", "repair", ["restore", "--from"]),
    "setup": ("Change the AI service", "repair", ["setup", "--non-interactive", "--key-stdin", "--provider"]),
}

# which action fixes a failing check (shown as a button next to it)
FIXES = {"memory server": "memory-start", "memory bank": "memory-start", "backup": "backup",
         "snapshots": "snapshot", "memory recovery": "restore", "AI service": "setup", "spending": "setup",
         "installed state": "repair", "tools": "repair", "hermes": "repair", "security policy": "repair",
         "memory plugin": "repair", "approval guard": "repair", "desktop app": "repair",
         "secret files": "repair", "schedule": "repair", "memory repository": "repair"}

_CHANGE_ID = re.compile(r"^\d{8}-\d{6}-\d{3}$")
_SERVICE = re.compile(r"^(hermes:)?[a-z0-9][a-z0-9_.-]{0,60}$")
_MODEL = re.compile(r"^[A-Za-z0-9][\w.:/@+-]{0,150}$")


def _job_file(paths: Paths) -> Path:
    return paths.home / "state" / "panel-job.json"


def _job_log(paths: Paths) -> Path:
    return paths.logs / "panel-job.log"


def overview(paths: Paths, st: dict[str, Any]) -> dict[str, Any]:
    """Everything the pages show, in plain words. Each part is gathered on its own: one broken part never
    hides the others."""
    from . import doctor, selfmanage
    out: dict[str, Any] = {"name": (st.get("agent") or {}).get("name") or "rurbot",
                           "user": (st.get("user") or {}).get("name") or ""}
    try:
        backups_on = bool((st.get("backup") or {}).get("enabled") and (st.get("backup") or {}).get("repo"))
        out["checks"] = [{"name": c.name, "status": c.status, "detail": plain(c.detail),
                          "fix": None if c.status == "ok" or (c.name == "backup" and not backups_on)
                          else FIXES.get(c.name)}
                         for c in doctor.checks(paths, st)]
    except Exception as exc:  # noqa: BLE001  (the page must still open to offer a repair)
        out["checks"] = [{"name": "health check", "status": "fail", "detail": f"couldn't run: {exc}",
                          "fix": "repair"}]
    try:
        out["changes"] = [{"id": e["id"], "summary": e.get("summary", ""), "when": _when(e["id"])}
                          for e in reversed(selfmanage._active(paths)[-10:])]
    except Exception:  # noqa: BLE001
        out["changes"] = []
    b = st.get("backup") or {}
    out["backup"] = {"on": bool(b.get("enabled") and b.get("repo")), "where": b.get("repo", ""),
                     "last": b.get("last_success", ""), "kind": b.get("last_kind", ""),
                     "error": b.get("last_error", ""), "time": b.get("time", "03:30")}
    up = st.get("upgrades") or {}
    from . import upgrade
    candidate = up.get("candidate") or {}
    points = upgrade.list_points(paths)
    out["update"] = {"policy": up.get("policy", "ask"), "available": bool(candidate.get("commit")),
                     "commit": candidate.get("commit", ""), "version": candidate.get("version", ""),
                     "point": points[-1].name if points else ""}
    out["job"] = job(paths)
    return out


_HINT = re.compile(r"\s*(?:\(\s*`[^`]*`\s*\)|[—–-]+\s*(?:run|use|try)?\s*`[^`]*`|;?\s*(?:run|use|try)\s+`[^`]*`)")


def plain(detail: str) -> str:
    """A check's detail for a page: without the terminal command at its end (the page has a button)."""
    return _HINT.sub("", detail).strip(" ;—-") or detail


def _when(cid: str) -> str:
    try:
        t = datetime.strptime(cid[:15], "%Y%m%d-%H%M%S").replace(tzinfo=timezone.utc)
        return t.astimezone().strftime("%d %b %H:%M")
    except ValueError:
        return ""


def job(paths: Paths) -> dict[str, Any]:
    """The current or last job: action, state (running/done/failed), when, and the end of its output."""
    f = _job_file(paths)
    if not f.exists():
        return {}
    try:
        j = json.loads(f.read_text())
    except ValueError:
        return {}
    if j.get("state") == "running" and "pid" not in j and _age(j) < 30:
        pass  # just started; the wrapper's process id is being recorded
    elif j.get("state") == "running" and not processes.alive(j.get("pid", 0)):
        j.update(state="failed", message="it stopped without finishing")
    log = _job_log(paths)
    j["output"] = _clean(log.read_text(errors="replace")[-4000:]) if log.exists() else ""
    return j


def _age(j: dict[str, Any]) -> float:
    try:
        return (datetime.now(timezone.utc) - datetime.fromisoformat(j["started"])).total_seconds()
    except (KeyError, ValueError):
        return 1e9


def _clean(text: str) -> str:
    """Program output for a page: no terminal colour codes, no progress-event lines."""
    text = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", text)
    return "\n".join(line for line in text.splitlines() if not line.startswith('{"type"'))


def command(action: str, arg: str = "", extra: dict[str, str] | None = None) -> list[str]:
    """The rurbot command line for an action. Only listed actions; arguments are checked, never shell text."""
    if action not in ACTIONS:
        raise RurbotError(f"unknown action {action!r}")
    args = list(ACTIONS[action][2])
    extra = extra or {}
    if action == "setup":
        from . import providers
        if not _SERVICE.match(arg) or (not arg.startswith("hermes:") and arg not in providers.PROVIDERS):
            raise RurbotError("choose one of the listed AI services")
        args.append(arg)
        if extra.get("model"):
            if not _MODEL.match(extra["model"]):
                raise RurbotError("that model name has characters a model name can't have")
            args += ["--model", extra["model"]]
        mem = extra.get("memory", "")
        if mem:
            if mem != "none" and (not _SERVICE.match(mem) or mem not in providers.PROVIDERS):
                raise RurbotError("choose a listed service for memory, or none")
            args += ["--memory-provider", mem]
        if extra.get("memory_model"):
            if not _MODEL.fullmatch(extra["memory_model"]):
                raise RurbotError("check the memory model name")
            args += ["--memory-model", extra["memory_model"]]
        if extra.get("limit"):
            from . import spending
            args += ["--monthly-limit", f"{spending.parse_limit(extra['limit']):g}"]
        if extra.get("unlimited"):
            args.append("--accept-unlimited")
        return args
    if extra and not (action == "restore" and extra == {"partial": "1"}):
        raise RurbotError(f"{action} takes no extra details")
    if action == "undo":
        if not _CHANGE_ID.match(arg):
            raise RurbotError("which change? (its id is missing or malformed)")
        args.append(arg)
    elif action == "limit":
        from . import spending
        args.append(f"{spending.parse_limit(arg):g}")
    elif action == "restore":
        if not arg or arg.startswith("-") or "\n" in arg:
            raise RurbotError("say where the backup is (a folder or a backup address)")
        args.append(arg)
        if extra:
            args.append("--partial")
    elif arg:
        raise RurbotError(f"{action} takes no details")
    return args


def _job_lock(paths: Paths):
    """Looking whether a job runs and writing the job file happen as one step, across processes."""
    from .selfmanage import _FileLock
    lock = paths.home / "state" / "panel-job.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    return _FileLock(lock)


def start(paths: Paths, action: str, arg: str = "", where: str = "app", key: str = "",
          extra: dict[str, str] | None = None) -> dict[str, Any]:
    """Start an action in the background. Refuses a Repair-only action from the app, and a second job while one
    runs. Keys (a backup key, an AI-service key) go to the job on its standard input, never on a command line
    or in a file."""
    target = action in ("update-apply", "rollback")
    args = command(action, "" if target else arg, extra)
    if ACTIONS[action][1] == "repair" and where != "repair":
        raise RurbotError(f"\"{ACTIONS[action][0]}\" replaces parts the open app uses: close the app and use "
                          "rurbot Repair from the menu")
    if target:
        from . import upgrade
        if action == "update-apply":
            candidate = state_mod.load(paths.state_file)["upgrades"].get("candidate") or {}
            if not arg or arg != candidate.get("commit"):
                raise RurbotError("the update changed; check again before installing")
        else:
            points = upgrade.list_points(paths)
            if arg != (points[-1].name if points else ""):
                raise RurbotError("rollback point changed; reload Repair first")
    with _job_lock(paths):
        cur = job(paths)
        if cur.get("state") == "running":
            raise RurbotError(f"\"{cur.get('label')}\" is still running; wait for it to finish")
        if action == "restore":
            if not key.strip():
                raise RurbotError("the backup key is needed to open the backup")
            args += ["--key-stdin"]
        log = _job_log(paths)
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_bytes(b"")
        j = {"action": action, "label": ACTIONS[action][0], "state": "running",
             "started": datetime.now(timezone.utc).isoformat()}
        if target:
            j["target"] = arg
        _save_job(paths, j)
        env = {**os.environ, "RURBOT_HOME": str(paths.home), "NO_COLOR": "1"}
        # a small wrapper process runs the command and records how it ended, whoever started it
        p = subprocess.Popen([sys.executable, "-m", "rurbot", "panel", "_job", "--", *args], stdin=subprocess.PIPE,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env, **processes.detached())
        assert p.stdin is not None
        try:
            p.stdin.write((key.strip() + "\n").encode() if key else b"")
            p.stdin.close()
        except OSError:
            pass
        j["pid"] = p.pid
        _save_job(paths, j)
        return j


def _save_job(paths: Paths, j: dict[str, Any]) -> None:
    f = _job_file(paths)
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(j))
    replace_file(tmp, f)


def repair_target(paths: Paths, action: str) -> str | None:
    """Only the child of this running Repair job may use the target shown on the page."""
    with _job_lock(paths):  # start() has recorded the wrapper PID
        j = job(paths)
        if j.get("state") == "running" and j.get("action") == action and processes.started_by(j.get("pid", 0)):
            return j.get("target")
    return None


def run_job(paths: Paths, args: list[str]) -> int:
    """The wrapper: run one rurbot command with its output in the job log, then record the outcome."""
    from . import selfmanage  # noqa: F401  (_job_lock needs it; after an update the files are another version's)
    key = sys.stdin.read()
    with _job_log(paths).open("ab") as out:
        code = subprocess.run([sys.executable, "-m", "rurbot", *args], input=key.encode(), stdout=out,
                              stderr=subprocess.STDOUT).returncode
    ran = code == 0 or (args == ["doctor"] and code == 1)  # the check ran; its findings are in the output
    with _job_lock(paths):  # a quick command can end before start() has finished writing the job file
        j = json.loads(_job_file(paths).read_text()) if _job_file(paths).exists() else {}
        _save_job(paths, {**j, "state": "done" if ran else "failed", "code": code,
                          "ended": datetime.now(timezone.utc).isoformat()})
    return code


def restart(paths: Paths, st: dict[str, Any]) -> int:
    """Close the app, start every background program again, open the app. The app is never forced to close, and the
    rest goes on when one part doesn't start."""
    from . import desktop, restore
    from .memory import server
    from .service import ServiceManager
    was_open = desktop._running(paths)
    if was_open:
        step("closing the app (if it asks whether to stop its work, answer there)")
    if not desktop.quit_app(paths):
        raise RurbotError("the app is still open, so nothing was restarted. If it asks whether to stop its work, "
                          "answer there, then try again")
    if app := desktop.current(paths, st):
        desktop.remove_old(paths, app)  # an update leaves the app that was open, on Windows
    problems = []
    try:
        restore._stop_background(paths)  # Hermes' gateway outlives the app, which would only connect to it again
    except (RurbotError, OSError, subprocess.SubprocessError) as exc:
        problems.append(str(exc))
    for name in sorted(f.stem for f in paths.run.glob("*.spec")):  # each installed background program has one
        if name != server.SERVICE:
            step(f"restarting {name}")
            try:
                ServiceManager(paths).start(name)
            except (RurbotError, OSError, subprocess.SubprocessError) as exc:
                problems.append(f"{name} didn't start ({exc})")
    try:
        server.ensure_running(paths, st, timeout=300, restart=True)
    except (RurbotError, OSError, subprocess.SubprocessError) as exc:
        problems.append(f"memory didn't start ({exc})")
    if (st.get("model") or {}).get("provider"):
        how = desktop.open_first_conversation(paths, st)
    else:  # nothing to chat with yet
        how = desktop.open_app(paths) if was_open else "handed"
    if how not in ("ready", "handed"):
        problems.append("the app didn't open")
    if problems:
        raise RurbotError("; ".join(problems))
    ok("rurbot is running again")
    return 0


def after_update(paths: Paths, st: dict[str, Any], replaced: bool = False) -> None:
    """Hermes' gateway outlives the app and would go on with the version from before. It ends here, unless the app
    or the chat that asked for the update is using it: then "Restart rurbot" does it. `replaced`: Hermes' own files are
    another version's now, so it can't go on in any case; an open app starts a new one."""
    from . import desktop, restore
    from .packs import always_on
    if restore.inside_background(paths) or (desktop._running(paths) and not replaced):
        return
    try:
        restore._stop_background(paths)
        if (paths.run / f"{always_on.SERVICE}.spec").exists():
            always_on.refresh(paths, st)
    except (RurbotError, OSError, subprocess.SubprocessError) as exc:  # the update itself is fine
        warn(f"{exc}. \"Restart rurbot\" in rurbot Repair tries again")


def wait_job(paths: Paths, timeout: float = 3600) -> dict[str, Any]:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        j = job(paths)
        if j.get("state") != "running":
            return j
        time.sleep(0.5)
    return job(paths)


def text(paths: Paths, st: dict[str, Any]) -> str:
    """The overview as chat text (the `/rurbot` command)."""
    o = overview(paths, st)
    icon = {"ok": "✓", "warn": "⚠", "fail": "✗"}
    bad = [c for c in o["checks"] if c["status"] != "ok"]
    lines = [f"**{o['name']}: " + ("everything is working**" if not bad else f"{len(bad)} thing(s) need attention**")]
    lines += [f"{icon[c['status']]} {c['name']}: {c['detail']}" for c in bad]
    b = o["backup"]
    lines.append("Backup: " + (f"last {b['last'][:16].replace('T', ' ')} UTC ({b['kind']}), daily at {b['time']}"
                               if b["on"] and b["last"] else "not set up" if not b["on"] else "none has succeeded yet"))
    if o["update"]["available"]:
        lines.append("An update is available: install it from rurbot Repair (menu).")
    if o["changes"]:
        lines.append("Recent changes you can undo: " + "; ".join(f"{c['summary']} ({c['id']})"
                                                                 for c in o["changes"][:3]))
    lines.append("Commands: /rurbot check · /rurbot backup · /rurbot memory · /rurbot undo <id>. "
                 "If the app misbehaves, open rurbot Repair from the menu.")
    return "\n".join(lines)


def chat_command(paths: Paths, raw: str) -> str:
    """`/rurbot [check|backup|memory|undo <id>]`: runs without the AI and waits for the result."""
    words = raw.split()
    st = state_mod.load(paths.state_file)
    if not words or words[0] in ("status", "help"):
        return text(paths, st)
    action = {"check": "check", "backup": "backup", "memory": "memory-start", "undo": "undo"}.get(words[0])
    if action is None:
        return f"I don't know /rurbot {words[0]}. Try /rurbot, /rurbot check, /rurbot backup or /rurbot memory."
    try:
        start(paths, action, words[1] if len(words) > 1 else "")
    except RurbotError as exc:
        return str(exc)
    j = wait_job(paths, timeout=1800)
    out = (j.get("output") or "").strip()
    head = "Done." if j.get("state") == "done" else "That didn't work." if j.get("state") == "failed" else "Still running."
    return head + ("\n```\n" + out[-1500:] + "\n```" if out else "")
