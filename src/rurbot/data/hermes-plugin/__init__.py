# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""rurbot's Hermes plugin.

0. The lock (box.py, lock.py): the assistant's commands, code, file tools and browser helper reach only its own
   folder, the wiki and folders the user shared. Linux enforces it. rurbot's own commands go through the `rurbot`
   tool, where each is listed as free, asking the user, or refused.
1. Approval guard (pre_tool_call): commands that change rurbot in a risky way go to Hermes' own
   approval prompt ("approve" directive). The model can't answer that prompt; a denial, a timeout or
   an unattended run (cron) refuses. Edits to rurbot's own settings files are blocked outright:
   changes go through `rurbot self`, which keeps a change log and an undo.
2. Standing instructions (system prompt section): how to manage itself with `rurbot self`, and,
   until the first-conversation setup is done, the guide for that conversation.

Without the lock (the user switched it off) the guard only reads command text, so it catches mistakes and simple tricks (quotes inside words, a
variable holding "rurbot", a Python list of arguments), not a determined attacker who already
controls the assistant: anything running as the user can in the end do what the user can."""

from __future__ import annotations

import ast
import hashlib
import importlib.util
import os
import re
import subprocess
import tomllib
from pathlib import Path


def _load(name: str):
    """box.py next to this file (Hermes and the tests load this file in different ways)."""
    spec = importlib.util.spec_from_file_location(f"rurbot_plugin_{name}", Path(__file__).with_name(f"{name}.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


box = _load("box")
spend = _load("spend")
learned = _load("learned")
if Path(__file__).with_name("standing.py").is_file():  # standalone copy in Hermes
    standing, redact = _load("standing"), _load("redact")
else:  # inside the rurbot package
    from rurbot import redact, standing
WINDOWS = os.name == "nt"
BROWSER_LOCKED = [False]  # set by register() once the browser helper starts through the lock

# Never allowed, whatever the approval settings (regexes on the normalized command).
BLOCK = [
    (r"\brurbot\b.*\buninstall\b|\buninstall\b.*\brurbot\b", "only the user can uninstall rurbot"),
    (r"\brurbot\s+install\b|\buv\s+tool\s+install\b.*\brurbot\b",
     "reinstalling is done by the user or by `rurbot self update`"),
    (r"\brurbot\b.*\s--source\b|\brurbot_source\b",
     "the place rurbot installs updates from can only be changed by the user, in a terminal"),
    (r"--yolo\b|\bhermes_yolo", "approvals can't be switched off"),
    (r"approvals\.mode|\bhermes\s+config\s+set\s+approvals", "approval settings can't be changed by the assistant"),
    (r"\bhermes\s+config\s+set\s+(security|memory|skills\.(guard|write_approval)|plugins)",
     "security settings can't be changed by the assistant"),
    (r"\bhermes\s+plugins\s+(disable|remove|uninstall|update)\b", "rurbot's plugins can't be switched off by the assistant"),
    (r"\bhermes\s+plugins\s+install\b", "new code plugins need the user"),
    (r"\bhermes\s+update\b", "Hermes is updated together with rurbot (`rurbot self update`)"),
    (r"\brurbot\s+panel\s+(start|_job|_restart)\b",
     "those buttons are the user's (the rurbot page and Repair); use the ordinary rurbot command instead"),
    (r"\brurbot\s+(self|memory)\s+forget\b",
     "forgetting is switched off in this version (it could delete the wrong things); offer to correct or replace "
     "the information instead, and don't delete or edit files or memories to imitate forgetting"),
]
# Sent to Hermes' approval prompt: (regex on the normalized command, what the prompt tells the user).
ASK = [
    (r"\brurbot\s+(self\s+)?update\s+apply\b", "install an upgrade of rurbot (it rolls back automatically if anything breaks)"),
    (r"\brurbot\s+update\s+rollback\b", "go back to the previous version of rurbot"),
    (r"\brurbot\s+(self\s+skill|skills)\s+accept\b", "turn on a new skill (instructions it will follow from now on)"),
    (r"\brurbot\s+self\s+project\s+add\b", "start a new project page in your wiki"),
    (r"\brurbot\s+(self\s+)?pack\s+remove\b", "remove an installed capability pack"),
    (r"\brurbot\s+self\s+set\s+network\.allow_lan\b", "change whether rurbot's web tools may reach your home network"),
    (r"\brurbot\s+self\s+set\s+upgrades\.auto_rollback\b",
     "change whether a failed upgrade is rolled back automatically"),
    (r"\brurbot\s+memory\s+rebuild\b", "rebuild its memory index from the saved snapshot"),
    (r"\brurbot\s+memory\s+extract\b",
     "send the conversations it stored without fact extraction to your memory service, to pull facts out"),
    (r"\brurbot\s+backup\s+(restore|init)\b", "restore or set up backups"),
    (r"\brurbot\s+restore\b", "replace everything with a backup (the current files are kept aside)"),
    (r"\brurbot\s+self\s+backup\s+set\s+\S*:", "send encrypted backups of your memories to another computer or service"),
    (r"\brurbot\s+setup\b", "change the AI service it uses"),
    (r"\brurbot\s+sandbox\b", "test an upgrade in a throwaway copy"),
]
_BLOCK = [(re.compile(p), why) for p, why in BLOCK]
_ASK = [(re.compile(p), what) for p, what in ASK]

# rurbot's own files, protected wherever they are named (also by a relative path after `cd`)
NAMES = ("rurbot.toml", "hindsight.env", "restic.pass", "plugins/rurbot", "state/changes", "state/rollback")
# Hermes' and rurbot's files with generic names, protected inside rurbot's folder
HOME_FILES = ("/hermes/config.yaml", "/hermes/.env", "/hermes/auth.json", "/secrets/", "/secrets",
              "/hindsight/chatgpt", "/hindsight/pgdata")
# files holding keys or sign-in tokens: even reading them needs the user's OK
SECRET_NAMES = ("hindsight.env", "restic.pass", "rurbot-backup-recovery-key")
SECRET_HOME = ("/secrets/", "/secrets", "/hermes/.env", "/hermes/auth.json", "/hindsight/chatgpt")
WRITE_TOOLS = {"write_file", "patch", "edit_file", "str_replace", "apply_patch"}
READ_TOOLS = {"read_file", "view_file", "cat_file"}
SEARCH_TOOLS = {"search_files"}
COMMAND_TOOLS = {"terminal", "process", "execute_code"}
# shell forms that change a file (after harmless redirections like 2>/dev/null are removed)
_HARMLESS_REDIRECT = re.compile(r"\d?>&\d|\d?>>?\s*/dev/null")
_WRITES = re.compile(r">|\btee\b|\bsed\s+(-[a-z]*\s+)*-[a-z]*i|\bperl\s+-[a-z]*i|\b(mv|cp|rm|rmdir|unlink|chmod|chown|"
                     r"truncate|ln|install|rsync|dd|shred)\b|open\([^)]*['\"][wa+]|write_text|write_bytes|unlink\(|"
                     r"rmtree|tomli_w|\.dump\(|os\.remove|os\.rename|shutil\.move")
# reading or copying many files at once (grep -r, find, tar, uploads)
_BULK = re.compile(r"\b(grep|egrep|fgrep)\b[^\n]*\s-[a-z]*[rR]|\b(rg|ag|ack|find|tar|zip|7z|rsync|scp)\b|"
                   r"\bcp\s+-[a-z]*[rRa]|\bcurl\b[^\n]*\s(-d|--data[a-z-]*|-F|--form|-T|--upload-file)\b|\bxargs\b")
# rurbot's folder itself or the parts holding settings and keys (the wiki in data/ and logs are fine)
# except the skills and the files the user attached: working with those is ordinary
_OPEN = rf"hermes/({'|'.join(('skills', *box.ATTACHED))})(?![^/\s])(?!\S*\.\.)"
# reading its own results is ordinary, changing them isn't
_RESULTS = re.compile(rf"\.rurbot/hermes/({'|'.join(box.RESULTS)})(?![^/\s])(?!\S*\.\.)")
_HOME_TREE = re.compile(rf"\.rurbot(/(?!{_OPEN})(hermes|secrets|hindsight|state)(/|\b|$)|/?(\s|$|\*))")
_CD_INTO_HOME = re.compile(rf"\b(cd|pushd)\s+\S*\.rurbot(?!/(data|logs)\b)(?!/{_OPEN})\S*")


def _rurbot_home() -> Path:
    if os.environ.get("RURBOT_HOME"):
        return Path(os.environ["RURBOT_HOME"])
    try:
        from hermes_constants import get_hermes_home
        return Path(get_hermes_home()).parent
    except Exception:
        return Path.home() / ".rurbot"


def _state() -> dict:
    try:
        with (_rurbot_home() / "rurbot.toml").open("rb") as f:
            return tomllib.load(f)
    except Exception:
        return {}


def _norm(cmd: str) -> str:
    """Lower case; simple variables inlined (r=rurbot; $r uninstall); quotes and escapes inside words
    dropped (rur''bot); list and call punctuation turned into spaces (['rurbot','uninstall'])."""
    s = cmd.lower()
    for name, value in re.findall(r"(?:^|[\s;&|(])([a-z_][a-z0-9_]*)=([^\s;&|)]+)", s):
        s = re.sub(r"\$\{?" + re.escape(name) + r"\}?(?![a-z0-9_])", lambda _m, v=value: v.strip("\"'"), s)
    s = re.sub(r"[\"'`\\]", "", s)
    s = re.sub(r"[,\[\](){};|&]", " ", s)
    return " ".join(s.split())


def _paths_text(raw: str) -> str:
    """The command with quotes and escapes removed, for spotting file paths. On Windows a backslash may be an escape
    (Git Bash) or part of a path, so both readings are in it."""
    text = re.sub(r"[\"'`]", "", raw.lower())
    text = " ".join([text.replace("\\", ""), *([re.sub(r"\\+", "/", text)] if WINDOWS and "\\" in text else [])])
    return text.replace("~/", "/~/")


def _show(raw: str) -> str:
    raw = " ".join(raw.split())
    return raw if len(raw) <= 240 else raw[:237] + "..."


def _approve(message: str, key: str) -> dict:
    return {"action": "approve", "message": message, "rule_key": "rurbot:" + key}


def _block(message: str) -> dict:
    return {"action": "block", "message": message}


def _is_secret(path: str) -> bool:
    return any(n in path for n in SECRET_NAMES) or (".rurbot" in path and any(p in path for p in SECRET_HOME))


def _is_protected(path: str) -> bool:
    return any(n in path for n in NAMES) or (".rurbot" in path and any(p in path for p in HOME_FILES))


def _version_before_edit(raw_path: str) -> None:
    """The assistant is about to change a file in the user's memory folder: commit that one file's current
    version first (also the user's own edits that weren't versioned yet), so git can always bring it back.
    Never blocks the edit; other staged or unstaged work is left alone."""
    try:
        data = (_rurbot_home() / "data").resolve()
        f = Path(os.path.expanduser(raw_path))
        f = (f if f.is_absolute() else Path.cwd() / f).resolve()
        rel = f.relative_to(data).as_posix()
    except (ValueError, OSError):
        return
    if not f.is_file() or rel.startswith(".git/"):
        return
    if box.nested_git(_rurbot_home()):
        return  # the nightly commit reports it
    git, env = box.git(_rurbot_home())
    env = {**os.environ, **env}
    try:
        st = subprocess.run([*git, "status", "--porcelain", "--", rel], capture_output=True, text=True, timeout=30,
                            env=env, **box.HIDDEN)
        if st.returncode != 0 or not st.stdout.strip():
            return  # not a repo, ignored by git, or already versioned as it is
        subprocess.run([*git, "add", "--", rel], capture_output=True, timeout=30, env=env, **box.HIDDEN)
        subprocess.run([*git, "commit", "-q", "--only", "-m", f"before an assistant edit: {rel}", "--", rel],
                       capture_output=True, timeout=60, env=env, **box.HIDDEN)
    except (OSError, subprocess.SubprocessError):
        return


def _new_project_page(raw_path: str) -> bool:
    """A file tool is about to create a page in wiki/projects that doesn't exist yet."""
    try:
        root = (_rurbot_home() / "data" / "wiki" / "projects").resolve()
        f = Path(os.path.expanduser(raw_path))
        f = (f if f.is_absolute() else Path.cwd() / f).resolve()
        f.relative_to(root)
    except (ValueError, OSError):
        return False
    return not f.exists()


def _file_tool(tool_name: str, args: dict):
    raw_path = str(args.get("path") or args.get("file_path") or "")
    path = raw_path.replace("\\", "/").lower()
    if not path:
        return None
    if tool_name in WRITE_TOOLS:
        if "plugins/rurbot" in path:
            return _block("rurbot's safety plugin can't be changed by the assistant.")
        if _is_protected(path) or _is_secret(path):
            return _block("rurbot's own settings are changed with `rurbot self` (it keeps a change log and an undo), "
                          "not edited directly.")
        if _RESULTS.search(path):
            return _block("Saved results stay as they are. Copy the file to your files folder and change the copy.")
        if _new_project_page(raw_path):
            return _block("A new project page is started with `rurbot self project add \"<name>\"` once the user "
                          "agreed (it gives the project its id); existing pages can be edited.")
        _version_before_edit(raw_path)
        return None
    if locked():
        if box.outside(_rurbot_home(), _as_path(raw_path)):  # Hermes would report an empty file
            return _block("You have no access to this file or folder. Tell the user, and offer to ask for its folder with "
                          "the rurbot tool: self folder share <folder> --read-only.")
        return None
    if tool_name in READ_TOOLS and _is_secret(path):
        return _approve(f"rurbot wants to read a file that holds keys or sign-ins: {path}", "read-secrets")
    if tool_name in SEARCH_TOOLS and (_is_secret(path) or _HOME_TREE.search(_RESULTS.sub("results", path.rstrip("/") + "/"))):
        return _approve(f"rurbot wants to search through its own settings folder, where keys are kept: {path}",
                        "search-settings")
    return None


def locked() -> bool:
    return not WINDOWS and (_state().get("access") or {}).get("sandbox", "on") != "off"


# Python names a page visit doesn't need: they reach files, programs or the network directly
_BROWSER_NAMES = {"open", "exec", "eval", "compile", "getattr", "setattr", "delattr", "globals", "locals", "vars",
                  "breakpoint", "os", "sys", "socket", "subprocess", "shutil", "pathlib", "Path", "importlib", "ctypes",
                  "urllib", "requests", "http", "asyncio", "multiprocessing", "signal", "builtins"}
_BROWSER_MODULES = ("json", "re", "time", "math", "datetime")
# of urllib only what turns text into addresses and back; other parts of it open addresses and files
_URL_TEXT = {"quote", "quote_plus", "unquote", "unquote_plus", "urlencode", "urljoin", "urlparse", "urlsplit", "urlunparse",
             "urlunsplit", "parse_qs", "parse_qsl"}


def _plain_browser_code(code: str) -> bool:
    """Only the helper's own functions and simple Python; anything else asks the user."""
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError):
        return False
    nodes = list(ast.walk(tree))
    url = {a.asname or a.name for n in nodes if isinstance(n, ast.Import) for a in n.names if a.name == "urllib.parse"}
    fine = {id(n.value if isinstance(n.value, ast.Name) else n.value.value) for n in nodes
            if isinstance(n, ast.Attribute) and n.attr in _URL_TEXT and ast.unparse(n.value) in url}
    for n in nodes:
        if isinstance(n, ast.Import) and any(a.name not in (*_BROWSER_MODULES, "urllib.parse") for a in n.names):
            return False
        if isinstance(n, ast.ImportFrom) and n.module not in _BROWSER_MODULES and not (
                n.module == "urllib.parse" and all(a.name in _URL_TEXT for a in n.names)):
            return False
        if isinstance(n, ast.Name) and id(n) not in fine and (n.id in _BROWSER_NAMES or n.id in url or n.id.startswith("__")):
            return False
        if isinstance(n, ast.Attribute) and (n.attr.startswith("__") or n.attr in _BROWSER_NAMES - {"open"}):
            return False
        # files and settings of the browser, and its cookies: they are the user's sign-ins
        if isinstance(n, ast.Constant) and isinstance(n.value, str) and re.search(
                r"\bfile:|\bchrome:|view-source:|get(all)?cookies|document\.cookie|cookiestore", n.value, re.I):
            return False
    return True


def _strings(value) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        value = list(value.values())
    return [s for v in value for s in _strings(v)] if isinstance(value, list) else []


# Tools that change what runs later or act outside the lock: (what the prompt says, actions that need no question of ours).
# Hermes asks by itself about connections, add-ons and everything that clicks or types.
_TOOLS_ASK = {
    "cronjob_manage": ("set up or change a task that runs on its own later", ("list", "status", "history")),
    "computer_use": ("see your screen", ("click", "double_click", "right_click", "middle_click", "drag", "scroll", "type", "key",
                                         "set_value", "focus_app", "wait")),
}


def _hermes_asks_about_tasks() -> bool:
    """It does, unless nobody can answer: then it would save the task without asking."""
    try:
        from approval.schedule_card import schedule_card_skip_reason
        return schedule_card_skip_reason(live=True) is None
    except Exception:  # noqa: BLE001
        return False


def _as_path(s: str) -> str:
    """What a tool would open for this argument: file:// links and names relative to the files folder count too."""
    if s.lower().startswith("file:"):
        from urllib.parse import unquote, urlsplit
        return unquote(urlsplit(s).path)
    if s[:1] in ("/", "~"):
        return s
    for base in (box.workspace(_rurbot_home()), Path.cwd(), Path.home()):
        try:
            if s and (base / s).exists():
                return str(base / s)
        except (OSError, ValueError):
            return ""
    return ""


def _other_tool(tool_name: str, args: dict):
    if tool_name in _TOOLS_ASK:
        what, fine = _TOOLS_ASK[tool_name]
        if str(args.get("action") or "").lower() in fine or (tool_name == "cronjob_manage" and _hermes_asks_about_tasks()):
            return None
        detail = _show(" ".join(f"{k}={v}" for k, v in args.items() if isinstance(v, (str, int, bool))))
        return _approve(f"rurbot wants to {what}:\n{detail}", tool_name)
    if tool_name == "browser_exec":
        # Hermes remembers "in a window or hidden" and the idle time from its first conversation; the pack may be newer
        try:
            from browser import session, session_cloud
            session_cloud.reset_caches()
            session.BROWSER_SESSION_INACTIVITY_TIMEOUT = session._get_session_inactivity_timeout()
        except Exception:  # noqa: BLE001  (the browser then keeps the older settings until rurbot restarts)
            pass
    if tool_name == "web_search" and importlib.util.find_spec("ddgs") is None:
        try:  # the search pack was added while this assistant was running: Hermes can move to the folder with its library
            from hermes_cli.plugins_loader import adopt_published_dependencies
            adopt_published_dependencies()
        except Exception:  # noqa: BLE001  (searching then works after a restart)
            pass
    if not locked():
        return None
    if tool_name == "browser_exec":
        if not BROWSER_LOCKED[0]:
            return _block("The browser helper couldn't be locked to rurbot's folders, so it is switched off; the "
                          "user can repair rurbot (rurbot Repair in the menu).")
        code = str(args.get("code") or "")
        if not _plain_browser_code(code):
            return _approve("rurbot wants to run code in its browser helper that does more than use web pages:\n" +
                            _show(code), "browser-code-" + hashlib.sha256(code.encode()).hexdigest()[:12])
        return None
    for s in _strings({k: v for k, v in args.items() if k != "action"}):  # pictures, videos and other media are read by Hermes itself, not through the lock
        if len(s) < 4096 and "\n" not in s and box.outside(_rurbot_home(), _as_path(s)):
            return _approve(f"rurbot wants to use a file outside the folders you shared: {s}",
                            "file-" + hashlib.sha256(s.encode()).hexdigest()[:12])
    return None


def _own_command(args: dict):
    words = box.tool_args(args)
    verdict, what = box.classify(words)
    if verdict == "no":
        return _block(f"Not allowed: {what}.")
    if verdict == "free":
        return None
    if words[:3] == ["self", "update", "apply"]:
        candidate = _state().get("upgrades", {}).get("candidate", {})
        if not candidate.get("commit") or words[3:] != ["--commit", candidate["commit"]]:
            return _block("Check for updates first, then use self update apply --commit with that exact commit.")
        what = f"install rurbot {candidate['version']}"
    if words[:3] == ["self", "skill", "accept"] and len(words) > 3:
        same = learned.by_name(learned.waiting(_rurbot_home() / "hermes")).get(words[3])
        if same:
            return _block(f"Name exactly what the user will see: self skill accept {learned.ids(same)}")
    if words[:3] == ["self", "skill", "accept"] and learned.IDS.fullmatch((words[3:] or [""])[0]):
        recs = learned.find(_rurbot_home() / "hermes", words[3])
        if not recs:
            return _block(f"No skill {words[3]} is waiting; `self skill list` shows the ones that are.")
        return _approve(f"rurbot wants to turn on something it learned (instructions it will follow from now on):\n"
                        f"{learned.text(recs)}", f"skill-{words[3]}")
    line = " ".join(words)
    # the key is the exact command: "always allow" covers only the same one again
    return _approve(f"rurbot wants to {what}:\nrurbot {line if len(line) < 1000 else line[:1000] + ' ...'}",
                    "own-" + hashlib.sha256("\0".join(words).encode()).hexdigest()[:12])


def guard(tool_name: str = "", args: dict | None = None, **_kw):
    args = args or {}
    if tool_name == "rurbot":
        return _own_command(args)
    if tool_name in WRITE_TOOLS | READ_TOOLS | SEARCH_TOOLS:
        return _file_tool(tool_name, args)
    if tool_name not in COMMAND_TOOLS:
        return _other_tool(tool_name, args)
    raw = str(args.get("command") or args.get("code") or "")
    workdir = str(args.get("workdir") or args.get("cwd") or "")
    if not raw.strip():
        return None
    cmd = _norm(raw)
    for rx, why in _BLOCK:
        if rx.search(cmd):
            return _block(f"Not allowed: {why}.")
    if tool_name == "terminal" and locked() and re.match(
            r"(\S*/)?rurbot\s+(self|backup|pack|skills|memory|doctor|update|setup|wiki)\b", cmd):
        return _block("rurbot's own commands don't work in the terminal tool: call the rurbot tool with the words "
                      "after `rurbot`.")
    if locked():
        return None  # what comes now keeps commands away from keys and settings; there Linux does that
    text = _paths_text(raw)
    wd = _paths_text(workdir)
    writes = bool(_WRITES.search(_HARMLESS_REDIRECT.sub("", text)))
    if "plugins/rurbot" in text + " " + wd and writes:
        return _block("Not allowed: rurbot's safety plugin can't be changed by the assistant.")
    for rx, what in _ASK:
        if rx.search(cmd):
            return _approve(f"rurbot wants to {what}:\n{_show(raw)}", re.sub(r"\W+", "-", what.split("(")[0]).strip("-")[:60])
    paths_seen = text + " " + (wd + "/" if wd else "")
    if _is_secret(paths_seen):
        return _approve(f"rurbot wants to run a command that reads or changes a file holding keys or sign-ins:\n"
                        f"{_show(raw)}", "secret-files")
    if _is_protected(paths_seen) and writes:
        return _approve(f"rurbot wants to change its own settings files directly (instead of with `rurbot self`, "
                        f"which keeps an undo):\n{_show(raw)}", "settings-files")
    if not writes:
        text, wd = _RESULTS.sub("results", text), _RESULTS.sub("results", wd)
    in_home_wd = ".rurbot" in wd and not re.search(rf"\.rurbot/((data|logs)\b|{_OPEN})", wd)
    if _CD_INTO_HOME.search(text) or in_home_wd:
        return _approve(f"rurbot wants to work inside its own settings folder (instead of using `rurbot self`):\n"
                        f"{_show(raw)}", "settings-folder")
    if _BULK.search(text) and _HOME_TREE.search(text):
        return _approve(f"rurbot wants to read or copy many of its own files at once (some hold keys):\n"
                        f"{_show(raw)}", "bulk-settings")
    return None


FOLDERS = """- Folders: you reach only your files folder, the wiki and folders the user shared. When a task needs another one,
  say which and why, then `rurbot self folder share <folder> [--read-only] [--days N]`; `folder list`, `folder remove`."""
# without the lock (on Windows, or switched off)
FOLDERS_OPEN = """- Folders: nothing stops you from reaching all of the user's files, so take care. Work in `rurbot-files` in their home
  folder. Before you read or change anything elsewhere that they didn't name, say which folder and why, and wait."""
SELF_GUIDE = f"""## Managing yourself (rurbot)
The user never runs commands or edits settings: you do it for them with the `rurbot` tool. Its `args` are the words
after `rurbot`: for `rurbot self status` pass ["self", "status"]. These commands don't work in the terminal.
{FOLDERS}
- `rurbot self status` shows names, uses, packs, rules, upgrade policy and recent changes (JSON).
- `rurbot self set <key> <value>`: user.name, user.aliases, user.uses, user.timezone, user.language,
  agent.name, upgrades.policy (ask|notify), upgrades.auto_rollback (yes|no), network.allow_lan (yes|no),
  model.model, memory.model, voice.voice, backup.time (HH:MM: when the daily backup runs),
  spending.monthly_limit (US dollars, for AI services that bill per use; never suggest raising it unasked).
- `rurbot self rule add "<rule>"`, `rurbot self rule list`, `rurbot self rule remove <n>`: the user's standing rules.
- `rurbot self pack add <name>... --background`, `rurbot self pack remove <name>`, `rurbot self pack list`.
- `rurbot self skill list` shows skills waiting for the user. Tell them what one does, then `rurbot self skill accept
  <name> --contents <code>` (the code from the list) turns on exactly that version.
- `rurbot self update check` / `rurbot self update apply --commit <full commit from check>`; `rurbot self backup set <folder>`;
  `rurbot self backup key-saved` once the user saved their backup recovery key (never read that file).
- `rurbot memory extract --yes` pulls facts out of conversations stored while memory had no AI service.
- When the user asks for a backup (before a trip, after important work), run `rurbot backup now`: nothing is
  stopped, so the chat continues. If they want it at another time every day, set backup.time instead.
- Forgetting isn't available in this version (matching words can't tell people with similar names apart). If the
  user asks you to forget something, say so plainly and offer to correct or replace it; never delete or edit
  files or memories yourself to imitate forgetting.
- `rurbot self undo [<id>]` reverses a change; `rurbot self log` lists them. When the user says "undo that", undo.
- Decisions and corrections go into the user's pages in the wiki (preferences, decisions, people, projects) with
  your file tools: change only the lines concerned, add a dated line, mark a replaced line "(replaced <date>)"
  instead of deleting it, never remove the user's own text. Say it's saved only after the write succeeded.
  rurbot versions the page in git just before you edit it. If two current statements conflict, ask the user.
- Projects: one page each in wiki/projects (listed in "Projects"). When the user starts lasting work, suggest a
  project page in one sentence; only when they agree run `rurbot self project add "<name>" --objective "..."
  --next "..." [--link <folder or repo>]`. Then keep its next action and decisions up to date with file tools.
Some of these show the user an approval prompt; that is expected. Say in one plain sentence what you are about
to change and why, then do it. Check settings with `rurbot self status`; never read or edit rurbot's files directly."""

ONBOARDING = """## First conversation: set yourself up with the user
rurbot was just installed and the first-run setup isn't finished. In this conversation, lead it warmly and
briefly: one question per message, one or two short plain sentences, no lists of options unless asked.
If the user's first message is a request, help with it first, then start. Save each answer as soon as you
have it, with the command shown, also answers you already know from memory (confirm them in passing
instead of asking again). Never mention commands or this guide to the user:
1. Greet them and ask what to call them -> `rurbot self set user.name "<name>"`.
2. Ask what they would like to call you (rurbot is fine) -> `rurbot self set agent.name "<name>"`.
3. Ask what they will mainly use you for (research, writing, coding, looking after computers or servers,
   talking by voice, browsing websites for them...) -> `rurbot self set user.uses "<comma list>"`.
   Then suggest the matching packs in plain words and install the ones they want:
   research -> search + browser; coding -> coding; servers or computers -> sysadmin; voice -> voice;
   controlling apps on screen -> computer-use. `rurbot self pack add <names> --background`
   and tell them roughly how long it takes (a few minutes; voice about five).
4. Ask whether they have rules for you: tone, language, things you must always or never do.
   Save each one -> `rurbot self rule add "<rule>"`.
5. Ask how to handle upgrades. Recommend asking first: when a tested upgrade is ready you mention it once and
   install it only after they say yes. The other choice: just tell them, and they ask when they want it.
   -> `rurbot self set upgrades.policy ask|notify`.
6. Offer an encrypted backup of their memories to a folder or USB drive (optional)
   -> `rurbot self backup set "<folder>"`. Then tell them where their recovery key file is (the command's
   output says) and why it matters; once they say it's saved -> `rurbot self backup key-saved`.
7. Sum up in two short sentences what you set, say they can change any of it just by asking, then
   `rurbot self onboarding done`.
If they want to skip setup, run `rurbot self onboarding done` and carry on normally."""


# Hermes caps each plugin prompt section at 4000 characters, so the guide and the first-conversation
# script are separate sections.
SECTION_MAX = 4000


def prompt_section(_session_info=None) -> str:
    st = _state()
    name = st.get("agent", {}).get("name") or "rurbot"
    guide = SELF_GUIDE if locked() else SELF_GUIDE.replace(FOLDERS, FOLDERS_OPEN)
    parts = [guide.replace("(rurbot)", f"({name})")]
    up = st.get("upgrades", {})
    if up.get("pending"):
        how = ("Tell the user once, briefly, then run `rurbot self update apply --commit <full commit>` if they agree."
               if up.get("policy", "ask") != "notify" else
               "Mention it once, briefly; the user said they will ask when they want it.")
        parts.append("## Upgrade available\n" + how + "\n" + str(up["pending"])[:1200])  # a long note is cut, not `how`
    return "\n\n".join(parts)[:SECTION_MAX]


SKILLS_GUIDE = """## Skills you write
When you work out how to do a task the user will want again, save it with `skill_manage`. It waits until the user agrees
and does nothing before. Right after saving one in a chat, say in one plain sentence what it does, then run
`rurbot self skill accept <pending_id>` (with files saved for it: all their ids, joined by commas). That shows it to the
user, who decides there. If they say no, run `rurbot skills reject <the same ids>`. Never send the user to `/skills`."""
WAITING = """

These are waiting now, from earlier work; the user doesn't know about them yet. End your first answer in this chat with one
sentence, on a line of its own, that says what they do and asks whether to turn them on, also when the user asked about
something else (never in a scheduled task):
"""


def skills_section(_session_info=None) -> str:
    waiting = learned.lines(learned.waiting(_rurbot_home() / "hermes"))
    if not waiting:
        return SKILLS_GUIDE
    out = SKILLS_GUIDE + WAITING
    for i, line in enumerate(waiting):
        if len(out) + len(line) > SECTION_MAX - 80:
            return out + f"- ... and {len(waiting) - i} more: `rurbot self skill list`"
        out += line + "\n"
    return out.rstrip()


WEB_GUIDE = """## The web
- With the browser pack, web pages open in a window the user can see. It has its own profile, which keeps sign-ins.
  When a site asks to sign in or to show you're human, ask the user to do that in this window, wait for their
  answer, then go on; never try to get around such a check.
- If `web_search` fails or finds nothing, don't repeat it: search engines often refuse programs. With the browser pack,
  open https://duckduckgo.com/?q=<words> with `browser_exec` and read the results there.
- Read web pages with `web_extract` or `browser_exec`, not with curl or a script in the terminal: many sites refuse those."""


def web_section(_session_info=None) -> str:
    return WEB_GUIDE


def setup_section(_session_info=None) -> str:
    st = _state()
    if st.get("onboarding", {}).get("done", False):
        return ""
    u = st.get("user", {})
    if u.get("name") and u.get("name_from") == "user":
        known = f"\nThey already told you their name ({u['name']}): greet them by it and go on to step 2."
    else:
        known = (f"\nThe name you have for them ({u.get('name') or 'none'}) is only their computer login: "
                 "ask in step 1.")
    return (ONBOARDING + known)[:SECTION_MAX]


CANON_HEAD = ("## {name}'s own pages (read from disk at the start of this chat)\n"
              "These are {name}'s own records and outrank anything inferred from conversations or memory. If one "
              "looks wrong or out of date, ask before relying on memory instead.\n")
CANON_ORDER = ("rules.md", "identity.md", "preferences.md", "decisions.md")
CANON_NOTE_MAX = 800  # kept free for saying which pages aren't all here


def _page_body(text: str) -> str:
    if text.startswith("---\n"):
        end = text.find("\n---\n", 4)
        if end != -1:
            text = text[end + 5:]
    text = re.sub(r"<!--.*?-->\n?", "", text, flags=re.S)
    return text.strip()


def canon_section(_session_info=None) -> str:
    """The user's own pages in wiki/me, straight from the files: a correction reaches the assistant even when the
    memory engine is down or hasn't indexed it yet."""
    me = _rurbot_home() / "data" / "wiki" / "me"
    if not me.is_dir():
        return ""
    real = me.resolve()
    st = _state()
    name = st.get("user", {}).get("name") or "the user"
    files = [me / n for n in CANON_ORDER if (me / n).is_file()]
    files += sorted(f for f in me.glob("*.md") if f.name not in CANON_ORDER + ("README.md",))
    head = CANON_HEAD.format(name=name)
    pages, missing = [], []  # (path, prompt block), (path, why the assistant doesn't see all of it)
    for f in files:
        if not f.is_file():
            continue
        rel = f"wiki/me/{f.name}"
        try:
            if f.resolve().parent != real or not real.is_relative_to(_rurbot_home().resolve()):
                missing.append((rel, "a link to a file outside the wiki, not followed"))
                continue
            body = _page_body(redact.redact(f.read_text(encoding="utf-8")))
            if f.name == "rules.md":
                lines = body.splitlines()
                body = "\n".join(lines[i] for i in standing.bullets(lines) if lines[i].strip() != "- (none yet)")
        except (OSError, UnicodeDecodeError):
            missing.append((rel, "not readable as UTF-8 text"))
            continue
        if body:
            pages.append((rel, f"\n### {rel}\n{body}\n"))
    out = head + "".join(block for _rel, block in pages)
    if not missing and len(out) <= SECTION_MAX:
        return out
    room = SECTION_MAX - len(head) - CANON_NOTE_MAX
    shown = ""
    for rel, block in pages:
        if len(block) <= room:
            shown += block
            room -= len(block)
        elif room > 200:
            end = f"\n... (cut; read the rest in {rel})\n"
            shown += block[:room - len(end)].rsplit("\n", 1)[0] + end
            missing.append((rel, "cut"))
            room = 0
        else:
            missing.append((rel, "not shown"))
    names = ""
    for i, (rel, why) in enumerate(missing):
        item = f"{rel} ({why})"
        if len(names) + len(item) > CANON_NOTE_MAX - 300:
            names += f", and {len(missing) - i} more pages in wiki/me/"
            break
        names += (", " if names else "") + item
    note = (f"IMPORTANT: you don't have all of these pages here: {names}. Before your first answer, read them with "
            f"your file tools (under {me.parent.parent.as_posix()}/); the rules and decisions in them apply in full. "
            "If one can't be read, tell the user.\n")[:CANON_NOTE_MAX]
    return head + note + shown


_PROJECT_ID = re.compile(r"^p-[0-9a-f]{8}$")


def _projects() -> list[dict]:
    """Same reading as rurbot.projects.all_projects (this plugin runs in Hermes and can't import rurbot)."""
    data = _rurbot_home() / "data"
    root = data / "wiki" / "projects"
    real = data.resolve()
    out = []
    for f in sorted(root.rglob("*.md")) if root.is_dir() else []:
        if any(p.startswith(".") for p in f.relative_to(root).parts) or f.name == "README.md" \
                or not f.resolve().is_relative_to(real):
            continue
        try:
            text = redact.redact(f.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError):
            continue
        m = re.match(r"^---\n(.*?)\n---\n", text, re.S)
        fm = {}
        for line in (m.group(1).splitlines() if m else []):
            if ":" in line and not line.startswith((" ", "\t", "-")):
                k, v = line.split(":", 1)
                fm[k.strip()] = v.strip().strip("\"'")
        if fm.get("type", "").lower() != "project" or not _PROJECT_ID.match(fm.get("id", "")):
            continue
        nxt = re.search(r"^Next action:[ \t]*(.*)$", text, re.M)
        out.append({"id": fm["id"], "title": fm.get("title") or f.stem, "status": fm.get("status") or "active",
                    "next": nxt.group(1).strip() if nxt else "", "page": f.relative_to(data).as_posix()})
    return sorted(out, key=lambda p: p["title"].lower())


PROJECTS_HEAD = """## Projects
The user's projects, one page each (paths under the memory folder). When the user refers to one ("continue the
book"), pick the project that matches; if more than one could, ask which. Read its page before working on it and
keep its next action and decisions current there. Mention another project only when the user brings it up.
Conversations about projects are kept in the user's personal memory like everything else; separate private
project memory isn't available yet, so say so plainly if the user asks for it.
"""


def projects_section(_session_info=None) -> str:
    items = _projects()
    if not items:
        return ""
    out = PROJECTS_HEAD
    for i, p in enumerate(items):
        nxt = f"; next: {p['next'][:160]}" if p["next"] else ""
        line = f"- {p['title']} ({p['id']}, {p['status']}): {p['page']}{nxt}\n"
        if len(out) + len(line) > SECTION_MAX - 120:
            out += f"- ... and {len(items) - i} more: `rurbot self project list`\n"
            break
        out += line
    return out[:SECTION_MAX]


def rurbot_command(raw_args: str = "", **_kw) -> str:
    """`/rurbot`: status and simple fixes that work without the AI (rurbot runs them, not the model)."""
    exe = _rurbot_home() / "bin" / "rurbot"
    try:
        cp = subprocess.run([str(exe), "panel", "chat", "--", *str(raw_args or "").split()[:2]],
                            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=1900, **box.HIDDEN,
                            env={**os.environ, "RURBOT_HOME": str(_rurbot_home()), "NO_COLOR": "1"})
    except (OSError, subprocess.SubprocessError) as exc:
        return f"rurbot couldn't run ({exc}). Open rurbot Repair from the menu."
    return (cp.stdout or "").strip() or (cp.stderr or "").strip()[-800:] or "No answer from rurbot."


def _connect_lock(ctx) -> None:
    """Without it Hermes has no backend called rurbot and runs no command at all, which is the safe way to fail."""
    import logging
    log = logging.getLogger("rurbot")
    try:
        ctx.register_terminal_environment_provider(box.provider())
    except Exception:  # noqa: BLE001
        log.exception("rurbot: commands can't be locked, so none will run")
    try:
        box.lock_browser()
        BROWSER_LOCKED[0] = True
    except Exception:  # noqa: BLE001
        log.exception("rurbot: the browser helper can't be locked, so it stays off")


def _search_quietly() -> None:
    """The web search's library looks up names itself, over a port open to every network. Windows then asks the person
    whether its firewall should let "Python" through. It can leave the lookup to Windows instead."""
    from plugins.web.ddgs import provider
    spawn = provider._spawn_worker
    if getattr(spawn, "rurbot", False):
        return

    def start(env):
        own = str(Path(__file__).with_name("search"))
        return spawn({**env, "PYTHONPATH": os.pathsep.join(filter(None, [own, env.get("PYTHONPATH")]))})
    start.rurbot = True
    provider._spawn_worker = start


def register(ctx):
    ctx.register_hook("pre_tool_call", guard)  # the guard first: it must load even if the rest fails
    if not os.environ.get("RURBOT_INSTALLING"):
        try:  # an interrupted installation, or Hermes' own repair, leaves a record that switches them on again
            box.own_updates(_rurbot_home() / "hermes" / "hermes-agent", False)
        except Exception:  # noqa: BLE001  (no record to correct; the health check reports it)
            pass
    if WINDOWS:
        try:
            _search_quietly()
        except Exception:  # noqa: BLE001  (searching works without it)
            pass
    if locked():
        _connect_lock(ctx)
    try:
        ctx.register_tool("rurbot", "rurbot", box.TOOL, box.run_tool, description=box.TOOL["description"])
    except Exception:  # noqa: BLE001  (the assistant then can't change rurbot; the guard check reports it)
        pass
    # without these a pay-per-use service would have no limit; `rurbot doctor` checks that they are in place
    try:
        ctx.register_middleware("llm_execution", spend.limited_call(_rurbot_home))
        ctx.register_hook("post_auxiliary_call", spend.helper_call(_rurbot_home))
        ctx.register_hook("transform_api_error_classification", spend.final_error)
    except Exception:  # noqa: BLE001  (the guard itself must still load)
        import logging
        logging.getLogger("rurbot").exception("rurbot: the spending limit isn't in place")
    cmd = getattr(ctx, "register_command", None)
    if cmd is not None:
        try:
            cmd("rurbot", rurbot_command, description="rurbot status and fixes (works without the AI)",
                args_hint="[check|backup|memory|undo <id>]")
        except Exception:  # noqa: BLE001  (an older Hermes without plugin commands: the guard still loads)
            pass
    reg = getattr(ctx, "register_system_prompt_section", None)
    if reg is None:
        return
    for sid, fn in (("rurbot.self", prompt_section), ("rurbot.skills", skills_section), ("rurbot.web", web_section),
                    ("rurbot.setup", setup_section), ("rurbot.canon", canon_section), ("rurbot.projects", projects_section)):
        try:
            reg(sid, fn, position="after_memory", max_chars=SECTION_MAX)
        except TypeError:
            reg(sid, fn)
