# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""tools/check-release.py: a small made-up checkout that passes, and one failure per problem."""

from __future__ import annotations

import hashlib
import importlib.util
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("check_release", ROOT / "tools" / "check-release.py")
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)

APP = b"a desktop app"
NAME = "rurbot-desktop-0123456789ab-linux-x86_64.tar.gz"
URL = f"https://github.com/me/bot/releases/download/v1/{NAME}"
SHA = hashlib.sha256(APP).hexdigest()
FILES = {
    "pyproject.toml": '[project]\nname = "rurbot"\nversion = "1.0"\n',
    "uv.lock": '[[package]]\nname = "rurbot"\nversion = "1.0"\n',
    "src/rurbot/__init__.py": '__version__ = "1.0"\n',
    "src/rurbot/release.py": 'REPOSITORY = "me/bot"\nCHANNEL = "stable"\n'
                             'FALLBACK = "git+https://example.invalid/rurbot.git@"\n',
    "src/rurbot/data/bundle.toml": f'[hermes]\ncommit = "0123456789abcdef"\n[desktop.linux-x86_64]\n'
                                   f'url = "{URL}"\nsha256 = "{SHA}"\n[desktop.windows-x86_64]\n'
                                   f'url = "{URL.replace("linux", "windows")}"\nsha256 = "{SHA}"\n',
    "install/install.sh": 'REPOSITORY="me/bot"\nS="git+https://github.com/$REPOSITORY.git@stable"\n',
    "install/install.ps1": '$Repository = "me/bot"\n',
    "README.md": "curl https://raw.githubusercontent.com/me/bot/stable/install/install.sh\n"
                 "[licence](LICENSE) [docs](docs/a.md#top) [web](https://x.org) `[not](a-link)`\n",
    "docs/a.md": "[back](../README.md) [folder](../install)\n",
    "CHANGELOG.md": "# Changelog\n\n## 1.0 (first)\n",
    "NOTICE.md": "The source is in the matching -source.tar.gz.\n",
    "LICENSE": "GPL\n",
    "LICENSES/GPL-3.0-or-later.txt": "GPL\n",
    "LICENSES/CC-BY-SA-4.0.txt": "CC\n",
}


@pytest.fixture
def checkout(tmp_path):
    root = tmp_path / "checkout"

    def make(changes: dict[str, str | None] | None = None) -> Path:
        for rel, text in {**FILES, **(changes or {})}.items():
            if text is not None:
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                (root / rel).write_text(text)
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        subprocess.run(["git", "-C", str(root), "add", "-A", "-f"], check=True)
        return root
    return make


def edit(rel: str, old: str, new: str) -> dict[str, str]:
    assert old in FILES[rel]
    return {rel: FILES[rel].replace(old, new)}


def test_a_ready_checkout_passes(checkout, tmp_path, capsys):
    (tmp_path / NAME).write_bytes(APP)
    assert tool.main([str(checkout()), "--artifact", str(tmp_path / NAME)]) == 0
    assert "ready to release" in capsys.readouterr().out


BUNDLE = "src/rurbot/data/bundle.toml"
CASES = {
    "empty repository": (edit("src/rurbot/release.py", '"me/bot"', '""'), "release.py: the repository is not set"),
    "installer without repository": (edit("install/install.sh", '"me/bot"', '""'), "install.sh: the repository is not set"),
    "placeholder in docs": ({"docs/a.md": "see github.com/OWNER/REPO\n"}, "docs/a.md:1: still says OWNER/REPO"),
    "placeholder in issue template": ({".github/ISSUE_TEMPLATE/config.yml": "url: https://example.invalid\n"},
                                      "config.yml:1: still says example.invalid"),
    "installers disagree": (edit("install/install.ps1", "me/bot", "you/bot"), "addresses disagree"),
    "README disagrees": (edit("README.md", "me/bot", "you/bot"), "addresses disagree"),
    "README branch": (edit("README.md", "/stable/", "/main/"), "uses branch 'main'"),
    "channel": (edit("src/rurbot/release.py", '"stable"', '"dev"'), "CHANNEL is 'dev'"),
    "no desktop pin for Windows": (edit(BUNDLE, "[desktop.windows-x86_64]", "[desktop.windows-arm64]"),
                                   "no desktop app pinned for windows-x86_64"),
    "no desktop pin": (edit(BUNDLE, "[desktop.linux-x86_64]", "[desktop.linux-arm64]"), "no desktop app pinned"),
    "no checksum": (edit(BUNDLE, f'sha256 = "{SHA}"\n', ""), "malformed sha256"),
    "short checksum": (edit(BUNDLE, SHA, "abc"), "malformed sha256"),
    "wrong file name": (edit(BUNDLE, NAME, "app.tar.gz"), "address must be a GitHub release file"),
    "pin from another repository": (edit(BUNDLE, "me/bot", "you/bot"), "downloads from you/bot"),
    "__init__ version": (edit("src/rurbot/__init__.py", "1.0", "0.9"), "__init__.py: version is 0.9"),
    "lock version": (edit("uv.lock", "1.0", "0.9"), "uv.lock: version is 0.9"),
    "changelog": (edit("CHANGELOG.md", "## 1.0", "## Unreleased\n\n## 1.0"), "newest section is 'Unreleased'"),
    "env file": ({".env.test": "X=1\n"}, ".env.test: an environment or local override file"),
    "uv override": ({"pyproject.toml": FILES["pyproject.toml"] + "[tool.uv.sources]\n"}, "development override"),
    "broken link": ({"docs/a.md": "[gone](gone.md)\n"}, "docs/a.md: broken link to gone.md"),
    "broken image": ({"docs/a.md": '<img src="gone.svg">\n'}, "broken link to gone.svg"),
    "no licence": ({"LICENSE": "", "README.md": FILES["README.md"]}, "LICENSE: missing or empty"),
    "no source statement": ({"NOTICE.md": "Notices.\n"}, "matching source"),
    "README says unpublished": ({"README.md": FILES["README.md"] + "**Not published yet.** Come back later.\n"},
                                "README.md:3: still says rurbot"),
    "README says no app": ({"README.md": FILES["README.md"] + "The app is not available for download yet.\n"},
                           "README.md:3: still says rurbot"),
    "SECURITY says unpublished": ({"SECURITY.md": "rurbot has not been published yet.\n"}, "SECURITY.md:1: still says rurbot"),
}


@pytest.mark.parametrize("changes,expected", CASES.values(), ids=CASES.keys())
def test_each_problem_is_reported(checkout, changes, expected):
    problems = tool.check(checkout(changes))
    assert any(expected in p for p in problems), problems


def test_a_link_to_an_untracked_file_is_broken(checkout):
    root = checkout({"docs/a.md": "[mine](private.md)\n"})
    (root / "docs" / "private.md").write_text("x")
    assert tool.check(root) == ["docs/a.md: broken link to private.md"]


@pytest.mark.parametrize("name,content,expected", [
    (NAME, b"tampered", "sha256 is"),
    ("other.tar.gz", APP, "pins no desktop app file with this name"),
    (NAME, None, "no such file"),
])
def test_artifact_is_verified(checkout, tmp_path, name, content, expected):
    if content is not None:
        (tmp_path / name).write_bytes(content)
    problems = tool.check(checkout(), artifact=tmp_path / name)
    assert len(problems) == 1 and expected in problems[0]


def test_network_is_used_only_when_asked(checkout, monkeypatch):
    seen = []
    monkeypatch.setattr(tool, "exists", lambda url: seen.append(url) or False)
    root = checkout()
    assert tool.check(root) == [] and seen == []
    problems = tool.check(root, online=True)
    raw = "https://raw.githubusercontent.com/me/bot/stable/install/install."
    assert seen == [URL, URL.replace("linux", "windows"), raw + "sh", raw + "ps1"]
    assert len(problems) == 4


def test_a_folder_without_git_is_refused(tmp_path):
    assert "not a git checkout" in tool.check(tmp_path)[0]
