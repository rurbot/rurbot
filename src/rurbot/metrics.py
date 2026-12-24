# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Is the assistant actually learning? Monthly metrics computed from the redacted session log (L0).

- correction_rate: share of user messages that correct the assistant (should fall over time)
- repeated_instruction_rate: share of standing instructions the user had to repeat in a later session
  (should fall: the assistant should remember them)
- skill_uses / skills_total / skills_created: is procedural memory being built and reused
- tool_error_rate: share of tool results that report an error"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from .paths import Paths

CORRECTION_RE = re.compile(
    r"^\s*(no[,.!]|nope\b|wrong\b|that'?s (?:wrong|not (?:right|what))|that is (?:wrong|not)|not what i|"
    r"i (?:said|told you|asked)|actually[, ]|stop\b|don'?t\b|do not\b|you forgot|again[,:]?\s+(?:please|i))", re.I)
INSTRUCTION_RE = re.compile(r"^\s*(please\s+)?(always|never|from now on|remember|don'?t|do not|make sure|use|prefer|keep)\b", re.I)
ERROR_RE = re.compile(r"\b(error|traceback|exception|failed|exit code [1-9]|permission denied|not found)\b", re.I)
SKILL_TOOLS = ("skill_view", "skills_list", "skill_run", "skill_manage")


def _norm(text: str) -> str:
    words = re.findall(r"[a-z0-9']+", text.lower())
    return " ".join(words[:14])


def _iter_sessions(paths: Paths, month: str) -> Iterator[tuple[str, list[dict[str, Any]]]]:
    y, m = month.split("-")
    root = paths.log / y / m
    if not root.exists():
        return
    for f in sorted(root.rglob("*.jsonl")):
        rows = [json.loads(x) for x in f.read_text(encoding="utf-8").splitlines() if x.strip()]
        yield f.stem, rows[1:]


def compute(paths: Paths, month: str | None = None) -> dict[str, Any]:
    month = month or datetime.now(timezone.utc).strftime("%Y-%m")
    user_msgs = corrections = tool_results = tool_errors = skill_uses = sessions = 0
    instructions: dict[str, set[str]] = defaultdict(set)
    for sid, rows in _iter_sessions(paths, month):
        sessions += 1
        for r in rows:
            role, content = r.get("role"), r.get("content") or ""
            if role == "user":
                user_msgs += 1
                if CORRECTION_RE.search(content):
                    corrections += 1
                if INSTRUCTION_RE.search(content):
                    instructions[_norm(content)].add(sid)
            elif role == "tool":
                tool_results += 1
                if ERROR_RE.search(content[:600]):
                    tool_errors += 1
            for call in r.get("tool_calls") or []:
                if call.split("(", 1)[0] in SKILL_TOOLS:
                    skill_uses += 1
    repeated = sum(1 for s in instructions.values() if len(s) > 1)
    skills = list(paths.skills.rglob("SKILL.md")) if paths.skills.exists() else []
    created = sum(1 for s in skills if datetime.fromtimestamp(s.stat().st_mtime, timezone.utc).strftime("%Y-%m") == month)

    def rate(a: int, b: int) -> float:
        return round(a / b, 4) if b else 0.0

    return {
        "month": month, "sessions": sessions, "user_messages": user_msgs,
        "correction_rate": rate(corrections, user_msgs),
        "repeated_instruction_rate": rate(repeated, len(instructions)),
        "standing_instructions": len(instructions),
        "skill_uses": skill_uses, "skills_total": len(skills), "skills_touched_this_month": created,
        "tool_error_rate": rate(tool_errors, tool_results),
    }


def update(paths: Paths, st: dict[str, Any] | None = None) -> dict[str, Any]:
    data = compute(paths)
    out = paths.metrics / f"{data['month']}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(data, indent=2) + "\n")
    return data


def history(paths: Paths) -> list[dict[str, Any]]:
    return [json.loads(f.read_text()) for f in sorted(paths.metrics.glob("????-??.json"))]


def format_table(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return "no metrics yet (they appear after the first nightly run with conversations)"
    cols = ("month", "sessions", "correction_rate", "repeated_instruction_rate", "skill_uses", "skills_total",
            "tool_error_rate")
    lines = ["  ".join(c.ljust(14) for c in cols)]
    for r in rows:
        lines.append("  ".join(str(r.get(c, "")).ljust(14) for c in cols))
    return "\n".join(lines)


__all__ = ["compute", "update", "history", "format_table", "Path"]
