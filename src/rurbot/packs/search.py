# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Search pack: web search for research.

Default: Hermes' keyless DuckDuckGo-style backend (ddgs). If you run SearXNG, set RURBOT_SEARXNG_URL before
installing and search goes there instead (no third-party search account either way).

Pages are read through Firecrawl's free public service (no account): neither ddgs nor SearXNG can read a page."""

from __future__ import annotations

import json
import os

import httpx

from .. import hermes
from ..proc import RurbotError

NAME = "search"
SUMMARY = "web search for research (keyless; or your own SearXNG)"
SIZE = "~10MB"
PLATFORMS = {"linux", "darwin", "windows"}
REQUIRES: list[str] = []
READER = "firecrawl"


def _searxng_ok(url: str) -> bool:
    try:
        r = httpx.get(f"{url.rstrip('/')}/search", params={"q": "test", "format": "json"}, timeout=10)
        return r.status_code == 200 and "results" in r.json()
    except (httpx.HTTPError, ValueError):
        return False


def install(paths, st) -> None:
    sx = os.environ.get("RURBOT_SEARXNG_URL", "").strip()
    if sx:
        if not _searxng_ok(sx):
            raise RurbotError(f"SearXNG at {sx} did not answer a JSON search (enable `json` in its formats)")
        hermes.write_env_values(paths, {"SEARXNG_URL": sx})
        hermes.config_set(paths, "web.search_backend", "searxng")
        st.setdefault("search", {})["backend"] = "searxng"
    else:
        hermes.hermes(paths, "pm", "install", "--extra", "ddgs", timeout=1800)
        hermes.config_set(paths, "web.search_backend", "ddgs")
        st.setdefault("search", {})["backend"] = "ddgs"
    hermes.config_set(paths, "web.extract_backend", READER)


def after_update(paths, st) -> None:
    """Versions up to 0.1.0a2 named a page reader Hermes doesn't have."""
    if hermes.get_key(hermes.read_config(paths), "web.extract_backend") == "native":
        hermes.config_set(paths, "web.extract_backend", READER)


def verify(paths, st):
    """A real search and a real page through Hermes' own web tools, with what this pack configured."""
    code = ("import asyncio, json\nfrom hermes_cli.plugins import discover_plugins\ndiscover_plugins()\n"
            "from tools.web_tools import web_extract_tool, web_search_tool\n"
            "r = json.loads(web_search_tool('Linux kernel', limit=3))\n"
            "hits = ((r.get('data') or {}).get('web')) or []\n"
            "p = json.loads(asyncio.run(web_extract_tool(['https://example.com'])))\n"
            "page = (p.get('results') or [{}])[0]\n"
            "print(json.dumps({'search': {'ok': bool(r.get('success')), 'n': len(hits), "
            "'first': (hits[0].get('url') if hits else ''), 'error': str(r.get('error') or '')[:160]}, "
            "'read': {'ok': 'Example Domain' in str(page), "
            "'error': str(page.get('error') or p.get('error') or '')[:160]}}))")
    backend = hermes.get_key(hermes.read_config(paths), "web.search_backend") or "auto"
    try:
        r = json.loads(hermes._hermes_py(paths, code, timeout=120) or "{}")
    except ValueError:
        r = {}
    read, r = r.get("read") or {}, r.get("search") or {}
    if r.get("ok") and r.get("n"):
        reading = "a test page was read" if read.get("ok") else \
            f"reading a test page failed for now ({read.get('error') or 'no answer'})"
        return True, f"backend {backend}: a test search found {r['n']} results ({r.get('first', '')[:60]}); {reading}"
    return False, f"backend {backend}: a test search found nothing ({r.get('error') or 'no answer'})"


def remove(paths, st) -> None:
    hermes.config_set(paths, "web.search_backend", "")
    st.pop("search", None)
