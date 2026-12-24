# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""`rurbot uninstall`: remove rurbot's programs and services; keep the user's memory unless told otherwise."""

from __future__ import annotations

import shutil
from pathlib import Path

from . import schedule
from . import state as state_mod
from .paths import Paths
from .proc import ok, say, warn
from .service import ServiceManager


SERVICES = ("memory", "voice", "model-gateway", "gateway")


def stop_leftover_processes(paths: Paths) -> int:
    """Stop programs still running from rurbot's folders: Hermes starts helpers of its own (a gateway that
    exits only after a while), and the desktop app may be open. Left running they would write new files
    (session history) into the folders being removed."""
    import os
    import signal
    import subprocess
    import time
    roots = [str(paths.hermes_home), str(paths.home / "desktop"), str(paths.hindsight), str(paths.packs)]
    cp = subprocess.run(["ps", "-axww", "-o", "pid=,command="], capture_output=True, text=True)
    pids = []
    for line in cp.stdout.splitlines():
        pid_s, _, cmd = line.strip().partition(" ")
        if pid_s.isdigit() and int(pid_s) != os.getpid() and any(r + "/" in cmd for r in roots):
            pids.append(int(pid_s))
    for sig in (signal.SIGTERM, signal.SIGKILL):
        for pid in pids:
            try:
                os.kill(pid, sig)
            except (ProcessLookupError, PermissionError):
                pass
        deadline = time.monotonic() + 10
        while sig == signal.SIGTERM and time.monotonic() < deadline and any(_alive(p) for p in pids):
            time.sleep(0.3)
    return len(pids)


def _alive(pid: int) -> bool:
    import os
    try:
        os.kill(pid, 0)
    except (ProcessLookupError, PermissionError):
        return False
    try:  # a finished child that nobody waited for still answers kill(0)
        return Path(f"/proc/{pid}/stat").read_text().split(") ", 1)[1][0] != "Z"
    except (OSError, IndexError):
        return True


def run(paths: Paths, keep_data: bool = True) -> int:
    st = state_mod.load(paths.state_file)
    what = "programs and services (your memory is kept)" if keep_data else "EVERYTHING, including your memory"
    ans = input(f"This removes rurbot's {what} from {paths.home}.\nType 'uninstall' to continue: ").strip()
    if ans != "uninstall":
        say("cancelled")
        return 0
    from . import backup
    backups = st.get("backup", {}).get("repo") if st.get("backup", {}).get("enabled") else ""
    if not keep_data and backups and not st["backup"].get("key_saved") and backup.password_file(paths).exists():
        backup._write_recovery(paths, st)  # the key is about to be removed and nobody confirmed having it
    exported = False
    final_snapshot = None
    if keep_data and paths.state_file.exists():
        try:
            from .memory import ops, server
            hs = server.client(paths, st, timeout=30)
            if hs.health():
                ops.export_facts(paths, st, hs)
                ops.export_pages(paths, st, hs)
                final_snapshot = ops.snapshot(paths, st, hs).name
                ok(f"final memory snapshot: {final_snapshot}")
                from . import datarepo
                datarepo.commit_all(paths, "rurbot: final export before uninstall")
                exported = True
        except Exception as exc:  # never block uninstall
            warn(f"final export skipped: {exc}")
    mgr = ServiceManager(paths)
    for name in SERVICES:
        mgr.uninstall(name)
    schedule.remove(paths)
    stop_leftover_processes(paths)
    from . import desktop
    desktop.remove(paths)
    desktop.remove_legacy_apparmor()
    if keep_data:
        from .restore import keep_chats
        keep_chats(paths, final_snapshot)  # Hermes' chat history stays with the user's data
        # These sign-ins and runtimes are about to be removed. Don't skip setup on reinstall.
        st["model"] = state_mod.DEFAULTS["model"].copy()
        st["memory"].update(llm_provider="none", llm_model="", llm_base_url="")
        st["spending"].update(unlimited_for="", memory_route="", memory_paused="")
        st["packs"] = {"installed": []}
        st.pop("model_gateway", None)
        state_mod.save(paths.state_file, st)
        say("After reinstalling, choose your AI service and sign in again. Optional packs need reinstalling too.")
    kept = None
    if keep_data and not exported and paths.hs_pgdata.exists():
        # the memory server wasn't answering, so the newest memories may be only in its database: keep it
        from datetime import datetime, timezone
        kept = paths.home / f"memory-database-kept-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}"
        paths.hs_pgdata.rename(kept)
    doomed = [paths.hermes_home, paths.hindsight, paths.bin, paths.packs, paths.home / "cache", paths.run,
              paths.home / "skills-bundled", paths.home / "skills-packs"]
    if not keep_data:
        from .memory.server import pg0_instance
        doomed += [paths.data, paths.snapshots, paths.secrets, paths.rollback, paths.state_file, paths.logs,
                   paths.home / "kept", paths.home / "assistant",  # the assistant's own locked home and scratch
                   paths.home / "state", paths.home / "rurbot.lock",
                   Path.home() / ".pg0" / "instances" / pg0_instance(paths), paths.home / "restore",
                   *paths.home.glob("before-restore-*"), *paths.home.glob("memory-database-kept-*")]
    for d in doomed:
        if d.is_dir():
            shutil.rmtree(d, ignore_errors=True)
        elif d.exists():
            d.unlink()
    icon = Path.home() / ".local" / "share" / "icons" / "hicolor" / "256x256" / "apps" / "rurbot.png"
    icon.unlink(missing_ok=True)
    if not keep_data and paths.home.exists() and not any(paths.home.iterdir()):
        paths.home.rmdir()
    if not keep_data:
        from .access import workspace
        files = workspace(st)  # what the assistant made for the user is theirs: only an empty folder goes
        if files.is_dir() and not any(files.iterdir()):
            files.rmdir()
        elif files.is_dir():
            say(f"Files the assistant made for you are still in {files}; delete that folder if you don't need them.")
    if kept:
        say(f"The memory server wasn't answering, so its database was kept at {kept}. "
            "Reinstalling puts it back. Delete it if you don't need it.")
    if not keep_data and backups:
        say(f"Your encrypted backups at {backups} were not touched; they open only with your recovery key.")
    if not keep_data and backup.recovery_file().exists():
        say(f"The recovery key was not deleted. It is in {backup.recovery_file()} and is the only way to open "
            "your backups: save it somewhere else, then delete that file.")
    say("rurbot removed." + (f" Your memory is still in {paths.data} and {paths.snapshots}, your chats in "
                             f"{paths.home / 'kept'}; reinstalling reconnects them." if keep_data else ""))
    say("To remove the command itself: uv tool uninstall rurbot")
    return 0
