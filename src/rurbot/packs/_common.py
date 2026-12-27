# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Helpers shared by packs."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path
from typing import Any

from .. import hermes, windows
from ..paths import Paths
from ..proc import run


def venv(paths: Paths, pack: str, python: str = "3.12") -> Path:
    from ..memory.server import uv_bin
    root = paths.packs / pack / "venv"
    py = root / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    if not py.exists():
        run([uv_bin(), "venv", "--python", python, str(root)], quiet=True)
    windows.python_finds_runtime(paths, py)
    return py


def pip_install(paths: Paths, py: Path, *specs: str, exclude: tuple[str, ...] = ()) -> None:
    """Install into a pack's venv. `exclude` names dependencies to leave out (and remove if an older
    install has them), e.g. a proprietary add-on that an extra pulls in."""
    from ..memory.server import uv_bin
    args = [uv_bin(), "pip", "install", "--python", str(py), *specs]
    if exclude:
        overrides = py.parent.parent / "rurbot-excluded.txt"
        # an override whose marker never matches drops the dependency from the resolution
        overrides.write_text("".join(f"{name} ; sys_platform == 'never'\n" for name in exclude))
        args += ["--overrides", str(overrides)]
    retry(lambda: run(args, quiet=True, timeout=3600))
    if exclude:
        run([uv_bin(), "pip", "uninstall", "--python", str(py), *exclude], quiet=True, check=False)


def retry(fn, attempts: int = 2, pause: float = 20):
    """Run a network step again after a pause when it fails (a busy package server, a dropped link)."""
    import time
    from ..proc import RurbotError
    for i in range(attempts):
        try:
            return fn()
        except RurbotError:
            if i + 1 == attempts:
                raise
            time.sleep(pause)


def venv_bin(py: Path, name: str) -> Path:
    return py.parent / (f"{name}.exe" if sys.platform == "win32" else name)


def hermes_tool(paths: Paths, name: str) -> Path | None:
    """A binary Hermes' package manager installed (ffmpeg, node, ...), else one on PATH."""
    for file in (f"{name}.exe", f"{name}.cmd") if sys.platform == "win32" else (name,):
        # the outermost first: npm carries another npm.cmd inside it that doesn't work there
        for cand in sorted((paths.hermes_home / "tools").rglob(file), key=lambda f: (len(f.parts) * (sys.platform == "win32"), f)):
            if cand.is_file() and cand.stat().st_mode & 0o111:
                return cand
    found = shutil.which(name)
    return Path(found) if found else None


def set_hermes(paths: Paths, settings: dict[str, Any]) -> None:
    for k, v in settings.items():
        hermes.config_set(paths, k, v)


def pack_skills_dir(paths: Paths, pack: str) -> Path:
    d = paths.home / "skills-packs" / pack
    d.mkdir(parents=True, exist_ok=True)
    return d


def write_skill(paths: Paths, pack: str, name: str, body: str) -> None:
    d = pack_skills_dir(paths, pack) / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "SKILL.md").write_text(body, encoding="utf-8")


def remove_skills(paths: Paths, pack: str) -> None:
    shutil.rmtree(paths.home / "skills-packs" / pack, ignore_errors=True)


def skills_loadable(paths: Paths, names: list[str]) -> tuple[list[str], str]:
    """Which of a pack's skills Hermes itself lists and can open (in its own Python, with rurbot's settings),
    and a short reason for the ones it can't. Files on disk alone don't prove the assistant can use them."""
    import json
    code = ("import json\nfrom tools.skills_tool import skills_list, skill_view\n"
            "listed = {s.get('name') for s in json.loads(skills_list()).get('skills', [])}\n"
            f"want = {names!r}\nout = {{}}\n"
            "for n in want:\n"
            "    v = json.loads(skill_view(n, preprocess=False)) if n in listed else {}\n"
            "    out[n] = 'ok' if n in listed and v.get('success') and v.get('content') else "
            "('not listed' if n not in listed else 'listed but would not open')\n"
            "print(json.dumps(out))")
    try:
        res = json.loads(hermes._hermes_py(paths, code, timeout=120) or "{}")
    except ValueError:
        res = {}
    good = [n for n in names if res.get(n) == "ok"]
    bad = [f"{n} {res.get(n, 'not checked')}" for n in names if n not in good]
    return good, "; ".join(bad)
