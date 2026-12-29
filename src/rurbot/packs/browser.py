# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Browser pack: Hermes' managed Chromium for browsing and web automation. It opens in a window of its own, because
many sites refuse a hidden browser, and keeps its own profile: the user can sign in or answer a check there."""

from __future__ import annotations

import json
import re
from pathlib import Path

from .. import hermes

NAME = "browser"
SUMMARY = "browse and automate websites (managed Chromium)"
SIZE = "~450MB"
PLATFORMS = {"linux", "darwin", "windows"}
REQUIRES: list[str] = []


def install(paths, st) -> None:
    hermes.hermes(paths, "pm", "install", "chromium", timeout=3600)
    _open_in_a_window(paths)


def _profile(paths):
    return paths.home / "browser"  # not in a folder the assistant's commands can read: it holds sign-ins


def _open_in_a_window(paths) -> None:
    hermes.config_set(paths, "browser.headed", True)
    hermes.config_set(paths, "browser.inactivity_timeout", 900)  # time to sign in; after 2 minutes it would close
    hermes.config_set(paths, "browser.user_data_dir", _profile(paths).as_posix())


def after_update(paths, st) -> None:
    have = hermes.get_key(hermes.read_config(paths), "browser.user_data_dir")
    if not have:  # once: later it's the user's choice
        _open_in_a_window(paths)
    elif not Path(have).parent.is_dir():  # restored from a computer where the user has another name
        hermes.config_set(paths, "browser.user_data_dir", _profile(paths).as_posix())


def verify(paths, st):
    """Hermes' own browser tool opens a page and reads it back (no network needed)."""
    page = "data:text/html,<title>BROWSER-OK</title><p>rurbot browser check</p>"
    probe = f"new_tab({page!r})\nwait_for_load()\nprint('TITLE=' + str(js('document.title')))"
    code = ("import json, os\n"
            # the app's sessions ask before a script runs; this one is rurbot's own and the user just approved the pack
            "for f in ('HERMES_GATEWAY_SESSION', 'HERMES_EXEC_ASK'): os.environ.pop(f, None)\n"
            "from hermes_cli.plugins import discover_plugins\n"
            "discover_plugins()\n"  # rurbot's lock around the browser, as when the assistant uses it
            "from tools.browser_use_cli import browser_exec\n"
            f"r = browser_exec(code={probe!r}, session='rurbot-check', timeout_s=120)\n"
            "text = r if isinstance(r, str) else json.dumps(r)\n"
            "print(json.dumps({'text': text}))")
    try:
        r = json.loads(hermes._hermes_py(paths, code, timeout=180) or "{}")
    except ValueError:
        r = {}
    if page_read(r.get("text") or ""):
        return True, "Hermes' browser opened a test page and read it"
    missing = _missing_libraries(paths)
    if missing:
        return False, ("the browser can't start: this system lacks libraries a desktop Linux normally has ("
                       + ", ".join(missing[:6]) + (" …" if len(missing) > 6 else "") + "). On Ubuntu or Debian: "
                       "sudo apt install " + " ".join(DESKTOP_LIBS) + ", then add the pack again")
    return False, f"Hermes' browser couldn't open a test page: {_reason(r.get('text') or 'no answer')}"


def _reason(text: str) -> str:
    """The first line and Chromium's own FATAL line; what follows is a crash trace."""
    lines = [ln.strip() for ln in text.replace("\\n", "\n").splitlines() if ln.strip()]
    fatal = [ln for ln in lines[1:] if "FATAL" in ln]
    return " ".join(ln[:240] for ln in (*lines[:1], *fatal[:1]))


def page_read(output: str) -> bool:
    """The probe printed the page's title. Hermes marks the tabs it drives with an emoji ("🐴 BROWSER-OK"), and
    its output also echoes the probe's own code, which contains the word without the TITLE= line."""
    return bool(re.search(r'TITLE=[^\n"\\]*BROWSER-OK', output))


# what Chromium needs beyond a minimal system (Ubuntu 24.04 package names; a desktop already has all of them)
DESKTOP_LIBS = ("libnss3", "libatk-bridge2.0-0t64", "libgbm1", "libxkbcommon0", "libasound2t64", "libpango-1.0-0",
                "libcairo2", "libcups2t64", "libxcomposite1", "libxdamage1", "libxfixes3", "libxrandr2")


def _missing_libraries(paths) -> list[str]:
    import subprocess
    from ._common import hermes_tool
    exe = hermes_tool(paths, "chrome") or hermes_tool(paths, "headless_shell") or hermes_tool(paths, "chromium")
    if not exe:
        return []
    try:
        cp = subprocess.run(["ldd", str(exe)], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return []
    return sorted({ln.split()[0] for ln in cp.stdout.splitlines() if "not found" in ln})


def remove(paths, st) -> None:
    import shutil
    for d in (paths.hermes_home / "tools").glob("*chrom*"):
        shutil.rmtree(d, ignore_errors=True)
    shutil.rmtree(_profile(paths), ignore_errors=True)
