# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Projects: one Markdown page each in wiki/projects, created only after the user approved it.

A project's identity is the `id` in its front matter, not its file name or title, so the page can be renamed or
moved within wiki/projects. Conversations about a project are kept in the user's personal memory like any other
(private, file-only projects are a later step)."""
from __future__ import annotations

import re
import secrets
import unicodedata
from datetime import date
from pathlib import Path

from . import datarepo, runner
from .paths import Paths
from .proc import RurbotError

_FRONT = re.compile(r"^---\n(.*?)\n---\n", re.S)
_ID = re.compile(r"^p-[0-9a-f]{8}$")


def folder(paths: Paths) -> Path:
    return datarepo.own(paths, paths.wiki / "projects")


def front_matter(text: str) -> dict[str, str]:
    m = _FRONT.match(text)
    out: dict[str, str] = {}
    if m:
        for line in m.group(1).splitlines():
            if ":" in line and not line.startswith((" ", "\t", "-")):
                k, v = line.split(":", 1)
                out[k.strip()] = v.strip().strip('"\'')
    return out


def _field(text: str, label: str) -> str:
    m = re.search(rf"^{label}:[ \t]*(.*)$", text, re.M)
    return m.group(1).strip() if m else ""


def all_projects(paths: Paths) -> list[dict[str, str]]:
    """Every page in wiki/projects with `type: Project` and an id, sorted by title."""
    root = folder(paths)
    real = paths.data.resolve()
    out = []
    for f in sorted(root.rglob("*.md")) if root.is_dir() else []:
        if any(p.startswith(".") for p in f.relative_to(root).parts) or f.name == "README.md" \
                or not f.resolve().is_relative_to(real):
            continue
        try:
            text = f.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        fm = front_matter(text)
        if fm.get("type", "").lower() != "project" or not _ID.match(fm.get("id", "")):
            continue
        out.append({"id": fm["id"], "title": fm.get("title") or f.stem, "status": fm.get("status") or "active",
                    "next": _field(text, "Next action"), "page": f.relative_to(paths.data).as_posix()})
    return sorted(out, key=lambda p: p["title"].lower())


def find(paths: Paths, ref: str) -> dict[str, str] | None:
    ref = ref.strip()
    for p in all_projects(paths):
        if p["id"] == ref or p["title"].casefold() == ref.casefold():
            return p
    return None


def slug(title: str) -> str:
    s = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode()
    s = re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:60].strip("-")
    return s or "project"


def page_text(pid: str, title: str, objective: str, next_action: str, links: list[str], today: str) -> str:
    link_lines = "\n".join(f"- {x}" for x in links) or "- (none yet)"
    return (f"---\ntype: Project\nid: {pid}\ntitle: {title}\nstatus: active\ncreated: {today}\n---\n"
            f"# {title}\n\n"
            f"Objective: {objective}\n"
            f"Next action: {next_action}\n\n"
            "## Decisions\n\n- (none yet)\n\n"
            f"## Links\n\n{link_lines}\n")


def new_page(paths: Paths, title: str, objective: str = "", next_action: str = "",
             links: list[str] | None = None) -> tuple[str, Path]:
    """Validate and pick the id and file for a new project. Writes nothing."""
    title = " ".join(title.split())
    if not title:
        raise RurbotError("the project needs a name")
    if "\n" in objective + next_action or any("\n" in x for x in links or []):
        raise RurbotError("keep the objective, next action and links to one line each")
    same = find(paths, title)
    if same:
        raise RurbotError(f"there is already a project called {same['title']!r} ({same['id']}, {same['page']})")
    taken = {p["id"] for p in all_projects(paths)}
    pid = next(i for i in (f"p-{secrets.token_hex(4)}" for _ in range(100)) if i not in taken)
    base = slug(title)
    f = folder(paths) / f"{base}.md"
    n = 2
    while f.exists():
        f = folder(paths) / f"{base}-{n}.md"
        n += 1
    return pid, f


def create(paths: Paths, title: str, objective: str = "", next_action: str = "",
           links: list[str] | None = None) -> dict[str, str]:
    pid, f = new_page(paths, title, objective, next_action, links)
    title = " ".join(title.split())
    f.parent.mkdir(parents=True, exist_ok=True)
    with runner.writing(f), f.open("x", encoding="utf-8") as out:
        out.write(page_text(pid, title, objective.strip(), next_action.strip(), list(links or []),
                            date.today().isoformat()))
    return {"id": pid, "title": title, "page": f.relative_to(paths.data).as_posix()}
