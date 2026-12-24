# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Nightly maintenance: everything that keeps the memory substrate portable, current and backed up."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from . import datarepo, hermes, proc
from . import state as state_mod
from .memory import ops, server, wiki
from .paths import Paths
from .proc import RurbotError, ok, warn


def run_nightly(paths: Paths, st: dict[str, Any] | None = None, backup: bool = True) -> dict[str, Any]:
    proc.set_log(paths.logs / "nightly.log")
    from . import selfmanage
    guarded_migrate = None
    try:
        selfmanage.migrate_legacy(paths)
    except Exception as exc:  # noqa: BLE001
        guarded_migrate = str(exc)
    st = st or state_mod.load(paths.state_file)
    report: dict[str, Any] = {"started": datetime.now(timezone.utc).isoformat(),
                              "errors": [f"migrate: {guarded_migrate}"] if guarded_migrate else []}

    def guarded(name: str, fn):
        try:
            report[name] = fn()
            return True
        except Exception as exc:  # one failing step must not stop the others
            report["errors"].append(f"{name}: {exc}")
            warn(f"nightly {name} failed: {exc}")
            return False

    hs = None

    def start_memory():
        nonlocal hs
        hs = server.ensure_running(paths, st)
        return "running"
    memory_up = guarded("memory_server", start_memory)
    guarded("log_sessions", lambda: ops.sync_log(paths))
    fresh = None
    problems: list[str] = []
    if memory_up:
        from . import spending
        guarded("spending", lambda: spending.check_memory(paths))
        guarded("wiki", lambda: wiki.sync(paths, st, hs))
        guarded("facts", lambda: ops.export_facts(paths, st, hs))
        guarded("pages", lambda: ops.export_pages(paths, st, hs))

        def snap():
            nonlocal fresh
            fresh = ops.snapshot(paths, st, hs)
            return fresh.name
        if not guarded("snapshot", snap):
            problems.append("tonight's memory snapshot failed")
    else:
        problems.append("the memory server didn't start, so tonight's memory snapshot is missing")

    def policy():
        drift = hermes.drift(paths, st)
        if drift:
            hermes.configure(paths, st, api_key=None, hindsight_key=server.tenant_key(paths))
            warn("security policy drift corrected: " + "; ".join(drift))
        return drift
    guarded("policy_drift", policy)

    def metrics():
        from . import metrics as m
        return m.update(paths, st)
    guarded("metrics", metrics)

    def commit():
        from .selfmanage import _locked
        with _locked(paths):  # never in the middle of a change the assistant is making
            return datarepo.commit_all(paths, f"rurbot: nightly {datetime.now(timezone.utc):%Y-%m-%d}")
    guarded("commit", commit)

    if backup and st["backup"].get("enabled"):
        from . import backup as b
        guarded("backup", lambda: b.run_backup(paths, st, "nightly"))

    report["upgrade"] = _upgrades(paths, st)
    report["finished"] = datetime.now(timezone.utc).isoformat()
    last = paths.home / "logs" / "nightly-last.json"
    last.write_text(json.dumps(report, indent=2, default=str))
    if report["errors"]:
        raise RurbotError("nightly finished with errors: " + "; ".join(report["errors"]))
    ok("nightly maintenance done")
    return report


def _upgrades(paths: Paths, st: dict[str, Any]) -> str:
    """Look for an upgrade and leave a note for the assistant; installing always waits for the user's yes.
    Never fails the nightly run:
    being offline or an unreachable update source just means trying again tomorrow."""
    from . import state as state_mod, upgrade
    try:
        msg = upgrade.check(paths, st, st["rurbot"].get("source") or None)
    except Exception as exc:  # noqa: BLE001
        return f"check skipped: {str(exc)[:200]}"
    if "up to date" in msg:
        st.setdefault("upgrades", {})["pending"] = ""
        state_mod.save(paths.state_file, st)
        return "up to date"
    st.setdefault("upgrades", {})["pending"] = msg
    state_mod.save(paths.state_file, st)
    return "available, waiting for the user"
