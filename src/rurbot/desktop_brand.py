# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Rebrand the Hermes desktop app's sources just before rurbot builds it, then put them back.

Only what a person sees changes: icons, the badge and empty-chat mark, the window/tab title and the
words "Hermes", "Hermes Agent" and "Hermes Desktop" in the interface text (all languages). Names of
Nous Research services ("Hermes Cloud", "Hermes Portal"), code identifiers and the program's own file
name stay as they are, so Hermes' build and update tooling keep working. Colours come from rurbot's
skin at run time (brand.py), not from here.
"""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

from . import bundle as bundle_mod

# (file in data/brand, destination under apps/desktop)
ASSETS = [
    ("icons/icon.png", "assets/icon.png"),
    ("icons/icon.png", "assets/icon-dark.png"),
    ("icons/icon.png", "assets/icon-mac.png"),
    ("icons/icon.ico", "assets/icon.ico"),
    ("icons/icon.ico", "assets/icon-dark.ico"),
    ("icons/icon.icns", "assets/icon.icns"),
    ("icons/icon.icns", "assets/icon-dark.icns"),
    ("icons/icon.png", "public/apple-touch-icon.png"),
    ("icons/badge.png", "public/nous-girl.png"),
    ("icons/badge.png", "public/nous-girl-dark.png"),
    ("face-mask.svg", "src/assets/catalog-wing-retro.svg"),
    ("icons/face-wide.png", "src/assets/wing-engraved.png"),
    ("mark.svg", "src/assets/rurbot-mark.svg"),
    ("icons/avatar.png", "src/assets/rurbot-avatar.png"),
]

WING_OLD = """    <div aria-label="Hermes Agent" className={cn('brand-wing', className)} ref={ref} role="img">
      <span />
      <span />
      <span />
    </div>"""
WING_NEW = """    <div aria-label="rurbot" className={cn('rurbot-wing', className)} ref={ref} role="img">
      <img alt="" src={rurbotMark} style={{ display: 'block', height: 72, width: 72 }} />
    </div>"""

# (file under apps/desktop, exact text, replacement); each must match exactly once
UPDATES = 'rurbot updates itself and Hermes together. Look for an update on its page "Health & backup".'
EDITS = [
    # the app asks this for updates: "external" = it neither offers nor runs any. Hermes changes only with rurbot.
    ("scripts/write-build-stamp.mjs", "    '': 'self',\n", "    '': 'external',\n"),
    ("electron/updater/external.ts", "'Updates are managed by the package owner outside this app.'", f"'{UPDATES}'"),
    # the second offer, on "About & Updates" under "Machines", comes from the assistant's side
    ("src/store/updates-backend-check.ts",
     "export function mapBackendCheck(res: BackendUpdateCheckResponse): DesktopUpdateStatus {\n",
     "export function mapBackendCheck(res: BackendUpdateCheckResponse): DesktopUpdateStatus {\n"
     "  res = { ...res, can_apply: false, update_available: false, channel_selectable: false, behind: null,\n"
     f"    message: '{UPDATES}' }}\n"),
    ("electron/desktop-uninstall.ts", """      'Another package manager installed this Hermes desktop app. ' +
      'Uninstall it with that package manager, the same way you installed it.'
""", """      'To uninstall rurbot, run "rurbot uninstall" in a terminal. ' +
      'It keeps your memory and chats unless you ask it to delete them.'
"""),
    ("index.html", "<title>Hermes</title>", "<title>rurbot</title>"),
    ("src/store/browser-tab-title.ts", "const APP_NAME = 'Hermes'", "const APP_NAME = 'rurbot'"),
    ("src/lib/machine-label.ts", "export const DEFAULT_AGENT_NAME = 'Hermes'",
     "export const DEFAULT_AGENT_NAME = 'rurbot'"),
    ("src/app/chat/sidebar/simplified-global-nav.tsx", "label: 'Hermes Market',", "label: 'Market',"),
    ("src/app/chat/sidebar/simplified-global-nav.tsx", '<span className="portal-nav-brand">Hermes Agent</span>',
     '<span className="portal-nav-brand">rurbot</span>'),
    ("src/components/chat/wing.tsx", WING_OLD, WING_NEW),
    ("src/components/chat/wing.tsx", "import { cn } from '@/lib/utils'\n",
     "import rurbotMark from '@/assets/rurbot-mark.svg'\nimport { cn } from '@/lib/utils'\n"),
    # the badge mask: a small SVG is inlined as a data URL with spaces, which an unquoted url() rejects
    ("src/app/chat/sidebar/simplified-global-nav.tsx", "WebkitMaskImage: `url(${catalogWingRetro})`,",
     'WebkitMaskImage: `url("${catalogWingRetro}")`,'),
    ("src/app/chat/sidebar/simplified-global-nav.tsx", "        maskImage: `url(${catalogWingRetro})`",
     '        maskImage: `url("${catalogWingRetro}")`'),
    # the loading screen: the picture is sized by its width, and a face is tall where Hermes' wing is flat
    ("src/components/gateway-connecting-overlay.tsx",
     "wing: { ...WING.wing, dotSize: 1, widthPct: 42, offsetXPct: 3, offsetYPct: 4 }",
     "wing: { ...WING.wing, dotSize: 1, widthPct: 20, offsetXPct: 0, offsetYPct: -4 }"),
    # an agent nobody picked a picture for wears rurbot's face (any pick still wins)
    ("src/store/portal-agent-avatar.ts",
     "const image = overrides && 'image' in overrides ? (overrides.image ?? null) : (stored?.image ?? null)",
     ("const picked = overrides?.index !== undefined || parsedShape !== null || stored?.index !== undefined\n"
      "  const image = overrides && 'image' in overrides ? (overrides.image ?? null)"
      " : (stored?.image ?? (picked ? null : rurbotAvatar))")),
    ("src/store/portal-agent-avatar.ts", "import { normalizeProfileKey } from '@/store/profile'\n",
     "import { normalizeProfileKey } from '@/store/profile'\nimport rurbotAvatar from '@/assets/rurbot-avatar.png'\n"),
]

# appended to a stylesheet (later rules of the same weight win)
APPENDS = [
    ("src/app/redesign/portal-shell.css", """
/* rurbot: the face in the nav badge (Hermes' wing there is 1:2; the face is 452:548) */
:root[data-shell='portal'] .portal-nav-wing-badge {
  width: 1.75rem;
  border-radius: 0.3rem;
}
:root[data-shell='portal'] .portal-nav-wing-glyph {
  width: 452px;
  height: 548px;
  mask-size: 452px 548px;
  transform: translate(-50%, -50%) scale(0.036);
}
"""),
]

# Interface text: the translations, plus the copy files that keep a screen's wording next to it.
COPY_FILES = ["src/i18n/**/*.ts", "src/**/*-copy.ts", "src/**/*-copy-*.ts", "src/**/*-wording.ts",
              "src/**/*-locales.ts", "src/plugins/hermes-bots/i18n.ts", "src/app/settings/constants.ts"]
# ASCII-only word edges: Python's \b counts CJK characters as letters, so "Hermesを" would be missed;
# identifiers like updateHermes or HermesCloud are never touched.
_L, _R = r"(?<![A-Za-z0-9_])", r"(?![A-Za-z0-9_])"
WORDS = [
    (re.compile(_L + r"Hermes[ -]Market" + _R), "Market"),
    (re.compile(_L + r"Hermes[ -](?:Desktop|Agent)" + _R), "rurbot"),
    # not Nous' services (Hermes Cloud, Hermes-Cloud-…, Hermes Portal) or its hosted Hermes models
    (re.compile(r"(?<!Hosted )" + _L + r"Hermes(?![ -]?(?:Cloud|Portal))" + _R), "rurbot"),
]


def copy_files(desktop: Path) -> list[Path]:
    found = {f for pattern in COPY_FILES for f in desktop.glob(pattern)}
    return sorted(f for f in found if f.is_file() and not f.name.endswith((".test.ts", ".d.ts")))


def _brand_dir() -> Path:
    return bundle_mod.data_file("brand")


def apply(desktop: Path) -> dict[str, object]:
    """Patch apps/desktop in place. Returns counts and the edits whose text wasn't found (a newer Hermes)."""
    src = _brand_dir()
    for name, dest in ASSETS:
        target = desktop / dest
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src / name, target)
    missing: list[str] = []
    for rel, old, new in EDITS:
        f = desktop / rel
        text = f.read_text(encoding="utf-8") if f.exists() else ""
        if text.count(old) != 1:
            missing.append(f"{rel}: {old.strip().splitlines()[0][:60]}")
            continue
        f.write_text(text.replace(old, new), encoding="utf-8")
    for rel, extra in APPENDS:
        f = desktop / rel
        if not f.exists():
            missing.append(f"{rel}: (file not found)")
            continue
        f.write_text(f.read_text(encoding="utf-8") + extra, encoding="utf-8")
    words = 0
    for f in copy_files(desktop):
        text = f.read_text(encoding="utf-8")
        new = text
        for pat, rep in WORDS:
            new, n = pat.subn(rep, new)
            words += n
        if new != text:
            f.write_text(new, encoding="utf-8")
    edits = len(EDITS) + len(APPENDS) - len(missing)
    return {"assets": len(ASSETS), "edits": edits, "words": words, "missing": missing}


def restore(repo: Path) -> None:
    """Put the Hermes checkout back as it was (tracked files from git, the added files removed)."""
    subprocess.run(["git", "-C", str(repo), "checkout", "--", "apps/desktop/assets", "apps/desktop/public",
                    "apps/desktop/src", "apps/desktop/index.html", "apps/desktop/scripts",
                    "apps/desktop/electron"],
                   capture_output=True, check=False)
    # pictures the patch added where Hermes has none (rurbot-mark.svg, or one a newer Hermes dropped)
    subprocess.run(["git", "-C", str(repo), "clean", "-fq", "--", *(f"apps/desktop/{dest}" for _, dest in ASSETS)],
                   capture_output=True, check=False)
