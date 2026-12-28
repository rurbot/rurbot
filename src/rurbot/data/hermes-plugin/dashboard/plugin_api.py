# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Backend of the rurbot page in the app, mounted by Hermes at /api/plugins/rurbot/ (behind the app's own
sign-in). It only passes requests to `rurbot panel`, which owns the list of actions and checks them."""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

router = APIRouter()


def _home() -> Path:
    if os.environ.get("RURBOT_HOME"):
        return Path(os.environ["RURBOT_HOME"])
    try:
        from hermes_constants import get_hermes_home
        return Path(get_hermes_home()).parent
    except Exception:  # noqa: BLE001
        return Path.home() / ".rurbot"


HIDDEN = {"creationflags": 0x08000000} if os.name == "nt" else {}  # no black window on Windows


def _panel(*args: str, timeout: float = 120) -> dict:
    exe = _home() / "bin" / "rurbot"
    try:
        cp = subprocess.run([str(exe), "panel", *args], capture_output=True, text=True, encoding="utf-8",
                            errors="replace", timeout=timeout, **HIDDEN,
                            env={**os.environ, "RURBOT_HOME": str(_home()), "NO_COLOR": "1"})
    except (OSError, subprocess.SubprocessError) as exc:
        raise HTTPException(503, f"rurbot couldn't run ({exc}); open rurbot Repair from the menu") from exc
    if cp.returncode != 0:
        err = (cp.stderr or cp.stdout or "").strip().splitlines()
        raise HTTPException(400, (err[-1] if err else "rurbot reported a problem").removeprefix("✗ ").strip())
    try:
        return json.loads(cp.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError) as exc:
        raise HTTPException(502, "rurbot gave an answer the page couldn't read") from exc


class Start(BaseModel):
    action: str
    arg: str = ""


@router.get("/overview")
def overview() -> dict:
    return _panel("status", "--json", timeout=180)


@router.get("/job")
def job() -> dict:
    return _panel("job")


@router.post("/start")
def start(body: Start) -> dict:
    # always as the app: actions that replace the running app are refused here and offered in Repair
    return _panel("start", body.action, "--arg", body.arg, "--where", "app")


class Open(BaseModel):
    section: str = ""


@router.post("/open-repair")
def open_repair(body: Open) -> dict:
    """Open rurbot Repair in the web browser (for the AI-service choice and the bigger fixes)."""
    exe = _home() / "bin" / "rurbot"
    section = body.section if body.section in ("ai", "restore", "report") else ""
    log = _home() / "logs" / "repair.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    try:
        with log.open("ab") as out:
            subprocess.Popen([str(exe), "repair", *(["--section", section] if section else [])], stdout=out,
                             stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True, **HIDDEN,
                             env={**os.environ, "RURBOT_HOME": str(_home())})
    except OSError as exc:
        raise HTTPException(503, f"rurbot Repair couldn't start ({exc})") from exc
    return {"opened": True}
