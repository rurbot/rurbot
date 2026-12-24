# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Licensing: SPDX headers everywhere, the GNU --version notice, and the desktop app's license folder
and source bundle."""

from __future__ import annotations

import json
import subprocess
import tarfile
from pathlib import Path

import pytest

from rurbot import cli, desktop_notices

ROOT = Path(__file__).resolve().parents[2]
COMMIT = "a6a705983d77be85fa50121eb5f7768f4f6c321d"

LOCK = """\
lockfileVersion: '9.0'
importers:
  apps/desktop:
    dependencies:
      react: {specifier: ^19, version: 19.0.0}
      '@hermes/shared': {specifier: 'workspace:*', version: link:../shared}
      string-width-cjs: {specifier: 'npm:string-width@4.2.3', version: string-width@4.2.3}
    devDependencies:
      vite: {specifier: ^8, version: 8.0.0(@types/node@22.0.0)}
    optionalDependencies:
      fsevents: {specifier: ^2, version: 2.3.3}
  apps/shared:
    dependencies:
      '@scope/pkg': {specifier: ^1, version: 1.0.0}
  web:
    dependencies:
      gsap: {specifier: '3', version: 3.15.1}
packages: {}
snapshots:
  react@19.0.0:
    dependencies:
      scheduler: 0.25.0
  scheduler@0.25.0: {}
  string-width@4.2.3: {}
  vite@8.0.0(@types/node@22.0.0):
    dependencies:
      esbuild: 0.25.0
  esbuild@0.25.0: {}
  '@scope/pkg@1.0.0': {}
  fsevents@2.3.3: {}
  gsap@3.15.1: {}
"""


def _pkg(repo: Path, name: str, version: str, license_text: str | None = None, declared: str = "MIT") -> None:
    store = name.replace("/", "+")
    d = repo / "node_modules" / ".pnpm" / f"{store}@{version}" / "node_modules" / name
    d.mkdir(parents=True)
    (d / "package.json").write_text(json.dumps({"name": name, "version": version, "license": declared,
                                                "repository": {"url": f"https://example.invalid/{name}"}}))
    if license_text:
        (d / "LICENSE").write_text(license_text)


@pytest.fixture
def hermes(tmp_path) -> Path:
    repo = tmp_path / "hermes-agent"
    repo.mkdir()
    (repo / "pnpm-lock.yaml").write_text(LOCK)
    (repo / "LICENSE").write_text("MIT License\n\nCopyright (c) 2025 Nous Research\n")
    _pkg(repo, "react", "19.0.0", "MIT License react")
    _pkg(repo, "scheduler", "0.25.0")
    _pkg(repo, "string-width", "4.2.3", "MIT License string-width")
    _pkg(repo, "vite", "8.0.0", "MIT License vite")
    _pkg(repo, "esbuild", "0.25.0", "MIT License esbuild")
    _pkg(repo, "@scope/pkg", "1.0.0", "ISC License scoped", declared="ISC")
    _pkg(repo, "gsap", "3.15.1", "Standard no-charge license", declared="custom")  # web app only
    return repo


def test_every_source_file_carries_its_license():
    files = [p for d in ("src", "tests", "tools", "install") for p in (ROOT / d).rglob("*")
             if p.is_file() and (p.suffix in {".py", ".sh", ".ps1"} or p.name == "Dockerfile")
             and "__pycache__" not in p.parts]
    assert len(files) > 60
    tag = "SPDX-License-" + "Identifier: GPL-3.0-or-later"  # split so REUSE doesn't read it as this file's tag
    missing = [str(p.relative_to(ROOT)) for p in files if tag not in "".join(p.read_text().splitlines(True)[:4])]
    assert missing == []


def test_license_files_and_metadata_agree():
    assert (ROOT / "LICENSE").read_text().startswith("                    GNU GENERAL PUBLIC LICENSE\n                       Version 3")
    assert "Attribution-ShareAlike 4.0" in (ROOT / "LICENSES" / "CC-BY-SA-4.0.txt").read_text()
    pyproject = (ROOT / "pyproject.toml").read_text()
    assert 'license = "GPL-3.0-or-later AND CC-BY-SA-4.0"' in pyproject
    reuse = (ROOT / "REUSE.toml").read_text()
    assert 'path = "src/rurbot/data/brand/**"' in reuse and '"CC-BY-SA-4.0"' in reuse


def test_version_shows_the_gnu_license_notice(capsys):
    with pytest.raises(SystemExit) as exit_:
        cli.build_parser().parse_args(["--version"])
    out = capsys.readouterr().out.splitlines()
    assert exit_.value.code == 0
    assert out[0].startswith("rurbot ") and out[1] == "Copyright (C) 2026 rurbot contributors"
    assert "GNU GPL version 3 or later" in out[2] and "NO WARRANTY" in out[4]


def test_package_list_follows_the_desktop_app_only(hermes):
    got = desktop_notices.closure(hermes)
    assert got == {("react", "19.0.0"), ("scheduler", "0.25.0"), ("string-width", "4.2.3"), ("vite", "8.0.0"),
                   ("esbuild", "0.25.0"), ("@scope/pkg", "1.0.0"), ("fsevents", "2.3.3")}


def test_notices_carry_each_installed_package_license(hermes):
    text, count = desktop_notices.third_party_notices(hermes)
    assert count == 6  # fsevents is for macOS and isn't installed here, so it isn't in the app
    assert "react 19.0.0\nLicense: MIT\nSource: https://example.invalid/react\n\nMIT License react" in text
    assert "scheduler 0.25.0\nLicense: MIT" in text and "has no license file" in text
    assert "@scope/pkg 1.0.0\nLicense: ISC" in text and "ISC License scoped" in text
    assert "fsevents" not in text and "gsap" not in text


def test_notices_refuse_an_unbuilt_tree(tmp_path):
    (tmp_path / "pnpm-lock.yaml").write_text(LOCK)
    with pytest.raises(desktop_notices.RurbotError, match="build the app first"):
        desktop_notices.third_party_notices(tmp_path)


def test_license_folder(hermes, tmp_path):
    app = tmp_path / "app"
    app.mkdir()
    assert desktop_notices.write_license_folder(hermes, app, COMMIT) == 6
    names = {p.name for p in app.iterdir()}
    assert names == {"ABOUT-LICENSES.txt", "LICENSE.rurbot.txt", "LICENSE.rurbot-artwork.txt", "TRADEMARKS.md",
                     "LICENSE.hermes.txt", "THIRD-PARTY-NOTICES.txt"}
    assert "GNU GENERAL PUBLIC LICENSE" in (app / "LICENSE.rurbot.txt").read_text()
    assert "Nous Research" in (app / "LICENSE.hermes.txt").read_text()
    about = (app / "ABOUT-LICENSES.txt").read_text()
    assert COMMIT in about and "rurbot-desktop-a6a705983d77-source.tar.gz" in about


def test_source_bundle_has_both_sources_and_nothing_private(hermes, tmp_path):
    git = ["git", "-C", str(hermes), "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    subprocess.run(["git", "init", "-q", str(hermes)], check=True)
    subprocess.run([*git, "add", "LICENSE", "pnpm-lock.yaml"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "pinned"], check=True)
    commit = subprocess.run([*git, "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
    src = tmp_path / "rurbot-src"
    for rel, text in {"pyproject.toml": "[project]\n", "src/rurbot/__init__.py": "", "LICENSE": "GPL",
                      ".env.test": "SECRET=1", "dist/old.tar.gz": "x", "src/rurbot/__pycache__/a.pyc": "x",
                      ".git/config": "x", ".venv/bin/python": "x"}.items():
        (src / rel).parent.mkdir(parents=True, exist_ok=True)
        (src / rel).write_text(text)
    out = desktop_notices.source_bundle(hermes, commit, src, tmp_path / "out" / "rurbot-desktop-abc-source.tar.gz")
    with tarfile.open(out) as tf:
        names = set(tf.getnames())
        readme = tf.extractfile("rurbot-desktop-abc-source/README.txt").read().decode()
    top = "rurbot-desktop-abc-source"
    assert {f"{top}/hermes-agent/LICENSE", f"{top}/hermes-agent/pnpm-lock.yaml", f"{top}/rurbot/pyproject.toml",
            f"{top}/rurbot/src/rurbot/__init__.py", f"{top}/rurbot/LICENSE"} <= names
    assert not [n for n in names if any(s in n for s in (".env", "/dist", "__pycache__", "/.git", ".venv"))]
    assert "node_modules" not in " ".join(names)  # git archive takes only tracked files
    assert "in this bundle" in readme and commit in readme
    assert not out.with_name(out.name + ".partial").exists()


def test_source_bundle_from_a_git_checkout_takes_only_what_git_would_publish(hermes, tmp_path):
    hg = ["git", "-C", str(hermes), "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    subprocess.run(["git", "init", "-q", str(hermes)], check=True)
    subprocess.run([*hg, "add", "LICENSE"], check=True)
    subprocess.run([*hg, "commit", "-q", "-m", "pinned"], check=True)
    src = tmp_path / "checkout"
    for rel, text in {"pyproject.toml": "[project]\n", "src/rurbot/__init__.py": "", ".gitignore": "notes/\n",
                      "notes/private.md": "mine", "new_module.py": "x = 1\n"}.items():
        (src / rel).parent.mkdir(parents=True, exist_ok=True)
        (src / rel).write_text(text)
    subprocess.run(["git", "init", "-q", str(src)], check=True)
    subprocess.run(["git", "-C", str(src), "add", "pyproject.toml", "src", ".gitignore"], check=True)
    out = desktop_notices.source_bundle(hermes, "HEAD", src, tmp_path / "b-source.tar.gz")
    with tarfile.open(out) as tf:
        names = set(tf.getnames())
    assert {"b-source/rurbot/pyproject.toml", "b-source/rurbot/new_module.py"} <= names  # untracked, not ignored
    assert not [n for n in names if "notes" in n or "/.git/" in n]


def test_source_bundle_needs_a_rurbot_checkout(hermes, tmp_path):
    with pytest.raises(desktop_notices.RurbotError, match="not a rurbot source checkout"):
        desktop_notices.source_bundle(hermes, COMMIT, tmp_path, tmp_path / "x-source.tar.gz")
