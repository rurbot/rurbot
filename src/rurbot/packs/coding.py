# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Coding pack: OpenCode as a coding worker in git worktrees, using the same model and key as rurbot."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

from .. import access, processes, providers, runner, spending, state as state_mod
from ..proc import RurbotError, run
from ._common import hermes_tool, remove_skills, skills_loadable, write_skill

NAME = "coding"
SUMMARY = "agentic coding: OpenCode worker in git worktrees + coding skills"
SIZE = "~150MB"
PLATFORMS = {"linux", "windows"}
REQUIRES: list[str] = []
OPENCODE_VERSION = "1.19.6"

# rurbot provider id -> OpenCode built-in provider id (keys are read from the same env names)
BUILTIN = {"anthropic": "anthropic", "openai": "openai", "openrouter": "openrouter", "deepseek": "deepseek"}

SKILLS = {"coding-worktree": """---
name: coding-worktree
description: Do a coding task safely in a separate git worktree with OpenCode, then show the user the diff and test results before anything is merged.
---
# Coding in a worktree

1. @REPOSITORY@ `git status` must be clean (otherwise ask). Create a branch and worktree in your files folder:
   `git worktree add ~/rurbot-files/<repo>-<short-task> -b rurbot/<short-task>` (write the full path).
2. Run the worker there with the rurbot tool: `rurbot code <worktree> "<precise task, acceptance criteria, test
   command>"`. The user is asked first, because it uses their AI service on its own for a while.
3. Review the result yourself: `git -C <worktree> diff`, run the project's tests and linters there.
4. Report to the user: what changed, test results, anything uncertain. Merge (`git merge rurbot/<short-task>`)
   ONLY after the user approves. Then `git worktree remove <worktree>`.
5. Never push, publish packages, or change CI secrets without explicit approval.
""".replace("@REPOSITORY@", """The user's repository must be in a folder shared for editing (otherwise ask, then share it with the rurbot
   tool).""" if os.name != "nt" else "Work only in a repository the user named.")}


def root(paths) -> Path:
    return paths.packs / NAME


def _opencode_bin(paths) -> Path:
    modules = root(paths) / "npm" / "node_modules"
    # On Windows .bin holds batch files, and those would run parts of the task's text as commands.
    return modules / "opencode-ai" / "bin" / "opencode.exe" if os.name == "nt" else modules / ".bin" / "opencode"


def _opencode_config(st: dict) -> dict:
    """OpenCode's settings, mirroring rurbot's model choice."""
    m = st["model"]
    p = providers.get(m["provider"])
    gw = st.get("model_gateway") or {}
    cfg: dict = {"$schema": "https://opencode.ai/config.json", "autoupdate": False, "share": "disabled"}
    if gw.get("enabled"):
        url, key_env, model = gw["base_url"], "RURBOT_GATEWAY_KEY", "rurbot-main"
    elif p.opencode:
        cfg["model"] = f"{p.opencode}/{m['model']}"
        return cfg
    else:
        url, key_env, model = m.get("base_url") or p.hs_base_url, p.key_env or "RURBOT_LOCAL_KEY", m["model"]
    cfg["provider"] = {"rurbot": {"npm": "@ai-sdk/openai-compatible", "name": "rurbot",
                                  "options": {"baseURL": url, "apiKey": "{env:%s}" % key_env},
                                  "models": {model: {"name": model}}}}
    cfg["model"] = f"rurbot/{model}"
    return cfg


def _write_config(paths, st) -> Path:
    cfg_file = root(paths) / "opencode.json"
    cfg_file.write_text(json.dumps(_opencode_config(st), indent=2))
    return cfg_file


def _key(paths, st) -> dict[str, str]:
    """The one key OpenCode needs, out of everything in Hermes' settings."""
    name = ("RURBOT_GATEWAY_KEY" if (st.get("model_gateway") or {}).get("enabled")
            else providers.get(st["model"]["provider"]).key_env)
    value = runner.read_env_file(paths.hermes_home / ".env").get(name or "", "")
    return {name: value} if value else {}


def work(paths, st, folder: str, task: str, timeout: float = 1700, check: bool = False) -> subprocess.CompletedProcess:
    """OpenCode does one task in a folder the assistant may change, under the same lock as its other commands. Its own
    settings folder is new each time: the assistant can't leave add-ons there that would run with the AI key."""
    root(paths).mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="run-", dir=root(paths), ignore_cleanup_errors=True) as own:
        return _work(paths, st, folder, task, timeout, own, check)


def _work(paths, st, folder: str, task: str, timeout: float, own: str, check: bool) -> subprocess.CompletedProcess:
    if NAME not in st["packs"].get("installed", []) and not _opencode_bin(paths).exists():
        raise RurbotError("the coding pack isn't installed (`rurbot self pack add coding`)")
    where = Path(folder).expanduser().resolve()
    if not where.is_dir():
        raise RurbotError(f"there is no folder {where}")
    box = access.box()
    core = spending.core()
    p = providers.get(st["model"]["provider"])
    route = f"{p.hermes_provider}/{st['model']['model']}"
    costs = spending.is_metered(p, st["model"].get("base_url", ""))
    if costs:
        priced = route in (st["spending"].get("prices") or {})
        why = core.why_not(paths.home, st, p.label, priced, True, route)
        if why:
            raise RurbotError(why)
    lock: tuple[str, ...] = ()
    if access.on(st):
        if not check and not any(where.is_relative_to(Path(p).resolve()) for p in box.allowed(paths.home)[1]):
            raise RurbotError(f"{where} isn't a folder the assistant may change; share it first "
                              f"(`rurbot self folder share {where}`)")
        extra = (own, str(where)) if check else (own,)
        lock = (*box.prefix(paths.home, extra_ro=(str(root(paths)),), extra_rw=extra)[:-1], "--env", f"HOME={own}", "--")
    node = (hermes_tool(paths, "node") or Path(sys.executable)).parent
    env = {k: os.environ[k] for k in ("LANG", "LC_ALL", "TERM", "USER") if k in os.environ}
    env |= {"HOME": own, "OPENCODE_DISABLE_PROJECT_CONFIG": "1", "PATH": f"{node}:/usr/local/bin:/usr/bin:/bin", "OPENCODE_CONFIG": str(_write_config(paths, st)),
            **_key(paths, st)}
    argv = [*lock, str(_opencode_bin(paths)), "run", "--format", "json", task]
    if os.name == "nt":
        env |= {k: os.environ[k] for k in ("SYSTEMROOT", "SYSTEMDRIVE", "COMSPEC", "PATHEXT", "WINDIR") if k in os.environ}
        env |= {k: own for k in ("USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP")}
        env["PATH"] = os.pathsep.join([str(node), os.environ.get("PATH", "")])
    proc = subprocess.Popen(argv, cwd=where, env=env, text=True, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **processes.detached())
    stopped: list[str] = []

    def stop(why: str) -> None:
        stopped.append(why)
        processes.end_group(proc.pid)
    timer = threading.Timer(timeout, stop, [f"after {int(timeout / 60)} minutes"])
    timer.start()
    said: list[str] = []
    try:
        for line in proc.stdout or ():  # one event per line; a finished step says how many tokens it used
            try:
                part = json.loads(line).get("part") or {}
            except (ValueError, AttributeError):
                said.append(line.rstrip())
                continue
            if part.get("type") == "text":
                said.append(part.get("text", ""))
            t = part.get("tokens")
            if costs and part.get("type") == "step-finish" and t:
                cache = t.get("cache") or {}
                read, write = cache.get("read", 0), cache.get("write", 0)
                core.add(paths.home, core.rate_cost(st, route, t.get("input", 0) + write + read,
                                                    t.get("output", 0) + t.get("reasoning", 0), read) or 0, "coding")
                why = core.why_not(paths.home, state_mod.load(paths.state_file), p.label, True, True, route)
                if why:
                    stop("because " + why)
        code = proc.wait()
    finally:
        timer.cancel()
        if proc.poll() is None:
            stop("because rurbot stopped")
            proc.wait()
    if stopped:
        raise RurbotError(f"the coding helper was stopped {stopped[0]}; its files so far are in {where}")
    return subprocess.CompletedProcess(argv, code, "\n".join(said), "")


def install(paths, st) -> None:
    npm = hermes_tool(paths, "npm")
    node = hermes_tool(paths, "node")
    if not npm or not node:
        raise RurbotError("Node.js from Hermes' toolchain not found (expected under ~/.rurbot/hermes/tools)")
    root(paths).mkdir(parents=True, exist_ok=True)
    env = {"PATH": os.pathsep.join([str(node.parent), str(npm.parent), os.environ.get("PATH", "")])}
    run([str(npm), "install", "--prefix", str(root(paths) / "npm"), "--no-fund", "--no-audit",
         f"opencode-ai@{OPENCODE_VERSION}"], env=env, timeout=1800, quiet=True)
    _write_config(paths, st)
    (paths.bin / "opencode").unlink(missing_ok=True)  # older installs: ran outside the lock with every key
    src = paths.hermes_agent / "optional-skills" / "autonomous-ai-agents" / "opencode"
    if src.exists():
        dest = paths.home / "skills-packs" / NAME / "opencode"
        shutil.rmtree(dest, ignore_errors=True)
        shutil.copytree(src, dest)
    for name, body in SKILLS.items():
        write_skill(paths, NAME, name, body)


def verify(paths, st):
    if not _opencode_bin(paths).exists():
        return False, "OpenCode is missing"
    with tempfile.TemporaryDirectory(prefix="check-", dir=root(paths), ignore_cleanup_errors=True) as d:
        run(["git", "init", "-q", d], check=False)
        cp = work(paths, st, d, "Reply with exactly the word CODING-OK and nothing else.", timeout=300, check=True)
    answered = "CODING-OK" in (cp.stdout or "")
    have, why = skills_loadable(paths, ["coding-worktree"])
    return answered and bool(have), (f"OpenCode {OPENCODE_VERSION}; model answered: "
                                     f"{'yes' if answered else (cp.stdout or cp.stderr or '')[-200:]}; "
                                     + ("the assistant can use its coding skill" if have else f"skill: {why}"))


def refresh(paths, st) -> None:
    """Re-point OpenCode after the model or gateway changes."""
    if (root(paths) / "npm").exists():
        _write_config(paths, st)


def remove(paths, st) -> None:
    (paths.bin / "opencode").unlink(missing_ok=True)
    shutil.rmtree(root(paths), ignore_errors=True)
    remove_skills(paths, NAME)
