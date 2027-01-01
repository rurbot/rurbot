# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""A problem report: one plain text about this installation, for rurbot Repair and `rurbot report`.

The user sees and can change the text first, and only that text is saved or sent. It leaves out conversations,
memory, names, addresses and keys: most logs are not used at all, and of Hermes' errors that may quote a conversation
only the time, the kind and the place in the code are kept. Making a report must work on a broken installation, so each
part is gathered on its own."""
from __future__ import annotations

import getpass
import json
import os
import platform
import re
import socket
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from . import __version__, platform_info, progress, redact, release, state as state_mod
from .paths import Paths
from .proc import RurbotError

MAX = 50_000       # characters of a whole report: a GitHub issue takes 65,536
_SAID = 5_000      # of the user's own words
_END = 200_000     # bytes read from the end of a log
_LINK = 7_000      # of the GitHub address; it refuses much longer ones

# account names that are ordinary words in these logs; the home folder's path is hidden anyway
_COMMON = {"rurbot", "hermes", "root", "user", "admin", "administrator", "test", "home", "linux", "ubuntu", "windows",
           "desktop", "localhost"}
_HOMES = re.compile(r"(?:/home/|/Users/)[^/\s\"':,]+|[A-Za-z]:(?:\\+|/)Users(?:\\+|/)[^\\/\"'\n:]+", re.I)
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_IPV4 = re.compile(r"(?<![\d.])(?!127\.|0\.0\.0\.0)(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")
_IPV6 = re.compile(r"(?<![\w:])(?=[0-9a-f:]*::|(?:[0-9a-f]{1,4}:){5})[0-9a-f]{0,4}(?::[0-9a-f]{0,4}){2,7}(?![\w:])", re.I)

_LOGGED = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ (.*)")  # as proc.log writes it
_STEP = re.compile(r"^\S+Z progress: \w+ added \d+ MB in \d+ s$")  # as progress.step writes it
_TEXT = re.compile(r"( -[zqc]| --name| --message)(?= ).*")
_RECORD = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\S* (\w+) +(?:\[[^\]]*\] +)?([\w.]+): ?(.*)")
_FRAME = re.compile(r'^\s+File "([^"]+)", line (\d+), in (\S+)')
_RAISED = re.compile(r"^([A-Za-z_][\w.]*)(?:: (.*))?$")
# parts of Hermes whose messages can quote a conversation, a command, a file or a memory
_QUOTES = re.compile(r"^(?:agent|approval|tools|run_agent|memory|skills|mcp|cron|hindsight\w*|_hermes_user\w*|gateway\.platforms)"
                     r"(?:\.|$)")


def _account() -> tuple[str, str]:
    try:
        name = getpass.getuser()
    except (OSError, KeyError, ImportError):
        name = ""
    return name, socket.gethostname()


def clean(text: str, st: dict[str, Any]) -> str:
    """Without keys, home folders, names, addresses and the backup's place."""
    text = redact.redact(re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", text))
    repo = str((st.get("backup") or {}).get("repo") or "")
    if repo:
        text = text.replace(repo, "[backup location]")
    home = str(Path.home())
    for form in (home.replace("\\", "\\\\"), home, home.replace("\\", "/")):
        text = text.replace(form, "~")
    text = _HOMES.sub("[home folder]", text)
    text = _EMAIL.sub("[email]", text)
    text = _IPV4.sub("[address]", text)
    text = _IPV6.sub(lambda m: m.group(0) if m.group(0) == "::1" else "[address]", text)
    account, host = _account()
    person = str((st.get("user") or {}).get("name") or "")
    for names, shown in (((person, *person.split()), "[user]"), ((account,), "[user]"), ((host,), "[computer]")):
        for name in names:
            if len(name) >= 3 and name.lower() not in _COMMON:
                text = re.sub(rf"(?<!\w){re.escape(name)}(?!\w)", shown, text, flags=re.I)
    return text


def _lines(f: Path) -> list[str]:
    if not f.is_file():
        return []
    with f.open("rb") as fh:
        fh.seek(max(0, f.stat().st_size - _END))
        return fh.read().decode("utf-8", errors="replace").splitlines()


def _tail(f: Path, lines: int) -> list[str]:
    """The end of one of rurbot's logs, without sign-in codes, texts given to a command (a prompt, a commit message)
    and what Git and the database answered, which can be names of memory pages."""
    keep: list[str] = []
    show, quiet = f.is_file() and f.stat().st_size <= _END, False  # a cut log may begin in the middle of an answer
    for ln in _lines(f):
        if m := _LOGGED.match(ln):
            said = m[1]
            if said.startswith("$ "):
                program = re.split(r"[\\/]", said[2:].split(" ")[0])[-1].removesuffix(".exe")
                quiet = program in ("git", "psql") or "lock.py " in said  # rurbot runs its Git under the lock
                show = False  # further lines belong to the command itself
                ln = _TEXT.sub(r"\1 …", re.sub(r"( -m)(?= ).*", r"\1 …", ln) if quiet else ln)
                keep.append(ln[:400])
                continue
            own = said[:1] in "→✓⚠✗" or said.startswith(("WARN ", "event "))
            show = own or not quiet
        if show and ln.strip() and not re.search(r'^\{"type"|\[(?:memory-)?signin\]', ln):
            keep.append(ln[:400])
    return keep[-lines:]


def _steps(f: Path) -> list[str]:
    """What each step of the newest installation downloaded and how long it took: far above the end of the log."""
    if not f.is_file():
        return []
    with f.open(encoding="utf-8", errors="replace") as fh:
        return [ln.rstrip("\n") for ln in fh if _STEP.match(ln)][-len(progress.STEPS):]


def hermes_errors(text: str, most: int = 40) -> list[str]:
    """Hermes' warnings and errors, the same ones counted once, without what may quote a conversation."""
    seen: dict[str, list[Any]] = {}
    current: list[Any] | None = None
    private = False
    for line in text.splitlines():
        if m := _RECORD.match(line):
            when, level, source, said = m.groups()
            private = bool(_QUOTES.match(source))
            key = f"{level} {source}" + ("" if private else f": {said[:200]}")
            current = seen.pop(key, [0, "", []])
            seen[key] = current = [current[0] + 1, when, []]  # moved to the end: the newest last
        elif current is None:
            continue
        elif m := _FRAME.match(line):
            place = "/".join(m[1].replace("\\", "/").split("/")[-3:])
            current[2].append(f"    {place}:{m[2]} {m[3]}")
        elif current[2] and (m := _RAISED.match(line)):
            current[2] = current[2][-6:] + ["    " + m[1] + (f": {m[2][:200]}" if m[2] and not private else "")]
    out = []
    for key, (count, when, trace) in list(seen.items())[-most:]:
        out += [f"{when} {key}" + (f" ({count} times)" if count > 1 else ""), *trace[-8:]]
    return out


def _system() -> str:
    s = platform_info.system()
    if s == "linux":
        try:
            name = platform.freedesktop_os_release().get("PRETTY_NAME", "Linux")
        except OSError:
            name = "Linux"
        name += f", kernel {platform.release()}"
    elif s == "windows":
        name = f"Windows build {platform.version()}"
    else:
        name = f"{platform.system()} {platform.release()}"
    return f"{name}, {platform_info.arch()}"


def _about(paths: Paths, st: dict[str, Any]) -> list[str]:
    model, memory = st.get("model") or {}, st.get("memory") or {}
    return [f"rurbot {__version__}", _system(),
            *([f"screen: {os.environ.get('XDG_SESSION_TYPE') or '-'}, {os.environ.get('XDG_CURRENT_DESKTOP') or '-'}"]
              if platform_info.system() == "linux" else []),
            f"free disk space: {platform_info.disk_free_gb(paths.home):.0f} GB",
            f"Hermes {(st.get('hermes') or {}).get('commit', '')[:12] or '-'}, "
            f"Hindsight {(st.get('hindsight') or {}).get('version') or '-'}",
            f"AI service: {model.get('provider') or 'none'} {model.get('model') or ''}; "
            f"memory: {memory.get('llm_provider') or 'none'} {memory.get('llm_model') or ''}",
            f"packs: {', '.join((st.get('packs') or {}).get('installed') or []) or 'none'}"]


def _health(paths: Paths, st: dict[str, Any]) -> list[str]:
    from . import doctor
    return [f"{ {'ok': '✓', 'warn': '!', 'fail': '✗'}.get(c.status, '?')} {c.name}: {c.detail}"
            for c in doctor.checks(paths, st)]


def _last_job(paths: Paths) -> list[str]:
    from . import panel
    j = panel.job(paths)
    if not j.get("action"):
        return []
    head = f"{j.get('label')}: {j.get('state')}"
    return [head] if j.get("state") == "done" else [head, *str(j.get("output", "")).splitlines()[-60:]]


def _newest_pack_log(paths: Paths) -> list[str]:
    logs = sorted(paths.logs.glob("packs-*.log"), key=lambda f: f.stat().st_mtime)
    return _tail(logs[-1], 40) if logs else []


def build(paths: Paths, said: str = "") -> str:
    """The whole report. What the user wrote comes first and is only searched for keys."""
    try:
        st = state_mod.load(paths.state_file)
    except Exception:  # noqa: BLE001  (damaged settings: the health check below says so)
        st = state_mod.load(paths.home / "no-such-file")

    def errors() -> list[str]:
        f = paths.hermes_home / "logs" / "errors.log"
        return hermes_errors("\n".join(_lines(f)))
    parts: list[tuple[str, Callable[[], list[str]]]] = [
        ("System", lambda: _about(paths, st)),
        ("Health check", lambda: _health(paths, st)),
        ("Last action in Repair or on the rurbot page", lambda: _last_job(paths)),
        ("How long each step of the installation took", lambda: _steps(paths.logs / "install.log")),
        ("End of the installation log", lambda: _tail(paths.logs / "install.log", 60)),
        ("End of the AI service setup log", lambda: _tail(paths.logs / "setup.log", 30)),
        ("End of the newest pack log", lambda: _newest_pack_log(paths)),
        ("End of the app's start log", lambda: _tail(paths.logs / "desktop-launch.log", 30)),
        ("Hermes' warnings and errors", errors),
    ]
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    out = [f"rurbot problem report, {now}", "",
           "== What happened", redact.redact(said.strip())[:_SAID] or "(nothing written)"]
    room = MAX - _SAID - 1_000
    for title, gather in parts:
        try:
            lines = gather()
        except Exception as exc:  # noqa: BLE001  (a broken part is what the report is about)
            lines = [f"couldn't be read: {type(exc).__name__}: {exc}"]
        if lines:
            text = clean("\n".join(lines), st)
            text = text if len(text) <= 9_000 else "…" + text[-9_000:]
            text = text[:max(0, room)]
            room -= len(text) + len(title) + 5
            out += ["", f"== {title}", text]
    return "\n".join(out)[:MAX]


def save(text: str) -> Path:
    """In the home folder, where the user finds it. Never replaces an earlier one."""
    stamp = datetime.now().strftime("%Y-%m-%d-%H%M%S")
    for n in range(100):
        f = Path.home() / (f"rurbot-report-{stamp}" + (f"-{n + 1}" if n else "") + ".txt")
        try:
            with f.open("x", encoding="utf-8") as fh:
                fh.write(redact.redact(text))
            return f
        except FileExistsError:
            continue
    raise RurbotError("the report couldn't be saved in your home folder")


def _section(text: str, title: str) -> str:
    m = re.search(rf"^== {re.escape(title)}\n(.*?)(?=\n\n== |\Z)", text, re.S | re.M)
    return m[1] if m else ""


def github_url(said: str, text: str) -> str:
    """The public bug form with the short parts filled in. The logs don't fit an address: the user adds the file."""
    system = _section(text, "System").splitlines()
    fields = {"template": "bug.yml", "what": redact.redact(said.strip()),
              "doctor": "\n".join(system[:1] + [_section(text, "Health check")]).strip(),
              "system": (system[1:2] or [_system()])[0]}
    base = f"https://github.com/{release.REPOSITORY}/issues/new?"
    while len(url := base + urllib.parse.urlencode(fields)) > _LINK:
        longest = max(("what", "doctor"), key=lambda k: len(urllib.parse.quote(fields[k])))
        fields[longest] = fields[longest][:int(len(fields[longest]) * 0.8)]
    return url


class _Stay(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None  # the tester code would go along to the other address


def _open(req: urllib.request.Request, timeout: float):
    return urllib.request.build_opener(_Stay).open(req, timeout=timeout)


# Sending straight to the maintainers isn't a public feature yet: only testers they invited have a code for it.
_CODE = re.compile(r"rurbot-tester-[a-z2-7]{24}")


def _code_file(paths: Paths) -> Path:
    return paths.secrets / "tester-code"


def tester_code(paths: Paths) -> str:
    """The code this installation's user was given, once it has worked; empty for everybody else."""
    try:
        code = _code_file(paths).read_text(encoding="utf-8").strip()
    except (OSError, ValueError):
        return ""
    return code if _CODE.fullmatch(code) else ""


def _remember(paths: Paths, code: str) -> None:
    paths.secrets.mkdir(parents=True, exist_ok=True)
    f = _code_file(paths)
    f.unlink(missing_ok=True)
    with os.fdopen(os.open(f, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as fh:
        fh.write(code + "\n")


def send(paths: Paths, text: str, code: str = "") -> str:
    """Send exactly this text to the project's private inbox, as the invited tester with this code. Returns its number."""
    if not release.REPORTS:
        raise RurbotError("this version can't send reports. Save it as a file, or use GitHub")
    code = code.strip() or tester_code(paths)
    if not code:
        raise RurbotError("sending is only for invited testers so far. Save it as a file, or use GitHub")
    if not _CODE.fullmatch(code):
        raise RurbotError("that isn't a tester code. It begins with rurbot-tester- and has 24 more letters and digits")
    body = {"format": 1, "version": __version__, "text": redact.redact(text)[:MAX]}
    req = urllib.request.Request(release.REPORTS, data=json.dumps(body).encode(), method="POST", headers={
        "Content-Type": "application/json", "User-Agent": f"rurbot/{__version__}", "X-Rurbot-Tester": code})
    answer: Any = {}
    try:
        with _open(req, timeout=30) as r:
            answer = json.loads(r.read(10_000))
    except urllib.error.HTTPError as exc:  # refused, with a reason
        try:
            answer = json.loads(exc.read(10_000))
        except (OSError, ValueError):
            pass
    except (OSError, ValueError):
        pass
    answer = answer if isinstance(answer, dict) else {}
    if not re.fullmatch(r"R-\d{1,9}", str(answer.get("id"))):
        if answer.get("tester") is False:  # cancelled, or never valid
            _code_file(paths).unlink(missing_ok=True)
        why = str(answer.get("error") or "The inbox can't be reached.")[:200]
        raise RurbotError(f"the report wasn't sent. {why} Save it as a file, or try again later")
    if code != tester_code(paths):
        _remember(paths, code)
    return str(answer["id"])
