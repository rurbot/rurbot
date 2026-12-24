# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Language packs: a local voice for another language, spoken through Piper next to Kokoro (English).

Speech recognition already covers these languages (Parakeet v3 detects them automatically)."""

from __future__ import annotations

import shutil

from ..download import fetch, sha256_file
from ..proc import RurbotError, ok
from . import voice
from ._common import pip_install, venv, venv_bin

NAME = "lang"
SUMMARY = "a local voice for another language (Piper)"
SIZE = "~65MB"
PLATFORMS = {"linux", "darwin", "windows"}
REQUIRES = ["voice"]
PIPER_VERSION = "1.9.2"  # GPL-3.0 program, run as a separate process
HF = "https://huggingface.co/rhasspy/piper-voices/resolve/c6f97394e50f7b497d4c739188a49a0f1b532767"

LANGS = {
    "bg": {"label": "Bulgarian", "voice": "bg_BG-dimitar-medium", "path": "bg/bg_BG/dimitar/medium",
           "onnx_sha256": "2305bc55def71c799fbfc866d15415f57a3465097b7bf9be41a14a26574ad6f3",
           "json_sha256": "5e604812cfc68864643ae2b76bdfaea24142afb21f1830f099f2362a3280d514",
           "size": "~65MB", "detect": "[\u0400-\u04FF]"},
}


def _info(code: str) -> dict:
    if code not in LANGS:
        raise RurbotError(f"no voice pack for {code!r}; available: {', '.join(LANGS)}")
    return LANGS[code]


def install(paths, st, code: str) -> None:
    info = _info(code)
    py = venv(paths, "voice")
    pip_install(paths, py, f"piper-tts=={PIPER_VERSION}")
    d = voice.root(paths) / "langs" / code
    d.mkdir(parents=True, exist_ok=True)
    onnx = d / f"{info['voice']}.onnx"
    js = d / f"{info['voice']}.onnx.json"
    for f, sha, ext in ((onnx, info["onnx_sha256"], ".onnx"), (js, info["json_sha256"], ".onnx.json")):
        if not (f.exists() and sha256_file(f) == sha):
            fetch(f"{HF}/{info['path']}/{info['voice']}{ext}", f, sha)
    cfg = voice.load_config(paths)
    cfg["piper"] = str(venv_bin(py, "piper"))
    cfg.setdefault("languages", {})[code] = {"model": str(onnx), "detect": info["detect"]}
    voice.save_config(paths, cfg)
    voice.restart(paths)
    if not voice.wait_health(st):
        raise RurbotError("voice server did not come back after adding the language")
    ok(f"{info['label']} voice added")


def verify(paths, st, code: str):
    samples = {"bg": "Здравейте, аз съм вашият асистент."}
    text = samples.get(code)
    if not text:
        return True, "installed (no sample sentence to test)"
    try:
        heard, tts_s, stt_s = voice.roundtrip(st, text)
    except Exception as exc:
        return False, f"round trip failed: {exc}"
    cyr = sum(1 for c in heard if "\u0400" <= c <= "\u04FF")
    return cyr >= 5, f"spoke and heard back '{heard}' (speech {tts_s:.1f}s, recognition {stt_s:.1f}s)"


def remove(paths, st, code: str) -> None:
    cfg = voice.load_config(paths)
    cfg.get("languages", {}).pop(code, None)
    voice.save_config(paths, cfg)
    shutil.rmtree(voice.root(paths) / "langs" / code, ignore_errors=True)
    voice.restart(paths)
