# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""`rurbot install`: preflight, first-run wizard, and an idempotent install/repair pipeline."""

from __future__ import annotations

import getpass
import os
import shutil
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import __version__, backup, bundle as bundle_mod, datarepo, download, hermes, platform_info, proc, progress
from . import schedule, state as state_mod, windows
from .memory import ops, server
from .paths import Paths
from .proc import RurbotError, ok, say, step, warn

MIN_DISK_GB = 8.0        # a new install: measured 5.7 GB without optional packs, plus 1.7 GB for the voice pack
MIN_DISK_REPAIR_GB = 2.0  # an install that is already there: room to download and unpack the app again


@dataclass
class Options:
    non_interactive: bool = False
    advanced: bool = False          # technical users: also ask name, LAN, backup, packs, memory service
    defer_provider: bool = False    # graphical Setup: install first, `rurbot setup` signs in afterwards
    no_open: bool = False           # don't open the desktop app / chat at the end
    name: str = ""
    aliases: list[str] = field(default_factory=list)
    provider: str = ""
    model: str = ""
    memory_provider: str = ""
    memory_model: str = ""
    memory_key_env: str = ""
    base_url: str = ""
    api_key_env: str = ""
    key_stdin: bool = False
    skip_test: bool = False
    monthly_limit: str = ""
    accept_unlimited: bool = False
    allow_lan: bool | None = None
    timezone: str = ""
    backup_repo: str = ""
    no_schedule: bool = False
    packs: list[str] | None = None   # None = none now; the agent offers packs in the first conversation


# ------------------------------------------------------------------------------ preflight
def preflight(paths: Paths) -> None:
    good, what = platform_info.supported()
    if not good:
        raise RurbotError(f"this computer is not supported: {what}")
    ok(f"platform: {what} ({platform_info.arch()})")
    windows.check_names(paths)
    missing = [t for t in ("git",) + (("curl",) if platform_info.system() != "windows" else ()) if not shutil.which(t)]
    if missing:
        raise RurbotError(f"missing required tools: {', '.join(missing)} — install them and run again")
    if not platform_info.has_libatomic():
        raise RurbotError("missing system library libatomic.so.1 (needed by Hermes' bundled Node.js).\n"
                          f"Fix: {platform_info.libatomic_hint()}  — then run `rurbot install` again")
    free = platform_info.disk_free_gb(paths.home)
    need = MIN_DISK_REPAIR_GB if paths.state_file.exists() else MIN_DISK_GB
    if free < need:
        raise RurbotError(f"only {free:.1f} GB free; rurbot needs {need:.0f} GB"
                          + (" (about 6 GB without the voice pack)" if need == MIN_DISK_GB else "")
                          + f". Free up {need - free:.1f} GB, then run the same command again")
    ok(f"{free:.0f} GB free disk")
    if (Path.home() / ".hermes").exists() and paths.hermes_home != Path.home() / ".hermes":
        ok("an existing Hermes install was found in ~/.hermes; rurbot keeps its own copy and will not touch it")


# ------------------------------------------------------------------------------ wizard
def detect_timezone() -> str:
    tz = os.environ.get("TZ", "")
    if tz and "/" in tz:
        return tz
    if windows.WINDOWS:
        return windows.timezone()
    lt = Path("/etc/localtime")
    if lt.is_symlink():
        target = str(lt.resolve())
        if "zoneinfo/" in target:
            return target.split("zoneinfo/", 1)[1]
    tzf = Path("/etc/timezone")
    if tzf.exists():
        return tzf.read_text().strip()
    return ""


def _ask(prompt: str, default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    ans = input(f"{prompt}{suffix}: ").strip()
    return ans or default


def _ask_yes(prompt: str, default: bool = False) -> bool:
    ans = input(f"{prompt} [{'Y/n' if default else 'y/N'}]: ").strip().lower()
    return default if not ans else ans.startswith("y")


def basics(st: dict[str, Any], opts: Options) -> None:
    """Settings that never need a question: the agent asks for names in the first conversation."""
    u = st["user"]
    if opts.name:
        u["name"], u["name_from"] = opts.name, "user"
    elif not u["name"]:
        u["name"], u["name_from"] = getpass.getuser(), "login"  # a placeholder: the assistant asks
    if opts.aliases:
        u["aliases"] = opts.aliases
    u["timezone"] = opts.timezone or u["timezone"] or detect_timezone()
    u["language"] = u.get("language") or "en"
    if opts.backup_repo:
        backup.set_location(st, opts.backup_repo)


def advanced_questions(st: dict[str, Any], opts: Options) -> None:
    """`--advanced`: the choices beginners leave to the agent, asked up front."""
    u = st["user"]
    say("\nAdvanced setup (Enter keeps the suggestion).\n")
    u["name"] = _ask("Your name", u["name"])
    u["name_from"] = "user"
    raw = _ask("Other names people use for you (comma separated, optional)", ", ".join(u["aliases"]))
    u["aliases"] = [a.strip() for a in raw.split(",") if a.strip()]
    u["timezone"] = _ask("Time zone", u["timezone"])
    if opts.allow_lan is None:
        opts.allow_lan = _ask_yes("Let the assistant's web tools reach your home network / homelab (private IPs)?")
    if not st["backup"]["repo"]:
        repo = _ask("Encrypted backup location (a folder or restic URL; Enter to skip)")
        if repo:
            backup.set_location(st, repo)
    if opts.packs is None and _ask_yes("Install the recommended packs now (search, browser, coding, sysadmin, "
                                      "voice; about 1.7 GB)?", default=True):
        opts.packs = list(RECOMMENDED_PACKS)
    if not opts.memory_provider and _ask_yes("Use a different AI service for memory extraction?"):
        opts.memory_provider = _ask("Memory service id (see `rurbot setup --list`)")
        opts.memory_model = _ask("Memory model (Enter = the service's default)")


# ------------------------------------------------------------------------------ packs
RECOMMENDED_PACKS = ["search", "browser", "coding", "sysadmin", "voice"]


def choose_packs(st: dict[str, Any], opts: Options) -> list[str]:
    return [p for p in (opts.packs or []) if p and p != "none"]


def install_packs(paths: Paths, st: dict[str, Any], names: list[str]) -> None:
    from . import packs
    for name in names:
        if name in st["packs"].get("installed", []):
            continue
        try:
            packs.install(paths, st, name)
        except RurbotError as exc:  # the core works without any pack
            warn(f"pack {name} not installed: {exc}  (retry: rurbot pack install {name})")


# ------------------------------------------------------------------------------ pipeline
def install_tools(paths: Paths, b: dict[str, Any]) -> None:
    for tool in ("gitleaks", "restic"):
        dest = paths.tool(tool)
        ver_file = paths.bin / f".{tool}.version"
        want = b["tools"][tool]["version"]
        if dest.exists() and ver_file.exists() and ver_file.read_text().strip() == want:
            continue
        step(f"installing {tool} {want} (checksum-verified)")
        download.install_tool(bundle_mod.tool_asset(b, tool), dest, paths.home / "cache")
        ver_file.write_text(want)
    if windows.WINDOWS:
        windows.install_runtime(paths, b)
    ok("gitleaks and restic ready")


PHASES = [
    ("check", "Checking this computer"),
    ("tools", "Getting the basic tools"),
    ("memory", "Setting up memory (downloads about 1.2 GB the first time)"),
    ("agent", "Installing the assistant"),
    ("app", "Getting the desktop app ready"),
    ("connect", "Connecting to your AI service"),
    ("finish", "Finishing up"),
]


def _setup_options(opts: Options):
    from .setup import SetupOptions
    return SetupOptions(provider=opts.provider, model=opts.model, base_url=opts.base_url,
                        api_key_env=opts.api_key_env, memory_provider=opts.memory_provider,
                        memory_model=opts.memory_model, memory_key_env=opts.memory_key_env,
                        key_stdin=opts.key_stdin, non_interactive=opts.non_interactive, skip_test=opts.skip_test,
                        monthly_limit=opts.monthly_limit, accept_unlimited=opts.accept_unlimited)


def run_install(opts: Options) -> int:
    from . import setup as setup_mod
    paths = Paths.default()
    paths.ensure()
    proc.set_log(paths.logs / "install.log")
    proc.set_phases(PHASES)
    if not proc.json_mode():
        from . import brand
        brand.print_banner()
    say(f"rurbot {__version__} — installing into {paths.home}")
    b = bundle_mod.load()
    st = state_mod.load(paths.state_file)
    proc.phase("check")
    from . import restore as restore_mod
    replaced = restore_mod.replaces_hermes(paths, b["hermes"]["commit"])
    preflight(paths)
    basics(st, opts)
    sopts = _setup_options(opts)
    interactive = setup_mod.interactive(sopts)
    # the one question, asked first so the rest can run unattended
    keep_service = False
    if not opts.defer_provider and not opts.provider:
        if st["model"].get("provider") and not opts.advanced:
            keep_service = True  # repair/upgrade keeps the current service and its sign-in
        elif interactive:
            opts.provider = sopts.provider = setup_mod.choose_interactively(paths, allow_more=False)
        elif st["rurbot"].get("installed_at") or paths.state_file.exists():
            opts.defer_provider = True  # unattended repair of an install whose service isn't chosen yet
        else:
            raise RurbotError("--provider is required with --non-interactive (or use --defer-provider)")
    early_key: str | None = None
    if sopts.provider and not opts.defer_provider:
        p = setup_mod.resolve(paths, sopts.provider) if not sopts.provider.startswith("hermes:") else None
        if p is not None and p.signin == "key" and not p.local and not (st["model"].get("provider") == p.id
                                                                          and _have_key(paths, p)):
            early_key = setup_mod.read_key(p, sopts, sopts.api_key_env)
            setup_mod.verify_key(p, early_key, sopts.base_url)
    if opts.advanced and interactive:
        advanced_questions(st, opts)
    if not st["memory"]["port"]:
        st["memory"]["port"] = platform_info.pick_port(server.DEFAULT_PORT)
    state_mod.save(paths.state_file, st)

    if not st["rurbot"].get("installed_at"):
        say("\nrurbot downloads about 2.5 GB now. That takes a few minutes with fast internet and up to an hour with slow\n"
            "internet. You can go on using your computer meanwhile: just leave this window open.")
    proc.phase("tools")
    with progress.step(paths, "tools", "Getting the basic tools"):
        install_tools(paths, b)
    proc.phase("memory")
    with progress.step(paths, "engine", "Downloading the memory engine"):
        st["hindsight"]["version"] = server.install(paths, b)
    with progress.step(paths, "models", "Downloading the memory models"):
        restore_mod.reattach_database(paths)  # before the settings are written: they need its password
        changed = server.configure(paths, st)
        server.install_service(paths)
        hs = server.ensure_running(paths, st, restart=changed)
        datarepo.init(paths, st["user"]["name"], st["user"]["aliases"])
        ok("memory repository ready at " + str(paths.data))
        ops.ensure_bank(hs, st)
        if st["rurbot"].get("installed_at") or restore_mod.kept_dir(paths).exists():
            say(restore_mod.reconnect_memory(paths, st, hs))

    proc.phase("agent")
    with progress.step(paths, "assistant", "Installing the assistant"):
        st["hermes"]["commit"] = hermes.install(paths, b)
        hermes.add_office_tools(paths)
    with progress.step(paths, "settings", "Setting up the assistant"):
        st["hermes"]["tag"] = b["hermes"]["tag"]
        n_skills = hermes.install_bundled_skills(paths)
        if opts.allow_lan is not None:
            st["network"]["allow_lan"] = opts.allow_lan
        hermes.configure(paths, st, api_key=None, hindsight_key=server.tenant_key(paths))
        hermes.install_memory_plugin(paths, b, st)
        restore_mod.reattach_chats(paths)
        hermes.write_soul(paths, st)
        from . import packs, panel, selfmanage, spending
        packs.refresh_installed(paths, st)
        spending.refresh(paths, st)
        selfmanage.install_guard(paths)
        panel.after_update(paths, st, replaced)  # after all of the above, which the gateway reads when it starts
        ok(f"{n_skills} rurbot skills available to the agent")

    proc.phase("app")
    from . import desktop
    with progress.step(paths, "app", "Installing the desktop app"):
        try:
            desktop.install(paths, b, st)
        finally:
            desktop.write_repair_entry(paths, st)  # even when the app couldn't be installed: that's when it's needed

    if opts.no_schedule:
        pass
    else:
        kind = schedule.install(paths)
        st["schedule"].update(installed=kind != "none", kind=kind)
        if kind == "none":
            warn("no scheduler found; run `rurbot nightly` yourself once a day")
    if os.environ.get("RURBOT_SOURCE"):
        st["rurbot"]["source"] = os.environ["RURBOT_SOURCE"]
    st["rurbot"].update(version=__version__, bundle=b["bundle"]["id"],
                        installed_at=st["rurbot"]["installed_at"] or datetime.now(timezone.utc).isoformat())
    st.setdefault("onboarding", {"done": False})
    state_mod.save(paths.state_file, st)

    if not opts.defer_provider and not keep_service:
        proc.phase("connect")
        if early_key is not None:
            os.environ["RURBOT_SETUP_KEY"] = early_key
            sopts.api_key_env = "RURBOT_SETUP_KEY"
        try:
            setup_mod.run_setup(sopts, st)
        finally:
            os.environ.pop("RURBOT_SETUP_KEY", None)
        st = state_mod.load(paths.state_file)
        ops.seed_identity(server.client(paths, st), st, paths.wiki / "me" / "identity.md")

    proc.phase("finish")
    with progress.step(paths, "finish", "Finishing and checking everything"):
        datarepo.commit_all(paths, "rurbot: install")
        install_packs(paths, st, choose_packs(st, opts))
        state_mod.save(paths.state_file, st)
        if st["backup"]["enabled"]:
            backup.init(paths, st)
        if st["backup"]["enabled"] and not os.environ.get("RURBOT_RESTORING"):  # restore backs up after its checks
            try:
                v = backup.first_backup(paths, st)
                ok(f"first backup {v['snapshot']} made and checked" + ("" if v["complete"] else " (partial)"))
            except Exception as exc:  # noqa: BLE001  (doctor reports it; the nightly job tries again)
                warn(f"the first backup failed: {exc}")
        from . import doctor
        failures = doctor.report(paths, st)
    proc.event("installed", failures=failures, provider=st["model"].get("provider", ""))
    if failures:
        warn(f"install finished with {failures} failing check(s); see `rurbot doctor`")
        return 1
    if opts.defer_provider:
        if not opts.no_open and desktop.has_display() and desktop.start_repair(paths, "#ai"):
            say("\nrurbot is installed. rurbot Repair opened in your web browser: choose your AI service there.\n"
                "Had rurbot on another computer? Bring it back from your backup on the same page first.")
            proc.event("repair_opened")
            return 0
        say("\nrurbot is installed. Next: choose your AI service with `rurbot setup`.")
        if not st["onboarding"].get("done"):
            say("Had rurbot on another computer? Bring it back first: `rurbot restore --from <backup location>`.")
        return 0
    say(f"\nrurbot is ready. Your memory lives in {paths.data} (plain files, yours to read and edit).")
    if not opts.no_open and interactive:
        desktop.open_first_conversation(paths, st)
    return 0


def _have_key(paths: Paths, p) -> bool:
    from . import runner
    return bool(p.key_env and runner.read_env_file(paths.hermes_home / ".env").get(p.key_env))
