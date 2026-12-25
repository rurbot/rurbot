# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""The monthly limit for AI services that bill per use: asking for it, prices, pausing memory. The check before each
call is in data/hermes-plugin/spend.py."""

from __future__ import annotations

import importlib.util
import json
import os
from typing import Any

from . import bundle, hermes, providers, state as state_mod
from .paths import Paths
from .proc import RurbotError, warn


def core():
    f = bundle.data_file("hermes-plugin") / "spend.py"
    spec = importlib.util.spec_from_file_location("rurbot_spend", f)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def is_metered(p: providers.Provider, base_url: str = "") -> bool:
    return not p.local and core().metered(p.hermes_provider, base_url or p.base_url)


def look_up(paths: Paths, routes: list[tuple[str, str, str]]) -> dict[str, list[float]]:
    """{"provider/model": [input, output, cached input] in dollars per million tokens}, for the known ones."""
    code = ("import json\nfrom agent.usage_pricing import get_pricing_entry\nout = {}\n"
            f"for p, m, u in {routes!r}:\n"
            "    try:\n        e = get_pricing_entry(m, provider=p, base_url=u)\n"
            "    except Exception:\n        e = None\n"
            "    i, o = getattr(e, 'input_cost_per_million', None), getattr(e, 'output_cost_per_million', None)\n"
            "    if i is not None and o is not None:\n"
            "        c = e.cache_read_cost_per_million\n"
            "        out[f'{p}/{m}'] = [float(i), float(o), float(i if c is None else c)]\n"
            "print(json.dumps(out))")
    try:
        return json.loads(hermes._hermes_py(paths, code) or "{}")
    except ValueError:
        return {}


def parse_limit(value: str) -> float:
    try:
        n = float(str(value).strip().lstrip("$"))
    except ValueError:
        n = -1
    if not 0 < n <= 100000:
        raise RurbotError("the monthly limit is an amount in US dollars, for example 10")
    return round(n, 2)


def prepare(paths: Paths, st: dict[str, Any], p: providers.Provider, model: str, base_url: str,
            mem: tuple, wanted: str, accept_unlimited: bool, ask=None, memory_was_named: bool = False) -> tuple:
    """Before a service is used: get the limit, or the user's explicit yes where none can be kept. Returns the memory
    route, switched to "none" when its cost can't be limited (memory works in the background)."""
    s = st.setdefault("spending", {})
    s.setdefault("prices", {})
    s["unlimited_for"] = ""
    base = base_url or p.base_url
    chat_metered = is_metered(p, base_url)
    mp = providers.get(mem[0]) if mem[0] not in ("", "none") else None
    mem_metered = bool(mp) and is_metered(mp, mem[2])
    route = f"{p.hermes_provider}/{model}"
    mem_route = f"{mp.hermes_provider}/{mem[1]}" if mp else ""
    todo = ([(p.hermes_provider, model, base)] if chat_metered else []) + (
        [(mp.hermes_provider, mem[1], mem[2] or mp.base_url)] if mem_metered else [])
    known = look_up(paths, todo) if todo else {}
    s["prices"].update(known)
    s.update(hermes_provider=p.hermes_provider, base_url=base, memory_route=mem_route if mem_metered else "")
    if mem_metered and mem_route not in known:
        why = f"the price of {mem[1]} at {mp.label} isn't known, so rurbot can't limit what memory costs in the background"
        if memory_was_named:
            raise RurbotError(why + "; choose another model or service for memory, or none")
        warn(why + ". Memories are stored as they are until you choose another service for memory.")
        mem, mem_metered = ("none", "", "", ""), False
        s["memory_route"] = ""
    if chat_metered and route not in known:
        if not accept_unlimited and ask:
            accept_unlimited = ask(f"{p.label} bills per use and the price of {model} isn't known, so rurbot can't stop at "
                                   "a limit. Set one on the service's own website. Use it anyway? (yes/no)",
                                   "no").lower() in ("y", "yes")
        if not accept_unlimited:
            raise RurbotError(f"{p.label} bills per use and the price of {model} isn't known, so rurbot can't limit what it "
                              "costs. Choose another model, or agree to use it without a limit (tick it in rurbot Repair, "
                              "or --accept-unlimited)")
        s["unlimited_for"] = route
    if (chat_metered and route in known) or mem_metered:
        if wanted:
            s["monthly_limit"] = parse_limit(wanted)
        elif not s.get("monthly_limit"):
            if not ask:
                raise RurbotError("this service bills per use: say the most it may cost per month in US dollars "
                                  "(in rurbot Repair, or --monthly-limit 10)")
            s["monthly_limit"] = parse_limit(ask("This service bills per use. The most to spend per month, in US dollars",
                                                 "10"))
    return mem


def refresh(paths: Paths, st: dict[str, Any]) -> None:
    """After an install or a model change: prices and what counts, without asking. Whatever has no limit yet is
    stopped by the check before each call, which says what to do."""
    from .memory import server
    s = st.setdefault("spending", {})
    pid = st["model"].get("provider")
    if not pid:
        return
    p, m = providers.get(pid), st["model"]
    base = m.get("base_url") or p.base_url
    s.update(hermes_provider=p.hermes_provider, base_url=base, memory_route="")
    todo = [(p.hermes_provider, m.get("model", ""), base)] if is_metered(p, base) else []
    mp, mmodel, mbase = server.chosen_route(st)
    if mp and is_metered(mp, mbase):
        s["memory_route"] = f"{mp.hermes_provider}/{mmodel}"
        todo.append((mp.hermes_provider, mmodel, mbase or mp.base_url))
    if todo:
        s.setdefault("prices", {}).update(look_up(paths, todo))
    state_mod.save(paths.state_file, st)


def memory_paused(st: dict[str, Any]) -> bool:
    budget = st.get("spending") or {}
    return bool(budget.get("memory_route") and not core().limit(st)) or budget.get("memory_paused") == core().month()


def check_memory(paths: Paths) -> str:
    """Count what memory used; at the limit switch its fact extraction off until next month (memories are still stored
    and processed later), and back on when the month or the limit changed."""
    from .memory import server
    st = state_mod.load(paths.state_file)
    c = core()
    try:
        stop = c.count_memory(paths.home, st)
    except OSError:
        stop = ""
        if memory_paused(st):
            return "paused"
    was = (st.get("spending") or {}).get("memory_paused") or ""
    want = c.month() if stop else ""
    if want == was:
        return "paused" if want else "running"
    st["spending"]["memory_paused"] = want
    changed = server.configure(paths, st)
    state_mod.save(paths.state_file, st)
    if changed:
        hs = server.ensure_running(paths, st, restart=True)
        if not want:
            from .memory import ops
            ops.note_waiting(paths, st, hs)
    return "paused" if want else "running"


def summary(paths: Paths, st: dict[str, Any]) -> tuple[str, str]:
    """For the health check."""
    s, c = st.get("spending") or {}, core()
    try:
        used = c.read(paths.home)["usd"]
    except (OSError, ValueError, KeyError, TypeError):
        return "fail", f"the record of this month's spending is damaged ({paths.home / 'state' / 'spending.json'}); " \
                       "pay-per-use services are stopped. Delete the file to start this month's count again"
    if s.get("unlimited_for"):
        return "warn", f"{s['unlimited_for']} is used without a limit, as you agreed; check its own website for the cost"
    pid = st["model"].get("provider")
    if not (pid and is_metered(providers.get(pid), st["model"].get("base_url", ""))) and not s.get("memory_route"):
        return "ok", "nothing you use bills per use"
    most = c.limit(st)
    # A stopped budget is a successful safety check during recovery, not a broken restore.
    stopped = "warn" if os.environ.get("RURBOT_RESTORING") else "fail"
    if not most:
        return stopped, "your AI service bills per use and no monthly limit is set, so it isn't used (`rurbot setup`)"
    text = f"about ${used:.2f} of ${most:.2f} this month" + ("; memory's fact extraction waits" if memory_paused(st) else "")
    return (stopped if used >= most else "warn" if used >= most * 0.8 else "ok"), text
