# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Optional capability packs. Each pack installs, verifies and removes itself cleanly.

A pack module defines: NAME, SUMMARY, SIZE, PLATFORMS (set of system names), REQUIRES (pack names),
install(paths, st), verify(paths, st) -> (bool, str), remove(paths, st), and if it needs them SKILLS (name -> text)
and after_update(paths, st), which corrects settings an earlier version wrote."""

from __future__ import annotations

import importlib
from types import ModuleType
from typing import Any

from .. import hermes, platform_info
from .. import state as state_mod
from ..paths import Paths
from ..proc import RurbotError, ok, say, step, warn

MODULES = {
    "voice": "voice", "browser": "browser", "computer-use": "computer_use", "search": "search",
    "coding": "coding", "sysadmin": "sysadmin", "model-gateway": "model_gateway", "local-models": "local_models",
    "always-on": "always_on", "evolve": "evolve",
}


def load(name: str) -> ModuleType:
    if name.startswith("lang-"):
        return importlib.import_module(".lang", __name__)
    if name not in MODULES:
        raise RurbotError(f"unknown pack {name!r}; see `rurbot pack list`")
    return importlib.import_module(f".{MODULES[name]}", __name__)


def installed(st: dict[str, Any]) -> list[str]:
    return list(st["packs"].get("installed", []))


def refresh_installed(paths: Paths, st: dict[str, Any]) -> None:
    """After an update: installed packs get this version's instructions and corrected settings."""
    from ._common import write_skill
    for name in installed(st):
        m = load(name)
        for skill, body in getattr(m, "SKILLS", {}).items():
            write_skill(paths, name, skill, body)
        if hasattr(m, "after_update"):
            with hermes.recording() as changed:
                m.after_update(paths, st)
            if changed:
                _remember_settings(paths, st, name, changed)


def _record(paths: Paths, st: dict[str, Any], name: str, add: bool) -> None:
    cur = [p for p in installed(st) if p != name]
    if add:
        cur.append(name)
    st["packs"]["installed"] = cur
    state_mod.save(paths.state_file, st)


def format_list(paths: Paths, st: dict[str, Any]) -> str:
    have = set(installed(st))
    lines = ["pack            status      size     what it adds"]
    for name in MODULES:
        m = load(name)
        avail = platform_info.system() in m.PLATFORMS
        status = "installed" if name in have else ("available" if avail else "n/a here")
        lines.append(f"{name:<15} {status:<11} {m.SIZE:<8} {m.SUMMARY}")
    from . import lang
    for code, info in lang.LANGS.items():
        name = f"lang-{code}"
        status = "installed" if name in have else "available"
        lines.append(f"{name:<15} {status:<11} {info['size']:<8} {info['label']} voice (needs the voice pack)")
    lines.append("\nInstall with: rurbot pack install <name>")
    return "\n".join(lines)


def install(paths: Paths, st: dict[str, Any], name: str | None) -> bool:
    if not name:
        raise RurbotError("name a pack (see `rurbot pack list`)")
    m = load(name)
    if platform_info.system() not in m.PLATFORMS:
        raise RurbotError(f"pack {name} is not available on {platform_info.system()}")
    for dep in getattr(m, "REQUIRES", []):
        if dep not in installed(st):
            step(f"{name} needs the {dep} pack first")
            if not install(paths, st, dep):
                return False
    step(f"installing pack {name}")
    with hermes.recording(on_change=lambda rec: _remember_settings(paths, st, name, rec)) as changed:
        if name.startswith("lang-"):
            m.install(paths, st, name[5:])
        else:
            m.install(paths, st)
    _remember_settings(paths, st, name, changed)
    if name.startswith("lang-"):
        good, detail = m.verify(paths, st, name[5:])
    else:
        good, detail = m.verify(paths, st)
    st["packs"]["last_check"] = detail
    if good:
        _record(paths, st, name, True)
        ok(f"pack {name} installed and verified: {detail}")
    else:
        warn(f"pack {name} installed but did not verify: {detail}")
    return good


def _remember_settings(paths: Paths, st: dict[str, Any], name: str, changed: dict[str, dict[str, Any]]) -> None:
    """What the pack changed in Hermes' settings. A reinstall keeps the value from before the first install."""
    allp = st["packs"].setdefault("settings", {})
    mine = allp.setdefault(name, {})
    for key, rec in changed.items():
        if rec.get("env"):  # a key in Hermes' .env: a value it replaced is kept privately, never in rurbot.toml
            if key not in mine:
                mine[key] = {"env": True, "was_set": rec["was_set"]}
                if rec["was_set"]:
                    _keep_secret(paths, name, key[4:], rec["keep"])
            mine[key]["new_sha"] = rec["new_sha"]
            continue
        if key not in mine:
            mine[key] = _enc("old", rec["old"])
        mine[key].pop("new", None)
        mine[key].pop("new_absent", None)
        mine[key].update(_enc("new", rec["new"]))
    if not mine:
        allp.pop(name, None)
    state_mod.save(paths.state_file, st)


def _enc(which: str, value: Any) -> dict[str, Any]:
    """The state file is TOML, which has no 'nothing': a setting that wasn't there is marked as absent."""
    return {f"{which}_absent": True} if value is None else {which: value}


def _dec(rec: dict[str, Any], which: str) -> Any:
    return None if rec.get(f"{which}_absent") else rec.get(which)


def _before_file(paths: Paths, name: str):
    return paths.secrets / f"pack-before-{name}.env"


def _keep_secret(paths: Paths, name: str, key: str, value: str) -> None:
    from .. import runner
    f = _before_file(paths, name)
    cur = runner.read_env_file(f) if f.exists() else {}
    cur[key] = value
    f.parent.mkdir(parents=True, exist_ok=True)
    runner.write_env_file(f, cur)


def _put_back_keys(paths: Paths, name: str, recorded: dict[str, Any]) -> None:
    import hashlib
    from .. import runner
    env_f = paths.hermes_home / ".env"
    cur = runner.read_env_file(env_f) if env_f.exists() else {}
    kept_f = _before_file(paths, name)
    kept = runner.read_env_file(kept_f) if kept_f.exists() else {}
    changed = False
    for rkey, rec in recorded.items():
        if not rec.get("env"):
            continue
        key = rkey[4:]
        if key in cur and hashlib.sha256(cur[key].encode()).hexdigest() != rec.get("new_sha"):
            continue  # the user put in their own value since: theirs stays
        if rec.get("was_set") and key in kept:
            cur[key] = kept[key]
        else:
            cur.pop(key, None)
        changed = True
    if changed:
        runner.write_env_file(env_f, cur)
    kept_f.unlink(missing_ok=True)


def _put_back_settings(paths: Paths, st: dict[str, Any], name: str, now: dict[str, Any]) -> None:
    """After the pack's own removal: each setting it changed goes back to what was there before, unless the user
    changed it since (then the user's value stays). *now* holds the values from just before the removal."""
    recorded = (st["packs"].get("settings") or {}).pop(name, None) or {}
    _put_back_keys(paths, name, recorded)
    for key, rec in recorded.items():
        if rec.get("env"):
            continue
        target = _dec(rec, "old") if now.get(key) == _dec(rec, "new") else now.get(key)
        if hermes.get_key(hermes.read_config(paths), key) == target:
            continue
        if target is None:
            hermes.config_unset(paths, key)
        else:
            hermes.config_set(paths, key, target)


def verify(paths: Paths, st: dict[str, Any], name: str | None) -> bool:
    names = [name] if name else installed(st)
    all_good = True
    for n in names:
        m = load(n)
        good, detail = m.verify(paths, st, n[5:]) if n.startswith("lang-") else m.verify(paths, st)
        say(f"{'✓' if good else '✗'} {n}: {detail}")
        all_good &= good
    return all_good


def remove(paths: Paths, st: dict[str, Any], name: str | None, quiet: bool = False) -> bool:
    if not name:
        raise RurbotError("name a pack to remove")
    m = load(name)
    dependants = [p for p in installed(st) if name in getattr(load(p), "REQUIRES", []) or
                  (p.startswith("lang-") and name == "voice")]
    if dependants:
        raise RurbotError(f"remove {', '.join(dependants)} first")
    recorded = (st["packs"].get("settings") or {}).get(name) or {}
    cfg = hermes.read_config(paths)
    now = {k: hermes.get_key(cfg, k) for k in recorded if not recorded[k].get("env")}
    if name.startswith("lang-"):
        m.remove(paths, st, name[5:])
    else:
        m.remove(paths, st)
    _put_back_settings(paths, st, name, now)
    _record(paths, st, name, False)
    if not quiet:
        ok(f"pack {name} removed")
    return True
