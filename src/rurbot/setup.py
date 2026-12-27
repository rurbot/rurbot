# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""`rurbot setup`: the one step a person does without the agent's help — choosing the AI service and
signing in. Everything else (names, packs, rules, upgrades, backup) is asked by the agent itself in
the first conversation.

Used three ways:
- beginners: `rurbot install` asks it first, or the graphical Setup drives it with `--json`;
- technical users: every choice as a flag (`--provider`, `--model`, `--memory-provider`, ...);
- later: run it again to switch service ("Change AI service" in Setup).

Keys are read from environment variables, a hidden prompt, or stdin (`--key-stdin`); never from
command-line arguments."""

from __future__ import annotations

import getpass
import os
import shutil
import sys
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from . import hermes, providers, state as state_mod
from .memory import server
from .paths import Paths
from .proc import RurbotError, event, json_mode, ok, say, step, warn
from .providers import Provider


@dataclass
class SetupOptions:
    provider: str = ""
    model: str = ""
    base_url: str = ""
    api_key_env: str = ""          # name of an env var holding the agent key
    memory_provider: str = ""      # "" = the same service, "none" = store memories without extraction
    memory_model: str = ""
    memory_key_env: str = ""
    key_stdin: bool = False        # keys arrive on stdin: agent key line, then memory key line if needed
    non_interactive: bool = False
    skip_test: bool = False
    monthly_limit: str = ""        # US dollars, for services that bill per use
    accept_unlimited: bool = False  # the user agreed to a service whose cost can't be limited


def interactive(opts: SetupOptions) -> bool:
    return not opts.non_interactive and not json_mode() and sys.stdin.isatty()


def _ask(prompt: str, default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    ans = input(f"{prompt}{suffix}: ").strip()
    return ans or default


_STDIN_LINES: list[str] | None = None


def _stdin_key() -> str:
    global _STDIN_LINES
    if _STDIN_LINES is None:
        _STDIN_LINES = [ln.strip() for ln in sys.stdin.read().splitlines()]
    return _STDIN_LINES.pop(0) if _STDIN_LINES else ""


# ------------------------------------------------------------------------------ choosing
GROUP_TITLES = {"subscription": "Use a subscription you already have",
                "key": "Use an API key", "local": "Run models on this computer", "advanced": "Advanced"}


def menu() -> list[Provider]:
    return providers.beginner_list()


def choose_interactively(paths: Paths, allow_more: bool = True) -> str:
    say("\nWhich AI should rurbot use? This is the only setup question; rurbot asks the rest itself.\n")
    items = menu()
    shown_group = ""
    for i, p in enumerate(items, 1):
        if p.group != shown_group:
            say(f"  {GROUP_TITLES.get(p.group, p.group)}:")
            shown_group = p.group
        say(f"    {i:2}. {p.label}\n        {p.blurb}")
    if allow_more:
        say("     m. More services Hermes supports (advanced)")
    while True:
        pick = _ask("\nNumber", "1").lower()
        if pick.isdigit() and 1 <= int(pick) <= len(items):
            return items[int(pick) - 1].id
        if pick == "m" and allow_more:
            return _choose_more(paths)
        say("Please type one of the numbers above.")


def _choose_more(paths: Paths) -> str:
    known = {p.hermes_provider for p in providers.PROVIDERS.values()}
    rows = [(i, label) for i, label, auth in hermes.registry_ids(paths) if auth == "api_key" and i not in known]
    if not rows:
        raise RurbotError("couldn't read Hermes' provider list; use --provider hermes:<id>")
    for n, (i, label) in enumerate(rows, 1):
        say(f"  {n:3}. {label} ({i})")
    while True:
        pick = _ask("Number")
        if pick.isdigit() and 1 <= int(pick) <= len(rows):
            return "hermes:" + rows[int(pick) - 1][0]


def resolve(paths: Paths, pid: str) -> Provider:
    """Catalog provider, or `hermes:<id>` looked up in Hermes' own registry."""
    if pid.startswith("hermes:"):
        hid = pid.split(":", 1)[1]
        entry = hermes.registry_entry(paths, hid)
        if entry is None:
            raise RurbotError(f"Hermes doesn't know a provider called {hid!r}")
        if entry.get("auth_type") not in ("api_key", ""):
            raise RurbotError(f"{entry.get('label') or hid} needs a sign-in rurbot can't drive yet; "
                              "run `rurbot hermes auth add " + hid + "` first, then `rurbot setup --provider "
                              f"hermes:{hid}`")
        p = providers.from_hermes_registry(hid, entry.get("label", ""), entry.get("key_env", ""),
                                           entry.get("base_url", ""))
        providers.register(p)
        st = state_mod.load(paths.state_file)  # so a fresh process (memory, doctor, packs) knows it too
        st.setdefault("providers_extra", {})[p.id] = {"label": entry.get("label", ""),
                                                      "key_env": entry.get("key_env", ""),
                                                      "base_url": entry.get("base_url", "")}
        state_mod.save(paths.state_file, st)
        return p
    try:
        return providers.get(pid)
    except KeyError as exc:
        raise RurbotError(str(exc)) from exc


# ------------------------------------------------------------------------------ keys and sign-in
def read_key(p: Provider, opts: SetupOptions, env_name: str = "", purpose: str = "") -> str:
    """An explicitly named key, then supplied lines in order, then the provider's default or saved key."""
    names = [n for n in (env_name, p.key_env) if n]
    if env_name and os.environ.get(env_name):
        return os.environ[env_name].strip()
    if opts.key_stdin:  # consume chat before memory even if a provider key exists in the environment
        key = _stdin_key()
        if key:
            return key
    if p.key_env and os.environ.get(p.key_env):
        return os.environ[p.key_env].strip()
    if p.key_env and not purpose:
        from . import runner
        kept = runner.read_env_file(Paths.default().hermes_home / ".env").get(p.key_env, "")
        if kept:
            verdict, msg = providers.check_key(p, kept)
            if verdict != providers.KeyCheck.BAD:
                return kept  # same service as before: keep the key already saved
            warn(f"the saved {p.label} key was refused ({msg}); a new one is needed")
    if not interactive(opts):
        raise RurbotError(f"no key for {p.label}: set {names[0] if names else 'the key variable'} "
                          "(keys are never taken as command-line arguments)")
    if p.key_url:
        say(f"Get a key here: {p.key_url}")
    while True:
        key = getpass.getpass(f"{p.label} key{purpose} (typing is hidden): ").strip()
        if not key:
            continue
        verdict, msg = providers.check_key(p, key)
        if verdict == providers.KeyCheck.BAD:
            warn(msg + " — please paste it again")
            continue
        (ok if verdict == providers.KeyCheck.OK else say)(msg)
        return key


def verify_key(p: Provider, key: str, base_url: str = "") -> None:
    verdict, msg = providers.check_key(p, key, base_url)
    event("key_check", provider=p.id, result=verdict, message=msg)
    if verdict == providers.KeyCheck.BAD:
        raise RurbotError(f"{p.label}: {msg}")
    (ok if verdict == providers.KeyCheck.OK else say)(f"{p.label}: {msg}")


def memory_chatgpt_signin(paths: Paths, timeout: float = 900) -> None:
    """Memory gets its own ChatGPT sign-in (OpenAI's documented flow for open-source apps).
    Separate from the agent's, because both refresh tokens rotate and must not share one grant."""
    import subprocess
    from .proc import log
    home = server.chatgpt_home(paths)
    if (home / "credentials.json").exists():
        ok("memory is already signed in to ChatGPT")
        return
    home.mkdir(parents=True, exist_ok=True)
    full = dict(os.environ)
    full.update(server.read_env(paths))
    full["HINDSIGHT_API_LLM_CHATGPT_HOME"] = home.as_posix()
    admin = paths.hs_venv / ("Scripts/hindsight-admin.exe" if os.name == "nt" else "bin/hindsight-admin")
    args = [str(admin), "chatgpt", "login", "--no-browser", "--enable-plan-usage"]
    log("$ " + " ".join(args))
    step("one more ChatGPT approval, this time for rurbot's memory")
    p = subprocess.Popen(args, env=full, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, text=True, errors="replace")
    import threading
    timer = threading.Timer(timeout, p.kill)  # one overall deadline, even if the sign-in hangs silently
    timer.daemon = True
    timer.start()
    assert p.stdout is not None
    for line in p.stdout:
        log(f"[memory-signin] {line.rstrip()}")
        if line.strip().startswith("http"):
            url = line.strip()
            if json_mode():
                event("signin", provider="chatgpt-memory", url=url, code="")
            else:
                say(f"Open this address in your browser and approve:\n  {url}")
                try:
                    import webbrowser
                    webbrowser.open(url)
                except Exception:
                    pass
    rc = p.wait()
    expired = not timer.is_alive() and rc != 0
    timer.cancel()
    if expired:
        raise RurbotError(f"the memory sign-in was not approved within {int(timeout // 60)} minutes; "
                          "run `rurbot setup` again")
    if rc != 0 or not (home / "credentials.json").exists():
        raise RurbotError("the memory sign-in with ChatGPT did not finish; run `rurbot setup` again")
    ok("memory signed in to ChatGPT")


# ------------------------------------------------------------------------------ models
def choose_models(paths: Paths, p: Provider, opts: SetupOptions, current: str = "") -> tuple[str, str]:
    """(chat model, memory model). *current* is the model in use when the same service is chosen again."""
    if p.local and not opts.model:
        url = opts.base_url or p.base_url
        available = providers.local_models(url)
        if not available:
            raise RurbotError(f"{p.label.split(' (')[0]} has no chat model yet: download a model in it first "
                              "(Ollama: `ollama pull llama3.2`), then choose it again")
        if p.id == "ollama":
            # Hermes refuses a model whose served window is under its minimum (64,000 tokens); many small
            # Ollama models serve 40,960. Pick one that fits, or say so before anything changes.
            windows, minimum = hermes.ollama_windows(paths, url, available)
            fits = [m for m in available if windows.get(m) is None or windows[m] >= minimum]
            if not fits:
                sizes = ", ".join(f"{m} ({windows[m]:,})" for m in available if windows.get(m))
                raise RurbotError(f"the assistant needs a model that reads at least {minimum:,} tokens at once; "
                                  f"the models in Ollama read fewer: {sizes}. Download one that reads more "
                                  "(for example `ollama pull llama3.2`), then choose Ollama again")
            available = fits
    else:
        available = hermes.model_ids(paths, p.hermes_provider) if p.hermes_provider != "custom" else []
    if current and available and current not in available:
        current = ""
    agent = opts.model or current or providers.pick_model(p.agent_model, p.agent_prefer, available)
    if not agent:
        if interactive(opts):
            agent = _ask(f"Model to use with {p.label}")
        if not agent:
            raise RurbotError(f"choose a model for {p.label} with --model")
    if available and agent not in available:
        raise RurbotError(f"{p.label} doesn't offer a model called {agent!r}; it offers: "
                          + ", ".join(available[:12]) + (" ..." if len(available) > 12 else ""))
    memory = providers.pick_model(p.memory_model, p.memory_prefer, available, otherwise=agent)
    return agent, memory


# ------------------------------------------------------------------------------ memory route
NO_MEMORY_AI = ("none", "", "", "")


def plan_memory(paths: Paths, st: dict[str, Any], p: Provider, agent_model: str, memory_model: str,
                agent_key: str, opts: SetupOptions) -> tuple[str, str, str, str | None]:
    """(memory provider id, model, base_url, key or None to keep the saved one).

    Memory uses the main service unless told otherwise. Later it is its own decision: changing the chat service
    keeps whatever memory uses now, including "none" (a person is asked whether that should change)."""
    if opts.memory_provider == "none":
        return NO_MEMORY_AI
    own_key = agent_key if p.signin == "key" and not p.local else ""
    prev = (st.get("memory") or {}).get("llm_provider") or ""
    if not opts.memory_provider and prev and (st.get("model") or {}).get("provider"):
        base = st["memory"].get("llm_base_url", "")
        same = prev == p.id and base == opts.base_url  # one service at one address: a new key is for both
        kept = (prev, st["memory"].get("llm_model", ""), base, own_key or None if same else None)
        if prev != "none":
            say(f"memory keeps using {providers.get(prev).label} (change it with `rurbot setup --memory-provider`)")
            return kept
        if not interactive(opts) or _ask("Memory has no AI service, so it keeps conversations without pulling facts "
                                         f"out of them. Let it use {p.label} too? (yes/no)", "yes").lower() not in ("y", "yes"):
            return kept
    mp = resolve(paths, opts.memory_provider) if opts.memory_provider else p
    why = providers.route_problem(mp, "memory")
    if why and opts.memory_provider:
        raise RurbotError(f"{why}; choose another service for memory, or --memory-provider none")
    if why:
        return other_memory(paths, st, p, agent_model, memory_model, agent_key, opts, p.id, why)
    if mp.id == p.id:
        return p.id, opts.memory_model or memory_model, opts.base_url or (p.base_url if p.local else ""), own_key
    if mp.id == "custom":
        raise RurbotError("memory can use your own service only together with the assistant (rurbot keeps one address "
                          "for it); choose it for both, or another service for memory")
    model = opts.memory_model or providers.pick_model(mp.memory_model, mp.memory_prefer,
                                                      hermes.model_ids(paths, mp.hermes_provider)
                                                      if mp.hermes_provider != "custom" else [])
    if not model and interactive(opts):
        model = _ask(f"Model memory should use with {mp.label}")
    if not model or not model.strip():
        raise RurbotError(f"choose the memory model with --memory-model for {mp.label}")
    key = "" if (mp.local or mp.signin != "key") else read_key(mp, opts, opts.memory_key_env, " for memory")
    if key and not mp.local:
        verify_key(mp, key)
    return mp.id, model, mp.base_url if mp.local else "", key


def other_memory(paths: Paths, st: dict[str, Any], p: Provider, agent_model: str, memory_model: str, agent_key: str,
                 opts: SetupOptions, failed: str, why: str) -> tuple[str, str, str, str | None]:
    """The service meant for memory doesn't work: offer another one, a local model, or none for now."""
    if not interactive(opts):
        event("memory_choice_needed", provider=failed, note=why)
        warn(why + ". Memories are stored as they are, without fact extraction, until you choose a service for memory "
             "(`rurbot setup --memory-provider <id>`); then `rurbot memory extract` processes what was stored.")
        return NO_MEMORY_AI
    say(f"\n{why}.\nrurbot's memory needs a model to pull facts out of conversations. Options:")
    say("  1. Use another service (DeepSeek or Gemini cost very little)")
    say("  2. Use a model on this computer (Ollama)")
    say("  3. None for now: memories are kept as they are; `rurbot memory extract` processes them later")
    pick = _ask("Number", "1")
    if pick == "2":
        model = ""
        while not model.strip():
            model = _ask("Ollama model name (for example qwen3:8b)")
        return "ollama", model.strip(), providers.get("ollama").base_url, ""
    if pick != "1":
        return NO_MEMORY_AI
    keyed = [x for x in providers.beginner_list() if x.group == "key" and x.id != failed]
    for i, x in enumerate(keyed, 1):
        say(f"  {i}. {x.label}")
    n = _ask("Number", "1")
    mp = keyed[int(n) - 1] if n.isdigit() and 1 <= int(n) <= len(keyed) else keyed[0]
    return plan_memory(paths, st, p, agent_model, memory_model, agent_key,
                       SetupOptions(memory_provider=mp.id, base_url=opts.base_url, key_stdin=opts.key_stdin))


# ------------------------------------------------------------------------------ apply
def apply(paths: Paths, st: dict[str, Any], p: Provider, agent_model: str, base_url: str, agent_key: str | None) -> None:
    from datetime import datetime, timezone
    m = st["model"]
    m.update(provider=p.id, model=agent_model, api_key_env=p.key_env, changed_at=datetime.now(timezone.utc).isoformat())
    m.pop("last_answer", None)  # an answer from the previous service proves nothing about this one
    m["base_url"] = base_url if base_url else (p.base_url if p.hermes_provider == "custom" else "")
    state_mod.save(paths.state_file, st)
    step("connecting the assistant to " + p.label)
    hermes.configure(paths, st, api_key=agent_key or None, hindsight_key=server.tenant_key(paths))
    _refresh_dependents(paths, st)


def connect_memory(paths: Paths, st: dict[str, Any], mem: tuple[str, str, str, str | None]) -> None:
    mp, mmodel, mbase, mkey = mem
    st["memory"].update(llm_provider=mp, llm_model=mmodel, llm_base_url=mbase)
    state_mod.save(paths.state_file, st)
    if mp != "none" and providers.get(mp).hs_signin == "chatgpt":
        memory_chatgpt_signin(paths)
    changed = server.configure(paths, st, llm_api_key=mkey)
    state_mod.save(paths.state_file, st)
    hs = server.ensure_running(paths, st, restart=changed)
    if hs.health():
        from .memory import ops
        ops.ensure_bank(hs, st)  # adds the memory pages once memory has a model
        waiting = ops.note_waiting(paths, st, hs) if ops.has_memory_model(st) else 0
        if waiting:
            say(f"{waiting} conversations and pages were stored without fact extraction; "
                "`rurbot memory extract` processes them with the memory service you just chose")


def _refresh_dependents(paths: Paths, st: dict[str, Any]) -> None:
    """Packs that mirror the model choice (coding, self-improvement) follow it."""
    installed = st.get("packs", {}).get("installed", [])
    if (st.get("model_gateway") or {}).get("enabled"):
        from .packs import model_gateway  # Hermes routes through it: it must point at the service chosen now
        model_gateway.install(paths, st)
    if "always-on" in installed:
        try:
            from .packs import always_on
            always_on.refresh(paths, st)  # its own copy of the keys must be the new ones
        except Exception as exc:  # a pack never blocks the provider switch
            warn(f"always-on service not updated: {exc}")
    if "coding" in installed:
        try:
            from .packs import coding
            coding.refresh(paths, st)
        except Exception as exc:  # a pack never blocks the provider switch
            warn(f"coding pack not updated: {exc}")


def live_test(paths: Paths) -> None:
    step("asking the AI for a first reply")
    try:
        out = hermes.oneshot(paths, "Reply with exactly the single word READY and nothing else.", timeout=300,
                             memory=False)
    except RurbotError as exc:
        raise RurbotError("the AI service didn't answer. Check the key or sign-in (or, for a service on this "
                          "computer, that it is running) and choose it again.\n"
                          + str(exc)[-600:]) from exc
    if "READY" not in out.upper():
        raise RurbotError("the AI service answered unexpectedly; run `rurbot doctor` for details")
    from datetime import datetime, timezone
    st = state_mod.load(paths.state_file)
    st["model"]["last_answer"] = datetime.now(timezone.utc).isoformat()
    state_mod.save(paths.state_file, st)
    ok("the AI answered")
    event("ai_ready")


# ------------------------------------------------------------------------------ entry
def run_setup(opts: SetupOptions, st: dict[str, Any] | None = None) -> int:
    paths = Paths.default()
    st = st if st is not None else state_mod.load(paths.state_file)
    if not paths.hermes_bin.exists():
        raise RurbotError("rurbot isn't installed yet; run `rurbot install`")
    now = st.get("model") or {}
    only_memory = bool(opts.memory_provider and not opts.provider and now.get("provider"))
    if only_memory:
        opts.base_url = opts.base_url or now.get("base_url", "")
    pid = opts.provider or (now["provider"] if only_memory else
                            choose_interactively(paths) if interactive(opts) else "")
    if not pid:
        raise RurbotError("choose an AI service with --provider (see `rurbot setup --list`)")
    p = resolve(paths, pid)
    event("provider", id=p.id, label=p.label)
    if (st.get("model_gateway") or {}).get("enabled"):
        why = providers.route_problem(p, "gateway")
        if why:
            raise RurbotError(f"{why}. The model gateway is on: remove it first (`rurbot pack remove model-gateway`) "
                              "or choose another service.")
    base_url = opts.base_url
    if p.id == "custom" and not base_url:
        if not interactive(opts):
            raise RurbotError("--base-url is required for a custom service")
        base_url = opts.base_url = _ask("Base URL of the OpenAI-compatible service")
    key: str | None = None
    if p.signin == "key" and not p.local:
        # a key on stdin belongs to the service that was named
        key = read_key(p, replace(opts, key_stdin=False) if only_memory else opts, opts.api_key_env)
        verify_key(p, key, base_url)
    elif p.signin == "device" and not only_memory:
        say(f"Signing in to {p.label}. Approve the request in your browser.")
        hermes.device_signin(paths, p.hermes_provider)
    agent_model, memory_model = choose_models(paths, p, opts, now.get("model", "") if now.get("provider") == p.id else "")
    mem = plan_memory(paths, st, p, agent_model, memory_model, key or "", opts)
    mem_before = (st.get("memory") or {}).get("llm_provider") or ""
    saved = _save_setup(paths)
    from . import spending

    def budget(mem, named: bool, accepted: bool = False):
        return spending.prepare(paths, st, p, agent_model, base_url, mem, opts.monthly_limit,
                                opts.accept_unlimited or accepted, _ask if interactive(opts) else None, named)
    try:
        mem = budget(mem, bool(opts.memory_provider))
    except BaseException:
        shutil.rmtree(saved, ignore_errors=True)  # nothing was changed yet
        raise
    import signal

    def _stopped(signum, frame):  # a cancelled setup (window closed, `kill`) also puts the previous setup back
        raise SystemExit(f"setup was stopped (signal {signum})")
    before = signal.signal(signal.SIGTERM, _stopped) if threading_main() else None
    try:
        apply(paths, st, p, agent_model, base_url, key)
        if not opts.skip_test:
            live_test(paths)
            st["model"] = state_mod.load(paths.state_file)["model"]  # it noted the answer there
        note = providers.get(mem[0]).memory_note if mem[0] not in ("none", mem_before) else ""
        connect_memory(paths, st, mem)
        while mem[0] != "none" and not opts.skip_test:
            label = providers.get(mem[0]).label
            step(f"asking {label} for a first reply to memory")
            why = server.llm_problem(paths, st)
            if not why:
                ok("memory's AI is connected")
                break
            why = f"memory can't use {label}: {why}"
            if not interactive(opts) and opts.memory_provider:
                raise RurbotError(why)
            if not interactive(opts) and mem[0] == mem_before:
                warn(why + ". It stays chosen; `rurbot setup --memory-provider <id>` changes it.")
                break
            mem = budget(other_memory(paths, st, p, agent_model, memory_model, key or "", opts, mem[0], why), True,
                         bool(st["spending"].get("unlimited_for")))
            note = providers.get(mem[0]).memory_note if mem[0] != "none" else ""
            connect_memory(paths, st, mem)
        if note:
            say(note)
    except BaseException as exc:
        if _restore_setup(paths, saved):
            raise RurbotError(f"{exc}\nThe previous AI service setup was put back; nothing changed.") from exc
        raise
    finally:
        shutil.rmtree(saved, ignore_errors=True)
        if before is not None:
            signal.signal(signal.SIGTERM, before)
    mem_desc = ("no fact extraction yet" if mem[0] == "none" else
                f"{providers.get(mem[0]).label if mem[0] else p.label}, model {mem[1] or memory_model}")
    ok(f"AI service: {p.label}, model {agent_model}; memory: {mem_desc}")
    return 0


def threading_main() -> bool:
    import threading
    return threading.current_thread() is threading.main_thread()


def _setup_files(paths: Paths) -> list[Path]:
    """What a provider switch rewrites (settings, keys, memory and gateway configuration)."""
    from .packs import model_gateway
    return [paths.state_file, paths.hermes_home / "config.yaml", paths.hermes_home / ".env",
            paths.hermes_home / "hindsight" / "config.json", paths.hs_env,
            model_gateway.root(paths) / "config.yaml", model_gateway.env_file(paths)]


def _save_setup(paths: Paths) -> Path:
    """Copies of what a provider switch rewrites, taken before it starts."""
    import tempfile
    d = Path(tempfile.mkdtemp(prefix="setup-", dir=str(paths.home)))
    os.chmod(d, 0o700)
    for i, f in enumerate(_setup_files(paths)):
        if f.exists():
            shutil.copy2(f, d / str(i))
    return d


def _restore_setup(paths: Paths, saved: Path) -> bool:
    """Put the previous setup back and restart memory with it. False if there was nothing to put back."""
    if not (saved / "0").exists():
        return False
    for i, f in enumerate(_setup_files(paths)):
        if (saved / str(i)).exists():
            shutil.copy2(saved / str(i), f)
    try:
        st = state_mod.load(paths.state_file)
        server.ensure_running(paths, st, restart=True)
        _refresh_dependents(paths, st)
    except Exception as exc:  # noqa: BLE001
        warn(f"the previous setup's files are back, but restarting memory failed: {exc}")
    return True


def list_text() -> str:
    lines = []
    for p in providers.beginner_list():
        lines.append(f"{p.id:12} {p.label}")
    lines.append("hermes:<id>  any API-key provider Hermes supports (`rurbot hermes auth list` shows them)")
    return "\n".join(lines)
