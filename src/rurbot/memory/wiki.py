# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""L2a: the user's wiki (Markdown in git) indexed into memory as authoritative documents."""

from __future__ import annotations

import hashlib
import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .. import redact
from ..hindsight import Hindsight
from ..paths import Paths

CONTEXT = "the user's own wiki page (authoritative canon; overrides anything inferred from conversation)"


RESEND_AFTER = 6 * 3600  # a page memory still hasn't got is sent again after this many seconds


def _index_file(paths: Paths) -> Path:
    return paths.data / ".sync-state" / "wiki-index.json"


def pages(paths: Paths) -> dict[str, Path]:
    """The wiki's pages. Hidden folders are judged inside the wiki only (the home folder itself is ~/.rurbot)."""
    out = {}
    if not paths.wiki.is_dir():
        return out
    root = paths.wiki.resolve()
    if not root.is_relative_to(paths.data.resolve()):
        return out
    for f in sorted(paths.wiki.rglob("*.md")):
        rel = f.relative_to(paths.wiki)
        if rel.as_posix() == "README.md" or any(part.startswith(".") for part in rel.parts):
            continue
        if not f.resolve().is_relative_to(root):  # a link: what it points to is not a page of the wiki
            continue
        out[rel.as_posix()] = f
    return out


def _text(f: Path) -> str | None:
    """A page's text, or None when it can't be read (not UTF-8, no permission, a broken link)."""
    try:
        return f.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def unreadable(paths: Paths) -> list[str]:
    return [rel for rel, f in pages(paths).items() if _text(f) is None]


def _load_index(paths: Paths, gen: str) -> dict[str, dict[str, Any]]:
    f = _index_file(paths)
    try:
        raw = json.loads(f.read_text()) if f.exists() else {}
    except ValueError:
        raw = {}
    if raw.get("generation") != gen:  # older format, or memory was rebuilt into another bank: check everything
        return {}
    return raw.get("pages", {})


def _held(hs: Hindsight, bank: str) -> set[str]:
    return {str(d.get("id") or d.get("document_id") or "") for d in hs.iter_documents(bank)}


def sync(paths: Paths, st: dict[str, Any], hs: Hindsight) -> dict[str, Any]:
    """Send changed wiki pages to memory. A page counts as indexed only once memory holds it; until then it stays
    pending and is sent again later. A scan that finds no pages never deletes anything."""
    from .. import state as state_mod
    bank = st["memory"]["bank"]
    gen = state_mod.bank_generation_id(st)
    idx = _load_index(paths, gen)
    current = pages(paths)
    now = time.time()
    errors: list[str] = []
    try:
        held = _held(hs, bank)
    except Exception as exc:  # noqa: BLE001
        held, errors = set(), [f"couldn't list memory's documents: {exc}"]
    send = []
    bad: list[str] = []  # left as they are in memory; named to the user
    for rel, f in current.items():
        text = _text(f)
        if text is None:
            bad.append(rel)
            continue
        digest = hashlib.sha256(text.encode()).hexdigest()
        doc = f"wiki:{rel}"
        e = idx.get(rel, {})
        if e.get("digest") == digest:
            if doc in held or (errors and e.get("state") == "indexed"):
                idx[rel] = {"digest": digest, "state": "indexed"}
                continue
            if now - float(e.get("sent", 0)) < RESEND_AFTER and not errors:
                continue  # sent recently, memory may still be processing it
        kind = rel.split("/", 1)[0]
        send.append((rel, digest, {
            "content": redact.redact(text), "document_id": doc, "update_mode": "replace", "context": CONTEXT,
            "timestamp": datetime.fromtimestamp(f.stat().st_mtime, timezone.utc).isoformat(),
            "tags": ["source:wiki", f"wiki:{kind}"],
        }))
    for i in range(0, len(send), 10):
        batch = send[i:i + 10]
        try:
            hs.retain(bank, [b[2] for b in batch], async_=True)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"sending {len(batch)} pages failed: {exc}")
            for rel, digest, _ in batch:
                idx[rel] = {"digest": digest, "state": "pending", "sent": 0}
            continue
        for rel, digest, _ in batch:
            idx[rel] = {"digest": digest, "state": "pending", "sent": now}
    if send and not errors:
        try:
            held = _held(hs, bank)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"couldn't check what memory holds: {exc}")
    for rel, digest, _ in send:
        if f"wiki:{rel}" in held and idx[rel]["state"] == "pending" and idx[rel]["sent"]:
            idx[rel] = {"digest": digest, "state": "indexed"}
    removed: list[str] = []
    gone = [rel for rel in idx if rel not in current]
    if gone and current:  # an empty scan (missing or unreadable folder) is not a request to delete everything
        gone = [rel for rel in gone if not (paths.wiki / rel).exists()]
        try:
            hs.delete_documents(bank, [f"wiki:{rel}" for rel in gone])
            removed = gone
        except Exception as exc:  # noqa: BLE001
            errors.append(f"removing deleted pages failed: {exc}")
    for rel in removed:
        idx.pop(rel, None)
    idx_f = _index_file(paths)
    idx_f.parent.mkdir(parents=True, exist_ok=True)
    idx_f.write_text(json.dumps({"generation": gen, "pages": idx}, indent=0, sort_keys=True))
    pending = sum(1 for e in idx.values() if e.get("state") != "indexed")
    errors += [f"the wiki page {rel} can't be read as UTF-8 text; it was skipped" for rel in bad]
    return {"updated": len(send), "indexed": len(idx) - pending, "pending": pending, "removed": len(removed),
            "errors": errors}
