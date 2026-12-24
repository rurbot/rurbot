# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""License files for the desktop app download, and the source bundle that goes with it.

The prebuilt app is the Hermes desktop app (MIT) with rurbot's look built in (GPL-3.0-or-later code,
CC BY-SA 4.0 artwork). Everyone who gets it must get the licenses of everything inside it, and a way
to get its source. `write_license_folder` puts the licenses into the app. `source_bundle` packs the
pinned Hermes source together with the rurbot source the app was built from."""

from __future__ import annotations

import importlib.metadata
import json
import posixpath
import re
import subprocess
import tarfile
import tempfile
from pathlib import Path

import yaml

from . import __version__
from .proc import RurbotError

LICENSE_NAME = re.compile(r"^(licen[cs]e|copying|notice)([.\-_].*)?$", re.IGNORECASE)
SKIP_SOURCE = {".git", ".venv", "dist", "__pycache__", ".pytest_cache", ".ruff_cache", "node_modules"}

NOTICES_HEADER = """\
Third-party software in the rurbot desktop app

The app is the Hermes Agent desktop app, built from source. This file lists every JavaScript package it
depends on, directly or through other packages, with each package's own license text. That includes the
tools used to build the app, so that nothing built into it is missed. Electron and Chromium are covered
by LICENSE.electron.txt and LICENSES.chromium.html. The fonts are covered by the files in
resources/app.asar.unpacked/dist/licenses/fonts/.

"""


def rurbot_file(name: str) -> str:
    """A license file shipped with rurbot (LICENSE, LICENSES/..., NOTICE.md, TRADEMARKS.md): from the source
    checkout this module runs from, else from the installed package's metadata. The checkout comes first
    because an editable install's metadata can be older than the files."""
    checkout = Path(__file__).resolve().parents[2]
    pyproject = checkout / "pyproject.toml"
    if pyproject.is_file() and 'name = "rurbot"' in pyproject.read_text(encoding="utf-8") and (checkout / name).is_file():
        return (checkout / name).read_text(encoding="utf-8")
    try:
        text = importlib.metadata.distribution("rurbot").read_text(f"licenses/{name}")
    except importlib.metadata.PackageNotFoundError:
        text = None
    if text:
        return text
    raise RurbotError(f"rurbot's {name} is missing from this install; reinstall rurbot")


# ------------------------------------------------------------------------------ JavaScript packages
def _base(key: str) -> str:
    return re.sub(r"\(.*$", "", key)  # "name@1.2.3(peer@4)" -> "name@1.2.3"


def _key(name: str, version: str) -> str | None:
    if version.startswith("link:"):
        return None
    if not version[:1].isdigit() and "@" in version.lstrip("@"):  # an npm alias: "real-name@1.2.3"
        return version
    return f"{name}@{version}"


def closure(repo: Path, importer: str = "apps/desktop") -> set[tuple[str, str]]:
    """Every (name, version) the importer needs, from Hermes' pnpm lockfile, following workspace links."""
    lock_file = repo / "pnpm-lock.yaml"
    if not lock_file.is_file():
        raise RurbotError(f"no pnpm-lock.yaml in {repo}; can't list the app's third-party packages")
    loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
    lock = yaml.load(lock_file.read_text(encoding="utf-8"), Loader=loader) or {}
    importers = lock.get("importers") or {}
    snapshots = lock.get("snapshots") or lock.get("packages") or {}
    todo, seen_importers, stack = [importer], set(), []
    while todo:
        imp = todo.pop()
        if imp in seen_importers or imp not in importers:
            continue
        seen_importers.add(imp)
        for section in ("dependencies", "optionalDependencies", "devDependencies"):
            for name, dep in (importers[imp].get(section) or {}).items():
                version = str(dep.get("version", "") if isinstance(dep, dict) else dep)
                if version.startswith("link:"):
                    todo.append(posixpath.normpath(posixpath.join(imp, version[5:])))
                elif key := _key(name, version):
                    stack.append(key)
    seen: set[str] = set()
    while stack:
        key = stack.pop()
        if key in seen:
            continue
        seen.add(key)
        snap = snapshots.get(key) or snapshots.get(_base(key)) or {}
        for section in ("dependencies", "optionalDependencies"):
            for name, version in (snap.get(section) or {}).items():
                if k := _key(name, str(version)):
                    stack.append(k)
    return {(n, v) for n, _, v in (_base(k).rpartition("@") for k in seen)}


def installed(repo: Path) -> dict[tuple[str, str], Path]:
    """(name, version) -> package folder, for every package in the pnpm store under node_modules."""
    store = repo / "node_modules" / ".pnpm"
    found: dict[tuple[str, str], Path] = {}
    for pj in sorted(store.glob("*/node_modules/*/package.json")) + sorted(store.glob("*/node_modules/@*/*/package.json")):
        try:
            data = json.loads(pj.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and data.get("name") and data.get("version"):
            found.setdefault((data["name"], data["version"]), pj.parent)
    return found


def _declared(pkg: dict) -> str:
    lic = pkg.get("license")
    if isinstance(lic, dict):
        lic = lic.get("type")
    if lic is None and isinstance(pkg.get("licenses"), list):
        lic = " OR ".join(str(x.get("type")) for x in pkg["licenses"] if isinstance(x, dict))
    return str(lic or "not declared")


def third_party_notices(repo: Path) -> tuple[str, int]:
    """The THIRD-PARTY-NOTICES text for the desktop app and how many packages it covers."""
    have = installed(repo)
    parts, count = [NOTICES_HEADER], 0
    for name, version in sorted(closure(repo)):
        folder = have.get((name, version))
        if folder is None:  # an optional package for another platform: not installed, so not in the app
            continue
        pkg = json.loads((folder / "package.json").read_text(encoding="utf-8"))
        repo_url = pkg.get("repository")
        repo_url = repo_url.get("url") if isinstance(repo_url, dict) else repo_url
        parts.append("=" * 78 + f"\n{name} {version}\nLicense: {_declared(pkg)}\n")
        if repo_url:
            parts.append(f"Source: {repo_url}\n")
        texts = [f for f in sorted(folder.iterdir()) if f.is_file() and LICENSE_NAME.match(f.name)]
        for f in texts:
            parts.append("\n" + f.read_text(encoding="utf-8", errors="replace").strip() + "\n")
        if not texts:
            parts.append("(The package has no license file; its package.json declares the license above.)\n")
        parts.append("\n")
        count += 1
    if count == 0:
        raise RurbotError(f"found none of the app's packages under {repo / 'node_modules'}; build the app first")
    return "".join(parts), count


# ------------------------------------------------------------------------------ the app's license folder
def about(commit: str, source: str = "") -> str:
    source = source or f"published next to this download as rurbot-desktop-{commit[:12]}-source.tar.gz"
    return f"""\
Licenses of the rurbot desktop app

This app is the Hermes Agent desktop app (https://github.com/NousResearch/hermes-agent, commit
{commit}), built from source with rurbot {__version__}'s look: its name, logo and colours.

- Hermes Agent: MIT License, Copyright (c) 2025 Nous Research. See LICENSE.hermes.txt.
- rurbot's changes: GNU General Public License, version 3 or (at your option) any later version.
  See LICENSE.rurbot.txt. Because rurbot's changes are built in, the app as a whole is shared under
  the GPL, and you may use, study, share and change it under its terms.
- rurbot's logo artwork: CC BY-SA 4.0. See LICENSE.rurbot-artwork.txt.
- The name "rurbot" and the logo are the project's marks. See TRADEMARKS.md.
- The JavaScript libraries in the app: see THIRD-PARTY-NOTICES.txt.
- Electron and Chromium: LICENSE.electron.txt and LICENSES.chromium.html.

Source code: {source}. It holds the full Hermes Agent source at the commit above and the rurbot source
this app was built from. To build the app from it, install rurbot from that source and run
`rurbot app build`.

This program comes with ABSOLUTELY NO WARRANTY, to the extent permitted by law.
"""


def write_license_folder(repo: Path, app: Path, commit: str) -> int:
    """Put the license files next to the app's binary. Returns how many third-party packages are listed."""
    notices, count = third_party_notices(repo)
    hermes_license = repo / "LICENSE"
    if not hermes_license.is_file():
        raise RurbotError(f"Hermes' LICENSE is missing from {repo}")
    files = {
        "ABOUT-LICENSES.txt": about(commit),
        "LICENSE.rurbot.txt": rurbot_file("LICENSE"),
        "LICENSE.rurbot-artwork.txt": rurbot_file("LICENSES/CC-BY-SA-4.0.txt"),
        "TRADEMARKS.md": rurbot_file("TRADEMARKS.md"),
        "LICENSE.hermes.txt": hermes_license.read_text(encoding="utf-8"),
        "THIRD-PARTY-NOTICES.txt": notices,
    }
    for name, text in files.items():
        (app / name).write_text(text, encoding="utf-8")
    return count


# ------------------------------------------------------------------------------ source bundle
def _skip(info: tarfile.TarInfo) -> tarfile.TarInfo | None:
    parts = set(Path(info.name).parts)
    name = Path(info.name).name
    if parts & SKIP_SOURCE or name.startswith(".env") or name.endswith(".pyc"):
        return None
    return info


def _git_listed(tree: Path) -> list[str] | None:
    """Files git would publish from a checkout (tracked, or untracked but not ignored); None if not a checkout."""
    if not (tree / ".git").exists():
        return None
    try:
        out = subprocess.run(["git", "-C", str(tree), "ls-files", "-z", "-co", "--exclude-standard"],
                             capture_output=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        return None
    return sorted(r for r in out.decode().split("\0") if r)


def source_bundle(repo: Path, commit: str, rurbot_source: Path, out: Path) -> Path:
    """Write the app's corresponding source: Hermes at `commit` (exactly as pinned, via git archive) and
    the rurbot source tree the app was built from (without secrets, caches or build output)."""
    if not (rurbot_source / "pyproject.toml").is_file() or not (rurbot_source / "src" / "rurbot").is_dir():
        raise RurbotError(f"{rurbot_source} is not a rurbot source checkout")
    top = out.name.removesuffix(".tar.gz")
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        hermes_tar = Path(tmp) / "hermes.tar"
        subprocess.run(["git", "-C", str(repo), "archive", "--format=tar", f"--prefix={top}/hermes-agent/",
                        "-o", str(hermes_tar), commit], check=True)
        readme = Path(tmp) / "README.txt"
        readme.write_text(about(commit, "in this bundle, in hermes-agent/ and rurbot/"), encoding="utf-8")
        partial = out.with_name(out.name + ".partial")
        with tarfile.open(partial, "w:gz") as dst:
            dst.add(readme, arcname=f"{top}/README.txt")
            with tarfile.open(hermes_tar) as src:
                for member in src:
                    dst.addfile(member, src.extractfile(member) if member.isfile() else None)
            listed = _git_listed(rurbot_source)
            if listed is not None:  # a developer checkout: only what git would publish
                for rel in listed:
                    path = rurbot_source / rel
                    if path.is_file():
                        info = dst.gettarinfo(str(path), arcname=f"{top}/rurbot/{rel}")
                        if _skip(info) is not None:
                            with path.open("rb") as fh:
                                dst.addfile(info, fh)
            else:
                dst.add(rurbot_source, arcname=f"{top}/rurbot", filter=_skip)
        partial.replace(out)
    return out
