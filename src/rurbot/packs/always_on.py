# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Always-on pack: keep Hermes' gateway running so scheduled tasks and messaging channels work while you
are not chatting. Messaging apps (Telegram, Signal, ...) are connected afterwards with `rurbot hermes gateway setup`."""

from __future__ import annotations

import subprocess
from pathlib import Path

from .. import hermes
from ..service import ServiceManager, ServiceSpec

NAME = "always-on"
SUMMARY = "background agent: scheduled tasks and messaging channels keep working"
SIZE = "0"
PLATFORMS = {"linux", "darwin", "windows"}
REQUIRES: list[str] = []
SERVICE = "gateway"
WAIT = 8


def _write_env(paths) -> Path:
    """The service's own copy of the keys (systemd units must not hold secrets): current keys, private."""
    from .. import runner
    env_file = paths.secrets / "gateway.env"
    runner.write_env_file(env_file, {k: v for k, v in hermes.env(paths).items()})
    return env_file


def install(paths, st) -> None:
    from .. import desktop, restore
    if not (desktop._running(paths) or restore.inside_background(paths)):
        restore._stop_background(paths)  # Hermes runs one per computer: ours would end at once beside the app's
    env_file = _write_env(paths)
    spec = ServiceSpec(name=SERVICE, command=[str(paths.hermes_bin), "gateway", "run"], env_file=env_file,
                       log_file=paths.logs / "gateway.log", workdir=paths.home, description="Hermes gateway")
    mgr = ServiceManager(paths)
    mgr.install(spec, start=True)
    if mgr.backend == "systemd" and _enable_linger():
        st.setdefault("always_on", {})["linger_by_rurbot"] = True  # so removing the pack turns it off again


def refresh(paths, st) -> None:
    """The AI service or its key changed: the background service gets the new keys and restarts."""
    _write_env(paths)
    ServiceManager(paths).start(SERVICE)


def _linger(verb: str) -> subprocess.CompletedProcess:
    import getpass
    return subprocess.run(["loginctl", verb, getpass.getuser()], capture_output=True, text=True)


def _enable_linger() -> bool:
    """systemd stops user services at logout unless the user 'lingers'; always-on needs that.
    True when rurbot turned it on (it was off before)."""
    import getpass
    from ..proc import ok, warn
    user = getpass.getuser()
    cp = subprocess.run(["loginctl", "show-user", user, "--property=Linger"], capture_output=True, text=True)
    if "Linger=yes" in cp.stdout:
        return False
    if _linger("enable-linger").returncode == 0:
        ok("background services keep running after you log out (loginctl enable-linger)")
        return True
    warn(f"could not enable lingering; the agent stops when you log out. Fix: sudo loginctl enable-linger {user}")
    return False


def verify(paths, st):
    import time
    from .. import restore
    time.sleep(WAIT)
    running = ServiceManager(paths).is_running(SERVICE)
    if not running and any(restore._background(c) for _pid, c in restore._hermes_processes(paths)):
        return True, ('ready; for now the background service the app started goes on. "Restart rurbot" in rurbot '
                      "Repair, or the next time you sign in, puts this one in its place")
    cp = hermes.hermes(paths, "gateway", "status", check=False)
    text = ((cp.stdout or "") + (cp.stderr or "")).strip().splitlines()
    return running, f"service {'running' if running else 'NOT running'}; {text[0][:120] if text else ''}"


def remove(paths, st) -> None:
    ServiceManager(paths).uninstall(SERVICE)
    (paths.secrets / "gateway.env").unlink(missing_ok=True)
    if (st.get("always_on") or {}).get("linger_by_rurbot"):
        from ..proc import ok, warn
        if _linger("disable-linger").returncode == 0:
            ok("background services stop again when you log out, as before")
        else:
            warn("could not switch off 'keep running after logout'; `loginctl disable-linger` does it")
    st.pop("always_on", None)
