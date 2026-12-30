# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Self-upgrade with a safety net.

check    — compare this install's bundle with the latest release at the source.
apply    — rollback point → install new rurbot → repair-install with the new bundle → conformance;
           any failure rolls back automatically.
rollback — restore rurbot's program, Hermes, Hindsight, config and (if the memory engine changed) memory.
sandbox  — install a candidate bundle into a throwaway home on other ports and run conformance there,
           leaving the real install untouched. This is how component swaps are evaluated."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import __version__, bundle as bundle_mod, platform_info, release
from . import state as state_mod
from .files import delete_folder, replace_file
from .paths import Paths
from .proc import RurbotError, ok, run, say, step, warn

# The published repository's `stable` branch (see release.py). Not read from the environment: the place
# updates come from is fixed at install time and only the user changes it (`rurbot update apply --source`).
DEFAULT_SOURCE = release.default_source()
OLD_PROGRAMS = "rurbot-old-program"  # the same name in install.ps1


# ------------------------------------------------------------------------------ helpers
def _uv() -> str:
    from .memory.server import uv_bin
    return uv_bin()


def _source(st: dict[str, Any], source: str | None) -> str:
    src = source or st["rurbot"].get("source") or DEFAULT_SOURCE
    if "example.invalid" in src:
        raise RurbotError("rurbot doesn't know where to download updates from yet: pass --source <git URL or folder>")
    return str(Path(src).resolve()) if Path(src).is_dir() else src


def _checkout(source: str, dest: Path) -> Path:
    """Materialise a source spec (git URL with optional @ref, or a local folder) as a folder."""
    if Path(source).is_dir():
        if not (Path(source) / ".git").exists():
            raise RurbotError(f"this rurbot was installed from the folder {source}, which has no updates to look "
                              "for: run the installer of a newer copy instead")
        if run(["git", "-C", source, "status", "--porcelain"], capture=True).stdout:
            raise RurbotError("the source changed since it was approved; commit or set aside local edits and check again")
        # Never build out of a mutable working directory, including its ignored files.
        run(["git", "clone", "--quiet", "--no-local", "--depth", "1", "--", source, str(dest)], timeout=600)
        return dest
    url = source.removeprefix("git+")
    ref = ""
    if "@" in url.rsplit("/", 1)[-1]:
        url, ref = url.rsplit("@", 1)
    args = ["git", "clone", "--quiet", "--depth", "1"] + (["--branch", ref] if ref else []) + [url, str(dest)]
    try:
        run(args, timeout=600, env={"GIT_TERMINAL_PROMPT": "0"})  # never hang on a password prompt
    except RurbotError:
        # some servers (plain web servers, old git hosts) can't do shallow clones: fetch everything instead
        delete_folder(dest)
        args = [x for x in args if x not in ("--depth", "1")]
        run(args, timeout=1800, env={"GIT_TERMINAL_PROMPT": "0"})
    return dest


def _bundle_at(src: Path) -> tuple[dict[str, Any], str]:
    b = tomllib.loads((src / "src" / "rurbot" / "data" / "bundle.toml").read_text())
    version = tomllib.loads((src / "pyproject.toml").read_text())["project"]["version"]
    return b, version


def _components(b: dict[str, Any]) -> dict[str, str]:
    out = {"Hermes Agent": f"{b['hermes']['tag']} ({b['hermes']['commit'][:10]})",
           "Hindsight": b["hindsight"]["version"]}
    for tool, spec in b.get("tools", {}).items():
        if platform_info.platform_key() in spec.get("assets", {}):
            out[tool] = spec.get("version", "?")
    return out


def _tool_dir() -> Path | None:
    cp = run([_uv(), "tool", "dir"], capture=True, check=False)
    return Path(cp.stdout.strip()) if cp.returncode == 0 and cp.stdout.strip() else None


def _tool_env_dir() -> Path | None:
    """uv's environment for the installed `rurbot` command (copied into rollback points)."""
    d = _tool_dir()
    return d / "rurbot" if d and (d / "rurbot").exists() else None


def delete_old_programs() -> None:
    """What _set_program_aside put away and isn't in use any more."""
    tools = _tool_dir() if sys.platform == "win32" else None
    if tools:
        shutil.rmtree(tools.parent / OLD_PROGRAMS, ignore_errors=True)


def _set_program_aside() -> list[tuple[Path, Path]]:
    """Windows doesn't let anyone replace a program that runs, and this one does. It can be moved, though; what isn't
    in use any more is deleted at the next update. Returns what was where, and where it is now."""
    tools = _tool_dir() if sys.platform == "win32" else None
    if tools is None:
        return []
    delete_old_programs()
    dest = tools.parent / OLD_PROGRAMS / f"{datetime.now(timezone.utc):%Y%m%dT%H%M%S%fZ}"
    dest.mkdir(parents=True)
    moved = []
    for f in (tools / "rurbot", Path.home() / ".local" / "bin" / "rurbot.exe"):
        if f.exists():
            moved.append((f, f.rename(dest / f.name)))
    return moved


def _install_program(src: Path) -> None:
    moved = _set_program_aside()
    try:
        run([_uv(), "tool", "install", "--force", "--python", "3.12", str(src)], timeout=1800)
    except BaseException:
        for f, old in moved:  # without the one from before there would be no `rurbot` to go back with
            shutil.rmtree(f, ignore_errors=True) if f.is_dir() else f.unlink(missing_ok=True)
            old.rename(f)
        raise


# ------------------------------------------------------------------------------ check
def _candidate(spec: str, src: Path) -> dict[str, str]:
    """What exactly is on offer: the commit (when the source is a git checkout), bundle and version."""
    new, version = _bundle_at(src)
    commit = ""
    if (src / ".git").exists():
        commit = run(["git", "-C", str(src), "rev-parse", "HEAD"], capture=True, check=False).stdout.strip()
    return {"source": spec, "commit": commit, "bundle": new["bundle"]["id"], "version": version}


def _remember_candidate(paths: Paths, st: dict[str, Any], cand: dict[str, str] | None) -> None:
    cur = state_mod.load(paths.state_file)
    for s_ in (cur, st):
        s_.setdefault("upgrades", {}).update(candidate=cand or {}, pending="")
    state_mod.save(paths.state_file, cur)


def check(paths: Paths, st: dict[str, Any], source: str | None = None) -> str:
    cur = bundle_mod.load()
    with tempfile.TemporaryDirectory() as d:
        spec = _source(st, source)
        src = _checkout(spec, Path(d) / "src")
        new, new_version = _bundle_at(src)
        cand = _candidate(spec, src)
    lines = [f"installed: rurbot {__version__}, bundle {cur['bundle']['id']}",
             f"available: rurbot {new_version}, bundle {new['bundle']['id']}"]
    a, b = _components(cur), _components(new)
    changes = [f"  {k}: {a.get(k, '-')} → {b[k]}" for k in b if a.get(k) != b[k]]
    if new["bundle"]["id"] == cur["bundle"]["id"] and new_version == __version__:
        lines.append("rurbot is up to date.")
        _remember_candidate(paths, st, None)
    else:
        _remember_candidate(paths, st, cand)
        if cand["commit"]:
            lines.append(f"candidate: commit {cand['commit']} (only this exact version is installed on approval)")
        lines += ["changes:"] + (changes or ["  (rurbot itself only)"])
        lines.append("Try it safely first:  rurbot sandbox <bundle>   then:  rurbot update apply")
    return "\n".join(lines)


# ------------------------------------------------------------------------------ rollback points
def make_point(paths: Paths, st: dict[str, Any], reason: str) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    pt = paths.rollback / stamp
    pt.mkdir(parents=True, exist_ok=False)
    os.chmod(pt, 0o700)
    step(f"creating rollback point {stamp}")
    try:
        _fill_point(paths, st, reason, pt)
    except Exception as exc:  # half a point can't be rolled back to, and it holds copies of the keys
        shutil.rmtree(pt, ignore_errors=True)
        raise RurbotError(f"couldn't save a rollback point, so nothing was installed: {exc}") from exc
    _prune_points(paths)
    return pt


def _fill_point(paths: Paths, st: dict[str, Any], reason: str, pt: Path) -> None:
    from . import hermes
    from .memory import ops, server
    shutil.copy2(paths.state_file, pt / "state.toml")
    for name in ("config.yaml", ".env", "SOUL.md"):
        f = paths.hermes_home / name
        if f.exists():
            shutil.copy2(f, pt / f"hermes-{name.lstrip('.')}")
    for f in (paths.hs_env, paths.hermes_home / "hindsight" / "config.json"):
        if f.exists():
            shutil.copy2(f, pt / f.name)
    hs = server.ensure_running(paths, st)
    snap = ops.snapshot(paths, st, hs)
    own = pt / "memory-snapshot.zip"  # the point's own copy: newer snapshots can't rotate it away
    try:
        os.link(snap, own)
    except OSError:
        shutil.copy2(snap, own)
    memories = hs.count_memories(st["memory"]["bank"])
    tool_env = _tool_env_dir()
    if tool_env:
        shutil.copytree(tool_env, pt / "rurbot-tool", symlinks=True)
    meta = {"created": pt.name, "reason": reason, "rurbot": __version__, "bundle": bundle_mod.load()["bundle"]["id"],
            "hermes_commit": hermes.installed_commit(paths), "hindsight": server.installed_version(paths),
            "snapshot": str(own), "memories": memories, "packs": st["packs"].get("installed", [])}
    (pt / "point.json").write_text(json.dumps(meta, indent=2))
    for f in pt.iterdir():
        if f.is_file():
            os.chmod(f, 0o600)


def _prune_points(paths: Paths, keep: int = 3) -> None:
    pts = sorted(p for p in paths.rollback.iterdir() if (p / "point.json").exists()) if paths.rollback.exists() else []
    for old in pts[:-keep]:
        shutil.rmtree(old, ignore_errors=True)


def list_points(paths: Paths) -> list[Path]:
    return sorted(p for p in paths.rollback.iterdir() if (p / "point.json").exists()) if paths.rollback.exists() else []


# ------------------------------------------------------------------------------ apply
def _rurbot_cli(*args: str, env: dict[str, str] | None = None, timeout: float = 7200) -> int:
    """Run the (possibly just upgraded) rurbot command in a fresh process."""
    exe = shutil.which("rurbot") or ""
    cmd = [exe, *args] if exe else [sys.executable, "-m", "rurbot", *args]
    return subprocess.call(cmd, env=dict(os.environ, **(env or {})), timeout=timeout)


def _program_version() -> str:
    """The version the installed `rurbot` command reports, from a fresh process."""
    exe = shutil.which("rurbot")
    cmd = [exe] if exe else [sys.executable, "-m", "rurbot"]
    cp = subprocess.run([*cmd, "--version"], capture_output=True, text=True, errors="replace", timeout=120)
    first = (cp.stdout or "").strip().splitlines()
    return first[0].split()[-1] if first else ""


def _verify_running(paths: Paths, bundle: dict[str, Any], memories_before: int | None,
                    version: str | None = None) -> list[str]:
    """What is actually installed and serving, not just exit codes: the program and component versions, the
    guard, memory."""
    from . import hermes, selfmanage
    from .memory import server
    problems = []
    if version is not None and _program_version() != version:
        problems.append(f"the rurbot program reports {_program_version() or 'nothing'}, expected {version}")
    if hermes.installed_commit(paths) != bundle["hermes"]["commit"]:
        problems.append(f"Hermes is at {hermes.installed_commit(paths)[:10] or 'nothing'}, "
                        f"expected {bundle['hermes']['commit'][:10]}")
    if server.installed_version(paths) != bundle["hindsight"]["version"]:
        problems.append(f"the memory engine is {server.installed_version(paths) or 'missing'}, "
                        f"expected {bundle['hindsight']['version']}")
    good, detail = selfmanage.guard_installed(paths)
    if not good:
        problems.append(f"approval guard: {detail}")
    if memories_before is not None:
        st = state_mod.load(paths.state_file)
        try:
            now = server.ensure_running(paths, st, timeout=120).count_memories(st["memory"]["bank"])
        except Exception as exc:  # noqa: BLE001
            now = -1
            problems.append(f"memory doesn't answer: {exc}")
        if 0 <= now < memories_before:
            problems.append(f"memory holds {now} memories, {memories_before} before")
    return problems


def apply(paths: Paths, st: dict[str, Any], source: str | None = None,
          expect: dict[str, str] | None = None) -> int:
    """Install exactly one tested candidate. `expect` is the candidate the user approved: if the source offers
    something else now, nothing is installed."""
    if not expect or not expect.get("commit"):
        raise RurbotError("run `rurbot update check` first; no checked commit to install")
    # all that runs after the new files are in place, loaded while the files on disk are still this version's
    from . import desktop, hermes, restore, selfmanage  # noqa: F401
    from .memory import ops, server  # noqa: F401
    spec = _source(st, source)
    with tempfile.TemporaryDirectory() as d:
        src = _checkout(spec, Path(d) / "src")
        cand = _candidate(spec, src)
        if cand != expect:
            raise RurbotError(f"the update on offer changed since it was approved (now rurbot {cand['version']}, "
                              f"bundle {cand['bundle']}); nothing was installed. Check again and ask once more.")
        new_bundle, _ = _bundle_at(src)
        restore.replaces_hermes(paths, new_bundle["hermes"]["commit"])  # refused from a chat, before anything changes
        pt = make_point(paths, st, f"update to {cand['version']} ({cand['commit'][:12] or cand['bundle']})")
        before = json.loads((pt / "point.json").read_text()).get("memories")
        step(f"installing rurbot {cand['version']}" + (f" (commit {cand['commit'][:12]})" if cand["commit"] else ""))
        try:
            _install_program(src)
            st["rurbot"]["source"] = spec
            state_mod.save(paths.state_file, st)
            step("upgrading components (Hermes, memory engine, tools) to the new bundle")
            if _rurbot_cli("install", "--non-interactive") != 0:
                raise RurbotError("repair-install with the new bundle failed")
            step("checking the upgraded install")
            if _rurbot_cli("conformance", "--quick") != 0:
                raise RurbotError("the checks after the update failed")
            problems = _verify_running(paths, new_bundle, before, version=cand["version"])
            if problems:
                raise RurbotError("; ".join(problems))
        except (RurbotError, subprocess.SubprocessError, OSError) as exc:
            return _after_failure(paths, pt, exc)
    _remember_candidate(paths, st, None)
    ok(f"update complete; rollback point {pt.name} kept (rurbot update rollback)")
    if desktop._running(paths) or restore.inside_background(paths):
        say('What is open now still runs the version from before. "Restart rurbot" in rurbot Repair (menu) starts the new one.')
    return 0


def _after_failure(paths: Paths, pt: Path, exc: BaseException) -> int:
    st = state_mod.load(paths.state_file)
    manual = f"`rurbot update rollback --point {pt.name}` (in a terminal) goes back to the version from before"
    if not st.get("upgrades", {}).get("auto_rollback", True):
        warn(f"update failed: {exc}. Automatic rollback is switched off; {manual}.")
        return 1
    warn(f"update failed: {exc} — rolling back to {pt.name}")
    try:
        rc = rollback(paths, st, pt.name, automatic=True)
    except Exception as rexc:  # noqa: BLE001
        warn(f"the rollback did not finish: {rexc}. Your memory files are untouched; {manual}, or "
             "reinstall with the installer.")
        return 2
    return 1 if rc == 0 else 2


# ------------------------------------------------------------------------------ rollback
def rollback(paths: Paths, st: dict[str, Any], point: str | None = None, automatic: bool = False) -> int:
    from . import desktop, hermes, panel, restore
    from .memory import ops, server
    from .packs import always_on  # noqa: F401  (panel.after_update needs it; the files are another version's by then)
    pts = list_points(paths)
    if not pts:
        raise RurbotError("no rollback points")
    pt = next((p for p in pts if p.name == point), None) if point else pts[-1]
    if not pt:
        raise RurbotError(f"no rollback point {point}; have: {', '.join(p.name for p in pts)}")
    if platform_info.system() == "windows" and not automatic and desktop._running(paths):
        raise RurbotError("nothing was changed. Close the app first, then go back: on Windows, the version from before "
                          "may not be able to put its own app back while this one is open")
    meta = json.loads((pt / "point.json").read_text())
    replaced = hermes.installed_commit(paths) != meta["hermes_commit"] if automatic else \
        restore.replaces_hermes(paths, meta["hermes_commit"])
    step(f"rolling back to {pt.name} (rurbot {meta['rurbot']}, bundle {meta['bundle']})")
    try:  # how much memory there is now: the rollback must not lose any of it
        before_n = server.ensure_running(paths, st, timeout=60).count_memories(st["memory"]["bank"])
    except Exception:  # noqa: BLE001
        before_n = None
    # 1. the rurbot program
    if (pt / "rurbot-tool").exists() and _tool_dir():
        _set_program_aside()
        tool_env = _tool_dir() / "rurbot"
        shutil.rmtree(tool_env, ignore_errors=True)
        shutil.copytree(pt / "rurbot-tool", tool_env, symlinks=True)
        command = Path.home() / ".local" / "bin" / "rurbot.exe"
        if sys.platform == "win32" and not command.exists():
            shutil.copy2(tool_env / "Scripts" / "rurbot.exe", command)
    # 2. config and state: components come from the point; memory, packs and settings stay live
    #    (memory may have moved to a newer generation since the point was taken)
    live = state_mod.load(paths.state_file)
    then = state_mod.load(pt / "state.toml")
    for section in ("rurbot", "hermes", "hindsight"):
        live[section] = then[section]
    state_mod.save(paths.state_file, live)
    for name in ("config.yaml", ".env", "SOUL.md"):
        f = pt / f"hermes-{name.lstrip('.')}"
        if f.exists():
            shutil.copy2(f, paths.hermes_home / name)
    if (pt / paths.hs_env.name).exists():
        shutil.copy2(pt / paths.hs_env.name, paths.hs_env)
    if (pt / "config.json").exists():
        shutil.copy2(pt / "config.json", paths.hermes_home / "hindsight" / "config.json")
    st = state_mod.load(paths.state_file)
    # 3. components, using the restored program's bundle (fresh process)
    env = {}
    aside = None  # the database copy this rollback sets aside, if any
    hs_changed = server.installed_version(paths) != meta["hindsight"]
    fresh = None
    if hs_changed:
        # a newer memory engine may have migrated the database: start clean and restore a snapshot.
        # Take one now, so memories made since the upgrade come along (the point's own is the fallback).
        try:
            fresh = ops.snapshot(paths, st, server.ensure_running(paths, st, timeout=120))
        except Exception as exc:  # noqa: BLE001
            warn(f"couldn't take a fresh memory snapshot ({exc}); using the one from {pt.name}")
        server.stop(paths)
        aside = paths.hindsight / f"pgdata.rolled-back-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}"
        if paths.hs_pgdata.exists():
            replace_file(paths.hs_pgdata, aside)
            say(f"newer memory database kept at {aside}")
    # Always repair-install with the restored program: it puts back what the failed version installed besides
    # the components (the approval guard plugin, rurbot's skills, instructions, services), not only changed versions.
    if _rurbot_cli("install", "--non-interactive", env=env) != 0:
        raise RurbotError("could not reinstall the previous version; see ~/.rurbot/logs/install.log")
    if hs_changed:
        st = state_mod.load(paths.state_file)
        hs = server.ensure_running(paths, st)
        restored = False
        if fresh is not None:
            try:
                ops.rebuild(paths, st, hs, archive=fresh, prune_old=True, older_point=True)
                restored = True
            except Exception as exc:  # noqa: BLE001  (an older engine may not read a newer snapshot)
                warn(f"the older memory engine couldn't read today's snapshot ({exc}); using {pt.name}'s")
        if not restored:
            # Never fall back to the point's older snapshot: that would quietly bring back older memories.
            note = (f"memory couldn't be carried back to the older memory engine. Nothing is lost: today's memory "
                    f"is in {fresh or 'the database kept in ' + str(paths.hindsight)}. Installing the update again "
                    "(`rurbot update apply`) brings it back.")
            cur = state_mod.load(paths.state_file)
            cur["memory"]["recovery_needed"] = note
            state_mod.save(paths.state_file, cur)
            raise RurbotError(note)
    if replaced:  # the version from before doesn't end a gateway that an open app uses
        panel.after_update(paths, state_mod.load(paths.state_file), replaced=True)
    problems = []
    if hermes.installed_commit(paths) != meta["hermes_commit"]:
        problems.append("Hermes is not at the version from before")
    if server.installed_version(paths) != meta["hindsight"]:
        problems.append("the memory engine is not at the version from before")
    if before_n is not None:
        st = state_mod.load(paths.state_file)
        now = server.ensure_running(paths, st).count_memories(st["memory"]["bank"])
        if now < before_n:
            problems.append(f"memory holds {now} memories, {before_n} before the rollback")
    if _rurbot_cli("doctor") != 0:  # the restored program checks itself: guard loaded, policy, memory, ...
        problems.append("`rurbot doctor` reports failing checks")
    if problems:
        warn(f"rolled back to {pt.name}, but: " + "; ".join(problems))
        return 1
    if aside:  # checked and nothing was lost: this rollback's own set-aside copy goes (never an earlier one)
        shutil.rmtree(aside, ignore_errors=True)
    ok(f"rolled back to {pt.name} and checked")
    return 0


# ------------------------------------------------------------------------------ sandbox
def sandbox(bundle_file: Path, keep: bool = False) -> int:
    """Install a candidate bundle in a throwaway home and run the full conformance suite there."""
    real = Paths.default()
    st = state_mod.load(real.state_file)
    if not bundle_file.exists():
        raise RurbotError(f"no bundle file {bundle_file}")
    tomllib.loads(bundle_file.read_text())  # must parse
    home = Path(tempfile.mkdtemp(prefix="rurbot-sandbox-", dir=str(real.home.parent)))
    from . import providers, runner
    env = {"RURBOT_HOME": str(home), "RURBOT_BUNDLE": str(bundle_file.resolve()), "RURBOT_SANDBOX": "1"}
    args = ["install", "--non-interactive", "--no-schedule", "--no-open", "--name", st["user"]["name"] or "Sandbox"]
    live = False
    pid = st["model"].get("provider") or ""
    p = providers.get(pid) if pid and not pid.startswith("hermes:") else None
    keyvals = runner.read_env_file(real.hermes_home / ".env")
    if p is not None and (p.local or (p.signin == "key" and p.key_env and keyvals.get(p.key_env))):
        live = True
        if p.key_env and keyvals.get(p.key_env):
            env[p.key_env] = keyvals[p.key_env]
        args += ["--provider", pid, "--model", st["model"]["model"]]
        if st["model"].get("base_url"):
            args += ["--base-url", st["model"]["base_url"]]
        mp = st["memory"].get("llm_provider") or ""
        if mp == "none":
            args += ["--memory-provider", "none"]
        elif mp:
            mprov = providers.get(mp)
            mkey = runner.read_env_file(real.hs_env).get("HINDSIGHT_API_LLM_API_KEY", "")
            if mprov.signin == "key" and mkey:
                env["RURBOT_SANDBOX_MEMORY_KEY"] = mkey
                args += ["--memory-provider", mp, "--memory-key-env", "RURBOT_SANDBOX_MEMORY_KEY"]
            else:
                args += ["--memory-provider", "none"]
        if st["memory"].get("llm_model"):
            args += ["--memory-model", st["memory"]["llm_model"]]
    else:
        # sign-in services (ChatGPT plan, …) can't share a login with a throwaway copy without
        # risking the real one: install and run the offline checks only
        args += ["--defer-provider"]
    say(f"sandbox home: {home}")
    rc = _rurbot_cli(*args, env=env)
    if rc == 0:
        rc = _rurbot_cli("conformance", env=env) if live else _rurbot_cli("doctor", env=env)
        if not live:
            say("(live AI tests skipped: your AI service uses a sign-in that a test copy can't share)")
    verdict = "PASSED" if rc == 0 else "FAILED"
    say(f"sandbox conformance {verdict} for {bundle_file.name}")
    if not keep:
        _destroy_sandbox(home)
    else:
        say(f"kept: {home} (remove with: RURBOT_HOME={home} rurbot uninstall --delete-data)")
    return rc


def _destroy_sandbox(home: Path) -> None:
    from . import schedule
    from .service import ServiceManager
    sp = Paths(home)
    mgr = ServiceManager(sp)
    from .uninstall import SERVICES, stop_leftover_processes
    for name in SERVICES:
        try:
            mgr.uninstall(name)
        except Exception:  # best effort
            pass
    stop_leftover_processes(sp)  # Windows deletes no folder that a program still uses
    try:
        schedule.remove(sp)
    except Exception:
        pass
    from .memory.server import pg0_instance
    shutil.rmtree(Path.home() / ".pg0" / "instances" / pg0_instance(sp), ignore_errors=True)
    delete_folder(home)
