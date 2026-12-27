#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Is this checkout ready to be released? Lists every problem and exits 1 if there is any.

    python3 tools/check-release.py [CHECKOUT] [--artifact FILE] [--online]

--artifact  also check a built desktop app archive (name and checksum) against the bundle
--online    also check that the pinned download and the stable branch exist (uses the network)
Without --online nothing is sent anywhere."""
import argparse
import hashlib
import re
import subprocess
import sys
import tomllib
import urllib.request
from fnmatch import fnmatch
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parent.parent
BUNDLE = "src/rurbot/data/bundle.toml"
DESKTOP_PLATFORMS = ["linux-x86_64", "windows-x86_64"]  # where README promises the desktop app
NOT_SCANNED = ("tests/", "tools/")    # they use the placeholders as examples
# the fail-closed address used while no repository is set; not a leftover
ALLOWED = ("git+https://example.invalid/rurbot.git@", '"example.invalid" in src', "set-repository.py OWNER/REPO",
           "rurbot@example.invalid")  # the last one: the neutral author of public commits
DEV_FILES = [".env", ".env.*", "*.env", "*.override.*", "*.local.*", "uv.toml"]
INSTALLERS = {  # file -> pattern whose first group is the repository
    "src/rurbot/release.py": r'^REPOSITORY = "([^"]*)"',
    "install/install.sh": r'^REPOSITORY="([^"]*)"',
    "install/install.ps1": r'^\$Repository = "([^"]*)"',
}
# what the pages people read first say while nothing is published
UNPUBLISHED = r"not (?:been )?published|not available for download|once a build of it is published"
RAW_URL = r"raw\.githubusercontent\.com/([^/\s]+/[^/\s]+)/([^/\s]+)/install/install\.(?:sh|ps1)"


def read(root: Path, rel: str) -> str:
    try:
        return (root / rel).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""


def toml(root: Path, rel: str, problems: list[str]) -> dict:
    try:
        return tomllib.loads((root / rel).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        problems.append(f"{rel}: can't be read ({exc})")
        return {}


def first(pattern: str, text: str) -> str | None:
    m = re.search(pattern, text, re.M)
    return m.group(1) if m else None


def tracked_files(root: Path) -> list[str]:
    cp = subprocess.run(["git", "-C", str(root), "ls-files", "-z"], capture_output=True, text=True)
    return [f for f in cp.stdout.split("\0") if f]


def check_placeholders(root: Path, files: list[str]) -> list[str]:
    problems = []
    for rel in files:
        if rel.startswith(NOT_SCANNED):
            continue
        for number, line in enumerate(read(root, rel).splitlines(), 1):
            for allowed in ALLOWED:
                line = line.replace(allowed, "")
            for word in ("OWNER/REPO", "example.invalid"):
                if word in line:
                    problems.append(f"{rel}:{number}: still says {word}")
    return problems


def check_unpublished(root: Path) -> list[str]:
    return [f"{rel}:{number}: still says rurbot or its app isn't published" for rel in ("README.md", "SECURITY.md")
            for number, line in enumerate(read(root, rel).splitlines(), 1) if re.search(UNPUBLISHED, line, re.I)]


def check_addresses(root: Path) -> list[str]:
    problems, found = [], {}
    for rel, pattern in INSTALLERS.items():
        value = first(pattern, read(root, rel))
        if value is None:
            problems.append(f"{rel}: no repository line found")
            continue
        found[rel] = value
        if not value:
            problems.append(f"{rel}: the repository is not set (tools/set-repository.py)")
    urls = re.findall(RAW_URL, read(root, "README.md"))
    if not urls:
        problems.append("README.md: no install address found")
    for repo, _ in urls:
        found[f"README.md ({repo})"] = "" if repo == "OWNER/REPO" else repo
    if len(set(found.values())) > 1:
        listed = ", ".join(f"{where.split(' ')[0]}={value or '(not set)'}" for where, value in found.items())
        problems.append(f"repository addresses disagree: {listed}")

    channel = first(r'^CHANNEL = "([^"]*)"', read(root, "src/rurbot/release.py"))
    if channel != "stable":
        problems.append(f"src/rurbot/release.py: CHANNEL is {channel!r}, releases are installed from 'stable'")
    branches = {branch for _, branch in urls}
    for rel in ("install/install.sh", "install/install.ps1"):
        branches.update(re.findall(r'\.git@([^"\s]+)"', read(root, rel)))
    for branch in sorted(branches - {channel}):
        problems.append(f"README.md or an installer uses branch {branch!r}, release.py says {channel!r}")
    return problems


def pinned_desktop(bundle: dict) -> dict[str, tuple[str, str]]:
    """platform -> (download address, sha256), with the placeholders filled in as desktop.py does."""
    commit = bundle.get("hermes", {}).get("commit", "")
    return {key: (d.get("url", "").replace("{commit}", commit).replace("{commit12}", commit[:12]), d.get("sha256", ""))
            for key, d in bundle.get("desktop", {}).items()}


def check_desktop(root: Path, bundle: dict) -> list[str]:
    problems = []
    pins = pinned_desktop(bundle)
    repo = first(INSTALLERS["src/rurbot/release.py"], read(root, "src/rurbot/release.py"))
    commit = bundle.get("hermes", {}).get("commit", "")
    for key in DESKTOP_PLATFORMS:
        if key not in pins:
            problems.append(f"{BUNDLE}: no desktop app pinned for {key} (tools/pin-desktop.py)")
            continue
        url, sha = pins[key]
        name = f"rurbot-desktop-{commit[:12]}-{key}.tar.gz"
        m = re.fullmatch(r"https://github\.com/([^/]+/[^/]+)/releases/download/[^/]+/([^/]+)", url)
        if not m or m.group(2) != name:
            problems.append(f"{BUNDLE}: desktop {key} address must be a GitHub release file named {name}, is {url!r}")
        elif repo and m.group(1) != repo:
            problems.append(f"{BUNDLE}: desktop {key} downloads from {m.group(1)}, release.py says {repo}")
        if not re.fullmatch(r"[0-9a-f]{64}", sha):
            problems.append(f"{BUNDLE}: desktop {key} has a missing or malformed sha256")
    return problems


def check_artifact(bundle: dict, artifact: Path) -> list[str]:
    for url, sha in pinned_desktop(bundle).values():
        if url.rsplit("/", 1)[-1] == artifact.name:
            if not artifact.is_file():
                return [f"{artifact}: no such file"]
            with artifact.open("rb") as fh:
                got = hashlib.file_digest(fh, "sha256").hexdigest()
            return [] if got == sha else [f"{artifact.name}: sha256 is {got}, the bundle says {sha or '(nothing)'}"]
    return [f"{artifact.name}: the bundle pins no desktop app file with this name"]


def check_versions(root: Path) -> list[str]:
    problems: list[str] = []
    project = toml(root, "pyproject.toml", problems).get("project", {})
    version = project.get("version")
    lock = toml(root, "uv.lock", problems).get("package", [])
    others = {
        "src/rurbot/__init__.py": first(r'^__version__ = "([^"]*)"', read(root, "src/rurbot/__init__.py")),
        "uv.lock": next((p.get("version") for p in lock if p.get("name") == project.get("name")), None),
    }
    for where, other in others.items():
        if other != version:
            problems.append(f"{where}: version is {other}, pyproject.toml says {version}")
    newest = first(r"^## (.+)$", read(root, "CHANGELOG.md")) or ""
    if (newest.split() or [""])[0].strip("[]") != version:
        problems.append(f"CHANGELOG.md: the newest section is {newest!r}, expected version {version}")
    return problems


def check_dev_files(root: Path, files: list[str]) -> list[str]:
    problems = [f"{rel}: an environment or local override file is tracked in git" for rel in files
                if any(fnmatch(Path(rel).name, p) for p in DEV_FILES) and not rel.endswith(".example")]
    if re.search(r"^\[tool\.uv\.sources\]|^override-dependencies", read(root, "pyproject.toml"), re.M):
        problems.append("pyproject.toml: contains a uv development override")
    return problems


def check_links(root: Path, files: list[str]) -> list[str]:
    known = {root.resolve()}
    for rel in files:
        path = root.resolve() / rel
        known.update([path, *path.parents])
    problems = []
    for rel in (f for f in files if f.endswith(".md")):
        text = re.sub(r"^(```|~~~).*?^\1|`[^`\n]*`", "", read(root, rel), flags=re.M | re.S)
        targets = re.findall(r"\]\(\s*<?([^)\s>]+)|^\[[^\]]+\]:\s+(\S+)|\b(?:src|href)=\"([^\"]+)\"", text, re.M)
        for target in (next(t for t in groups if t) for groups in targets):
            path = unquote(target.split("#")[0].split("?")[0])
            if not path or re.match(r"[a-zA-Z][a-zA-Z0-9+.-]*:", target):
                continue
            base = root if path.startswith("/") else (root / rel).parent
            if (base / path.lstrip("/")).resolve() not in known:
                problems.append(f"{rel}: broken link to {target}")
    return problems


def check_licences(root: Path) -> list[str]:
    needed = ["LICENSE", "LICENSES/GPL-3.0-or-later.txt", "LICENSES/CC-BY-SA-4.0.txt", "NOTICE.md"]
    problems = [f"{rel}: missing or empty" for rel in needed if not read(root, rel).strip()]
    if "-source.tar.gz" not in read(root, "NOTICE.md"):
        problems.append("NOTICE.md: doesn't say where the desktop app's matching source (-source.tar.gz) is")
    return problems


def exists(url: str) -> bool:
    try:
        with urllib.request.urlopen(urllib.request.Request(url, method="HEAD"), timeout=30):
            return True
    except (OSError, ValueError):
        return False


def check_online(root: Path, bundle: dict) -> list[str]:
    urls = [url for url, _ in pinned_desktop(bundle).values() if url]
    repo = first(INSTALLERS["src/rurbot/release.py"], read(root, "src/rurbot/release.py"))
    if repo:
        urls += [f"https://raw.githubusercontent.com/{repo}/stable/install/install.{end}" for end in ("sh", "ps1")]
    return [f"can't be downloaded: {url}" for url in urls if not exists(url)]


def check(root: Path, artifact: Path | None = None, online: bool = False) -> list[str]:
    files = tracked_files(root)
    if not files:
        return [f"{root}: not a git checkout (no tracked files)"]
    problems: list[str] = []
    bundle = toml(root, BUNDLE, problems)
    problems += check_addresses(root) + check_placeholders(root, files) + check_desktop(root, bundle)
    problems += check_unpublished(root)
    problems += check_versions(root) + check_dev_files(root, files) + check_links(root, files) + check_licences(root)
    if artifact:
        problems += check_artifact(bundle, artifact)
    if online:
        problems += check_online(root, bundle)
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("checkout", nargs="?", type=Path, default=ROOT)
    parser.add_argument("--artifact", type=Path)
    parser.add_argument("--online", action="store_true")
    args = parser.parse_args(argv)
    problems = check(args.checkout, args.artifact, args.online)
    for problem in problems:
        print(f"✗ {problem}")
    print(f"not ready to release: {len(problems)} problem(s)" if problems else "✓ ready to release")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
