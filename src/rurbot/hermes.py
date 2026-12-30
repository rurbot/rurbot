# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""rurbot's own Hermes Agent: pinned install in RURBOT_HOME, configuration, memory plugin, persona.

Any Hermes the user already has (~/.hermes, ~/.local/bin/hermes) is left exactly as it was."""

from __future__ import annotations

import contextlib
import json
import os
import tomllib
from pathlib import Path
from typing import Any

from . import bundle as bundle_mod
from . import download, platform_info, runner, windows
from .paths import Paths
from .proc import RurbotError, ok, run, step, warn

SHIM_NAMES = ("hermes", "hermes-acp", "hermes-agent")
SOUL_BEGIN, SOUL_END = "<!-- rurbot:begin -->", "<!-- rurbot:end -->"


def env(paths: Paths) -> dict[str, str]:
    # rurbot's own launchers (e.g. the coding pack's `opencode`) come first on the agent's PATH
    path = os.pathsep.join([str(paths.bin), os.environ.get("PATH", "")])
    return {"HERMES_HOME": str(paths.hermes_home), "PATH": path,
            **runner.NO_USAGE_REPORTS}


def shim_dirs() -> list[Path]:
    dirs = [Path.home() / ".local" / "bin"]
    if platform_info.system() == "windows":
        la = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
        dirs += [la / "hermes" / "bin", la / "Programs" / "hermes", Path.home() / ".hermes" / "bin"]
    return dirs


def snapshot_shims() -> dict[str, bytes | None]:
    snap: dict[str, bytes | None] = {}
    for d in shim_dirs():
        for n in SHIM_NAMES:
            for cand in (d / n, d / f"{n}.cmd", d / f"{n}.exe", d / f"{n}.ps1"):
                snap[str(cand)] = cand.read_bytes() if cand.is_file() else None
    return snap


def restore_shims(before: dict[str, bytes | None]) -> list[str]:
    """Put every pre-existing launcher back; remove the ones the Hermes installer just added."""
    changed = []
    for path_s, content in before.items():
        p = Path(path_s)
        now = p.read_bytes() if p.is_file() else None
        if now == content:
            continue
        if content is None:
            p.unlink(missing_ok=True)
        else:
            p.write_bytes(content)
        changed.append(path_s)
    return changed


def installed_commit(paths: Paths) -> str:
    if not (paths.hermes_agent / ".git").exists():
        return ""
    cp = run(["git", "-C", str(paths.hermes_agent), "rev-parse", "HEAD"], check=False, capture=True)
    return cp.stdout.strip() if cp.returncode == 0 else ""


def _record(paths: Paths) -> dict[str, Any]:
    """Hermes' record of how it was installed. Its installer writes it last: {} means it didn't finish."""
    try:
        got = json.loads((paths.hermes_agent / "install-stamp.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


def version_check(paths: Paths, bundle: dict[str, Any]) -> tuple[str, str]:
    h, have = bundle["hermes"], installed_commit(paths)
    if have != h["commit"]:
        return "fail", f"Hermes commit {have[:10] or 'missing'} != bundle {h['commit'][:10]}"
    if _record(paths).get("updateMechanism") != "external":
        return "fail", ("Hermes could update itself to a version rurbot doesn't work with; \"Repair the installation\" "
                        "in rurbot Repair switches that off")
    return "ok", f"{h['tag']} ({have[:10]})"


def own_updates(paths: Paths, on: bool) -> None:
    from . import access
    if on and not (paths.hermes_agent / "install-stamp.json").exists():
        return
    try:
        access.box().own_updates(paths.hermes_agent, on)
    except (OSError, ValueError, AttributeError) as exc:
        if not on:
            warn(f"couldn't switch off Hermes' own updates ({exc}); don't use its update button")


def install(paths: Paths, bundle: dict[str, Any]) -> str:
    h = bundle["hermes"]
    if installed_commit(paths) == h["commit"] and paths.hermes_bin.exists() and _record(paths):
        own_updates(paths, False)
        ok(f"Hermes Agent {h['tag']} already installed")
        return h["commit"]
    step(f"installing Hermes Agent {h['tag']} (official installer, pinned to {h['commit'][:10]}); this can take 5 to 20 minutes")
    cache = paths.home / "cache"
    before, user_path = snapshot_shims(), windows.user_path()
    own_updates(paths, True)
    installer_env = {**env(paths), "RURBOT_INSTALLING": "1"}  # rurbot's plugin then leaves Hermes' record alone
    try:
        if platform_info.system() == "windows":
            script = download.fetch(bundle_mod.hermes_url(bundle, "install_ps1"), cache / "install-hermes.ps1",
                                    h.get("install_ps1_sha256"))
            run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script),
                 "-Commit", h["commit"], "-HermesHome", str(paths.hermes_home), "-NonInteractive",
                 "-SkipBrowser", "-SkipComputerUse", "-NoGatewayService"], env=installer_env, quiet=True, timeout=3600)
        else:
            script = download.fetch(bundle_mod.hermes_url(bundle), cache / "install-hermes.sh", h.get("install_sh_sha256"))
            args = ["bash", str(script), "--commit", h["commit"], "--hermes-home", str(paths.hermes_home),
                    "--dir", str(paths.hermes_agent), "--non-interactive", "--skip-browser", "--skip-computer-use",
                    "--no-gateway-service"]
            try:
                run(args, env=installer_env, quiet=True, timeout=3600)
            except RurbotError as exc:  # its own downloads may hit a busy server; once more after a pause
                import time
                warn(f"Hermes' installer stopped ({str(exc)[:200]}); trying again in 30 seconds")
                time.sleep(30)
                run(args, env=installer_env, quiet=True, timeout=3600)
    finally:
        windows.restore_user_path(user_path, str(paths.hermes_home / "bin"))
        restored = restore_shims(before)
        if restored:
            ok("kept your existing command-line launchers unchanged" if any(before[p] for p in restored)
               else "removed Hermes' global launcher (use `rurbot` instead)")
    got = installed_commit(paths)
    if got != h["commit"]:
        raise RurbotError(f"Hermes install ended on commit {got[:10] or 'none'}, expected {h['commit'][:10]}")
    if not paths.hermes_bin.exists():
        raise RurbotError(f"Hermes launcher missing at {paths.hermes_bin}")
    own_updates(paths, False)
    ok(f"Hermes Agent {h['tag']} installed")
    return got


def add_office_tools(paths: Paths) -> None:
    """The libraries of Hermes' own Word, Excel, PowerPoint and PDF skills, put into Hermes' program folder by its package
    manager. Otherwise the skills fetch them on first use, into a folder the lock doesn't let them change."""
    try:
        hermes(paths, "pm", "install", "--extra", "documents", "--extra", "documents-pdf", timeout=1800)
    except RurbotError as exc:
        warn(f"the parts for Word, Excel and PDF files couldn't be added ({str(exc)[:200]}); \"Repair the installation\" "
             "in rurbot Repair tries again")


def hermes_python(paths: Paths) -> Path | None:
    """The Python interpreter of Hermes' current environment (for probing optional packages).

    Hermes' package manager keeps environments under HERMES_HOME/installs/<id>/environments/<gen>/venv;
    the most recently modified one is current."""
    cands = []
    for venv in paths.hermes_home.glob("installs/*/environments/*/venv"):
        for py in (venv / "bin" / "python", venv / "Scripts" / "python.exe"):
            if py.exists():
                cands.append((venv.stat().st_mtime, py))
    return max(cands)[1] if cands else None


def hermes(paths: Paths, *args: str, capture: bool = True, check: bool = True, timeout: float | None = 600,
           input_text: str | None = None, extra_env: dict[str, str] | None = None, cwd: Path | None = None):
    return run([str(paths.hermes_bin), *args], env={**env(paths), **(extra_env or {})}, capture=capture, check=check,
               timeout=timeout, input_text=input_text, cwd=cwd)


def _yaml_value(v: Any) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (list, dict)):
        return json.dumps(v)
    return str(v)


# Active recordings of setting changes ({key: {"old": before, "new": after}}): a pack install records what it
# changes, so removing the pack puts back exactly that (see packs.install/remove).
_recordings: list[dict[str, dict[str, Any]]] = []
_recording_callbacks: list[Any] = []


@contextlib.contextmanager
def recording(on_change: Any = None):
    """*on_change(rec)* runs after each change, so a process that dies halfway has still saved what it did."""
    rec: dict[str, dict[str, Any]] = {}
    _recording_callbacks.append(on_change)
    _recordings.append(rec)
    try:
        yield rec
    finally:
        i = next(n for n, r in enumerate(_recordings) if r is rec)  # nested ones can be equal
        _recordings.pop(i)
        _recording_callbacks.pop(i)


def config_set(paths: Paths, key: str, value: Any) -> None:
    old = get_key(read_config(paths), key) if _recordings else None
    with runner.writing(paths.hermes_home / "config.yaml"):
        hermes(paths, "config", "set", key, _yaml_value(value))
    _note_setting(paths, key, old)


def _note_setting(paths: Paths, key: str, old: Any) -> None:
    if _recordings:
        new = get_key(read_config(paths), key)
        for rec, cb in zip(_recordings, _recording_callbacks):
            rec.setdefault(key, {"old": old})["new"] = new
            if cb:
                cb(rec)


def config_unset(paths: Paths, key: str) -> None:
    old = get_key(read_config(paths), key) if _recordings else None
    with runner.writing(paths.hermes_home / "config.yaml"):
        hermes(paths, "config", "unset", key)
    _note_setting(paths, key, old)


def read_config(paths: Paths) -> dict[str, Any]:
    import yaml
    f = paths.hermes_home / "config.yaml"
    return yaml.safe_load(f.read_text()) if f.exists() else {}


def get_key(cfg: dict[str, Any], dotted: str) -> Any:
    cur: Any = cfg
    for part in dotted.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


def load_policy() -> dict[str, Any]:
    with bundle_mod.data_file("policy.toml").open("rb") as f:
        return tomllib.load(f)


# Tools that Hermes shows only after a search for them, up to three steps. This is its own list (tools.tool_search.defer)
# without session_search: the assistant seldom took those steps to search old chats, so answers were missed.
HIDDEN_TOOLS = ("computer_use", "image_generate", "todo_list", "process_manage", "cronjob_manage", "browser_vault",
                "text_to_speech", "drive_preview", "gui_tour", "desktop_preview", "annotate_preview", "manage_catalog",
                "show_tip", "desktop_project", "close_terminal", "set_theme", "read_terminal", "read_window_below",
                "focus_pane")


def desired_settings(st: dict[str, Any]) -> dict[str, Any]:
    pol = load_policy()
    want: dict[str, Any] = dict(pol["hermes"])
    want["approvals.deny"] = pol["deny"]["patterns"]
    m = st["model"]
    from . import access, providers
    want.update(access.settings(st))
    want["security.allow_private_urls"] = st.get("network", {}).get("allow_lan", False)
    want["web.keyless_rescue"] = True  # Hermes' default, written out: rurbot up to 0.1.0a9 saved False
    want["tools.tool_search.defer"] = list(HIDDEN_TOOLS)
    want["skills.create_dir"] = None  # filled by caller with a path
    want["skills.external_dirs"] = None  # filled by caller with paths
    want["timezone"] = st["user"].get("timezone") or None
    if not m.get("provider"):
        return want  # AI service not chosen yet (`rurbot setup` does it)
    p = providers.get(m["provider"])
    want["model.default"] = m["model"]
    gw = st.get("model_gateway") or {}
    if gw.get("enabled"):
        # every model call goes through rurbot's local LiteLLM gateway (model-gateway pack)
        want["model.provider"] = "rurbot"
        want["providers.rurbot.base_url"] = gw["base_url"]
        want["providers.rurbot.key_env"] = "RURBOT_GATEWAY_KEY"
        want["model.default"] = "rurbot-main"
    elif p.hermes_provider == "custom":
        # Hermes reads keys for a custom endpoint from a named provider entry
        want["model.provider"] = "rurbot"
        want["providers.rurbot.base_url"] = m.get("base_url") or p.hs_base_url
        want["providers.rurbot.key_env"] = p.key_env or "RURBOT_LOCAL_KEY"
    else:
        want["model.provider"] = p.hermes_provider
    return want


def write_env_values(paths: Paths, values: dict[str, str]) -> None:
    f = paths.hermes_home / ".env"
    cur = runner.read_env_file(f)
    if _recordings:  # a pack install: note which keys it set, never their values (see packs.install/remove)
        import hashlib
        for k, v in values.items():
            if not v:
                continue
            for rec, cb in zip(_recordings, _recording_callbacks):
                entry = rec.setdefault(f"env:{k}", {"env": True, "was_set": k in cur, "keep": cur.get(k, "")})
                entry["new_sha"] = hashlib.sha256(v.encode()).hexdigest()
                if cb:
                    cb(rec)
    cur.update({k: v for k, v in values.items() if v})
    runner.write_env_file(f, cur)


def configure(paths: Paths, st: dict[str, Any], api_key: str | None, hindsight_key: str) -> None:
    step("configuring Hermes for rurbot (model, memory, security policy)")
    want = desired_settings(st)
    want["skills.create_dir"] = paths.skills.as_posix()
    want["skills.external_dirs"] = external_skill_dirs(paths)
    for k, v in want.items():
        if v is None:
            continue
        config_set(paths, k, v)
    from . import access, providers
    if not access.LOCKS_HERE:  # with the lock, its first command makes the folder
        access.workspace(st).mkdir(parents=True, exist_ok=True)
    values = {"HINDSIGHT_API_KEY": hindsight_key, **runner.NO_USAGE_REPORTS}
    if st["model"].get("provider"):
        p = providers.get(st["model"]["provider"])
        if api_key and p.key_env:
            values[p.key_env] = api_key
        if p.local:
            values["RURBOT_LOCAL_KEY"] = "no-key-required"
    write_env_values(paths, values)
    from . import brand
    brand.write_skin(paths, st)
    ok("Hermes configured")


def external_skill_dirs(paths: Paths) -> list[str]:
    return [(paths.home / "skills-bundled").as_posix(), (paths.home / "skills-packs").as_posix()]


def install_bundled_skills(paths: Paths) -> int:
    """Copy rurbot's own skills (component scout, memory wiki, ...) where Hermes reads them."""
    import shutil
    src = bundle_mod.data_file("skills")
    dest = paths.home / "skills-bundled"
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(src, dest)
    (paths.home / "skills-packs").mkdir(exist_ok=True)
    return sum(1 for _ in dest.rglob("SKILL.md"))


def plugin_settings_file(paths: Paths) -> Path:
    return paths.hermes_home / "hindsight" / "config.json"


def write_plugin_config(paths: Paths, st: dict[str, Any]) -> None:
    f = plugin_settings_file(paths)
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(plugin_config(paths, st), indent=2) + "\n")


def plugin_config(paths: Paths, st: dict[str, Any]) -> dict[str, Any]:
    from .memory import server
    # Leaves out what doesn't fit the message at all. Kept low, because a stricter score also drops facts that are needed.
    # Only the ONNX re-ranker gives such scores: with "rrf" Hindsight would drop facts by their rank.
    lowest = {"recall_min_scores": {"reranker": 0.01}} if server.reranker(st) == "onnx" else {}
    return {
        "mode": "local_external",
        "api_url": f"http://127.0.0.1:{st['memory']['port']}",
        "bank_id": st["memory"]["bank"],
        "timeout": 120,
        "memory_mode": "hybrid",
        "auto_recall": True,
        "auto_retain": True,
        "recall_sync": True,  # facts for this message; upstream's default brings those for the message before
        **lowest,
        "recall_budget": "mid",
        "reflect_budget": "low",
        "recall_types": "observation,world,experience",
        "session_context": "mental_model:user-profile,mental_model:active-projects",
        "retain_context": "conversation between rurbot (the assistant) and the user",
        "retain_source": "rurbot-hermes",
        "mirror_builtin_memory": False,
        "page_tools": True,
    }


def plugin_revision(paths: Paths, name: str) -> str | None:
    """The commit a plugin is held at (installed with --ref), from Hermes' own install record; else None."""
    f = paths.hermes_home / "plugins" / ".install-metadata.json"
    try:
        rec = json.loads(f.read_text(encoding="utf-8-sig")).get(name)
    except (OSError, ValueError):
        return None
    if isinstance(rec, dict) and rec.get("pinned") is True and isinstance(rec.get("revision"), str):
        return rec["revision"].lower()
    return None


def install_memory_plugin(paths: Paths, bundle: dict[str, Any], st: dict[str, Any]) -> None:
    name = bundle["hermes"]["memory_plugin"]
    ref = bundle["hermes"]["memory_plugin_ref"]
    held = plugin_revision(paths, name)
    if held != ref:
        cp = hermes(paths, "plugins", "list", check=False)
        present = name in (cp.stdout or "")
        step("installing the Hindsight memory plugin into Hermes" if not present
             else "pinning the Hindsight memory plugin to the tested version")
        hermes(paths, "plugins", "install", name, "--ref", ref, "--enable", "--yes-deps",
               *(("--force",) if present else ()), timeout=1200)
        if plugin_revision(paths, name) != ref:
            raise RurbotError(f"the memory plugin did not install at the tested revision {ref[:10]}")
    write_plugin_config(paths, st)
    ok("memory plugin connected to rurbot's memory server")


def soul_section(paths: Paths, st: dict[str, Any]) -> str:
    name = st["user"].get("name") or "the user"
    me = (st.get("agent") or {}).get("name") or "rurbot"
    data = paths.data.as_posix()
    uses = ", ".join(st["user"].get("uses") or []) or "not said yet"
    lang = st["user"].get("language") or "en"
    return f"""{SOUL_BEGIN}
## You are {me}

You are {me}, {name}'s long-term personal assistant. You run on their own computer and will work
with them for years, so continuity matters: remember, follow their preferences, get better at their
recurring tasks. They mainly use you for: {uses}. Speak their language ({lang}) unless asked otherwise.

Follow the current standing rules in wiki/me/rules.md supplied with the user's own pages. They override inferences.

Memory
- Long-term memory is automatic. Use `hindsight_recall` for facts, `hindsight_reflect` for synthesis,
  and the page tools for the user's profile, projects, environment and procedures.
- Facts from memory come with each message. If they answer a question about the past clearly, answer. If they
  don't, use `session_search` in the old chats with the two or three rarest words, once or twice. Only then say
  that nothing is known.
- The user's own canon is the wiki at {data}/wiki (Markdown in git). When the user states something
  durable about themselves, a project or a person, offer to write or update a page there.
- Never store secret values (passwords, keys, tokens) anywhere. Suggest a password manager instead.

Looking after yourself
- The user never has to configure anything: you change your own setup with `rurbot self` (see the
  "Managing yourself" section). Most changes can be undone.
- Skills you create are saved in {data}/skills and versioned in git. Prefer improving an existing
  skill over creating a near-duplicate.
- Capability packs (`rurbot self pack list`): voice, browser, computer use, search, coding, sysadmin,
  gateway, local models. Suggest one when a task needs it and install it when the user agrees.
{SOUL_END}
"""


def write_soul(paths: Paths, st: dict[str, Any]) -> None:
    f = paths.hermes_home / "SOUL.md"
    cur = f.read_text(encoding="utf-8") if f.exists() else ""
    section = soul_section(paths, st)
    if SOUL_BEGIN in cur and SOUL_END in cur:
        pre, rest = cur.split(SOUL_BEGIN, 1)
        post = rest.split(SOUL_END, 1)[1].lstrip("\n")
        new = pre.rstrip() + "\n\n" + section + post
    else:
        new = (cur.rstrip() + "\n\n" if cur.strip() else "") + section
    with runner.writing(f):
        f.write_text(new, encoding="utf-8")


def _hermes_py(paths: Paths, code: str, timeout: float = 90) -> str:
    """Run a snippet inside Hermes' own Python (reads its provider registry and model catalog)."""
    py = hermes_python(paths)
    if py is None:
        return ""
    cp = run([str(py), "-c", code], env=env(paths), cwd=paths.hermes_agent, capture=True, check=False,
             timeout=timeout)
    return (cp.stdout or "").strip().splitlines()[-1] if cp.returncode == 0 and (cp.stdout or "").strip() else ""


def model_ids(paths: Paths, hermes_provider: str) -> list[str]:
    """Hermes' current model list for a provider (live when reachable, else its built-in list)."""
    code = ("import json,sys\nfrom hermes_cli.models import provider_model_ids\n"
            f"print(json.dumps(provider_model_ids({hermes_provider!r})))")
    try:
        out = _hermes_py(paths, code)
        ids = json.loads(out) if out else []
        return [i for i in ids if isinstance(i, str)]
    except (ValueError, RurbotError):
        return []


def ollama_windows(paths: Paths, base_url: str, models: list[str]) -> tuple[dict[str, int | None], int]:
    """({model: the window Ollama serves it with}, Hermes' minimum), both from Hermes' own code: the same
    numbers Hermes checks when it starts a conversation. Unknown windows are None."""
    code = ("import json\nfrom agent.model_metadata import MINIMUM_CONTEXT_LENGTH, query_ollama_num_ctx\n"
            f"ms = {models!r}\nout = {{}}\n"
            "for m in ms:\n"
            "    try:\n"
            f"        out[m] = query_ollama_num_ctx(m, {base_url!r})\n"
            "    except Exception:\n"
            "        out[m] = None\n"
            "print(json.dumps([out, MINIMUM_CONTEXT_LENGTH]))")
    try:
        sizes, minimum = json.loads(_hermes_py(paths, code))
        return {k: (int(v) if v else None) for k, v in sizes.items()}, int(minimum)
    except (ValueError, TypeError, RurbotError):
        return {}, 64_000


def registry_entry(paths: Paths, hermes_provider: str) -> dict[str, str] | None:
    """(label, key_env, base_url, auth_type) of a provider in Hermes' registry, or None."""
    code = ("import json\nfrom hermes_cli.auth import PROVIDER_REGISTRY as R\n"
            f"c=R.get({hermes_provider!r})\n"
            "print(json.dumps(None if c is None else {'label': getattr(c,'name',''), "
            "'key_env': (list(getattr(c,'api_key_env_vars',()) or ['']))[0], "
            "'base_url': getattr(c,'inference_base_url','') or '', 'auth_type': getattr(c,'auth_type','')}))")
    try:
        out = _hermes_py(paths, code)
        return json.loads(out) if out else None
    except (ValueError, RurbotError):
        return None


def registry_ids(paths: Paths) -> list[tuple[str, str, str]]:
    """Every API-key provider Hermes knows: (id, label, auth_type)."""
    code = ("import json\nfrom hermes_cli.auth import PROVIDER_REGISTRY as R\n"
            "print(json.dumps([(k, getattr(c,'name',''), getattr(c,'auth_type','')) for k,c in R.items()]))")
    try:
        out = _hermes_py(paths, code)
        return [tuple(x) for x in json.loads(out)] if out else []
    except (ValueError, RurbotError):
        return []


_ANSI = __import__("re").compile(r"\x1b\[[0-9;]*[A-Za-z]")


def device_signin(paths: Paths, hermes_provider: str, timeout: float = 900) -> None:
    """Sign in to a subscription with Hermes' device-code flow (`hermes auth add <provider>`).

    Terminal: Hermes' own instructions are shown as they come. Setup (JSON mode): the address and the
    code are sent as one `signin` event so the window can show them and open the browser."""
    import re
    import subprocess
    from .proc import event, json_mode, log
    args = [str(paths.hermes_bin), "auth", "add", hermes_provider, "--no-browser"]
    log("$ " + " ".join(args))
    full = dict(os.environ)
    full.update(env(paths))
    proc_ = subprocess.Popen(args, env=full, stdin=subprocess.DEVNULL if json_mode() else None,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
    import threading
    timer = threading.Timer(timeout, proc_.kill)  # one overall deadline, even if the sign-in hangs silently
    timer.daemon = True
    timer.start()
    url = code = ""
    want_url = want_code = False
    sent = False
    assert proc_.stdout is not None
    for raw in proc_.stdout:
        line = _ANSI.sub("", raw).rstrip()
        log(f"[signin] {line}")
        if not json_mode():
            print(raw, end="", flush=True)
        low = line.lower()
        if "open this url" in low:
            want_url = True
            continue
        if "enter this code" in low:
            want_code = True
            continue
        m = re.search(r"https?://\S+", line)
        if want_url and m:
            url, want_url = m.group(0), False
        elif want_code and line.strip():
            code, want_code = line.strip(), False
        if url and code and not sent:
            event("signin", provider=hermes_provider, url=url, code=code)
            sent = True
    rc = proc_.wait()
    expired = not timer.is_alive() and rc != 0
    timer.cancel()
    if expired:
        raise RurbotError(f"sign-in was not approved within {int(timeout // 60)} minutes; run setup again")
    if rc != 0:
        raise RurbotError("sign-in did not finish. Try again, and approve the request in your browser.")
    from .proc import ok as _ok
    _ok("signed in")


def oneshot(paths: Paths, prompt: str, timeout: float = 600, memory: bool = True) -> str:
    """One question, one answer. memory=False: a check that must leave nothing in the user's memory
    (Hermes' --ignore-rules mode: no memory provider, no context files)."""
    cp = hermes(paths, "-z", prompt, timeout=timeout, extra_env=None if memory else {"HERMES_IGNORE_RULES": "1"})
    return (cp.stdout or "").strip()


def drift(paths: Paths, st: dict[str, Any]) -> list[str]:
    """Policy keys whose current value differs from what rurbot enforces."""
    cfg = read_config(paths)
    want = desired_settings(st)
    want["skills.create_dir"] = paths.skills.as_posix()
    want["skills.external_dirs"] = external_skill_dirs(paths)
    out = []
    for k, v in want.items():
        if v is None:
            continue
        have = get_key(cfg, k)
        if k == "approvals.deny":
            missing = set(v) - set(have or [])
            if missing:
                out.append(f"{k}: missing {sorted(missing)}")
        elif have != v:
            out.append(f"{k}: is {have!r}, should be {v!r}")
    return out


__all__ = ["install", "configure", "install_memory_plugin", "write_soul", "oneshot", "drift", "hermes", "warn"]
