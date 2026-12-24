# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Evolve pack: improve a skill with GEPA (NousResearch hermes-agent-self-evolution), statistically tested on
held-out examples. Results only ever become *proposals*: `rurbot skills accept` is the user's gate.

Run: rurbot evolve <skill> [--dataset DIR | --synthetic] [--max-calls N]"""

from __future__ import annotations

import json
import shutil
from datetime import datetime, timezone
from pathlib import Path

from .. import providers
from ..proc import RurbotError, run, say
from ._common import pip_install, venv

NAME = "evolve"
SUMMARY = "improve skills with GEPA; results go to your review queue, never straight in"
SIZE = "~600MB"
PLATFORMS = {"linux", "darwin", "windows"}
REQUIRES: list[str] = []
REPO = "https://github.com/NousResearch/hermes-agent-self-evolution"
COMMIT = "fb6d752c915b75dd25daafcc64f20fbf2b759ee8"


def root(paths) -> Path:
    return paths.packs / NAME


def _service_problem(st) -> str:
    """Why the assistant's AI service can't run it ('' = it can)."""
    if not st["model"].get("provider"):
        return "no AI service is chosen yet (`rurbot setup`)"
    try:
        _model_args(st)
    except RurbotError as exc:
        return str(exc)
    return ""


def install(paths, st) -> None:
    why = _service_problem(st)
    if why:  # say so before a large download
        raise RurbotError(why)
    py = venv(paths, NAME)
    pip_install(paths, py, f"hermes-agent-self-evolution @ git+{REPO}@{COMMIT}")


def verify(paths, st):
    py = venv(paths, NAME)
    cp = run([str(py), "-m", "evolution.skills.evolve_skill", "--help"], capture=True, check=False, timeout=120)
    if cp.returncode != 0 or "--skill" not in cp.stdout:
        return False, f"self-evolution {COMMIT[:10]} won't start: {(cp.stderr or cp.stdout or '')[-200:]}"
    why = _service_problem(st)  # the service may have changed since the install
    if why:
        return False, f"self-evolution {COMMIT[:10]} is installed, but {why}"
    return True, f"self-evolution {COMMIT[:10]} ready"


def remove(paths, st) -> None:
    shutil.rmtree(root(paths), ignore_errors=True)


def _model_args(st) -> list[str]:
    m = st["model"]
    p = providers.get(m["provider"])
    why = providers.route_problem(p, "worker")
    if why:
        raise RurbotError(f"skill self-improvement: {why}")
    gw = st.get("model_gateway") or {}
    if gw.get("enabled"):
        return ["--api-base", gw["base_url"], "--api-key-env", "RURBOT_GATEWAY_KEY",
                "--eval-model", "openai/rurbot-main", "--optimizer-model", "openai/rurbot-main"]
    if p.litellm:
        model = f"{p.litellm}/{m['model']}"
        return ["--eval-model", model, "--optimizer-model", model]
    if p.signin != "key" and not p.local:
        raise RurbotError(f"skill self-improvement can't use a {p.label} sign-in yet; use an API-key service")
    return ["--api-base", m.get("base_url") or p.hs_base_url, "--api-key-env", p.key_env or "RURBOT_LOCAL_KEY",
            "--eval-model", f"openai/{m['model']}", "--optimizer-model", f"openai/{m['model']}"]


def find_skill(paths, name: str) -> Path:
    for base in (paths.skills, paths.home / "skills-bundled", paths.home / "skills-packs"):
        for md in base.rglob("SKILL.md") if base.exists() else []:
            if md.parent.name == name:
                return md.parent
    raise RurbotError(f"skill {name!r} not found in your skills")


def evolve(paths, st, skill: str, dataset: str | None, synthetic: bool, max_calls: int) -> Path:
    """Run one evolution; if it beats the original on held-out examples, file it as a proposal."""
    from .. import runner
    if "evolve" not in st["packs"].get("installed", []):
        raise RurbotError("install the evolve pack first: rurbot pack install evolve")
    if not dataset and not synthetic:
        raise RurbotError("give --dataset DIR (your own examples) or --synthetic (the model writes examples)")
    src = find_skill(paths, skill)
    out = root(paths) / "runs"
    out.mkdir(parents=True, exist_ok=True)
    args = [str(venv(paths, NAME)), "-m", "evolution.skills.evolve_skill", "--skill", str(src),
            *(["--eval-source", "golden", "--dataset-path", dataset] if dataset else ["--eval-source", "synthetic"]),
            *_model_args(st), "--max-lm-calls", str(max_calls), "--max-wall-seconds", "3600"]
    say(f"evolving {skill} (up to {max_calls} model calls; nothing is changed without your review)")
    env = runner.read_env_file(paths.hermes_home / ".env")
    run(args, env=env, cwd=out, timeout=4000)
    runs = sorted((out / "output").glob("*/*/metrics.json"), key=lambda p: p.stat().st_mtime)
    if not runs:
        raise RurbotError("the evolution run produced no result")
    run_dir = runs[-1].parent
    metrics = json.loads(runs[-1].read_text())
    improved = bool(metrics.get("improved") or metrics.get("significant") or
                    (metrics.get("holdout_gain") or metrics.get("improvement") or 0) > 0)
    evolved = run_dir / "evolved_skill.md"
    if not (improved and evolved.exists()):
        say(f"no significant improvement for {skill}; details in {run_dir}")
        return run_dir
    from ..skills import proposals_dir
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d")
    dest = proposals_dir(paths) / skill
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(src, dest)
    shutil.copy2(evolved, dest / "SKILL.md")
    diff = (run_dir / "skill.diff").read_text() if (run_dir / "skill.diff").exists() else ""
    (dest / "PROPOSAL.md").write_text(
        f"Evolved {skill} on {stamp}: better on held-out examples.\n\n"
        f"metrics: {json.dumps(metrics, indent=2)[:3000]}\n\n```diff\n{diff[:20000]}\n```\n")
    say(f"proposal ready: rurbot skills proposals  →  rurbot skills accept {skill}")
    return dest
