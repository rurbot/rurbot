# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Folders the user shares with the assistant. The lock itself is in data/hermes-plugin (lock.py, box.py)."""

from __future__ import annotations

import datetime
import importlib.util
import json
import os
from pathlib import Path
from typing import Any

from . import bundle, hermes
from .paths import Paths
from .proc import RurbotError

MIN_KERNEL = "6.2"


LOCKS_HERE = os.name != "nt"  # the lock is a part of Linux; nothing on Windows does the same yet
NO_LOCK = ("there is no file lock on Windows yet: the assistant can reach everything your account can. It asks before "
           "sensitive actions, but that check can be wrong")


def on(st: dict[str, Any]) -> bool:
    return LOCKS_HERE and (st.get("access") or {}).get("sandbox", "on") != "off"


def box():
    """The plugin's rules on what the assistant may touch (one set of rules, used here and inside Hermes)."""
    f = bundle.data_file("hermes-plugin") / "box.py"
    spec = importlib.util.spec_from_file_location("rurbot_box", f)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def workspace(st: dict[str, Any]) -> Path:
    return Path(st["access"].get("workspace") or Path.home() / "rurbot-files")


def settings(st: dict[str, Any]) -> dict[str, Any]:
    """Hermes settings that send its command, code and file tools through the lock."""
    if not LOCKS_HERE:
        return {"terminal.backend": "local", "terminal.cwd": workspace(st).as_posix()}
    if not on(st):
        return {"terminal.backend": "local"}
    # Hermes keeps the browser off beside a sandbox it doesn't know; the plugin starts it through the same lock
    return {"terminal.backend": "rurbot", "terminal.cwd": workspace(st).as_posix(), "bot_desktop.placement": "gateway"}


def parse(entry: str) -> tuple[str, str, str]:
    mode, until, path = (entry.split(" ", 2) + ["", ""])[:3]
    return mode, until, path


def listing(st: dict[str, Any]) -> list[dict[str, str]]:
    today = datetime.date.today().isoformat()
    out = []
    for e in st["access"].get("folders") or []:
        mode, until, path = parse(e)
        if until == "-" or until >= today:
            out.append({"folder": path, "access": "read and change" if mode == "edit" else "read only",
                        "until": "until taken back" if until == "-" else until})
    return out


def check_folder(paths: Paths, raw: str) -> Path:
    """The real folder behind a name, or why it can't be shared."""
    if not raw.strip():
        raise RurbotError("name the folder to share")
    p = Path(raw).expanduser()
    if not p.is_absolute():
        raise RurbotError(f"give the folder's full path, not {raw!r}")
    if not p.is_dir():
        raise RurbotError(f"there is no folder {p}")
    if p.resolve() != Path(str(p)):  # the approval must show the folder that is really shared
        raise RurbotError(f"{p} is a link to {p.resolve()}; name that folder")
    home = Path.home().resolve()
    own = paths.home.resolve()
    if home.is_relative_to(p) or own.is_relative_to(p):
        raise RurbotError(f"{p} holds your whole home folder, with keys and private data; share the folder needed instead")
    if p.is_relative_to(own):
        raise RurbotError("rurbot's own folder can't be shared")
    if p.is_relative_to(home) and any(part.startswith(".") for part in p.relative_to(home).parts):
        raise RurbotError(f"{p} is a hidden settings folder (keys, sign-ins, programs' data) and can't be shared")
    for top in ("/etc", "/usr", "/boot", "/root", "/proc", "/sys", "/dev", "/run", "/var"):
        if p == Path(top) or (p.is_relative_to(top) and not p.is_relative_to("/run/media")):
            raise RurbotError(f"{p} belongs to the system and can't be shared")
    if "\n" in str(p):
        raise RurbotError("a folder with a line break in its name can't be shared")
    return p


def share(paths: Paths, st: dict[str, Any], raw: str, read_only: bool, days: int | None) -> str:
    if not LOCKS_HERE:
        raise RurbotError("there is nothing to share on Windows: the assistant can already use every folder you can")
    p = check_folder(paths, raw)
    if days is not None and not 1 <= days <= 3650:
        raise RurbotError("--days must be between 1 and 3650")
    for e in [f"edit - {workspace(st)}", *(st["access"].get("folders") or [])]:
        mode, end, path = parse(e)
        # inside a folder the assistant can change, it could swap this one for a link to somewhere else
        if mode == "edit" and p != Path(path) and p.is_relative_to(path):
            raise RurbotError(f"{p} is inside {path}, which the assistant can already change")
    until = (datetime.date.today() + datetime.timedelta(days=days - 1)).isoformat() if days else "-"
    keep = [e for e in st["access"].get("folders") or []
            if parse(e)[2] != str(p) and (read_only or not Path(parse(e)[2]).is_relative_to(p))]
    st["access"]["folders"] = [*keep, f"{'read' if read_only else 'edit'} {until} {p}"]
    return f"{p} is shared ({'read only' if read_only else 'read and change'}" + (f", until {until})" if days else ")")


def remove(st: dict[str, Any], raw: str) -> str:
    want = {raw, str(Path(raw).expanduser()), str(Path(raw).expanduser().resolve())}
    have = st["access"].get("folders") or []
    keep = [e for e in have if parse(e)[2] not in want]
    if len(keep) == len(have):
        raise RurbotError(f"{raw} isn't shared (`rurbot self folder list` shows what is)")
    st["access"]["folders"] = keep
    return f"{raw} is no longer shared; this counts from the next command on"


def works(paths: Paths, st: dict[str, Any]) -> tuple[bool, str]:
    """Ask Hermes itself to run a command, and see that it can use its own folder and can't read rurbot's keys."""
    if not LOCKS_HERE:
        return False, NO_LOCK
    if not on(st):
        return False, "switched off by you: the assistant can reach everything your account can"
    code = ("import json, os\nfrom hermes_cli import plugins\nplugins._ensure_plugins_discovered()\n"
            "from agent.terminal_env_registry import get_provider\n"
            "p = get_provider('rurbot')\n"
            "e = p.create_environment(cwd='', timeout=60) if p else None\n"
            f"keys = {str(paths.state_file)!r}\n"
            "own = e.execute('echo LOCK-OK > $TMPDIR/check && cat $TMPDIR/check; rm -f $TMPDIR/check') if e else {}\n"
            "bad = e.execute('head -c 1 ' + keys + ' | wc -c; echo; head -c 1 ' + keys + ' >/dev/null && echo LEAK') "
            "if e else {}\n"
            "e and e.cleanup()\n"
            "from tools import browser_use_cli as b\nfrom browser import launcher\n"
            "print(json.dumps({'found': bool(p), 'own': own.get('output', ''), 'bad': bad.get('output', ''), "
            "'browser': bool(getattr(b._run_cli_killing_process_group, 'rurbot_locked', False)) and "
            "bool(getattr(launcher._spawn, 'rurbot_locked', False))}))")
    try:
        r = json.loads(hermes._hermes_py(paths, code, timeout=120) or "{}")
    except ValueError:
        r = {}
    if not r.get("found"):
        return False, "Hermes didn't load the lock, so the assistant can't run commands"
    if "LOCK-OK" not in r.get("own", ""):
        why = r.get("own", "").strip().splitlines()
        return False, (f"commands don't run ({why[-1][:200] if why else 'no answer'}). It needs Linux {MIN_KERNEL} or "
                       "newer")
    if "LEAK" in r.get("bad", "") or "denied" not in r.get("bad", "").lower():
        return False, "a test command could read rurbot's own settings"
    if not r.get("browser"):
        return False, "commands are locked, but the browser helper isn't, so it stays off"
    n = len(listing(st))
    return True, f"commands reach only {workspace(st)}, the wiki and {n} shared folder{'' if n == 1 else 's'}"
