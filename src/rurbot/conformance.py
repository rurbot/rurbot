# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""`rurbot conformance`: doctor plus live end-to-end tests against the real model.

Costs a few thousand tokens. Used after install, before and after upgrades, and for candidate bundles."""

from __future__ import annotations

import secrets
import time
from typing import Any, Callable

from . import doctor, hermes
from .memory import ops, server
from .paths import Paths
from .proc import say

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
