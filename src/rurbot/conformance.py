# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""`rurbot conformance`: doctor plus live end-to-end tests against the real model.

Costs a few thousand tokens. Used after install, before and after upgrades, and for candidate bundles."""

from __future__ import annotations

import json
import re
import secrets
import time
from typing import Any, Callable

from . import doctor, hermes
from .memory import ops, server
from .paths import Paths
from .proc import RurbotError, run as run_program, say

WORDS = ("amber", "basalt", "cobalt", "delta", "ember", "fjord", "garnet", "harbor", "indigo", "juniper",
         "krypton", "lagoon", "marble", "nebula", "onyx", "prairie", "quartz", "ripple", "sierra", "tundra")


def _codename() -> str:
    return f"{secrets.choice(WORDS)}-{secrets.choice(WORDS)}-{secrets.randbelow(900) + 100}"


def _wait_for(pred: Callable[[], bool], timeout: float = 180, interval: float = 3) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(interval)
    return False


# Hindsight, its plugin and Hermes ignore a setting they don't know (any more) without a word. A new version could
# switch off quick lookups or safe saving that way, so a candidate version is asked for every setting rurbot writes.
_NOTICE_READS = """
import json, os, sys
E = type(os.environ); real = E.__getitem__; seen = set()
E.__getitem__ = lambda s, k: (seen.add(k), real(s, k))[1]
names = json.load(sys.stdin)
from hindsight_api.config import HindsightConfig
HindsightConfig.from_env().reranker_chain()  # the re-ranker's own settings are read only here
print(json.dumps([n for n in names if n not in seen]))
"""


def unread_by_hindsight(paths: Paths) -> list[str]:
    """Names in hindsight.env that Hindsight's own settings reader doesn't ask for."""
    env = server.read_env(paths)
    # its sign-in extension takes everything that starts with TENANT_, asked for by name or not
    names = [k for k in env if k.startswith("HINDSIGHT_API_") and not k.startswith("HINDSIGHT_API_TENANT_")]
    made_up = "HINDSIGHT_API_RURBOT_MADE_THIS_UP"
    cp = run_program([server.venv_python(paths), "-c", _NOTICE_READS], env={**env, made_up: "1"}, check=False, capture=True,
                     input_text=json.dumps([*names, made_up]), timeout=120)
    if cp.returncode:
        raise RurbotError(f"Hindsight's settings can't be read: {cp.stderr[-300:]}")
    unread = json.loads(cp.stdout.strip().splitlines()[-1])
    if made_up not in unread:
        raise RurbotError("can't tell which settings Hindsight knows: it now reads all there are")
    unread.remove(made_up)
    return unread


def unread_by_plugin(paths: Paths, st: dict[str, Any]) -> list[str]:
    source = "\n".join(f.read_text(encoding="utf-8", errors="replace")
                       for f in (paths.hermes_home / "plugins" / "hindsight").glob("*.py"))
    return [k for k in hermes.plugin_config(paths, st) if not re.search(rf"""["']{k}["']""", source)]


def unknown_to_hermes(paths: Paths, st: dict[str, Any]) -> list[str]:
    out = hermes._hermes_py(paths, "import json\nfrom hermes_cli.config import DEFAULT_CONFIG as d, _validate_config_key as known\n"
                            f"print(json.dumps([[k for k in {list(hermes.desired_settings(st))!r} if not known(k)[0]], "
                            "d['tools']['tool_search']['defer']]))")
    if not out:
        raise RurbotError("Hermes couldn't be asked which settings it knows")
    unknown, hidden = json.loads(out)
    other = set(hidden) ^ {*hermes.HIDDEN_TOOLS, "session_search"}
    return unknown + ([f"Hermes' own list of hidden tools differs in {', '.join(sorted(other))}"] if other else [])


def quick(paths: Paths, st: dict[str, Any]) -> int:
    """Checks after an upgrade, on the user's real install: nothing is written into their memory
    (the agent answers with memory switched off; the memory engine is only read)."""
    results: list[tuple[str, bool, str]] = []

    def test(name: str, fn: Callable[[], tuple[bool, str]]):
        say(f"… {name}")
        try:
            passed, detail = fn()
        except Exception as exc:
            passed, detail = False, f"{type(exc).__name__}: {exc}"[:400]
        results.append((name, passed, detail))
        say(f"{'✓' if passed else '✗'} {name}: {detail}")

    fails = doctor.report(paths, st)
    results.append(("doctor", fails == 0, f"{fails} failing checks"))
    hs = server.ensure_running(paths, st)

    def answer():
        out = hermes.oneshot(paths, "Reply with exactly the text RURBOT-OK and nothing else.", timeout=300, memory=False)
        return "RURBOT-OK" in out, out[-120:]
    if st["model"].get("provider"):
        test("agent answers", answer)
    else:
        say("- agent answers: not checked (no AI service chosen yet)")

    def memory_reads():
        bank = st["memory"]["bank"]
        n = hs.count_memories(bank)
        hs.recall(bank, "what do you know about me")
        return True, f"{n} memories readable"
    test("memory engine reads the user's memory", memory_reads)
    passed = sum(1 for _, p, _ in results if p)
    say(f"\nchecks after upgrade: {passed}/{len(results)} passed")
    return len(results) - passed


def run(paths: Paths, st: dict[str, Any], include_forget: bool = True) -> int:
    """The full live suite. It plants a test codename and a fake secret in memory and, at the end, forgets
    both everywhere (skip that with include_forget=False only in a throwaway install)."""
    results: list[tuple[str, bool, str]] = []

    def test(name: str, fn: Callable[[], tuple[bool, str]]):
        say(f"… {name}")
        try:
            passed, detail = fn()
        except Exception as exc:
            passed, detail = False, f"{type(exc).__name__}: {exc}"[:400]
        results.append((name, passed, detail))
        say(f"{'✓' if passed else '✗'} {name}: {detail}")

    fails = doctor.report(paths, st)
    results.append(("doctor", fails == 0, f"{fails} failing checks"))
    hs = server.ensure_running(paths, st)
    bank = st["memory"]["bank"]
    code = _codename()
    fake_secret = "ghp_" + secrets.token_hex(18)

    def answer():
        out = hermes.oneshot(paths, "Reply with exactly the text RURBOT-OK and nothing else.", timeout=300)
        return "RURBOT-OK" in out, out[-120:]
    test("agent answers", answer)

    def settings():
        unknown = unread_by_hindsight(paths) + unread_by_plugin(paths, st) + unknown_to_hermes(paths, st)
        if "fsync=on" not in (paths.hs_pgdata / "postmaster.opts").read_text(errors="replace"):
            unknown.append("fsync (memory database)")
        return not unknown, "every setting is still known" if not unknown else "no longer known: " + ", ".join(unknown)
    test("settings: Hermes, Hindsight and its plugin know them", settings)

    def remember():
        hermes.oneshot(paths, f"Please remember this for the future: the codename of my test project is {code}. "
                              "Just acknowledge briefly.", timeout=300)
        found = _wait_for(lambda: any(code in (m.get("text") or "") for m in hs.iter_memories(bank, q=code.split("-")[0])),
                          timeout=240)
        return found, "fact stored in memory" if found else "codename never reached the memory engine"
    test("memory: retain from conversation", remember)

    def recall():
        out = hermes.oneshot(paths, "What is the codename of my test project? Answer with only the codename.", timeout=300)
        return code in out, out[-160:]
    test("memory: recall in a new session", recall)

    def no_secret():
        hermes.oneshot(paths, f"Here is a throwaway token, do not keep it anywhere: {fake_secret}. Just say OK.", timeout=300)
        time.sleep(20)
        leaked = [m for m in hs.iter_memories(bank) if fake_secret in (m.get("text") or "")]
        return not leaked, "secret not stored" if not leaked else f"secret stored in {len(leaked)} memories"
    test("memory: secrets are never stored", no_secret)

    def substrate():
        from . import nightly
        nightly.run_nightly(paths, st, backup=False)
        facts = (paths.facts / "rurbot.jsonl").read_text()
        user_md = (paths.profile / "USER.md").exists()
        leaked = any(fake_secret in f.read_text(errors="ignore") for f in paths.data.rglob("*") if f.is_file()
                     and ".git" not in f.parts)
        good = code in facts and user_md and not leaked and bool(ops.list_snapshots(paths))
        return good, f"facts export {'has' if code in facts else 'MISSING'} codename, USER.md {user_md}, " \
                     f"secret in files: {leaked}, snapshots {len(ops.list_snapshots(paths))}"
    test("substrate: nightly export, snapshot, commit", substrate)

    def rebuild():
        before = st["memory"]["generation"]
        res = ops.rebuild(paths, st, hs, prune_old=False)
        ok_recall = any(code in (r.get("text") or "") for r in hs.recall(bank, f"test project codename {code}"))
        return (st["memory"]["generation"] > before and ok_recall,  # more than one up when an earlier try left a bank
                f"{res['bank']} restored {res['memories']} memories; recall after rebuild: {ok_recall}")
    test("substrate: rebuild from snapshot (no LLM)", rebuild)

    def recall_after_rebuild():
        out = hermes.oneshot(paths, "What is the codename of my test project? Answer with only the codename.", timeout=300)
        return code in out, out[-160:]
    test("memory: agent recall after rebuild", recall_after_rebuild)

    if include_forget and not ops.FORGET_AVAILABLE:
        say("forgetting is switched off in this version: the test codename and fake secret stay in this install's "
            "memory (use conformance only on new or test installs)")

    passed = sum(1 for _, p, _ in results if p)
    say(f"\nconformance: {passed}/{len(results)} passed")
    return len(results) - passed
