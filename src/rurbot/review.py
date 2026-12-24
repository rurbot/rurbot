# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Monthly review: 'what I learned about you'. The user corrects the wiki; corrections outrank inference."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from . import datarepo, metrics, redact
from .memory import server, wiki
from .paths import Paths


def make(paths: Paths, st: dict[str, Any]) -> Path:
    hs = server.ensure_running(paths, st)
    bank = st["memory"]["bank"]
    month = datetime.now(timezone.utc).strftime("%Y-%m")
    since = (datetime.now(timezone.utc) - timedelta(days=31)).isoformat()
    models = {m["id"]: m for m in hs.mental_models(bank)}
    corrections = [m for m in hs.iter_memories(bank, tags="kind:correction")
                   if (m.get("mentioned_at") or m.get("date") or "") >= since[:10]]
    data = metrics.update(paths, st)
    hist = metrics.history(paths)
    out = [f"# What I learned about you — {month}", "",
           "Read this, then correct anything wrong or missing by editing the pages in `wiki/me/` "
           "(or tell me in chat and ask me to update the wiki). Run `rurbot review apply` afterwards; "
           "your wiki always outranks what I inferred.", ""]
    for mm_id, title in (("user-profile", "About you"), ("active-projects", "Your active projects"),
                         ("environment", "Your environment"), ("procedures", "How I do your recurring tasks")):
        content = (models.get(mm_id, {}).get("content") or "").strip()
        out += [f"## {title}", "", redact.redact(content) or "_nothing learned yet_", ""]
    out += ["## Corrections you made this month", ""]
    out += [f"- {redact.redact(m.get('text', ''))[:300]}" for m in corrections[:40]] or ["_none_"]
    out += ["", "## Am I learning?", "",
            f"- corrections per message: {data['correction_rate']:.1%} (lower is better)",
            f"- standing instructions you had to repeat: {data['repeated_instruction_rate']:.1%} (lower is better)",
            f"- skills: {data['skills_total']} total, used {data['skill_uses']} times this month",
            f"- tool error rate: {data['tool_error_rate']:.1%}", ""]
    if len(hist) > 1:
        prev = hist[-2]
        out.append(f"Last month: corrections {prev['correction_rate']:.1%}, repeats {prev['repeated_instruction_rate']:.1%}.")
    dest = paths.reviews / f"{month}.md"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text("\n".join(out).rstrip() + "\n", encoding="utf-8")
    datarepo.commit_all(paths, f"review: {month}")
    return dest


def apply(paths: Paths, st: dict[str, Any]) -> str:
    hs = server.ensure_running(paths, st)
    res = wiki.sync(paths, st, hs)
    for mm in ("user-profile", "active-projects"):
        hs.refresh_mental_model(st["memory"]["bank"], mm)
    datarepo.commit_all(paths, "review: apply wiki corrections")
    waiting = f", {res['pending']} still waiting for memory" if res["pending"] else ""
    return f"wiki sent to memory ({res['updated']} pages updated{waiting}); profile pages are refreshing"
