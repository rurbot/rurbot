# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Subprocess helpers. Commands are logged with secret values masked."""

from __future__ import annotations

import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Mapping, Sequence

from . import redact


class RurbotError(RuntimeError):
    """A failure with a message meant for the user."""


_LOG: Path | None = None
_JSON = False  # machine-readable progress for the graphical Setup (one JSON object per line)


out = print  # progress.py puts its own here while it shows a live line


def set_json(on: bool) -> None:
    global _JSON
    _JSON = on


def json_mode() -> bool:
    return _JSON


def event(kind: str, **fields) -> None:
    """A structured event for the graphical Setup; in terminal mode only logged."""
    import json as _json
    if _JSON:
        print(_json.dumps({"type": kind, **fields}, ensure_ascii=False), flush=True)
    log(f"event {kind} {redact.redact(str(fields))}")


def set_log(path: Path) -> None:
    global _LOG
    path.parent.mkdir(parents=True, exist_ok=True)
    _LOG = path


_MASKS: list = []  # compiled patterns of text being forgotten: never written to a log


def mask(term: str) -> None:
    """From now on in this process, log lines and error messages show `term` as [forgotten]."""
    import re
    _MASKS.append(re.compile(re.escape(term), re.IGNORECASE))


def scrub(text: str) -> str:
    for rx in _MASKS:
        text = rx.sub("[forgotten]", text)
    return text


def log(msg: str) -> None:
    if _LOG is None:
        return
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with _LOG.open("a", encoding="utf-8") as f:
        f.write(f"{stamp} {scrub(redact.redact(msg))}\n")


def say(msg: str) -> None:
    if _JSON:
        event("say", text=msg)
        return
    out(msg, flush=True)
    log(msg)


def step(msg: str) -> None:
    if _JSON:
        event("step", text=msg)
        return
    say(f"→ {msg}")


def ok(msg: str) -> None:
    if _JSON:
        event("ok", text=msg)
        return
    say(f"✓ {msg}")


def warn(msg: str) -> None:
    if _JSON:
        event("warn", text=msg)
        return
    out(f"⚠ {msg}", file=sys.stderr, flush=True)
    log(f"WARN {msg}")


_PHASES: list[tuple[str, str]] = []


def set_phases(phases: list[tuple[str, str]]) -> None:
    """Declare the install's phases (id, plain label) so Setup can draw one progress bar."""
    _PHASES[:] = phases
    event("phases", phases=[{"id": i, "label": label} for i, label in phases])


def phase(pid: str) -> None:
    ids = [i for i, _ in _PHASES]
    label = dict(_PHASES).get(pid, pid)
    idx = ids.index(pid) if pid in ids else -1
    if _JSON:
        event("phase", id=pid, label=label, index=idx, total=len(ids))
    else:
        say(f"\n[{idx + 1}/{len(ids)}] {label}" if idx >= 0 else f"\n{label}")


def run(cmd: Sequence[str | os.PathLike], *, env: Mapping[str, str] | None = None,
        cwd: Path | None = None, check: bool = True, capture: bool = False,
        timeout: float | None = None, input_text: str | None = None,
        quiet: bool = False) -> subprocess.CompletedProcess:
    args = [str(c) for c in cmd]
    log("$ " + " ".join(args))
    if _JSON and not capture:
        quiet = True  # never let a child's output break the JSON stream
    full_env = dict(os.environ)
    if env:
        full_env.update(env)
    stdout = subprocess.PIPE if (capture or quiet) else None
    stderr = subprocess.PIPE if (capture or quiet) else None
    try:
        cp = subprocess.run(args, env=full_env, cwd=cwd, stdout=stdout, stderr=stderr, text=True, errors="replace",
                            timeout=timeout, input=input_text)
    except FileNotFoundError as exc:
        raise RurbotError(f"command not found: {args[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise RurbotError(f"timed out after {timeout}s: {' '.join(args[:3])}") from exc
    if capture or quiet:
        log((cp.stdout or "")[-4000:] + (cp.stderr or "")[-4000:])
    if check and cp.returncode != 0:
        tail = ((cp.stderr or "") + (cp.stdout or ""))[-1500:] if (capture or quiet) else ""
        raise RurbotError(scrub(f"command failed ({cp.returncode}): {' '.join(args[:4])}\n{redact.redact(tail)}"))
    return cp
