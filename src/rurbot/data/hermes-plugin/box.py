# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""What the assistant may touch, and how that is applied to everything it runs (see lock.py for the lock itself).

- Hermes' terminal, code and file tools run through its slot for sandboxes (`terminal.backend: rurbot`).
- The browser helper, which runs Python too, is started through the same lock.
- rurbot's own commands can't work inside the lock (they change the settings it protects), so the assistant calls
  them with the `rurbot` tool. Each is on a list here: free, asks the user, or refused."""

from __future__ import annotations

import datetime
import importlib.util
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tomllib
from pathlib import Path

LOCK = Path(__file__).with_name("lock.py")
LOCKED_PYTHON = Path(__file__).with_name("locked")  # what Python needs to know in there, see the file in it
HIDDEN = {"creationflags": 0x08000000} if os.name == "nt" else {}  # no black window for a program we start on Windows
SYSTEM = ("/usr", "/bin", "/sbin", "/lib", "/lib32", "/lib64", "/etc", "/opt", "/snap", "/nix", "/proc", "/sys",
          "/run/systemd/resolve", "/run/resolvconf", "/var/lib/dpkg", "/var/lib/rpm", "/var/lib/pacman", "/var/lib/snapd")
DEVICES = ("/dev/null", "/dev/zero", "/dev/full", "/dev/random", "/dev/urandom", "/dev/tty", "/dev/ptmx",
           "/dev/shm", "/dev/fd")  # not /dev/pts: those are the user's open terminals
X11 = "/tmp/.X11-unix/X"


def rurbot_home() -> Path:
    if os.environ.get("RURBOT_HOME"):
        return Path(os.environ["RURBOT_HOME"])
    try:
        from hermes_constants import get_hermes_home
        return Path(get_hermes_home()).parent
    except ImportError:
        return Path.home() / ".rurbot"


def own_updates(agent: Path, on: bool) -> None:
    """Hermes' app and terminal offer Hermes' own updates, which would leave the version rurbot tested. Hermes' record
    of how it was installed can say that a build gets none; then it neither offers nor runs them. Its installer
    needs the ordinary record: with the other one it leaves out its launcher."""
    f = agent / "install-stamp.json"
    source, mechanism = ("git", "self") if on else ("commit-build", "external")
    stamp = json.loads(f.read_text(encoding="utf-8-sig"))
    if (stamp.get("source"), stamp.get("updateMechanism")) == (source, mechanism):
        return
    stamp.update(source=source, updateMechanism=mechanism)
    new = f.with_name(f.name + ".new")
    new.write_text(json.dumps(stamp, indent=2) + "\n", encoding="utf-8")
    new.replace(f)


def access(home: Path) -> dict:
    """The [access] settings; {} when they can't be read (then nothing extra is shared)."""
    try:
        with (home / "rurbot.toml").open("rb") as f:
            return tomllib.load(f).get("access") or {}
    except (OSError, ValueError):
        return {}


def workspace(home: Path) -> Path:
    return Path(access(home).get("workspace") or Path.home() / "rurbot-files")


def shared(home: Path) -> list[tuple[str, str]]:
    """Folders the user shared and that haven't run out: (edit|read, path). Entries: "edit 2026-12-31 /path"."""
    out = []
    today = datetime.date.today().isoformat()
    for entry in access(home).get("folders") or []:
        mode, until, path = (str(entry).split(" ", 2) + ["", ""])[:3]
        if mode in ("edit", "read") and path.startswith("/") and (until == "-" or until >= today) \
                and os.path.realpath(path) == path:  # not since replaced by a link to somewhere else
            out.append((mode, path))
    return out


def own_pages(home: Path) -> list[str]:
    """Folders the assistant writes and rurbot reads and changes outside the lock: ordinary files only (lock.py)."""
    return [str(home / "data" / "wiki"), str(home / "data" / "proposals")]


# Where Hermes keeps the files the user attaches to a message in the app or sends through a messenger, and its own skills
ATTACHED = ("attachments", "images", "composer-pastes", "uploads", "image_cache", "audio_cache", "video_cache", "document_cache",
            "cache/images", "cache/audio", "cache/videos", "cache/documents")
# The assistant's own results, kept by Hermes, which names the file to it: pictures and videos it made, long pages, long
# results of commands and tools, what its helpers reported
RESULTS = ("cache/generated", "cache/screenshots", "cache/web", "cache/terminal-output", "cache/exec", "cache/spillover",
           "cache/pruned", "cache/delegation")


def allowed(home: Path) -> tuple[list[str], list[str]]:
    """(read only, read and change). Read again for every command, so a folder taken back is gone at once."""
    user = Path.home()
    ro = [*SYSTEM, sys.prefix, sys.base_prefix, str(LOCK), str(LOCKED_PYTHON), str(home / "data"), str(home / "skills-bundled"),
          str(home / "skills-packs"), *(str(home / "hermes" / p) for p in ("tools", "installs", "skills", *ATTACHED, *RESULTS)),
          str(user / ".local" / "bin"), str(user / ".local" / "share" / "uv")]
    rw = [*DEVICES, str(workspace(home)), str(home / "assistant"), *own_pages(home)]
    for mode, path in shared(home):
        (rw if mode == "edit" else ro).append(path)
    return ro, rw


def dirs(home: Path) -> tuple[Path, Path]:
    """The assistant's own HOME (tools keep caches and settings there) and scratch folder."""
    own, scratch = home / "assistant" / "home", home / "assistant" / "tmp"
    for d in (own, scratch, workspace(home)):
        d.mkdir(parents=True, exist_ok=True, mode=0o700)
    return own, scratch


def prefix(home: Path, *, extra_ro: tuple[str, ...] = (), extra_rw: tuple[str, ...] = (), sockets: bool = False,
           screen: bool = False) -> tuple[str, ...]:
    own, scratch = dirs(home)
    ro, rw = allowed(home)
    args = [sys.executable, "-I", "-S", str(LOCK)]
    for p in (*ro, *extra_ro):
        args += ["--ro", p]
    plain = own_pages(home)
    for p in (*rw, *extra_rw):
        args += ["--files" if p in plain else "--rw", p]
    args += ["--env", f"HOME={own}", "--env", f"TMPDIR={scratch}"]
    if not sockets:
        args += ["--python", str(LOCKED_PYTHON)]
    return (*args, *(["--sockets"] if sockets else []), *(["--screen"] if screen else []), "--")


def nested_git(home: Path) -> str:
    """A git repository inside those folders ('' = none). git runs programs named in a repository's own settings,
    and the assistant could have written these."""
    for top in own_pages(home):
        for folder, dirs_, files in os.walk(top):
            if any(n.lower() == ".git" for n in (*dirs_, *files)):
                return folder
    return ""


def git(home: Path) -> tuple[list[str], dict[str, str]]:
    """How rurbot runs git on its memory folder: (start of the command, environment). Where the kernel can, git
    reaches only that folder, whatever the assistant put into it. The user's own git settings don't apply."""
    env = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
           "XDG_CONFIG_HOME": str(home / "data" / ".git")}
    spec = importlib.util.spec_from_file_location("rurbot_lock", LOCK)
    lock = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(lock)
    # the full path: looking a name up inside the lock would need Python's own files, which git has no use for
    program = shutil.which("git") or "git"
    base = [program, "-C", str(home / "data")]
    if lock.abi() < lock.MIN_ABI:
        return base, env
    args = [sys.executable, "-I", "-S", str(LOCK)]
    own = Path(program).resolve().parent.parent  # git installed somewhere else, by a package manager for one user
    extra = [] if any(own.is_relative_to(p) for p in SYSTEM) or own in (Path("/"), Path.home()) else [str(own)]
    for p in (*SYSTEM, *extra, str(home / "bin")):  # bin: the secret scanner of the pre-commit hook
        args += ["--ro", p]
    for p in (*DEVICES, str(home / "data")):
        args += ["--rw", p]
    return [*args, "--", *base], env


def outside(home: Path, raw: str) -> bool:
    """A file that exists but that the assistant wasn't given."""
    if not raw:
        return False
    try:
        f = Path(os.path.expanduser(raw)).resolve()
        if not f.is_absolute() or not f.exists():
            return False
    except (OSError, ValueError, RuntimeError):
        return False
    ro, rw = allowed(home)
    return not any(f.is_relative_to(Path(p).resolve()) for p in (*ro, *rw))


# ------------------------------------------------------------------------------ rurbot's own commands
FREE = [("self", "status"), ("self", "log"), ("self", "onboarding"), ("self", "rule"), ("self", "project", "list"),
        ("self", "pack", "list"), ("self", "skill", "list"), ("self", "update", "check"), ("self", "folder", "list"),
        ("self", "folder", "remove"), ("backup", "now"), ("backup", "list"), ("backup", "check"), ("pack", "list"),
        ("pack", "verify"), ("skills", "status"), ("skills", "proposals"), ("skills", "reject"), ("doctor",),
        ("memory", "status"), ("memory", "stats"), ("wiki",), ("metrics",), ("review", "make")]
FREE_SETTINGS = {"user.name", "user.aliases", "user.uses", "user.timezone", "user.language", "agent.name",
                 "voice.voice", "backup.time", "upgrades.policy"}
ASK = [
    (("self", "set"), "change one of its settings"),
    (("self", "project", "add"), "start a new project page in your wiki"),
    (("self", "pack", "add"), "download and install a capability pack"),
    (("self", "pack", "remove"), "remove an installed capability pack"),
    (("self", "skill", "accept"), "turn on a new skill (instructions it will follow from now on)"),
    (("self", "update", "apply"), "install an upgrade of rurbot (it rolls back automatically if anything breaks)"),
    (("self", "backup", "set"), "keep encrypted backups of your memories, chats and AI keys at this place"),
    (("self", "backup", "key-saved"), "delete the file with your backup recovery key. Only agree if you saved the key "
                                      "somewhere safe: without it the backups can't be opened"),
    (("self", "folder", "share"), "get access to a folder of yours"),
    (("self", "undo"), "undo a change to rurbot"),
    (("code",), "let its coding helper work in this folder. The helper uses your AI service, and its key, on its own"),
    (("memory", "rebuild"), "rebuild its memory index from the saved snapshot"),
    (("memory", "extract"), "send the conversations it stored without fact extraction to your memory service"),
]


def classify(args: list[str]) -> tuple[str, str]:
    """('free' | 'ask' | 'no', what it does or why not) for `rurbot ARGS`. Not on a list = no."""
    words = tuple(args)
    if any(a.startswith("--source") for a in words):
        return "no", "the place rurbot installs updates from can only be changed by the user, in a terminal"
    if "forget" in words[:2]:
        return "no", ("forgetting is switched off in this version (it could delete the wrong things); offer to "
                      "correct or replace the information instead")
    if words[:2] == ("self", "set") and len(words) > 2 and words[2] in FREE_SETTINGS:
        return "free", ""
    if any(words[: len(f)] == f for f in FREE):
        return "free", ""
    for head, what in ASK:
        if words[: len(head)] == head:
            return "ask", what
    return "no", "only the user can do this, in rurbot Repair or a terminal"


TOOL = {
    "name": "rurbot",
    "description": "Run one of rurbot's own commands: its settings, rules, packs, skills, projects, shared folders, "
                   "updates, backups. `args` are the words after `rurbot`, one per item, for example "
                   '["self", "set", "user.name", "Ann"]. Some ask the user first. rurbot commands do not work in the '
                   "terminal tool.",
    "parameters": {"type": "object", "required": ["args"], "properties": {
        "args": {"type": "array", "items": {"type": "string"}, "description": "words after `rurbot`"}}},
}


def tool_args(args: dict | None) -> list[str]:
    words = (args or {}).get("args")
    if not isinstance(words, list) or not words or not all(isinstance(w, str) and "\0" not in w for w in words):
        return []
    return words[1:] if words[0] == "rurbot" else words


def run_tool(args: dict | None = None, **_kw) -> str:
    """Handler of the `rurbot` tool. The approval was asked for before this runs (guard in __init__.py)."""
    import json
    words = tool_args(args)
    if not words:
        return json.dumps({"error": 'give the words after `rurbot`, for example ["self", "status"]'})
    verdict, why = classify(words)
    if verdict == "no":
        return json.dumps({"error": f"Not allowed: {why}."})
    home = rurbot_home()
    try:
        cp = subprocess.run([str(home / "bin" / "rurbot"), *words], capture_output=True, text=True, encoding="utf-8",
                            errors="replace", timeout=1900, stdin=subprocess.DEVNULL, **HIDDEN, env={**os.environ, "RURBOT_HOME": str(home), "NO_COLOR": "1"})
    except (OSError, subprocess.SubprocessError) as exc:
        return json.dumps({"error": f"rurbot couldn't run ({exc})"})
    return json.dumps({"exit_code": cp.returncode, "output": (cp.stdout or "")[-12000:],
                       **({"messages": cp.stderr[-3000:]} if cp.stderr else {})}, ensure_ascii=False)


# ------------------------------------------------------------------------------ connecting it to Hermes
def provider():
    """rurbot's entry in Hermes' list of places commands can run."""
    from agent.terminal_env_provider import HostSandbox, TerminalEnvironmentProvider

    class Box(HostSandbox):
        def prefix(self, launch):
            return prefix(rurbot_home())

    class Provider(TerminalEnvironmentProvider):
        name = "rurbot"
        display_name = "rurbot (locked to shared folders)"
        is_remote = False
        is_container = False
        skip_container_guards = False

        @property
        def description(self):
            return "Commands on this computer that reach only the assistant's own and shared folders."

        @property
        def env_description(self):
            return environment_text(rurbot_home())

        @property
        def default_cwd(self):
            return str(workspace(rurbot_home()))

        def is_available(self):
            return LOCK.exists()

        def create_environment(self, *, cwd="", timeout=180, **_kw):
            home = rurbot_home()
            _, scratch = dirs(home)
            start = cwd if cwd and Path(cwd).is_dir() and not outside(home, cwd) else str(workspace(home))
            return Box().open(cwd=start, timeout=timeout, scratch=str(scratch))
    return Provider()


def environment_text(home: Path) -> str:
    own = workspace(home)
    lines = [f"Your commands and file tools work on the user's own Linux computer, in {own} (your files folder).",
             f"You can change files there, in the wiki ({home / 'data' / 'wiki'}) and in folders the user shared:"]
    lines += [f"- {path} ({'read and change' if mode == 'edit' else 'read only'})" for mode, path in shared(home)] \
        or ["- none yet"]
    lines.append("Files the user attaches, and results of yours that were saved in a file, can be read where they are; to "
                 "change one, copy it to your files folder first.")
    lines.append("Linux refuses everything else ('Permission denied'), sudo included. For another folder, ask the user "
                 "and call the rurbot tool: self folder share <folder> [--read-only] [--days N].")
    lines.append(f"Your scratch folder is {dirs(home)[1]} ($TMPDIR). /tmp and {home / 'hermes' / 'cache/scratch'} are closed to you.")
    return "\n".join(lines)


def screen_open(env: dict[str, str]) -> bool:
    """A desktop is there to show a window on. rurbot's service outlives the desktop session it was started in; the
    screen in its variables, or the key to it, can be gone."""
    places = []
    x = re.fullmatch(r"(?:unix)?:(\d+)(?:\.\d+)?", env.get("DISPLAY", ""))
    if x and os.path.exists(env.get("XAUTHORITY") or "/"):
        places.append(X11 + x[1])
    if env.get("WAYLAND_DISPLAY"):
        places.append(os.path.join(env.get("XDG_RUNTIME_DIR") or "/", env["WAYLAND_DISPLAY"]))
    for place in places:
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(2)
            try:
                s.connect(place)
                return True
            except OSError:
                continue
    return False


def session_screen() -> dict[str, str]:
    """The screen of the desktop session that is open now, which desktops tell systemd when someone logs in."""
    try:
        said = subprocess.run(["systemctl", "--user", "show-environment"], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    got = dict(line.split("=", 1) for line in said.splitlines() if "=" in line)
    return {k: got[k] for k in ("DISPLAY", "XAUTHORITY", "WAYLAND_DISPLAY", "XDG_RUNTIME_DIR") if got.get(k)}


def lock_browser() -> None:
    """Start Hermes' browser helper, and the browser itself, through the lock. Raises when Hermes' code isn't what this was written for;
    the guard then refuses the browser tool instead of running it unlocked."""
    from browser import launcher
    from tools import browser_use_cli as b
    real = b._run_cli_killing_process_group
    real_spawn, has_display = launcher._spawn, launcher._has_display
    if getattr(real, "rurbot_locked", False):
        return
    parts = tuple(str(Path(m.__file__).parent) for m in (launcher, b))  # the helper loads files of Hermes from there

    def locked(cmd, code, env, timeout):
        home = rurbot_home()
        own = {str(home / "hermes" / "cache")}
        own.update(v for k, v in env.items()
                   if (k.startswith("BH_") or k == b.CREATED_TARGETS_ENV) and v.startswith("/"))
        own -= {"/", "/tmp", str(Path.home()), str(home), str(home / "hermes")}
        for k in ("BH_RUNTIME_DIR", "BH_TMP_DIR"):  # on first use; inside the lock the helper can't create them
            if env.get(k) in own:
                Path(env[k]).mkdir(parents=True, exist_ok=True, mode=0o700)
        return real([*prefix(home, extra_ro=parts, extra_rw=tuple(sorted(own)), sockets=True), *cmd], code, env, timeout)
    locked.rurbot_locked = True

    def spawn(argv, env, user_data_dir):  # so a page can't show the user's files (file://...)
        # /proc: the browser sets up its own sandbox for web pages there, and doesn't start without it. System
        # settings there stay read-only for a normal user, and the lock keeps it out of other programs' memory.
        key, argv = Path.home() / ".Xauthority", list(argv)
        if key.exists():  # where X programs look by themselves; inside the lock HOME is another folder
            env = {"XAUTHORITY": str(key), **env}
        window = "--headless=new" not in argv and screen_open(env)
        if not window and "--headless=new" not in argv:
            argv.insert(1, "--headless=new")
        return real_spawn([*prefix(rurbot_home(), extra_rw=(str(user_data_dir), "/proc"), sockets=True, screen=window,
                                   extra_ro=(env["XAUTHORITY"],) if window and env.get("XAUTHORITY") else ()), *argv],
                          env, user_data_dir)
    spawn.rurbot_locked = True

    def look_for_a_screen(env):  # Hermes asks this only when the browser should be visible, and starts it with this env
        if not screen_open(env):
            env.update(session_screen())
        return has_display(env)
    launcher._spawn, launcher._has_display = spawn, look_for_a_screen
    b._run_cli_killing_process_group = locked
