# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""The data repo (~/.rurbot/data): canonical, portable memory as plain files in git."""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
import sys
from importlib import resources
from pathlib import Path

from .files import delete_folder, replace_file
from .paths import Paths
from .proc import RurbotError, run

GITIGNORE = """# never commit secrets or engine internals
*.env
.env*
*.key
*.pem
*.zip
*.tmp
.sync-state/
"""

PRE_COMMIT = """#!/bin/sh
# rurbot: block commits that contain secrets (gitleaks), as a final net behind redaction.
GITLEAKS="{gitleaks}"
if [ -x "$GITLEAKS" ]; then
  "$GITLEAKS" git --pre-commit --staged --redact --no-banner --log-level error . || {{
    echo "rurbot: gitleaks found a possible secret in staged files; commit blocked." >&2
    exit 1
  }}
fi
exit 0
"""

SKELETON_DIRS = ("wiki/me", "wiki/people", "wiki/projects", "wiki/concepts", "wiki/sources", "wiki/synthesis",
                 "log", "facts", "pages", "profile", "skills", "proposals/components", "proposals/skills",
                 "reviews", "metrics")


def own(paths: Paths, f: Path) -> Path:
    """The same path, if it really is in the memory folder. The assistant writes there too, and rurbot must not be
    led to another file by a link."""
    if not f.resolve().is_relative_to(paths.data.resolve()):
        raise RurbotError(f"{f} is a link to somewhere else ({f.resolve()}); rurbot doesn't follow it. Remove the link")
    return f


def _cmd(paths: Paths) -> tuple[list[str], dict[str, str]]:
    from . import access
    return access.box().git(paths.home)


def _git(paths: Paths, *args: str, check: bool = True, capture: bool = True):
    base, env = _cmd(paths)
    return run([*base, *args], check=check, capture=capture, env=env)


def _git_raw(paths: Paths, *args: str, **kw) -> subprocess.CompletedProcess:
    base, env = _cmd(paths)
    return subprocess.run([*base, *args], capture_output=True, env={**os.environ, **env}, **kw)


def _no_nested(paths: Paths) -> None:
    from . import access
    where = access.box().nested_git(paths.home)
    if where:
        raise RurbotError(f"{where} is a git repository of its own, so its pages can't be versioned with your memory. "
                          f"Move it to another folder, or delete the .git in it")


def is_repo(paths: Paths) -> bool:
    return (paths.data / ".git").is_dir()


def _copy_skeleton(dest: Path) -> None:
    root = resources.files("rurbot") / "data" / "wiki-skeleton"
    for item in _walk(root):
        rel = item[0]
        target = dest / rel
        if target.exists():
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(item[1], encoding="utf-8")


def _walk(root, prefix: str = ""):
    for entry in root.iterdir():
        rel = f"{prefix}{entry.name}"
        if entry.is_dir():
            yield from _walk(entry, rel + "/")
        else:
            yield rel, entry.read_text(encoding="utf-8")


def install_hook(paths: Paths) -> None:
    hook = paths.data / ".git" / "hooks" / "pre-commit"
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text(PRE_COMMIT.format(gitleaks=paths.tool("gitleaks").as_posix()), newline="\n")
    hook.chmod(0o755)


def init(paths: Paths, name: str = "", aliases: list[str] | None = None) -> None:
    paths.data.mkdir(parents=True, exist_ok=True)
    fresh = not is_repo(paths)
    if fresh:
        run(["git", "init", "-q", "-b", "main", str(paths.data)], capture=True)
    _git(paths, "config", "user.name", "rurbot")
    _git(paths, "config", "user.email", "rurbot@localhost")
    _git(paths, "config", "commit.gpgsign", "false")
    _git(paths, "config", "core.autocrlf", "false")
    keep_preimages(paths)
    for d in SKELETON_DIRS:
        (paths.data / d).mkdir(parents=True, exist_ok=True)
        keep = paths.data / d / ".gitkeep"
        if not any((paths.data / d).iterdir()):
            keep.write_text("")
    gi = paths.data / ".gitignore"
    if not gi.exists():
        gi.write_text(GITIGNORE)
    _copy_skeleton(paths.data)
    if name:
        seed_identity(paths, name, aliases or [])
    install_hook(paths)
    if fresh:
        commit_all(paths, "rurbot: initialise memory repository")


NAMES_BEGIN = "<!-- rurbot:names (rurbot keeps this part up to date when your name changes) -->"
NAMES_END = "<!-- /rurbot:names -->"
_FOOTER = ("Edit this page to correct anything; it is the user's own canon and overrides what the assistant inferred.\n")
# what older rurbot versions wrote (everything from the heading to the last generated list line)
_LEGACY_NAMES = re.compile(r'^# [^\n]*\n\nThe user of this assistant is \*\*[^\n]*\n\n(?:- [^\n]*\n)*?'
                           r'- "the user", "me", "I" \(when the user is speaking\)\n', re.M)
_FRONTMATTER = re.compile(r"\A---\n.*?\n---\n", re.S)


def names_block(name: str, aliases: list[str]) -> str:
    alias_lines = "\n".join(f"- {a}" for a in aliases) or "- (none yet)"
    return (f"{NAMES_BEGIN}\n# {name}\n\n"
            f"The user of this assistant is **{name}**. All of these names refer to the same person, the user:\n\n"
            f"- {name}\n{alias_lines}\n- \"the user\", \"me\", \"I\" (when the user is speaking)\n{NAMES_END}\n")


def seed_identity(paths: Paths, name: str, aliases: list[str]) -> Path:
    page = own(paths, paths.wiki / "me" / "identity.md")
    if page.exists():  # the user's page: only `update_identity` touches it, and only the names part
        return page
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text("---\ntype: identity\nauthority: user\n---\n" + names_block(name, aliases) + "\n" + _FOOTER,
                    encoding="utf-8")
    return page


def update_identity(paths: Paths, name: str, aliases: list[str]) -> Path:
    """Change only the names part of the identity page; the user's own text and front matter stay as they are."""
    page = own(paths, paths.wiki / "me" / "identity.md")
    if not page.exists():
        return seed_identity(paths, name, aliases)
    text = page.read_text(encoding="utf-8")
    block = names_block(name, aliases)
    if NAMES_BEGIN in text and NAMES_END in text:
        pre, rest = text.split(NAMES_BEGIN, 1)
        post = rest.split(NAMES_END, 1)[1]
        new = pre + block.rstrip("\n") + post
    elif _LEGACY_NAMES.search(text):
        new = _LEGACY_NAMES.sub(lambda _m: block, text, count=1)
    else:  # a page the user wrote themselves: add the names, change nothing of theirs
        m = _FRONTMATTER.match(text)
        cut = m.end() if m else 0
        new = text[:cut] + block + "\n" + text[cut:]
    if new != text:
        page.write_text(new, encoding="utf-8")
    return page


def keep_preimages(paths: Paths) -> None:
    """Undo keeps earlier versions of files as plain git objects (also of edits that were never committed);
    git must not prune them as unreachable."""
    _git(paths, "config", "gc.pruneExpire", "never")


def commit_all(paths: Paths, message: str) -> bool:
    """Version everything (nightly, review, install). A single change commits only its own files
    (`commit_paths`)."""
    _no_nested(paths)
    _git(paths, "add", "-A")
    if _git(paths, "diff", "--cached", "--quiet", check=False).returncode == 0:
        return False
    cp = _git(paths, "commit", "-q", "-m", message, check=False)
    if cp.returncode != 0:
        raise RurbotError(f"data repo commit refused: {(cp.stderr or cp.stdout)[-800:]}")
    return True


def commit_paths(paths: Paths, message: str, files: list[str]) -> bool:
    """Commit exactly these paths (relative to the repo). Other staged, unstaged and untracked work stays as it was."""
    files = sorted(set(files))
    if files:
        _no_nested(paths)
        known = set(_git(paths, "ls-files", "-z", "--", *files).stdout.split("\0"))
        files = [f for f in files if (paths.data / f).exists() or f in known
                 or any(k.startswith(f.rstrip("/") + "/") for k in known)]
    if not files:
        return False
    _git(paths, "add", "-A", "--", *files)
    if _git(paths, "diff", "--cached", "--quiet", "--", *files, check=False).returncode == 0:
        return False
    cp = _git(paths, "commit", "-q", "--only", "-m", message, "--", *files, check=False)
    if cp.returncode != 0:
        raise RurbotError(f"data repo commit refused: {(cp.stderr or cp.stdout)[-800:]}")
    return True


def blob_id(data: bytes) -> str:
    """git's object id for these bytes (what `git hash-object` prints)."""
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def fingerprint(paths: Paths) -> dict[str, str]:
    """Every file git would version (tracked or untracked, not ignored) -> its blob id."""
    cp = _git_raw(paths, "ls-files", "-z", "-co", "--exclude-standard", check=True)
    out: dict[str, str] = {}
    for rel in {x.decode("utf-8", "surrogateescape") for x in cp.stdout.split(b"\0") if x}:
        f = paths.data / rel
        if f.is_file() and not f.is_symlink():
            out[rel] = blob_id(f.read_bytes())
    return out


def store(paths: Paths, rels: list[str]) -> None:
    """Write these files' current contents into git's object store (so an undo can bring them back)."""
    rels = [r for r in rels if (paths.data / r).is_file()]
    if rels:
        _git_raw(paths, "hash-object", "-w", "--no-filters", "--stdin-paths", input="\n".join(rels) + "\n", text=True,
                 check=True)


def store_missing(paths: Paths, fp: dict[str, str]) -> None:
    """Store the files whose current version git doesn't hold yet (edits not committed, new files)."""
    if not fp:
        return
    cp = _git_raw(paths, "cat-file", "--batch-check", input="\n".join(fp.values()) + "\n", text=True, check=True)
    missing = {line.split()[0] for line in cp.stdout.splitlines() if line.endswith(" missing")}
    store(paths, [r for r, b in fp.items() if b in missing])


def current_blob(paths: Paths, rel: str) -> str | None:
    f = paths.data / rel
    return blob_id(f.read_bytes()) if f.is_file() else None


def has_blob(paths: Paths, blob: str) -> bool:
    return _git_raw(paths, "cat-file", "-e", blob).returncode == 0


def put_file(paths: Paths, rel: str, blob: str | None) -> None:
    """Make one file hold a stored version (None: the file didn't exist)."""
    f = own(paths, paths.data / rel)
    if blob is None:
        if f.exists():
            f.unlink()
        d = f.parent
        while d != paths.data and d.is_dir() and not any(d.iterdir()):
            d.rmdir()
            d = d.parent
        return
    data = _git_raw(paths, "cat-file", "blob", blob, check=True).stdout
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_name(f".{f.name}.rurbot-tmp")
    tmp.write_bytes(data)
    replace_file(tmp, f)


def is_clean(paths: Paths) -> bool:
    return _git(paths, "status", "--porcelain").stdout.strip() == ""


def head(paths: Paths) -> str:
    return _git(paths, "rev-parse", "--verify", "-q", "HEAD", check=False).stdout.strip()


def _objects(paths: Paths):
    """Every object in the repository (reachable or not): yields (type, bytes)."""
    cp = _git_raw(paths, "cat-file", "--batch-all-objects", "--batch")
    buf, i = cp.stdout, 0
    while i < len(buf):
        nl = buf.index(b"\n", i)
        parts = buf[i:nl].split()
        if len(parts) < 3:
            break
        size = int(parts[2])
        yield parts[1].decode(), buf[nl + 1:nl + 1 + size]
        i = nl + 1 + size + 1


def history_contains(paths: Paths, term: str) -> bool:
    """The term in any file version, commit message or file name the repository still holds
    (in any capitalisation, also outside ASCII)."""
    low = term.lower()
    for _kind, data in _objects(paths):
        try:
            if low in data.decode("utf-8").lower():
                return True
        except UnicodeDecodeError:
            if term.encode() in data or low.encode() in data:
                return True
    return False


# git-filter-repo callbacks: the terms come from the environment, never from a command line or a log
_LOAD = ("import os, json, re\n"
         "pats = [re.compile(re.escape(t), re.I) for t in json.loads(os.environ['RURBOT_FORGET_TERMS'])]\n")
_BLOB_CB = _LOAD + ("try:\n    s = blob.data.decode('utf-8')\nexcept UnicodeDecodeError:\n    return\n"
                    "n = s\nfor p in pats:\n    n = p.sub(REPL, n)\nif n != s:\n    blob.data = n.encode('utf-8')\n")
_TEXT_CB = _LOAD + ("try:\n    s = {var}.decode('utf-8')\nexcept UnicodeDecodeError:\n    return {var}\n"
                    "for p in pats:\n    s = p.sub(REPL, s)\nreturn s.encode('utf-8')\n")


def scrub_history(paths: Paths, terms: list[str], replacement: str = "[FORGOTTEN]") -> None:
    """Rewrite every commit so the terms never existed (file contents, commit messages and file names),
    then drop the old objects."""
    import json
    if not is_repo(paths) or not terms:
        return
    repl = f"REPL = {replacement!r}\n"
    env = {"RURBOT_FORGET_TERMS": json.dumps(terms, ensure_ascii=False)}
    run([sys.executable, "-m", "git_filter_repo", "--force", "--quiet",
         "--blob-callback", repl + _BLOB_CB,
         "--message-callback", repl + _TEXT_CB.format(var="message"),
         "--filename-callback", repl.replace("[FORGOTTEN]", "FORGOTTEN") + _TEXT_CB.format(var="filename")],
        capture=True, cwd=paths.data, env=env)
    _git(paths, "reflog", "expire", "--expire=now", "--all")
    _git(paths, "gc", "--prune=now", "-q")
    install_hook(paths)


def remove(paths: Paths) -> None:
    if paths.data.exists():
        delete_folder(paths.data)


def ignored_files(paths: Paths, folder: str) -> list[str]:
    """Files under a folder of the memory repository that git ignores, so no version of them exists."""
    if not is_repo(paths):
        return []
    cp = _git(paths, "ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--", folder, check=False)
    return [f for f in (cp.stdout or "").split("\0") if f and not (paths.data / f).is_symlink()]
