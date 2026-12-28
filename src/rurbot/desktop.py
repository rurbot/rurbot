# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""The desktop app: Hermes' own Electron app, built from rurbot's pinned Hermes, run against rurbot's
Hermes home. It is installed prebuilt (nothing is compiled on the user's computer) and opened at the
end of the install straight into the first conversation.

Not the official Hermes download: that one carries its own separate copy of Hermes. This one gets
its own app name, data folder and menu entry, and never registers itself as the `hermes://` handler,
so a Hermes install the user already has is left alone."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import tarfile
import time
from pathlib import Path
from typing import Any

from . import (access, bundle as bundle_mod, download, hermes, platform_info, processes, runner, state as state_mod,
               windows)
from .paths import Paths
from .proc import RurbotError, event, ok, say, step, warn

ENTRY_ID = "rurbot"
KICKOFF = "Hi! I just installed you."


# ------------------------------------------------------------------------------ locations
def root(paths: Paths) -> Path:
    return paths.home / "desktop"


def app_dir(paths: Paths, commit: str) -> Path:
    """The app's folder; the newest one, where an open app kept its own (see install)."""
    done = list(root(paths).glob(f"{commit[:12]}*/.rurbot-sha256"))  # written last
    return max(done, key=lambda f: f.stat().st_mtime_ns).parent if done else root(paths) / commit[:12]


def app_binary(d: Path) -> Path:
    sysname = platform_info.system()
    if sysname == "windows":
        return d / "Hermes.exe"
    if sysname == "darwin":
        return d / "Hermes.app" / "Contents" / "MacOS" / "Hermes"
    return d / "Hermes"


def current(paths: Paths, st: dict[str, Any]) -> Path | None:
    commit = st.get("hermes", {}).get("commit") or ""
    if not commit:
        return None
    d = app_dir(paths, commit)
    return d if app_binary(d).exists() else None


def launcher(paths: Paths) -> Path:
    return paths.bin / "rurbot-app"


def artifact_name(commit: str, target: str | None = None) -> str:
    return f"rurbot-desktop-{commit[:12]}-{target or platform_info.platform_key()}.tar.gz"


# ------------------------------------------------------------------------------ install
def _source(b: dict[str, Any], commit: str) -> tuple[str, str | None] | None:
    """Where the prebuilt app comes from: RURBOT_DESKTOP_ARTIFACT (file or URL) or the bundle."""
    override = os.environ.get("RURBOT_DESKTOP_ARTIFACT", "").strip()
    if override:
        return override, os.environ.get("RURBOT_DESKTOP_SHA256") or None
    d = (b.get("desktop") or {}).get(f"{platform_info.system()}-{platform_info.arch()}")
    if d and d.get("url"):
        return d["url"].replace("{commit}", commit).replace("{commit12}", commit[:12]), d.get("sha256")
    return None


def install(paths: Paths, b: dict[str, Any], st: dict[str, Any]) -> bool:
    """Install the prebuilt app for the pinned Hermes. False (with a plain note) when none is available."""
    commit = st["hermes"]["commit"]
    d = app_dir(paths, commit)
    hermes.config_set(paths, "onboarding.run", False)  # rurbot's own first conversation replaces Hermes' guide
    if os.environ.get("RURBOT_SANDBOX"):
        return False  # upgrade test copies don't need the app (and must not touch the real menu entry)
    src = _source(b, commit)
    marker = d / ".rurbot-sha256"
    want_sha = (src[1] or "") if src else ""
    have_sha = marker.read_text().strip() if marker.exists() else ""
    broken = failed_start(paths) is not None and src is not None  # it didn't start: put a verified copy back
    if broken or not app_binary(d).exists() or (want_sha and have_sha and want_sha != have_sha):
        if src is None:
            warn("no prebuilt desktop app for this system yet; you can chat in the terminal with `rurbot`")
            event("desktop", status="unavailable")
            return False
        where, sha = src
        size = 180 if platform_info.system() == "windows" else 150
        step(f"installing the desktop app (about {size} MB download)")
        cache = paths.home / "cache"
        if "://" in where and not where.startswith("file://"):
            if not sha:
                raise RurbotError("refusing to download the desktop app without a checksum to verify it")
            archive = download.fetch(where, cache / artifact_name(commit), sha)
        else:
            archive = Path(where.removeprefix("file://"))
            if sha and download.sha256_file(archive) != sha:
                raise RurbotError(f"the desktop app file {archive} doesn't match its checksum")
        tmp = d.with_suffix(".tmp")
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir(parents=True)
        with tarfile.open(archive) as tf:
            tf.extractall(tmp, filter="data")
        inner = next((p for p in tmp.iterdir() if p.is_dir()), None)
        src_dir = inner if (inner and app_binary(inner).exists()) else tmp
        if d.exists():
            try:
                d.rename(root(paths) / f"old-{time.time_ns()}")
            except PermissionError:  # Windows doesn't move an open app's folder: the new one goes beside it
                d = root(paths) / f"{commit[:12]}-{time.time_ns()}"
        shutil.move(str(src_dir), str(d))
        shutil.rmtree(tmp, ignore_errors=True)
        if sha:
            (d / ".rurbot-sha256").write_text(sha)
        failed_marker(paths).unlink(missing_ok=True)
    remove_old(paths, d)
    _write_launcher(paths, d)
    _write_menu_entry(paths, st, d)
    quiet_hermes_guidance(paths)
    set_display_name(paths, st)
    ok("desktop app ready")
    event("desktop", status="ready")
    return True


def remove_old(paths: Paths, keep: Path) -> None:
    """The folders of earlier apps. On Windows not while the app is open: it may be one of them."""
    if platform_info.system() == "windows" and _running(paths):
        return
    for old in root(paths).iterdir():
        if old.is_dir() and old != keep:
            shutil.rmtree(old, ignore_errors=True)


# Hermes' own welcome screens and nudges ("Welcome to Hermes", "Hermes got a new look", the check-in
# and usage-stats offers) cover the first conversation, which rurbot leads itself. They are marked as
# already settled in Hermes' machine-level UI preference store, through Hermes' own code.
GUIDANCE = {"renameSplash": "not_applicable", "firstTimeSplash": "seen", "starterIdeas": "hidden",
            "usageStatsOffer": "cleared", "checkIn": "answered", "developerViewOffer": "declined"}


def quiet_hermes_guidance(paths: Paths) -> bool:
    code = ("import json\nfrom hermes_cli import ui_preferences as u\n"
            "k='hermes.desktop.guidance.v1'\n"
            "cur=u.read_preferences().get('values',{}).get(k)\n"
            "led=json.loads(cur) if cur else {}\n"
            f"led.update({json.dumps(GUIDANCE)})\n"
            # Hermes' own provider picker is skipped: rurbot chooses the AI service (its rules, its test and
            # rollback); the rurbot page and Repair offer that choice
            "u.write_preferences({k: json.dumps(led), 'hermes-onboarding-skipped-v1': '1'})\nprint('ok')")
    return hermes._hermes_py(paths, code) == "ok"


def _env(paths: Paths, st: dict[str, Any] | None = None) -> dict[str, str]:
    name = ((st or {}).get("agent") or {}).get("name") or "rurbot"
    return {
        "HERMES_HOME": str(paths.hermes_home),
        **runner.NO_USAGE_REPORTS,
        "HERMES_DESKTOP_HERMES_ROOT": str(paths.hermes_agent),
        "HERMES_DESKTOP_APP_NAME": name,
        "HERMES_DESKTOP_USER_DATA_DIR": str(paths.home / "desktop-data"),
        "HERMES_DESKTOP_SKIP_PROTOCOL_REGISTRATION": "1",
        "RURBOT_HOME": str(paths.home),
    }


def _write_launcher(paths: Paths, d: Path) -> None:
    if platform_info.system() == "windows":
        return  # its menu entry starts `rurbot app`
    paths.bin.mkdir(parents=True, exist_ok=True)
    env = _env(paths, state_mod.load(paths.state_file))
    binary = app_binary(d)
    q = shlex.quote  # every name and path is quoted: a name like O'Brien or a folder with spaces is ordinary
    body = "#!/bin/sh\n# rurbot desktop app launcher (written by rurbot)\n"
    body += "".join(f"export {k}={q(str(v))}\n" for k, v in env.items())
    body += f"export PATH={q(str(paths.bin))}:\"$PATH\"\n"
    # Started from the menu there is no one to tell when the app can't open, so Repair opens and says why;
    # `rurbot app` (RURBOT_LAUNCH_QUIET) says it itself.
    to_repair = (f"[ -n \"$RURBOT_LAUNCH_QUIET\" ] || exec {q(str(paths.bin / 'rurbot'))} repair "
                 f">> {q(str(paths.logs / 'repair.log'))} 2>&1")
    # after an app update the new sandbox helper needs the one admin step again (a password prompt)
    sb = q(str(d / "chrome-sandbox"))
    body += (f"if [ -z \"$RURBOT_DESKTOP_FLAGS\" ] && [ -e {sb} ] && [ ! -u {sb} ] && "
             "{ [ \"$(cat /proc/sys/kernel/apparmor_restrict_unprivileged_userns 2>/dev/null)\" = 1 ] || "
             "[ \"$(cat /proc/sys/kernel/unprivileged_userns_clone 2>/dev/null)\" = 0 ]; }; then\n"
             f"  {q(str(paths.bin / 'rurbot'))} app fix-sandbox || {{\n    {to_repair}\n    exit 1\n  }}\nfi\n")
    # RURBOT_DESKTOP_FLAGS: extra Electron switches for unusual environments (containers, CI).
    # A start that fails within a minute is remembered (health shows it, Repair reinstalls the app).
    mark = q(str(failed_marker(paths)))
    body += (f"rm -f {mark}\nstarted=$(date +%s)\n"
             f"{q(str(binary))} $RURBOT_DESKTOP_FLAGS \"$@\"\nrc=$?\n"
             "if [ \"$rc\" -ne 0 ] && [ $(( $(date +%s) - started )) -lt 60 ]; then\n"
             f"  mkdir -p {q(str(failed_marker(paths).parent))} {q(str(paths.logs))} && "
             f"printf '%s %s\\n' \"$rc\" \"$(date -u +%Y-%m-%dT%H:%M:%SZ)\" > {mark}\n"
             f"  {to_repair}\n"
             "fi\nexit $rc\n")
    launcher(paths).write_text(body)
    launcher(paths).chmod(0o755)


def failed_marker(paths: Paths) -> Path:
    return paths.home / "state" / "app-failed"


def failed_start(paths: Paths) -> dict[str, Any] | None:
    """The app's last start failed: {"code": exit code, "at": when}; None when it started (or never tried)."""
    try:
        code, at = failed_marker(paths).read_text().split()[:2]
        return {"code": int(code), "at": at}
    except (OSError, ValueError):
        return None


def _icon(d: Path) -> str:
    """rurbot's icon, copied where the desktop looks for per-user icons (a stable path across upgrades)."""
    src = bundle_mod.data_file("brand") / "icons" / "icon-256.png"
    share = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
    dest = share / "icons" / "hicolor" / "256x256" / "apps" / "rurbot.png"
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dest)
        return str(dest)
    except OSError:
        pass
    for cand in (d / "resources" / "icon.png", d / "resources" / "app.asar.unpacked" / "dist" / "icon.png"):
        if cand.exists():
            return str(cand)
    return "utilities-terminal"


def _entry_text(v: str) -> str:
    """A value for a .desktop file: one line, with the spec's escapes."""
    return " ".join(str(v).split()).replace("\\", "\\\\")


def _entry_exec(path: Path) -> str:
    """A program path for a .desktop Exec line, quoted by the spec's rules when it needs quoting."""
    p = str(path)
    if not any(c in p for c in ' \t"\'\\><~|&;$*?#()`'):
        return p
    inner = p.replace("\\", "\\\\").replace('"', '\\"').replace("`", "\\`").replace("$", "\\$")
    return _entry_text(f'"{inner}"')


def _write_menu_entry(paths: Paths, st: dict[str, Any], d: Path) -> None:
    if platform_info.system() == "windows":
        windows.menu_entry(paths, "app", (st.get("agent") or {}).get("name") or "rurbot", "Your personal AI assistant")
    if platform_info.system() != "linux":
        return
    name = _entry_text((st.get("agent") or {}).get("name") or "rurbot")
    apps = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "applications"
    apps.mkdir(parents=True, exist_ok=True)
    (apps / f"{ENTRY_ID}.desktop").write_text(
        "[Desktop Entry]\nType=Application\n"
        f"Name={name}\nComment=Your personal AI assistant\n"
        f"Exec={_entry_exec(launcher(paths))} %U\nIcon={_icon(d)}\nTerminal=false\n"
        "Categories=Utility;Office;\nStartupWMClass=com.nousresearch.hermes\n")  # the main window's WM_CLASS (xprop)


REPAIR_ID = "rurbot-repair"


def _apps_dir() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "applications"


def write_repair_entry(paths: Paths, st: dict[str, Any]) -> None:
    """The menu's "rurbot Repair": checks and fixes in the web browser, without the app or the AI."""
    if platform_info.system() == "windows":
        windows.menu_entry(paths, "repair", "rurbot Repair", "Check and fix rurbot, restore a backup, install updates")
    if platform_info.system() != "linux":
        return
    # always "rurbot Repair": every message, the recovery key file and the documents send people there by that name
    agent = _entry_text((st.get('agent') or {}).get('name') or 'rurbot').replace(";", " ")
    apps = _apps_dir()
    apps.mkdir(parents=True, exist_ok=True)
    (apps / f"{REPAIR_ID}.desktop").write_text(
        "[Desktop Entry]\nType=Application\n"
        f"Name=rurbot Repair\nComment=Check and fix {agent}, restore a backup, install updates\n"
        f"Keywords={agent};repair;backup;restore;update;\n"
        f"Exec={_entry_exec(paths.bin / 'rurbot')} repair\nIcon=rurbot\nTerminal=false\n"
        "Categories=Utility;System;\n")


def rename(paths: Paths, st: dict[str, Any]) -> None:
    """The agent got a new name: the menu entry, window title and the app's agent card follow."""
    set_display_name(paths, st)
    write_repair_entry(paths, st)
    d = current(paths, st)
    if d is not None:
        _write_launcher(paths, d)
        _write_menu_entry(paths, st, d)


def set_display_name(paths: Paths, st: dict[str, Any]) -> None:
    """Hermes shows its default profile as "Hermes"; give it the assistant's name (the id stays 'default')."""
    name = (st.get("agent") or {}).get("name") or "rurbot"
    hermes.hermes(paths, "profile", "rename", "default", name, check=False, timeout=120)


def remove(paths: Paths) -> None:
    shutil.rmtree(root(paths), ignore_errors=True)
    shutil.rmtree(paths.home / "desktop-data", ignore_errors=True)
    launcher(paths).unlink(missing_ok=True)
    if platform_info.system() == "windows":
        windows.remove_menu_entries(paths)
    if platform_info.system() == "linux":
        apps = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "applications"
        (apps / f"{ENTRY_ID}.desktop").unlink(missing_ok=True)
        (apps / f"{REPAIR_ID}.desktop").unlink(missing_ok=True)


# ------------------------------------------------------------------------------ sandbox (Linux)
LEGACY_APPARMOR = Path("/etc/apparmor.d/rurbot-desktop")  # written by test builds before 0.1.0a1


def userns_restricted() -> bool:
    """Does this kernel stop normal programs from using user namespaces (Ubuntu 23.10+, some Debian)?
    Then Electron needs its setuid sandbox helper."""
    for f, bad in (("/proc/sys/kernel/apparmor_restrict_unprivileged_userns", "1"),
                   ("/proc/sys/kernel/unprivileged_userns_clone", "0")):
        p = Path(f)
        if p.exists() and p.read_text().strip() == bad:
            return True
    return False


def _nosuid(path: Path) -> bool:
    try:
        return bool(os.statvfs(path).f_flag & getattr(os, "ST_NOSUID", 2))
    except OSError:
        return False


def linux_sandbox(d: Path) -> tuple[bool, str]:
    """Can Electron's sandbox start here? (True, '') or (False, 'suid'|'nosuid').

    Where user namespaces are restricted, the app uses Electron's setuid helper `chrome-sandbox`, owned by
    root. That grants nothing to any other file (unlike an AppArmor rule for a path the user can write),
    and the helper is built to be run by anyone. A new app version brings a new helper, so the one
    password prompt comes back after an app update."""
    if platform_info.system() != "linux" or not userns_restricted():
        return True, ""
    sb = d / "chrome-sandbox"
    if sb.exists() and sb.stat().st_uid == 0 and bool(sb.stat().st_mode & 0o4000):
        return True, ""
    return False, "nosuid" if _nosuid(d) else "suid"


def fix_sandbox(paths: Paths, st: dict[str, Any]) -> bool:
    """One admin step: make the app's sandbox helper root-owned and setuid (pkexec on a desktop, else sudo)."""
    d = current(paths, st)
    if d is None:
        return False
    good, kind = linux_sandbox(d)
    if good:
        return True
    if kind == "nosuid":
        warn("the folder rurbot is installed in doesn't allow the app's sandbox helper (mounted nosuid); "
             "chat in the terminal with `rurbot` instead")
        return False
    tool = shutil.which("pkexec") if os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY") else None
    tool = tool or shutil.which("sudo")
    if tool is None:
        return False
    sb = str(d / "chrome-sandbox")
    if Path(tool).name == "pkexec":
        _explain_password()
    # the path is an argument, never part of the script text
    cp = subprocess.run([tool, "/bin/sh", "-c", 'chown root:root "$1" && chmod 4755 "$1"', "rurbot-sandbox", sb])
    return cp.returncode == 0 and linux_sandbox(d)[0]


def _explain_password() -> None:
    """The system's password window names neither rurbot nor the reason, so say both first."""
    why = ("rurbot needs your computer password once, so its app can open with its protection switched on. "
           "Your system asks for it next. You may be asked again after an app update.")
    say(why)
    zenity = shutil.which("zenity")
    if zenity and not sys.stdin.isatty():  # started from the menu: no terminal to read it in
        subprocess.run([zenity, "--info", "--title=rurbot", "--width=420", "--no-markup", f"--text={why}"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)


def remove_legacy_apparmor() -> None:
    """Test builds before 0.1.0a1 allowed the sandbox with an AppArmor rule; take it away (needs root)."""
    if not LEGACY_APPARMOR.exists():
        return
    tool = (shutil.which("pkexec") if os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY") else None) \
        or shutil.which("sudo")
    if tool:
        subprocess.run([tool, "/bin/sh", "-c", 'apparmor_parser -R "$1" 2>/dev/null; rm -f "$1"', "rurbot", str(LEGACY_APPARMOR)])
    if LEGACY_APPARMOR.exists():
        warn(f"please remove {LEGACY_APPARMOR} (needs admin rights): sudo rm {LEGACY_APPARMOR}")


# ------------------------------------------------------------------------------ open
def has_display() -> bool:
    if platform_info.system() != "linux":
        return True
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def kickoff_session(paths: Paths, st: dict[str, Any]) -> str:
    """Start the first conversation so the agent has spoken before the window opens.
    The opening line reads as the user's own hello; the agent answers with its first setup question."""
    ob = st.setdefault("onboarding", {})
    if ob.get("session"):
        return ob["session"]
    files = access.workspace(st)  # Hermes works in the folder it was started from
    files.mkdir(parents=True, exist_ok=True)
    # --source cli: a quiet one-off run is otherwise stored as "oneshot", which the app's chat list hides
    cp = hermes.hermes(paths, "chat", "-Q", "-q", KICKOFF, "--source", "cli", "--format", "stream-json",
                       timeout=600, check=False, cwd=files)
    sid = ""
    for line in (cp.stdout or "").splitlines():
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if ev.get("type") == "result" and ev.get("session_id"):
            sid = ev["session_id"]
    if not sid:
        raise RurbotError("couldn't start the first conversation; open the app and say hello")
    name = (st.get("agent") or {}).get("name") or "rurbot"
    hermes.hermes(paths, "sessions", "rename", sid, f"Welcome to {name}", check=False)
    hermes.hermes(paths, "sessions", "pin", sid, check=False)
    ob["session"] = sid
    state_mod.save(paths.state_file, st)
    return sid


def launch(paths: Paths, *args: str) -> subprocess.Popen | None:
    """Start the app (or hand *args* to the one already running). None when it can't start at all."""
    env = dict(os.environ, RURBOT_LAUNCH_QUIET="1")
    if platform_info.system() == "windows":
        st = state_mod.load(paths.state_file)
        d = current(paths, st)
        if d is None:
            return None
        access.workspace(st).mkdir(parents=True, exist_ok=True)  # else new chats work in Hermes' program folder
        env.update(_env(paths, st), PATH=os.pathsep.join([str(paths.bin), env.get("PATH", "")]))
        cmd = [str(app_binary(d)), *shlex.split(env.get("RURBOT_DESKTOP_FLAGS", "")), *args]
    elif launcher(paths).exists() and has_display():
        cmd = [str(launcher(paths)), *args]
    else:
        return None
    logf = paths.logs / "desktop-launch.log"
    logf.parent.mkdir(parents=True, exist_ok=True)
    with logf.open("ab") as out:
        return subprocess.Popen(cmd, stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                env=env, **processes.detached())


def open_first_conversation(paths: Paths, st: dict[str, Any]) -> str:
    """Open the app on the first conversation (end of install, and Repair's "Open the app"), or say what to do
    instead. Returns how it went: what open_app returns, "repair" (Repair opened for the AI-service choice),
    "terminal" (no app or no screen) or "sandbox" (the one admin step was declined)."""
    if not (st.get("model") or {}).get("provider"):
        # nothing to chat with yet: the AI service comes first, in Repair (the app opens from there)
        if start_repair(paths, "#ai"):
            ok("opened rurbot Repair in your web browser: choose your AI service there, then open the app")
            event("repair_opened")
            return "repair"
        say("\nChoose your AI service:  rurbot setup   (or open \"rurbot Repair\" from the menu)")
        return "terminal"
    d = current(paths, st)
    if d is None or not has_display():
        say("\nStart talking with rurbot:  rurbot\n(It will ask you a few questions to set itself up.)")
        return "terminal"
    good, _ = linux_sandbox(d)
    if not good and not os.environ.get("RURBOT_DESKTOP_FLAGS"):
        say("\nThe desktop app needs your password once to turn on its security sandbox.")
        if not fix_sandbox(paths, st):
            say("Skipped. Start talking in the terminal with:  rurbot   (or run `rurbot app` later)")
            return "sandbox"
    ob = st.get("onboarding") or {}
    sid = ""
    if not ob.get("done"):
        try:
            step("starting your first conversation")
            sid = kickoff_session(paths, st)
        except RurbotError as exc:
            warn(str(exc))
    how = open_app(paths, sid)
    if not say_open_result(how):
        say("\nYou can also talk with rurbot in a terminal:  rurbot")
        event("not_opened", how=how)
        return how
    event("opened", session=sid)
    return how


def start_repair(paths: Paths, section: str = "") -> bool:
    """Open rurbot Repair in the web browser, in the background (it stops by itself when not used)."""
    if not has_display():
        return False
    exe = paths.tool("rurbot")
    if not exe.exists():
        return False
    logf = paths.logs / "repair.log"
    logf.parent.mkdir(parents=True, exist_ok=True)
    with logf.open("ab") as out:
        subprocess.Popen([str(exe), "repair", *(["--section", section.lstrip("#")] if section else [])],
                         stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, **processes.detached())
    return True


def _log_size(paths: Paths) -> int:
    f = paths.hermes_home / "logs" / "desktop.log"
    return f.stat().st_size if f.exists() else 0


def wait_ready(paths: Paths, since: int, timeout: float = 120, proc: subprocess.Popen | None = None) -> str:
    """How a start went: "ready" (the window loaded its backend and chat list), "handed" (an app already
    running took over and this start exited cleanly), "failed" (it exited with an error) or "slow"."""
    import time
    f = paths.hermes_home / "logs" / "desktop.log"
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if f.exists():
            with f.open("rb") as fh:
                fh.seek(since if f.stat().st_size >= since else 0)
                if b"renderer.ready" in fh.read():
                    return "ready"
        code = proc.poll() if proc is not None else None
        if code is not None:
            return "handed" if code == 0 and _running(paths) else "failed"
        time.sleep(1)
    return "slow"


def _running(paths: Paths) -> bool:
    return bool(_main_pids(paths))


def quit_app(paths: Paths, timeout: float = 60) -> bool:
    """Ask the open app to quit; True when it did. Never forced: it asks the user first when an answer is still
    being written."""
    for pid in _main_pids(paths):
        if platform_info.system() == "windows":  # there SIGTERM ends a program without asking it
            subprocess.run(["taskkill", "/PID", str(pid)], capture_output=True)
            continue
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
    end = time.monotonic() + timeout
    while _main_pids(paths):
        if time.monotonic() >= end:
            return False
        time.sleep(0.2)
    return True


def _main_pids(paths: Paths) -> list[int]:
    """This rurbot's app window: its main program (not a helper or background process it left)."""
    base = str(root(paths)) + os.sep
    return [p.pid for p in processes.running()
            if p.argv[0].startswith(base) and Path(p.argv[0]).name == app_binary(Path(p.argv[0]).parent).name
            and not any(a.startswith("--type=") for a in p.argv)]  # Chromium's helpers carry --type=


def open_app(paths: Paths, session: str = "", timeout: float = 120) -> str:
    """Open the app, then (once it is ready) the given conversation. Returns how the start went (see
    wait_ready), or "none" when there is no app or no screen. Only "ready" and "handed" mean it opened."""
    since = _log_size(paths)
    proc = launch(paths)
    if proc is None:
        return "none"
    how = wait_ready(paths, since, timeout, proc)
    if platform_info.system() == "windows":  # on Linux the launcher does this
        mark = failed_marker(paths)
        if how == "failed":
            mark.parent.mkdir(parents=True, exist_ok=True)
            mark.write_text(f"{proc.returncode} {time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}\n")
        elif how != "slow":
            mark.unlink(missing_ok=True)
    if how == "ready" and session:
        launch(paths, f"hermes://open/{session}")
    elif how == "handed" and session:
        launch(paths, f"hermes://open/{session}")
    return how


def say_open_result(how: str) -> bool:
    """Tell the user what really happened; True only when a window is known to be open."""
    if how in ("ready", "handed"):
        ok("opened the rurbot app — say hello")
        return True
    if how == "slow":
        warn("the app hasn't finished starting after 2 minutes. It may still appear; if it doesn't, open "
             "\"rurbot Repair\" from the menu or run `rurbot doctor`")
    elif how == "failed":
        warn("the app didn't start (details: ~/.rurbot/logs/desktop-launch.log). Open \"rurbot Repair\" from the "
             "menu or run `rurbot doctor`")
    return False


# ------------------------------------------------------------------------------ build (technical users, CI)
def _build_here(paths: Paths) -> Path:
    """The app for this computer, built by Hermes' own command. Returns the unpacked folder."""
    from . import desktop_brand
    theirs = _apps_dir() / "com.nousresearch.hermes.desktop"  # Hermes' build adds itself to the menu
    had = theirs.read_bytes() if theirs.is_file() else None
    try:
        hermes.hermes(paths, "desktop", "--build-only", capture=False, timeout=3600)
    finally:
        desktop_brand.restore(paths.hermes_agent)
        if had is None:
            theirs.unlink(missing_ok=True)
        else:
            theirs.write_bytes(had)
    rel = paths.hermes_agent / "apps" / "desktop" / "release"
    unpacked = next((p for p in rel.glob("*-unpacked") if p.is_dir()), None) if rel.exists() else None
    if unpacked is None:
        raise RurbotError(f"the build finished but no unpacked app was found in {rel}")
    return unpacked


def build(paths: Paths, st: dict[str, Any], output: Path | None = None, source: Path | None = None,
          target: str | None = None) -> Path:
    """Build the app from the pinned Hermes (needs a C toolchain: make, g++) and package it with its
    license files. With `source` (a rurbot checkout), also write the source bundle that must be
    published next to the app. `target` "windows-x86_64" cross-builds the Windows app (see desktop_windows)."""
    from . import desktop_windows
    if target not in (None, desktop_windows.TARGET):
        raise RurbotError(f"can't build the desktop app for {target}; only {desktop_windows.TARGET} is cross-built")
    for tool in ("make", "g++"):
        if shutil.which(tool) is None:
            raise RurbotError(f"building the desktop app needs {tool} (Debian/Ubuntu: sudo apt install build-essential)")
    from . import desktop_brand
    step("building the desktop app from rurbot's pinned Hermes (a few minutes)")
    res = desktop_brand.apply(paths.hermes_agent / "apps" / "desktop")
    say(f"  rurbot look applied: {res['assets']} pictures, {res['edits']} interface edits, "
        f"{res['words']} words of interface text")
    for m in res["missing"]:  # type: ignore[union-attr]
        warn(f"  not rebranded (this Hermes version changed it): {m}")
    if target:
        try:
            unpacked = desktop_windows.pack(paths)
        finally:
            desktop_brand.restore(paths.hermes_agent)
    else:
        unpacked = _build_here(paths)
    commit = st["hermes"]["commit"]
    from . import desktop_notices
    listed = desktop_notices.write_license_folder(paths.hermes_agent, unpacked, commit)
    say(f"  licenses added: rurbot, Hermes, {listed} third-party packages")
    if target:
        say(f"  checked: {desktop_windows.check_app(unpacked)} program files, all Windows x64")
    out = output or (paths.home / "cache" / artifact_name(commit, target))
    out.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(out, "w:gz") as tf:
        tf.add(unpacked, arcname=f"rurbot-desktop-{commit[:12]}")
    digest = download.sha256_file(out)
    ok(f"desktop app packaged: {out}\n  sha256 {digest}")
    if source is not None:
        src = desktop_notices.source_bundle(paths.hermes_agent, commit, source,
                                            out.with_name(f"rurbot-desktop-{commit[:12]}-source.tar.gz"))
        ok(f"source bundle (publish it next to the app): {src}\n  sha256 {download.sha256_file(src)}")
    return out
