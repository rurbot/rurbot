# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Local-models pack: use a model server already running on this computer (Ollama, LM Studio, llama.cpp)."""

from __future__ import annotations

import httpx

from ..proc import RurbotError, say

NAME = "local-models"
SUMMARY = "use local models (Ollama, LM Studio, llama.cpp) for chat or memory"
SIZE = "0 (uses your server)"
PLATFORMS = {"linux", "darwin", "windows"}
REQUIRES: list[str] = []

SERVERS = {"ollama": "http://127.0.0.1:11434/v1", "lmstudio": "http://127.0.0.1:1234/v1",
           "llama.cpp": "http://127.0.0.1:8080/v1"}


def detect() -> dict[str, list[str]]:
    found = {}
    for name, url in SERVERS.items():
        try:
            r = httpx.get(f"{url}/models", timeout=3)
            if r.status_code == 200:
                found[name] = [m.get("id", "") for m in r.json().get("data", [])]
        except (httpx.HTTPError, ValueError):
            continue
    return found


def install(paths, st) -> None:
    found = detect()
    if not found:
        raise RurbotError("no local model server found. Install Ollama (https://ollama.com/download) or LM Studio, "
                          "load a model, then run `rurbot pack install local-models` again.")
    st.setdefault("local_models", {})["servers"] = {k: SERVERS[k] for k in found}
    for name, models in found.items():
        say(f"  {name}: {', '.join(models[:8]) or '(no models loaded)'}")
    say("To make a local model your assistant's model:  rurbot install --provider ollama --model <name>\n"
        "To use it only for memory extraction:         rurbot install --memory-model <name>  (same provider)")


def verify(paths, st):
    found = detect()
    return bool(found), (", ".join(f"{k}: {len(v)} models" for k, v in found.items()) or "no local model server running")


def remove(paths, st) -> None:
    st.pop("local_models", None)
