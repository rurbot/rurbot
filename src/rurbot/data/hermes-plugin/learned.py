# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Skills the assistant wrote. Hermes holds them back until the user agrees (its setting skills.write_approval), in one file
for each step: a skill first, then the files that belong to it. Read here for rurbot and for its plugin in Hermes."""
from __future__ import annotations

import json
import re
from pathlib import Path

IDS = re.compile(r"[0-9a-f]{8}(,[0-9a-f]{8})*")
WHAT = {"create": "a new skill", "edit": "written anew", "patch": "changed", "write_file": "a file for it",
        "remove_file": "delete a file of it", "delete": "delete this skill"}


def waiting(hermes_home: Path) -> list[dict]:
    """Hermes' records, oldest first."""
    out = []
    for f in (hermes_home / "pending" / "skills").glob("*.json"):
        try:
            rec = json.loads(f.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        if isinstance(rec, dict) and rec.get("id") == f.stem and IDS.fullmatch(f.stem) and isinstance(rec.get("payload"), dict):
            out.append(rec)
    return sorted(out, key=lambda r: r.get("created_at") or 0)


def find(hermes_home: Path, wanted: str) -> list[dict]:
    """The records with these ids (joined by commas). [] unless every one of them is waiting."""
    want = set(wanted.split(","))
    got = [r for r in waiting(hermes_home) if r["id"] in want]
    return got if len(got) == len(want) else []


def steps(rec: dict) -> list[dict]:
    payload = rec["payload"]
    ops = payload.get("operations") or [payload]
    return [{**op, "name": str(op.get("name") or payload.get("name") or "?")} for op in ops if isinstance(op, dict)]


def by_name(recs: list[dict]) -> dict[str, list[dict]]:
    """The records that belong together, under the name of their skill."""
    skills: dict[str, list[dict]] = {}
    for rec in recs:
        skills.setdefault((steps(rec) or [{"name": "?"}])[0]["name"], []).append(rec)
    return skills


def ids(recs: list[dict]) -> str:
    return ",".join(r["id"] for r in recs)


def lines(recs: list[dict]) -> list[str]:
    """One line for each skill: its ids, its name and what it is for."""
    out = []
    for name, group in by_name(recs).items():
        done = [s for rec in group for s in steps(rec)]
        about = next((m[1].strip().strip("\"'") for s in done
                      if (m := re.search(r"^description:\s*(.+)$", str(s.get("content") or ""), re.M))), "")
        about = about or ", ".join(dict.fromkeys(WHAT.get(str(s.get("action")), "changed") for s in done))
        out.append(f"- {ids(group)}: {name}: {about[:200]}")
    return out


def text(recs: list[dict], limit: int = 1800) -> str:
    """What the user agrees to, for the approval prompt."""
    out = []
    for step in (s for rec in recs for s in steps(rec)):
        where = f" ({step['file_path']})" if step.get("file_path") else ""
        out.append(f"{step['name']}: {WHAT.get(str(step.get('action')), 'changed')}{where}")
        out += [str(step[k]) for k in ("content", "file_content") if step.get(k)]
        if step.get("old_string") or step.get("new_string"):
            out.append(f"old: {step.get('old_string') or ''}\nnew: {step.get('new_string') or ''}")
    full = "\n".join(out)
    rest = len(full) - limit
    return full if rest <= 0 else f"{full[:limit]}\n... ({rest} more characters are not shown here; the assistant can show you all of it)"
