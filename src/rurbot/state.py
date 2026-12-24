# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Installed state in rurbot.toml: what is installed, where, and with which settings.

Secrets never live here (keys stay in env files with 0600 permissions)."""

from __future__ import annotations

import copy
import os
import tomllib
from pathlib import Path
from typing import Any

import tomli_w

DEFAULTS: dict[str, Any] = {
    "rurbot": {"version": "", "bundle": "", "installed_at": ""},
    "user": {"name": "", "aliases": [], "language": "en", "timezone": "", "uses": [], "name_from": ""},
    "agent": {"name": "rurbot"},
    "model": {"provider": "", "model": "", "base_url": "", "api_key_env": ""},
    "memory": {
        "port": 0,
        "bank": "rurbot",
        "generation": 1,
        "llm_provider": "",
        "llm_model": "",
        "llm_base_url": "",
        "reranker": "auto",  # auto: plain rank fusion on machines with 2 cores or fewer, else the ONNX model
        "snapshots_keep": 14,
    },
    "hermes": {"tag": "", "commit": ""},
    "hindsight": {"version": ""},
    "packs": {"installed": []},
    "backup": {"repo": "", "enabled": False},
    "schedule": {"installed": False, "kind": ""},
    "upgrades": {"policy": "ask", "pending": ""},
    "network": {"allow_lan": False},
    "spending": {"monthly_limit": 0.0, "unlimited_for": "", "memory_route": "", "memory_paused": "", "prices": {}},
    "access": {"sandbox": "on", "workspace": "", "folders": []},
    "voice": {"voice": ""},
    "onboarding": {"done": False, "session": ""},
}


def _merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


# Several rurbot processes can hold the settings at once (the assistant changing a setting while a pack
# installs in the background, the nightly job, an upgrade). Each loaded copy remembers what it was loaded
# as, and save() writes only what this copy changed on top of what is on disk now, under a file lock.
_BASES: dict[int, tuple[dict[str, Any], dict[str, Any]]] = {}
_TOUCHED: dict[int, set[str]] = {}  # keys a loaded copy changed itself (saved or not), for a precise revert
_MISSING = object()


def leaves(d: Any, prefix: str = "") -> dict[str, Any]:
    """Flatten nested dicts to dotted keys (lists and empty dicts are values)."""
    if not isinstance(d, dict) or (not d and prefix):
        return {prefix: d}
    out: dict[str, Any] = {}
    for k, v in d.items():
        out.update(leaves(v, f"{prefix}.{k}" if prefix else str(k)))
    return out


def _diff(a: dict[str, Any], b: dict[str, Any]) -> set[str]:
    la, lb = leaves(a), leaves(b)
    return {k for k in set(la) | set(lb) if la.get(k, _MISSING) != lb.get(k, _MISSING)}


def own_changes(state: dict[str, Any]) -> set[str]:
    """Dotted keys this loaded copy changed itself, not what it took over from other processes when saving."""
    out = set(_TOUCHED.get(id(state), set()))
    tracked = _BASES.get(id(state))
    if tracked is not None and tracked[0] is state:
        out |= _diff(tracked[1], state)
    return out


def _read(path: Path) -> dict[str, Any]:
    if not path.exists():
        return copy.deepcopy(DEFAULTS)
    with path.open("rb") as f:
        return _merge(DEFAULTS, tomllib.load(f))


def _remember(state: dict[str, Any]) -> None:
    if len(_BASES) > 256:
        old = next(iter(_BASES))
        _BASES.pop(old)
        _TOUCHED.pop(old, None)
    _BASES[id(state)] = (state, copy.deepcopy(state))


def load(path: Path) -> dict[str, Any]:
    st = _read(path)
    _TOUCHED.pop(id(st), None)
    _remember(st)
    return st


def merge3(base: Any, mine: Any, theirs: Any) -> Any:
    """Three-way merge: keep their changes, apply mine; lists merge as sets (order kept)."""
    if mine == base:
        return theirs
    if theirs == base or theirs is _MISSING:
        return mine
    if isinstance(mine, dict) and isinstance(theirs, dict):
        b = base if isinstance(base, dict) else {}
        out: dict[str, Any] = {}
        for k in list(theirs) + [k for k in mine if k not in theirs]:
            v = merge3(b.get(k, _MISSING), mine.get(k, _MISSING), theirs.get(k, _MISSING))
            if v is not _MISSING:
                out[k] = v
        return out
    if isinstance(mine, list) and isinstance(theirs, list):
        b = base if isinstance(base, list) else []
        removed = [x for x in b if x not in mine]
        return [x for x in theirs if x not in removed] + [x for x in mine if x not in b and x not in theirs]
    return mine  # both changed the same value: the latest save wins


def _assign(dst: dict[str, Any], src: dict[str, Any]) -> None:
    """Make dst equal src while keeping nested dict/list objects callers may hold."""
    for k in [k for k in dst if k not in src]:
        del dst[k]
    for k, v in src.items():
        if isinstance(v, dict) and isinstance(dst.get(k), dict):
            _assign(dst[k], v)
        elif isinstance(v, list) and isinstance(dst.get(k), list):
            dst[k][:] = v
        else:
            dst[k] = v


class _Lock:
    def __init__(self, path: Path):
        self.f = path.with_suffix(".lock").open("a+")

    def __enter__(self):
        try:
            import fcntl
            fcntl.flock(self.f, fcntl.LOCK_EX)
        except ImportError:  # Windows: msvcrt locks a byte range
            import msvcrt
            self.f.seek(0)
            msvcrt.locking(self.f.fileno(), msvcrt.LK_LOCK, 1)
        return self

    def __exit__(self, *exc):
        self.f.close()  # closing releases the lock


def save(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with _Lock(path):
        tracked = _BASES.get(id(state))
        if tracked is not None and tracked[0] is state:
            _TOUCHED.setdefault(id(state), set()).update(_diff(tracked[1], state))
        if tracked is not None and tracked[0] is state and path.exists():
            merged = merge3(tracked[1], state, _read(path))
        else:
            merged = state
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(tomli_w.dumps(merged).encode())
        os.replace(tmp, path)
    if merged is not state:
        _assign(state, merged)
    _remember(state)


def bank_generation_id(state: dict[str, Any], generation: int | None = None) -> str:
    g = state["memory"]["generation"] if generation is None else generation
    return f"{state['memory']['bank']}-g{g}"
