# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""rurbot's look: the Hermes theme ("skin") for the terminal and the desktop app, and the install banner.

The logo, icons and terminal art live in data/brand/ (made by tools/brand/make_brand.py; their visual cues
come from the public-domain 1920 first-edition cover of Čapek's R.U.R., see data/brand/SOURCES.md).
The skin is written to $HERMES_HOME/skins/rurbot.yaml and carries the assistant's name.
"""
from __future__ import annotations

import os
import shutil
import sys
from typing import Any

from . import bundle as bundle_mod
from .paths import Paths

SKIN = "rurbot"

# palette (from the 1920 cover: charcoal ground, kraft-paper squares, cream rules)
INK = "#2F2C29"
KRAFT = "#D6C4A2"
CREAM = "#EADDC2"
UMBER = "#A9875A"

# Dark terminals and the desktop app (a skin is one palette there); `light_colors` covers light terminals.
COLORS = {
    "banner_border": "#8C7A5E", "banner_title": KRAFT, "banner_accent": KRAFT, "banner_dim": "#8F857A",
    "banner_text": CREAM, "ui_accent": KRAFT, "ui_label": "#B8A27C", "ui_ok": "#8DB07A",
    "ui_error": "#D9644A", "ui_warn": "#D9A441", "prompt": CREAM, "input_rule": "#5E5850",
    "response_border": UMBER, "status_bar_bg": INK, "status_bar_text": "#CFC3AE",
    "status_bar_strong": KRAFT, "status_bar_dim": "#8F857A", "status_bar_good": "#8DB07A",
    "status_bar_warn": "#D9A441", "status_bar_bad": "#D98A4A", "status_bar_critical": "#D9644A",
    "session_label": "#B8A27C", "session_border": "#5E5850", "completion_menu_bg": INK,
    "completion_menu_current_bg": "#4A453F", "selection_bg": "#4A453F", "shell_dollar": "#B8A27C",
    "voice_status_bg": INK,
}
LIGHT_COLORS = {
    "banner_border": "#A9875A", "banner_title": "#6B5536", "banner_accent": "#8A6A3E", "banner_dim": "#8F857A",
    "banner_text": "#3A332B", "ui_accent": "#8A6A3E", "ui_label": "#7A6446", "ui_ok": "#4E7A3A",
    "ui_error": "#A8402C", "ui_warn": "#A87420", "prompt": "#3A332B", "response_border": "#8A6A3E",
    "session_label": "#7A6446", "status_bar_bg": CREAM, "status_bar_text": "#4A453F",
    "status_bar_strong": "#6B5536", "completion_menu_bg": "#F3EBDB", "completion_menu_current_bg": "#E2D3B5",
    "selection_bg": "#E2D3B5", "shell_dollar": "#6B5536", "voice_status_bg": CREAM,
}
SPINNER = {
    # robot faces: R's for eyes, the mouth between them (plain ASCII, so every terminal font has them)
    "waiting_faces": ["[R_R]", "[R.R]", "[R_R]", "[R-R]"],
    "thinking_faces": ["[RuR]", "[R_R]", "[R=R]", "[R~R]", "[RoR]"],
    "thinking_verbs": ["thinking", "working it out", "checking my notes", "putting it together",
                       "looking into it", "connecting the dots", "weighing it up"],
    "wings": [],
}
# The desktop app: its brand accent is a CSS variable a skin doesn't set. Set rurbot's kraft as the default;
# an accent the person picks in the app's "Make it yours" sets data-portal-accent and still wins.
DESKTOP_CSS = f"""
:root[data-shell='portal']:not([data-portal-accent]) {{
  --portal-raw-accent: {KRAFT};
  --portal-raw-accent-on: {INK};
  --portal-raw-accent-ink-light: #8A6A3E;
  --portal-raw-accent-ink-dark: {KRAFT};
}}
:root[data-shell='portal']:not([data-portal-accent]) .portal-composer-edge {{
  background: linear-gradient(to right, {KRAFT}, {UMBER});
}}
""".strip()


def art(name: str) -> str:
    """Terminal art from data/brand: banner.txt (wordmark), hero.txt (face tile), ascii.txt (plain)."""
    return (bundle_mod.data_file("brand") / name).read_text(encoding="utf-8").rstrip("\n")


def skin(agent_name: str) -> dict[str, Any]:
    name = (agent_name or "rurbot").strip() or "rurbot"
    return {
        "name": SKIN,
        "description": "rurbot: charcoal and kraft paper, after the 1920 cover of Čapek's R.U.R.",
        "colors": COLORS,
        "light_colors": LIGHT_COLORS,
        "spinner": SPINNER,
        "branding": {
            "agent_name": name,
            "welcome": f"Hi, I'm {name}. Type a message, or /help for commands.",
            "goodbye": "See you soon.",
            "response_label": f" {name} ",
            "prompt_symbol": "›",
            "help_header": "[R_R] Commands",
        },
        "tool_prefix": "┊",
        "banner_logo": art("banner.txt"),
        "banner_hero": art("hero.txt"),
        "customCSS": DESKTOP_CSS,
    }


def _yaml(data: dict[str, Any]) -> str:
    import yaml

    class _Dumper(yaml.SafeDumper):
        pass

    def _str(dumper: yaml.SafeDumper, value: str) -> yaml.ScalarNode:
        style = "|" if "\n" in value else None
        return dumper.represent_scalar("tag:yaml.org,2002:str", value, style=style)

    _Dumper.add_representer(str, _str)
    return yaml.dump(data, Dumper=_Dumper, allow_unicode=True, sort_keys=False, width=1000)


def write_skin(paths: Paths, st: dict[str, Any]) -> bool:
    """Write rurbot's skin (with the assistant's current name); True when the file changed.
    Hermes is switched to it only while it is still on its own default skin, so a skin the person
    picked later is left alone."""
    from . import hermes
    f = paths.hermes_home / "skins" / f"{SKIN}.yaml"
    f.parent.mkdir(parents=True, exist_ok=True)
    text = _yaml(skin(st.get("agent", {}).get("name", "rurbot")))
    changed = not f.exists() or f.read_text(encoding="utf-8") != text
    if changed:
        f.write_text(text, encoding="utf-8")
    current = hermes.get_key(hermes.read_config(paths), "display.skin")
    if current in (None, "", "default"):
        hermes.config_set(paths, "display.skin", SKIN)
    return changed


def print_banner() -> None:
    """The wordmark at the start of an interactive install (plain ASCII when colour or width is short)."""
    if not sys.stdout.isatty() or os.environ.get("NO_COLOR"):
        return
    cols = shutil.get_terminal_size((80, 24)).columns
    if cols >= 90 and os.environ.get("COLORTERM") in ("truecolor", "24bit"):
        import re
        out = []
        for line in art("banner.txt").splitlines():
            # [#RRGGBB]text[/] -> 24-bit ANSI colour
            out.append(re.sub(r"\[#([0-9A-Fa-f]{6})\](.*?)\[/\]",
                              lambda m: "\033[38;2;{};{};{}m{}\033[0m".format(
                                  *(int(m.group(1)[i:i + 2], 16) for i in (0, 2, 4)), m.group(2)), line))
        print("\n" + "\n".join(out) + "\n")
    elif cols >= 40:
        print("\n" + art("ascii.txt") + "\n")
