# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""rurbot's look: the Hermes skin, the terminal art and the desktop rebrand patch."""
import re
import subprocess
from pathlib import Path

import yaml

from rurbot import brand, bundle, desktop_brand
from rurbot.paths import Paths

PLAIN = re.compile(r"\[/?[^\]]*\]")


def _plain(markup: str) -> list[str]:
    return [PLAIN.sub("", line) for line in markup.splitlines()]


def test_terminal_art_fits_where_hermes_shows_it():
    banner, hero = _plain(brand.art("banner.txt")), _plain(brand.art("hero.txt"))
    assert max(map(len, banner)) <= 90          # Hermes prints the banner on terminals 95+ wide
    assert len(hero) <= 15 and max(map(len, hero)) <= 30   # beside the info panel, like its own art
    assert all(ord(c) < 128 for c in brand.art("ascii.txt"))  # really plain ASCII


def test_skin_carries_the_assistant_name_and_rurbot_art():
    s = brand.skin("Ada")
    assert s["name"] == "rurbot"
    assert s["branding"]["agent_name"] == "Ada" and "Ada" in s["branding"]["welcome"]
    assert s["banner_logo"] == brand.art("banner.txt") and s["banner_hero"] == brand.art("hero.txt")
    assert all(f.isascii() for f in s["spinner"]["thinking_faces"])
    css = s["customCSS"]
    assert "--portal-raw-accent:" in css and ":not([data-portal-accent])" in css and len(css) < 32768
    assert brand.skin("")["branding"]["agent_name"] == "rurbot"


def test_skin_yaml_round_trips_with_block_art():
    text = brand._yaml(brand.skin("Ada"))
    assert "banner_logo: |" in text
    back = yaml.safe_load(text)
    assert back["banner_hero"] == brand.art("hero.txt") and back["colors"]["status_bar_bg"] == brand.INK


def test_write_skin_switches_only_from_the_default(tmp_path, monkeypatch):
    from rurbot import hermes
    paths = Paths(home=tmp_path / ".rurbot")
    cfg: dict = {}
    sets = []
    monkeypatch.setattr(hermes, "read_config", lambda p: cfg)
    monkeypatch.setattr(hermes, "config_set", lambda p, k, v: sets.append((k, v)))
    st = {"agent": {"name": "Ada"}}
    assert brand.write_skin(paths, st) is True
    f = paths.hermes_home / "skins" / "rurbot.yaml"
    assert yaml.safe_load(f.read_text())["branding"]["agent_name"] == "Ada"
    assert sets == [("display.skin", "rurbot")]
    assert brand.write_skin(paths, st) is False          # unchanged file is not rewritten
    cfg["display"] = {"skin": "ares"}                     # the person picked another skin
    sets.clear()
    st["agent"]["name"] = "Max"
    assert brand.write_skin(paths, st) is True and sets == []


def test_banner_is_quiet_when_not_a_terminal(capsys):
    brand.print_banner()
    assert capsys.readouterr().out == ""


def test_brand_files_exist_and_mask_is_white():
    d = bundle.data_file("brand")
    for name, _ in desktop_brand.ASSETS:
        assert (d / name).is_file(), name
    assert 'stroke="#FFFFFF"' in (d / "face-mask.svg").read_text() or 'fill="#FFFFFF"' in (d / "face-mask.svg").read_text()
    assert (d / "SOURCES.md").read_text().count("1920") >= 2


def _fake_desktop(root: Path) -> Path:
    """The handful of files the patch edits, as they read in the pinned Hermes."""
    d = root / "apps" / "desktop"
    files = {
        "index.html": "<head><title>Hermes</title></head>",
        "src/store/browser-tab-title.ts": "const APP_NAME = 'Hermes'\n",
        "src/lib/machine-label.ts": "export const DEFAULT_AGENT_NAME = 'Hermes'\n",
        "src/components/gateway-connecting-overlay.tsx":
            "  wing: { ...WING.wing, dotSize: 1, widthPct: 42, offsetXPct: 3, offsetYPct: 4 }\n",
        "src/app/chat/sidebar/simplified-global-nav.tsx":
            "label: 'Hermes Market',\n<span className=\"portal-nav-brand\">Hermes Agent</span>\n"
            "      style={{\n        WebkitMaskImage: `url(${catalogWingRetro})`,\n"
            "        maskImage: `url(${catalogWingRetro})`\n      }}\n",
        "src/store/portal-agent-avatar.ts":
            "import { normalizeProfileKey } from '@/store/profile'\n"
            "  const parsedShape = parseOrbShape(overrides?.shape)\n"
            "  const image = overrides && 'image' in overrides ? (overrides.image ?? null) : (stored?.image ?? null)\n",
        "src/app/redesign/portal-shell.css": ".portal-nav-wing-glyph { width: 78.1px; }\n",
        "src/components/chat/wing.tsx": "import { cn } from '@/lib/utils'\n  return (\n" + desktop_brand.WING_OLD + "\n  )\n",
        "src/i18n/en.ts": "a: 'Update Hermes', b: 'Hermes Cloud', c: 'Welcome to Hermes Agent', d: 'Hermes Market',"
                          " e: 'Open Hermes Portal', f: updateHermes, g: 'run `hermes doctor`'\n",
        "src/i18n/en.test.ts": "x: 'Hermes'\n",
        "src/i18n/redesign/en.ts": "a: 'Hermes can count how you use it.',\n",
        "src/i18n/ja.ts": "a: 'Hermesを再起動', b: 'Hermes Desktopを再起動',\n",
        "src/i18n/de.ts": "a: 'eine Hermes-Cloud-Anmeldeseite', b: 'den Hermes-Agent', c: 'das Hermes-Backend',\n",
        "src/app/settings/settings-home-copy.ts": "d: 'How Hermes looks.',\n",
        "src/app/settings/constants.ts": "a: 'Hosted Hermes & Nous-trained models', b: 'before Hermes stops a run.',\n",
        "src/lib/browser-transport.ts": "const who = 'Hermes'\n",
        "src/store/updates-backend-check.ts":
            "export function mapBackendCheck(res: BackendUpdateCheckResponse): DesktopUpdateStatus {\n  return {}\n}\n",
        "electron/updater/external.ts": "const M = 'Updates are managed by the package owner outside this app.'\n",
        "electron/desktop-uninstall.ts":
            "      'Another package manager installed this Hermes desktop app. ' +\n"
            "      'Uninstall it with that package manager, the same way you installed it.'\n",
        "scripts/write-build-stamp.mjs": "  const updateMechanism = {\n    '': 'self',\n    bootstrap: 'self',\n  }[variant]\n",
        "assets/icon.png": "old", "public/nous-girl.png": "old",
    }
    for rel, text in files.items():
        (d / rel).parent.mkdir(parents=True, exist_ok=True)
        (d / rel).write_text(text)
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                    "commit", "-q", "-m", "base"], check=True)
    return d


def test_desktop_patch_rebrands_what_people_see_and_restores(tmp_path):
    d = _fake_desktop(tmp_path)
    res = desktop_brand.apply(d)
    assert res["missing"] == [] and res["edits"] == len(desktop_brand.EDITS) + len(desktop_brand.APPENDS)
    assert (d / "index.html").read_text() == "<head><title>rurbot</title></head>"
    nav = (d / "src/app/chat/sidebar/simplified-global-nav.tsx").read_text()
    assert "label: 'Market'," in nav and ">rurbot</span>" in nav
    assert 'url("${catalogWingRetro}")`,' in nav and "url(${" not in nav
    avatar = (d / "src/store/portal-agent-avatar.ts").read_text()
    assert "import rurbotAvatar from '@/assets/rurbot-avatar.png'" in avatar
    assert "(picked ? null : rurbotAvatar)" in avatar
    assert (d / "src/app/redesign/portal-shell.css").read_text().rstrip().endswith("}")
    assert "scale(0.036)" in (d / "src/app/redesign/portal-shell.css").read_text()
    wing = (d / "src/components/chat/wing.tsx").read_text()
    assert "rurbotMark" in wing and "brand-wing" not in wing
    en = (d / "src/i18n/en.ts").read_text()
    assert "'Update rurbot'" in en and "'Welcome to rurbot'" in en and "d: 'Market'" in en
    assert "'Hermes Cloud'" in en and "Hermes Portal" in en          # Nous services keep their names
    assert "updateHermes" in en and "`hermes doctor`" in en           # code and commands untouched
    assert (d / "src/i18n/en.test.ts").read_text() == "x: 'Hermes'\n"
    assert (d / "src/i18n/redesign/en.ts").read_text() == "a: 'rurbot can count how you use it.',\n"
    assert (d / "src/i18n/ja.ts").read_text() == "a: 'rurbotを再起動', b: 'rurbotを再起動',\n"
    assert (d / "src/i18n/de.ts").read_text() == (
        "a: 'eine Hermes-Cloud-Anmeldeseite', b: 'den rurbot', c: 'das rurbot-Backend',\n")
    assert (d / "src/app/settings/settings-home-copy.ts").read_text() == "d: 'How rurbot looks.',\n"
    assert (d / "src/app/settings/constants.ts").read_text() == (
        "a: 'Hosted Hermes & Nous-trained models', b: 'before rurbot stops a run.',\n")
    assert (d / "src/lib/browser-transport.ts").read_text() == "const who = 'Hermes'\n"   # code stays
    # the app never offers Hermes' own updates: Hermes changes only together with rurbot. It says where to look instead
    assert "Health & backup" in (d / "electron/updater/external.ts").read_text()
    machines = (d / "src/store/updates-backend-check.ts").read_text()   # a second offer, from the assistant's side
    assert "can_apply: false, update_available: false" in machines and "Health & backup" in machines
    assert "rurbot uninstall" in (d / "electron/desktop-uninstall.ts").read_text()
    assert "    '': 'external',\n    bootstrap: 'self'," in (d / "scripts/write-build-stamp.mjs").read_text()
    assert (d / "assets/icon.png").read_bytes()[:4] == b"\x89PNG"
    desktop_brand.restore(tmp_path)
    status = subprocess.run(["git", "-C", str(tmp_path), "status", "--short"], capture_output=True, text=True,
                            check=True).stdout
    assert status == ""


def test_desktop_patch_reports_text_a_newer_hermes_changed(tmp_path):
    d = _fake_desktop(tmp_path)
    (d / "index.html").write_text("<title>Hermes Desktop</title>")
    res = desktop_brand.apply(d)
    assert len(res["missing"]) == 1 and res["missing"][0].startswith("index.html")


def test_undoing_a_rename_brings_the_app_and_theme_back(tmp_path, monkeypatch):
    from rurbot import desktop, selfmanage, state
    paths = Paths(home=tmp_path / ".rurbot")
    paths.state_file.parent.mkdir(parents=True, exist_ok=True)
    st = state.load(paths.state_file)
    st["agent"]["name"] = "rurbot"            # the name the restore point brought back
    state.save(paths.state_file, st)
    seen = []
    monkeypatch.setattr(desktop, "rename", lambda p, s: seen.append(("app", s["agent"]["name"])))
    monkeypatch.setattr(brand, "write_skin", lambda p, s: seen.append(("theme", s["agent"]["name"])))
    selfmanage._follow_setting(paths, "user.name")
    assert seen == []                          # other settings live inside the restore point
    selfmanage._follow_setting(paths, "agent.name")
    assert seen == [("app", "rurbot"), ("theme", "rurbot")]
    logged = {}
    monkeypatch.setattr(selfmanage, "change", lambda p, summary, fn, **kw: logged.update(kw) or "id")
    selfmanage.set_setting(paths, "agent.name", "Ada")
    assert logged["undo"] == {"setting": "agent.name", "old": {"agent.name": "rurbot"}}
