# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""rurbot command line."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from . import __version__, processes, runner, windows
from . import state as state_mod
from .paths import Paths
from .proc import RurbotError, say


def _st(paths: Paths):
    if not paths.state_file.exists():
        raise RurbotError("rurbot is not installed yet — run `rurbot install`")
    return state_mod.load(paths.state_file)


def _from_assistant() -> bool:
    """Was this started by the assistant? Its environment says so, and when that was cleaned, Hermes is
    still among the parent processes (also behind a faked terminal such as `script`)."""
    if os.environ.get("HERMES_SESSION_ID") or os.environ.get("RURBOT_AGENT"):
        return True
    try:
        marks = {str(Paths.default().hermes_agent), str(Paths.default().home / "desktop")}
        programs = {p.pid: p for p in processes.running()}
        p = programs.get(os.getppid())
        for _ in range(64):
            if p is None:
                break
            if any(m in p.command for m in marks):
                return True
            p = programs.get(p.parent)
    except Exception:  # noqa: BLE001  (then the environment check above is all there is)
        pass
    return False


def _terminal() -> bool:
    """A person at a terminal, who can be asked."""
    return sys.stdin.isatty() and not _from_assistant()


def _require_tty(action: str) -> None:
    if not sys.stdin.isatty() or _from_assistant():
        raise RurbotError(f"`{action}` must be run by you in a terminal, not by the assistant")


def _typed_confirm(prompt: str, word: str) -> bool:
    ans = input(f"{prompt}\nType '{word}' to continue: ").strip()
    return ans == word


# ------------------------------------------------------------------------------ handlers
def _json_mode(a) -> None:
    if getattr(a, "json", False):
        from .proc import set_json
        set_json(True)


def cmd_install(a) -> int:
    from .install import Options, run_install
    _json_mode(a)
    non_interactive = a.non_interactive or a.json
    if not non_interactive:
        _require_tty("rurbot install")
    return run_install(Options(non_interactive=non_interactive, advanced=a.advanced, defer_provider=a.defer_provider,
                               no_open=a.no_open, name=a.name or "", aliases=a.alias or [],
                               provider=a.provider or "", model=a.model or "", memory_model=a.memory_model or "",
                               memory_provider=a.memory_provider or "", memory_key_env=a.memory_key_env or "",
                               base_url=a.base_url or "", api_key_env=a.api_key_env or "", key_stdin=a.key_stdin,
                               skip_test=a.skip_test, monthly_limit=a.monthly_limit,
                               accept_unlimited=a.accept_unlimited, allow_lan=a.allow_lan, timezone=a.timezone or "",
                               backup_repo=a.backup or "", no_schedule=a.no_schedule,
                               packs=[x.strip() for x in a.packs.split(",")] if a.packs is not None else None))


def cmd_setup(a) -> int:
    import json as _json
    from . import providers, setup
    _json_mode(a)
    if a.list:
        if a.json:
            print(_json.dumps([{"id": p.id, "label": p.label, "group": p.group, "blurb": p.blurb,
                                "signin": p.signin, "key_url": p.key_url, "local": p.local,
                                "memory_note": p.memory_note}
                               for p in providers.beginner_list()], indent=1))
        else:
            print(setup.list_text())
        return 0
    from .proc import set_log
    paths = Paths.default()
    set_log(paths.logs / "setup.log")
    return setup.run_setup(setup.SetupOptions(
        provider=a.provider or "", model=a.model or "", base_url=a.base_url or "", api_key_env=a.api_key_env or "",
        memory_provider=a.memory_provider or "", memory_model=a.memory_model or "",
        memory_key_env=a.memory_key_env or "", key_stdin=a.key_stdin, non_interactive=a.non_interactive or a.json,
        skip_test=a.skip_test, monthly_limit=a.monthly_limit, accept_unlimited=a.accept_unlimited))


def cmd_self(a) -> int:
    import json as _json
    from . import selfmanage as sm
    paths = Paths.default()
    _st(paths)
    from .proc import set_log
    set_log(paths.logs / "self.log")
    sm.migrate_legacy(paths)
    what = a.what
    out: object
    if what == "status":
        out = sm.status(paths)
    elif what == "set":
        out = sm.set_setting(paths, a.key, " ".join(a.value))
    elif what == "rule":
        if a.action == "add":
            out = sm.add_rule(paths, " ".join(a.text))
        elif a.action == "remove":
            out = sm.remove_rule(paths, int(a.text[0]) if a.text else 0)
        else:
            out = [r for r in sm.rules(paths) if r != "(none yet)"]
    elif what == "project":
        if a.action == "add":
            out = sm.project_add(paths, " ".join(a.title), a.objective or "", getattr(a, "next") or "", a.link or [])
        else:
            from . import projects
            out = projects.all_projects(paths)
    elif what == "folder":
        from . import access
        if a.action == "share":
            out = sm.folder_share(paths, a.folder or "", a.read_only, a.days)
        elif a.action == "remove":
            out = sm.folder_remove(paths, a.folder or "")
        else:
            out = access.listing(_st(paths))
    elif what == "pack":
        from . import packs
        if a.action == "add":
            out = sm.pack_add(paths, a.names, background=a.background)
        elif a.action == "remove":
            out = sm.pack_remove(paths, a.names[0] if a.names else "")
        else:
            out = packs.format_list(paths, _st(paths))
    elif what == "skill":
        from . import skills
        out = sm.skill_accept(paths, a.name, a.contents or "") if a.action == "accept" else skills.status(paths)
    elif what == "update":
        out = sm.update(paths, apply_it=a.action == "apply", commit=a.commit)
    elif what == "backup":
        out = sm.backup_key_saved(paths) if a.action == "key-saved" else sm.backup_set(paths, a.folder or "")
    elif what == "undo":
        out = sm.undo(paths, a.id)
    elif what == "log":
        out = sm.history(paths)[-30:]
    elif what == "forget":
        out = sm.forget(paths, " ".join(a.term))
    elif what == "onboarding":
        out = sm.onboarding_done(paths) if a.action == "done" else {"done": sm.status(paths)["onboarding_done"]}
    else:
        raise RurbotError("see `rurbot self --help`")
    print(out if isinstance(out, str) else _json.dumps(out, indent=1, ensure_ascii=False))
    return 0


def cmd_app(a) -> int:
    from . import desktop
    paths = Paths.default()
    st = _st(paths)
    if a.action == "build":
        desktop.build(paths, st, Path(a.output) if a.output else None, Path(a.source) if a.source else None,
                      a.target)
        return 0
    if a.action == "fix-sandbox":
        return 0 if desktop.fix_sandbox(paths, st) else 1
    from .memory import server
    if windows.from_menu():  # nobody sees messages: the app comes first, and Repair when it doesn't open
        if desktop.open_app(paths) not in ("ready", "handed", "slow"):
            desktop.start_repair(paths)
            return 1
        server.ensure_running(paths, st)
        return 0
    server.ensure_running(paths, st)
    how = desktop.open_app(paths)
    if how == "none":
        raise RurbotError("the desktop app isn't installed or there is no screen; chat with `rurbot` instead")
    return 0 if desktop.say_open_result(how) else 1


def cmd_chat(a) -> int:
    from . import hermes
    from .memory import server
    paths = Paths.default()
    st = _st(paths)
    server.ensure_running(paths, st)
    env = dict(os.environ, **hermes.env(paths))
    args = [str(paths.hermes_bin), *a.args]
    if os.name == "nt":
        import subprocess
        return subprocess.call(args, env=env)
    os.execvpe(args[0], args, env)
    return 0


def cmd_doctor(a) -> int:
    from . import doctor
    paths = Paths.default()
    return 1 if doctor.report(paths, _st(paths)) else 0


def cmd_conformance(a) -> int:
    from . import conformance
    paths = Paths.default()
    st = _st(paths)
    if a.quick:
        return 1 if conformance.quick(paths, st) else 0
    if sys.stdin.isatty() and (st.get("onboarding") or {}).get("done"):
        say("The full test talks with the assistant and stores a few test conversations in your memory. The\n"
            "test codename and fake secret in them stay there: forgetting is switched off. It's for new or test installs;\n"
            "`rurbot conformance --quick` checks this install without writing anything.")
        if input("Run the full test anyway? [y/N] ").strip().lower() not in ("y", "yes"):
            return 0
    return 1 if conformance.run(paths, st, include_forget=not a.no_forget) else 0


def cmd_memory(a) -> int:
    from .memory import ops, server
    paths = Paths.default()
    st = _st(paths)
    sub = a.memory_cmd
    if sub == "start":
        server.ensure_running(paths, st)
    elif sub == "stop":
        server.stop(paths)
    elif sub == "status":
        hs = server.client(paths, st, timeout=10)
        if hs.health():
            say(f"memory server up on 127.0.0.1:{st['memory']['port']}, bank {state_mod.bank_generation_id(st)} "
                f"({hs.count_memories(st['memory']['bank'])} memories)")
        else:
            say("memory server is not running")
            return 1
    elif sub == "snapshot":
        say(str(ops.snapshot(paths, st, server.ensure_running(paths, st))))
    elif sub == "rebuild":
        _require_tty("rurbot memory rebuild")
        archive = Path(a.archive) if a.archive else None
        if archive is not None:
            import datetime as _dt
            when = _dt.datetime.fromtimestamp(archive.stat().st_mtime).strftime("%Y-%m-%d %H:%M") if archive.exists() else "?"
            if not _typed_confirm(f"Restore the memory snapshot from {when}? Anything learned after it will no longer "
                                  "be recalled (the current memory bank is kept).", "restore"):
                say("cancelled; nothing changed")
                return 0
        res = ops.rebuild(paths, st, server.ensure_running(paths, st), archive=archive, prune_old=a.prune,
                          older_point=archive is not None)
        say(f"rebuilt into {res['bank']} ({res['memories']} memories)")
    elif sub == "repair":
        say(ops.repair(paths, st, server.ensure_running(paths, st)))
    elif sub == "extract":
        hs = server.ensure_running(paths, st)
        ids = ops.unextracted(hs, st)
        if not ids:
            say("nothing waits for fact extraction")
            return 0
        from .memory.server import memory_route
        p, model, _ = memory_route(st)
        where = f"{p.label}, model {model}" if p else "no service"
        say(f"{len(ids)} stored conversations and pages wait for fact extraction; they will be sent to {where}.")
        if p is not None and not p.local and not a.yes:
            if not sys.stdin.isatty():
                raise RurbotError("this sends your stored conversations to an online service; confirm with --yes")
            if not input(f"Send them to {p.label} now? [y/N] ").strip().lower().startswith("y"):
                say("cancelled; nothing changed")
                return 0
        done, failed = ops.extract_stored(paths, st, hs,
                                          progress=lambda i, n: say(f"  {i}/{n}") if i % 25 == 0 or i == n else None)
        say(f"facts extracted from {done} of {len(ids)}" + (f"; {len(failed)} failed" if failed else ""))
        return 1 if failed else 0
    elif sub == "forget":
        raise RurbotError(ops.FORGET_OFF)
    elif sub == "sync":
        from . import nightly
        nightly.run_nightly(paths, st, backup=False)
    elif sub == "stats":
        hs = server.ensure_running(paths, st)
        bank = st["memory"]["bank"]
        say(f"memories: {hs.count_memories(bank)}; pages: {len(hs.mental_models(bank))}; "
            f"snapshots: {len(ops.list_snapshots(paths))}; generation: {state_mod.bank_generation_id(st)}")
    return 0


def cmd_wiki(a) -> int:
    from .memory import server, wiki
    paths = Paths.default()
    st = _st(paths)
    res = wiki.sync(paths, st, server.ensure_running(paths, st))
    say(f"wiki: {res['indexed']} pages in memory, {res['pending']} waiting for memory to take them in, "
        f"{res['removed']} removed" + (f"; problems: {'; '.join(res['errors'])}" if res["errors"] else ""))
    return 0


def cmd_nightly(a) -> int:
    from . import nightly
    paths = Paths.default()
    nightly.run_nightly(paths, _st(paths), backup=not a.no_backup)
    return 0


def cmd_schedule(a) -> int:
    from . import schedule
    paths = Paths.default()
    st = _st(paths)
    if a.schedule_cmd == "install":
        kind = schedule.install(paths)
        st["schedule"].update(installed=kind != "none", kind=kind)
        state_mod.save(paths.state_file, st)
        say(f"nightly job: {kind}")
    elif a.schedule_cmd == "remove":
        schedule.remove(paths)
        st["schedule"].update(installed=False)
        state_mod.save(paths.state_file, st)
    else:
        say("installed" if schedule.installed(paths) else "not installed")
    return 0


def cmd_backup(a) -> int:
    from . import backup
    paths = Paths.default()
    st = _st(paths)
    if a.backup_cmd == "init":
        backup.set_location(st, a.location)
        backup.init(paths, st)
        state_mod.save(paths.state_file, st)
        v = backup.first_backup(paths, st)
        say(f"first backup {v['snapshot']} checked: " + ("complete" if v["complete"] else
                                                         "partial — " + "; ".join(v["omissions"])))
    elif a.backup_cmd in ("run", "now"):
        if not st["backup"].get("enabled"):
            raise RurbotError("backups aren't set up yet; choose where they go first "
                              "(`rurbot self backup set <folder or address>`)")
        snap = backup.run_backup(paths, st, "asked" if a.backup_cmd == "now" else "manual")
        st = state_mod.load(paths.state_file)
        say(f"backup snapshot {snap[:8]} done ({st['backup'].get('last_kind', '')})"
            + (" — " + "; ".join(st["backup"].get("last_omissions") or []) if st["backup"].get("last_omissions")
               else ""))
    elif a.backup_cmd == "check":
        v = backup.verify_latest(paths, st)
        say(f"backup {v['snapshot']} is readable and " + ("complete" if v["complete"] else
                                                         "partial — " + "; ".join(v["omissions"])))
    elif a.backup_cmd == "list":
        for s in backup.list_snapshots(paths, st):
            say(f"{s.get('short_id')}  {s.get('time', '')[:19]}  {', '.join(s.get('tags') or [])}")
    elif a.backup_cmd == "key":
        _require_tty("rurbot backup key")
        say(f"recovery key written to {backup._write_recovery(paths, st)}; save it, then: rurbot backup key-saved")
    elif a.backup_cmd == "key-saved":
        backup.key_saved(paths, st)
        state_mod.save(paths.state_file, st)
        say("noted; the key file was deleted")
    elif a.backup_cmd == "restore":
        _require_tty("rurbot backup restore")
        target = Path(a.target).expanduser()
        key = None
        if a.location or not backup.password_file(paths).exists():
            import getpass
            key = getpass.getpass("Backup recovery key: ")
        backup.extract(paths, st, target, a.snapshot, location=a.location, key=key)
        say(f"the backup's files were unpacked into {target} (nothing in this install changed). To bring the "
            "assistant itself back from a backup, use `rurbot restore --from <backup location>`.")
    return 0


def cmd_restore(a) -> int:
    from . import restore
    paths = Paths.default()
    _st(paths)
    if not a.key_stdin:
        _require_tty("rurbot restore")
    import getpass
    key = sys.stdin.readline().strip() if a.key_stdin else getpass.getpass("Backup recovery key: ")
    if not key.strip():
        raise RurbotError("no key typed; nothing was changed")
    res = restore.restore(paths, a.location, key, a.snapshot, partial=a.partial)
    say(f"Your AI service, its keys and sign-ins came back with the rest. Your previous files in this install "
        f"were kept in {res['aside']}. If a sign-in has expired since the backup, `rurbot setup` renews it.")
    return 0


def cmd_pack(a) -> int:
    from . import packs
    paths = Paths.default()
    st = _st(paths)
    if a.pack_cmd == "list":
        say(packs.format_list(paths, st))
        return 0
    if a.pack_cmd == "remove":
        _require_tty("rurbot pack remove")
    fn = {"install": packs.install, "verify": packs.verify, "remove": packs.remove}[a.pack_cmd]
    return 0 if fn(paths, st, a.name) else 1


def cmd_code(a) -> int:
    from .packs import coding
    paths = Paths.default()
    cp = coding.work(paths, _st(paths), a.folder, a.task)
    say(cp.stdout)
    if cp.returncode:
        say(cp.stderr[-3000:])
    return cp.returncode


def cmd_metrics(a) -> int:
    from . import metrics
    paths = Paths.default()
    _st(paths)
    metrics.update(paths)
    say(metrics.format_table(metrics.history(paths)))
    return 0


def cmd_review(a) -> int:
    from . import review
    paths = Paths.default()
    st = _st(paths)
    if a.review_cmd == "make":
        say(f"review written to {review.make(paths, st)} — correct anything in wiki/me/, then `rurbot review apply`")
    else:
        say(review.apply(paths, st))
    return 0


def cmd_skills(a) -> int:
    from . import skills
    paths = Paths.default()
    st = _st(paths)
    if a.skills_cmd == "status":
        say(skills.status(paths))
    elif a.skills_cmd == "proposals":
        say(skills.list_proposals(paths))
    elif a.skills_cmd == "accept":
        _require_tty("rurbot skills accept")
        say(skills.accept(paths, st, a.name))
    elif a.skills_cmd == "reject":
        say(skills.reject(paths, a.name))
    return 0


def cmd_evolve(a) -> int:
    from .packs import evolve
    paths = Paths.default()
    st = _st(paths)
    from . import providers, spending
    if st["model"].get("provider") and spending.is_metered(providers.get(st["model"]["provider"]),
                                                           st["model"].get("base_url", "")):
        _require_tty("rurbot evolve")  # it calls the service on its own, outside the monthly limit
        if not _typed_confirm(f"This makes up to {a.max_calls} calls to an AI service that bills per use. rurbot can't "
                              "limit or count what they cost.", "evolve"):
            say("cancelled")
            return 0
    say(f"result: {evolve.evolve(paths, st, a.skill, a.dataset, a.synthetic, a.max_calls)}")
    return 0


def cmd_update(a) -> int:
    from . import upgrade
    paths = Paths.default()
    st = _st(paths)
    if a.update_cmd == "check":
        say(upgrade.check(paths, st, source=a.source))
        return 0
    from . import panel
    applying = a.update_cmd == "apply"
    target = panel.repair_target(paths, "update-apply" if applying else "rollback")
    if target is None:
        _require_tty(f"rurbot update {a.update_cmd}")
    if not applying:
        return upgrade.rollback(paths, st, a.point if target is None else target)
    cand = st["upgrades"].get("candidate") or {}
    if not cand.get("commit") or (a.source and upgrade._source(st, a.source) != cand["source"]):
        raise RurbotError("check this source first with `rurbot update check` before installing")
    if target is not None and target != cand["commit"]:
        raise RurbotError("the checked update changed; check again")
    if target is None and not _typed_confirm(f"Install rurbot {cand['version']} ({cand['commit']})?", "install"):
        return 1
    return upgrade.apply(paths, st, source=cand["source"], expect=cand)


def cmd_sandbox(a) -> int:
    from . import upgrade
    return upgrade.sandbox(Path(a.bundle), keep=a.keep)


def cmd_repair(a) -> int:
    from . import repair
    repair.leave_service(Paths.default())
    return repair.serve(Paths.default(), open_browser=not a.no_browser, section=a.section)


def cmd_report(a) -> int:
    from . import release, report
    paths, person = Paths.default(), _terminal()
    said = input("What happened? (one line, or just press Enter) ") if person else ""
    f = report.save(report.build(paths, said))
    say(f"The report is in {f}\nIt has rurbot's version, your system, the health check and the end of the logs. Your "
        "conversations and memory stay out, and names, addresses and keys are hidden where rurbot recognises them. "
        "Look it over; you can change it.")
    if release.REPORTS and person and report.tester_code(paths):
        if input("You're an invited tester. Send it to rurbot's maintainers now? [y/N] ").strip().lower() in ("y", "yes"):
            say(f"✓ sent. Its number is {report.send(paths, f.read_text(encoding='utf-8'))}")
            return 0
    elif release.REPORTS and person:
        say("Sending it straight to rurbot's maintainers isn't public yet, only for testers they invited. If you have a "
            "tester code, enter it in rurbot Repair, under \"Report a problem\".")
    if release.REPOSITORY:
        say(f"To report it on GitHub, where everyone can read it: https://github.com/{release.REPOSITORY}/issues/new?template=bug.yml")
    if release.EMAIL:
        say(f"Or send the file by email to {release.EMAIL}: only rurbot's maintainers read it")
    return 0


def cmd_panel(a) -> int:
    """The pages' and the chat command's door to rurbot (they run it; people use the pages)."""
    import json
    from . import panel
    paths = Paths.default()
    rest = [x for x in (a.action, *a.args) if x and x != "--"]
    if a.panel_cmd == "_job":
        return panel.run_job(paths, rest)
    if a.panel_cmd == "_memory-limit":
        from . import spending
        say(spending.check_memory(paths))
        return 0
    st = _st(paths)
    if a.panel_cmd == "_restart":
        return panel.restart(paths, st)
    if a.panel_cmd == "status":
        print(json.dumps(panel.overview(paths, st)) if a.json else panel.text(paths, st))
        return 0
    if a.panel_cmd == "job":
        print(json.dumps(panel.job(paths)))
        return 0
    if a.panel_cmd == "chat":
        print(panel.chat_command(paths, " ".join(rest)))
        return 0
    key = sys.stdin.readline() if a.key_stdin else ""
    if a.where == "repair":
        raise RurbotError("open rurbot Repair to use its buttons")
    print(json.dumps(panel.start(paths, a.action, a.arg, a.where, key)))
    return 0


def cmd_uninstall(a) -> int:
    from . import uninstall
    _require_tty("rurbot uninstall")
    return uninstall.run(Paths.default(), keep_data=not a.delete_data)


# ------------------------------------------------------------------------------ parser
VERSION_TEXT = (f"rurbot {__version__}\n"
                "Copyright (C) 2026 rurbot contributors\n"
                "License GPLv3+: GNU GPL version 3 or later <https://gnu.org/licenses/gpl.html>\n"
                "This is free software: you are free to change and redistribute it.\n"
                "There is NO WARRANTY, to the extent permitted by law.")


class _Version(argparse.Action):
    """`--version` in the GNU style: version, copyright and license (argparse's own action rewraps lines)."""

    def __init__(self, option_strings, dest=argparse.SUPPRESS, **kw):
        super().__init__(option_strings, dest=dest, default=argparse.SUPPRESS, nargs=0,
                         help="show the version and license, then exit")

    def __call__(self, parser, namespace, values, option_string=None):
        print(VERSION_TEXT)
        parser.exit()


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="rurbot", description="Your long-term personal AI agent.")
    p.add_argument("--version", action=_Version)
    sp = p.add_subparsers(dest="cmd")

    i = sp.add_parser("install", help="install or repair rurbot (asks only which AI service to use)")
    i.add_argument("--non-interactive", action="store_true")
    i.add_argument("--advanced", action="store_true",
                   help="technical users: also ask name, network, backup, packs and memory service up front")
    i.add_argument("--defer-provider", action="store_true", help="install now, choose the AI service later (`rurbot setup`)")
    i.add_argument("--no-open", action="store_true", help="don't open the app at the end")
    i.add_argument("--json", action="store_true", help="machine-readable progress (used by the graphical Setup)")
    i.add_argument("--monthly-limit", default="", help="the most a pay-per-use service may cost per month, in US dollars")
    i.add_argument("--accept-unlimited", action="store_true",
                   help="use a pay-per-use service whose price isn't known, without a limit")
    i.add_argument("--memory-provider", help="a different AI service for memory extraction ('none' to skip)")
    i.add_argument("--memory-key-env", help="NAME of the environment variable holding the memory service key")
    i.add_argument("--key-stdin", action="store_true", help="read the key(s) from standard input")
    i.add_argument("--skip-test", action="store_true", help="don't ask the AI for a first reply")
    i.add_argument("--name")
    i.add_argument("--alias", action="append", help="another name for you (repeatable)")
    i.add_argument("--provider")
    i.add_argument("--model")
    i.add_argument("--memory-model", help="model for memory extraction (defaults to --model)")
    i.add_argument("--base-url")
    i.add_argument("--api-key-env", help="NAME of the environment variable holding the API key")
    i.add_argument("--allow-lan", action="store_true", default=None, help="let web tools reach private IPs")
    i.add_argument("--timezone")
    i.add_argument("--backup", help="encrypted backup location (folder or restic URL)")
    i.add_argument("--no-schedule", action="store_true")
    i.add_argument("--packs", help="comma-separated packs to install now (e.g. search,browser,coding,voice; 'none')")
    i.set_defaults(fn=cmd_install)

    su = sp.add_parser("setup", help="choose the AI service and sign in (the one manual step)")
    su.add_argument("--list", action="store_true", help="list the services")
    su.add_argument("--provider", help="service id (see --list) or hermes:<id>")
    su.add_argument("--model")
    su.add_argument("--base-url")
    su.add_argument("--api-key-env", help="NAME of the environment variable holding the key")
    su.add_argument("--monthly-limit", default="", help="the most a pay-per-use service may cost per month, in US dollars")
    su.add_argument("--accept-unlimited", action="store_true",
                   help="use a pay-per-use service whose price isn't known, without a limit")
    su.add_argument("--memory-provider", help="a different service for memory extraction ('none' to skip)")
    su.add_argument("--memory-model")
    su.add_argument("--memory-key-env")
    su.add_argument("--key-stdin", action="store_true", help="read the key(s) from standard input")
    su.add_argument("--non-interactive", action="store_true")
    su.add_argument("--skip-test", action="store_true")
    su.add_argument("--json", action="store_true")
    su.set_defaults(fn=cmd_setup)

    se = sp.add_parser("self", help="how the assistant manages itself (settings, rules, packs, upgrades, undo)")
    ssp = se.add_subparsers(dest="what")
    ssp.add_parser("status")
    x = ssp.add_parser("set")
    x.add_argument("key")
    x.add_argument("value", nargs="+")
    x = ssp.add_parser("rule")
    x.add_argument("action", choices=["add", "list", "remove"])
    x.add_argument("text", nargs="*")
    x = ssp.add_parser("project", help="the user's projects (a page each in wiki/projects)")
    x.add_argument("action", choices=["add", "list"])
    x.add_argument("title", nargs="*")
    x.add_argument("--objective")
    x.add_argument("--next", help="the next action")
    x.add_argument("--link", action="append", help="a file, folder, repository or address belonging to it")
    x = ssp.add_parser("folder", help="folders of yours the assistant may use")
    x.add_argument("action", choices=["share", "remove", "list"])
    x.add_argument("folder", nargs="?")
    x.add_argument("--read-only", action="store_true")
    x.add_argument("--days", type=int, help="stop sharing after this many days (1 = today only)")
    x = ssp.add_parser("pack")
    x.add_argument("action", choices=["add", "remove", "list"])
    x.add_argument("names", nargs="*")
    x.add_argument("--background", action="store_true")
    x = ssp.add_parser("skill")
    x.add_argument("action", choices=["accept", "list"])
    x.add_argument("name", nargs="?")
    x.add_argument("--contents", help="the code `skill list` shows for the version the user agreed to")
    x = ssp.add_parser("update")
    x.add_argument("action", choices=["check", "apply"])
    x.add_argument("--commit", default="", help="full commit from the update check")
    x = ssp.add_parser("backup")
    x.add_argument("action", choices=["set", "key-saved"])
    x.add_argument("folder", nargs="?")
    x = ssp.add_parser("undo")
    x.add_argument("id", nargs="?")
    ssp.add_parser("log")
    x = ssp.add_parser("forget")
    x.add_argument("term", nargs="+")
    x = ssp.add_parser("onboarding")
    x.add_argument("action", choices=["done", "status"])
    se.set_defaults(fn=cmd_self)

    ap = sp.add_parser("app", help="open the desktop app")
    ap.add_argument("action", nargs="?", choices=["open", "build", "fix-sandbox"], default="open")
    ap.add_argument("--output", help="with build: where to write the packaged app")
    ap.add_argument("--source", help="with build: a rurbot checkout; also write the source bundle to publish with the app")
    ap.add_argument("--target", choices=["windows-x86_64"], help="with build: cross-build for another system")
    ap.set_defaults(fn=cmd_app)

    c = sp.add_parser("chat", help="talk to rurbot (default)")
    c.add_argument("args", nargs=argparse.REMAINDER)
    c.set_defaults(fn=cmd_chat)
    h = sp.add_parser("hermes", help="run any Hermes command against rurbot's own Hermes")
    h.add_argument("args", nargs=argparse.REMAINDER)
    h.set_defaults(fn=cmd_chat)

    sp.add_parser("doctor", help="check the install").set_defaults(fn=cmd_doctor)
    cf = sp.add_parser("conformance", help="doctor plus live end-to-end tests (uses the model; for new or test installs)")
    cf.add_argument("--no-forget", action="store_true",
                    help="no effect: forgetting is switched off in this version, so the planted test facts stay")
    cf.add_argument("--quick", action="store_true",
                    help="checks that write nothing into memory (run after every upgrade)")
    cf.set_defaults(fn=cmd_conformance)

    m = sp.add_parser("memory", help="memory server and substrate")
    msp = m.add_subparsers(dest="memory_cmd", required=True)
    for n in ("start", "stop", "status", "snapshot", "sync", "stats", "repair"):
        msp.add_parser(n)
    rb = msp.add_parser("rebuild")
    rb.add_argument("--archive", help="restore this older snapshot instead of re-indexing what memory holds now")
    rb.add_argument("--prune", action="store_true",
                    help="delete the previous bank once the new one was checked memory by memory")
    ex = msp.add_parser("extract", help="pull facts out of what was stored while memory had no extraction service")
    ex.add_argument("--yes", action="store_true", help="don't ask before sending them to an online service")
    fg = msp.add_parser("forget")
    fg.add_argument("term")
    m.set_defaults(fn=cmd_memory)

    sp.add_parser("wiki", help="index your wiki into memory").set_defaults(fn=cmd_wiki)
    n = sp.add_parser("nightly", help="run nightly maintenance now")
    n.add_argument("--no-backup", action="store_true")
    n.set_defaults(fn=cmd_nightly)

    s = sp.add_parser("schedule", help="nightly job")
    s.add_argument("schedule_cmd", choices=("install", "remove", "status"))
    s.set_defaults(fn=cmd_schedule)

    b = sp.add_parser("backup", help="encrypted backups (restic)")
    bsp = b.add_subparsers(dest="backup_cmd", required=True)
    bi = bsp.add_parser("init")
    bi.add_argument("location")
    bsp.add_parser("run")
    bsp.add_parser("now", help="make a backup right now (the assistant may run this when you ask)")
    bsp.add_parser("check", help="read the newest backup back and check the repository")
    bsp.add_parser("list")
    br = bsp.add_parser("restore")
    br.add_argument("target")
    br.add_argument("--snapshot", default="latest")
    br.add_argument("--from", dest="location", help="backup location, when restoring on a new computer")
    bsp.add_parser("key", help="write the recovery key to a file in your home folder again")
    bsp.add_parser("key-saved", help="you saved the recovery key: delete its file")
    b.set_defaults(fn=cmd_backup)

    rs = sp.add_parser("restore", help="bring your assistant back from an encrypted backup (on a new computer)")
    rs.add_argument("--from", dest="location", required=True, help="the backup location (folder, drive or URL)")
    rs.add_argument("--snapshot", default="latest", help="which backup (`rurbot backup list`); default the newest")
    rs.add_argument("--key-stdin", action="store_true", help="read the key from standard input (the Repair page)")
    rs.add_argument("--partial", action="store_true",
                    help="bring back an incomplete backup; this computer keeps its own copy of what is missing")
    rs.set_defaults(fn=cmd_restore)

    pk = sp.add_parser("pack", help="optional capability packs")
    pk.add_argument("pack_cmd", choices=("list", "install", "verify", "remove"))
    pk.add_argument("name", nargs="?")
    pk.set_defaults(fn=cmd_pack)

    co = sp.add_parser("code", help="let the coding pack's helper do a task in a folder")
    co.add_argument("folder")
    co.add_argument("task")
    co.set_defaults(fn=cmd_code)

    sp.add_parser("metrics", help="is the assistant learning?").set_defaults(fn=cmd_metrics)
    rv = sp.add_parser("review", help="monthly 'what I learned about you'")
    rv.add_argument("review_cmd", choices=("make", "apply"))
    rv.set_defaults(fn=cmd_review)

    sk = sp.add_parser("skills", help="skills and skill proposals")
    sk.add_argument("skills_cmd", choices=("status", "proposals", "accept", "reject"))
    sk.add_argument("name", nargs="?")
    sk.set_defaults(fn=cmd_skills)

    ev = sp.add_parser("evolve", help="improve a skill with GEPA (result goes to your review queue)")
    ev.add_argument("skill")
    ev.add_argument("--dataset", help="folder of your own examples (golden dataset)")
    ev.add_argument("--synthetic", action="store_true", help="let the model write the examples")
    ev.add_argument("--max-calls", type=int, default=300, help="model-call budget (default 300)")
    ev.set_defaults(fn=cmd_evolve)

    up = sp.add_parser("update", help="tested upgrades with rollback")
    up.add_argument("update_cmd", choices=("check", "apply", "rollback"))
    up.add_argument("--source", help="git URL or path of the rurbot release to upgrade to")
    up.add_argument("--point", help="rollback point (default: latest)")
    up.set_defaults(fn=cmd_update)

    sb = sp.add_parser("sandbox", help="install a candidate bundle in a throwaway home and run conformance")
    sb.add_argument("bundle")
    sb.add_argument("--keep", action="store_true")
    sb.set_defaults(fn=cmd_sandbox)

    rp = sp.add_parser("repair", help="check and fix rurbot in your web browser (works without the app or the AI)")
    rp.add_argument("--no-browser", action="store_true", help="only print the link")
    rp.add_argument("--section", choices=("ai", "restore", "report"), default="", help="open at this part of the page")
    rp.set_defaults(fn=cmd_repair)
    sp.add_parser("report", help="make a problem report, to read, save and pass on").set_defaults(fn=cmd_report)
    pn = sp.add_parser("panel", help="status and actions for the rurbot page, /rurbot and rurbot Repair")
    pn.add_argument("panel_cmd", choices=("status", "start", "job", "chat", "_job", "_restart"))
    pn.add_argument("action", nargs="?", default="")
    pn.add_argument("args", nargs="*")  # a job's command comes after `--`, so its own options stay its own
    pn.add_argument("--arg", default="")
    pn.add_argument("--where", choices=("app", "repair"), default="app")
    pn.add_argument("--key-stdin", action="store_true")
    pn.add_argument("--json", action="store_true")
    pn.set_defaults(fn=cmd_panel)
    un = sp.add_parser("uninstall", help="remove rurbot")
    un.add_argument("--delete-data", action="store_true", help="also delete your memory (data repo, snapshots)")
    un.set_defaults(fn=cmd_uninstall)
    return p


def main(argv: list[str] | None = None) -> int:
    if argv is None:
        windows.start()
    argv = list(sys.argv[1:] if argv is None else argv)
    os.environ.update(runner.NO_USAGE_REPORTS)
    parser = build_parser()
    if not argv:
        argv = ["chat"]
    if argv[0] in ("chat", "hermes"):
        # pass everything through to Hermes untouched (argparse would swallow options like -z)
        try:
            return int(cmd_chat(argparse.Namespace(args=argv[1:])) or 0)
        except RurbotError as exc:
            print(f"rurbot: {exc}", file=sys.stderr)
            return 1
    a = parser.parse_args(argv)
    if not getattr(a, "fn", None):
        parser.print_help()
        return 2
    try:
        return int(a.fn(a) or 0)
    except (RurbotError, PermissionError) as exc:
        if isinstance(exc, PermissionError):
            if getattr(exc, "winerror", None) != 32:
                raise
            exc = RurbotError(f"another program is using {exc.filename}. Close it, or restart the computer, and try again")
        from .proc import event, json_mode
        if json_mode():
            event("error", message=str(exc))
        else:
            print(f"✗ {exc}", file=sys.stderr)
            if _terminal() and argv[0] != "report":
                print("  If this looks like a fault in rurbot, make a report with: rurbot report", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\ninterrupted", file=sys.stderr)
        return 130
