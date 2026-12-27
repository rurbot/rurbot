# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""A monthly limit on AI services that bill per use, checked before every call.

Plans and models on this computer cost nothing extra and aren't limited. For the rest the user sets a limit
(`spending.monthly_limit`, US dollars). What calls cost is worked out from the service's published prices and added up
in state/spending.json, together with memory's own calls (its engine counts its tokens) and the coding helper's.
A call that would start after the limit is reached isn't made. A service whose price isn't known can't be limited, so it
is used only for chat the user takes part in, after they agreed to that service and model, and never in the background."""

from __future__ import annotations

import contextlib
import datetime
import ipaddress
import json
import os
import subprocess
import threading
import time
import tomllib
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

PLANS = {"openai-codex", "opencode-go"}  # Hermes' names of the services with a fixed price (data/providers.toml)
MEMORY_CHECK = 60  # seconds between looks at what memory used


class SpendingStop(RuntimeError):
    pass


def settings(home: Path) -> dict:
    try:
        with (home / "rurbot.toml").open("rb") as f:
            return tomllib.load(f)
    except (OSError, ValueError):
        return {}


def month() -> str:
    return datetime.date.today().strftime("%Y-%m")


def is_local(base_url: str) -> bool:
    host = urlsplit(base_url or "").hostname or ""
    if host == "localhost" or host.endswith(".local"):
        return True
    try:
        return ipaddress.ip_address(host).is_private  # this computer or the home network
    except ValueError:
        return False


def metered(provider: str, base_url: str) -> bool:
    return (provider or "").lower() not in PLANS and not is_local(base_url)


# ------------------------------------------------------------------------------ the running total
def _wait_for(lock) -> None:
    """Closing the file lets go of it."""
    try:
        import fcntl
    except ImportError:  # Windows
        import msvcrt
        while True:
            try:
                return msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
            except OSError:  # it gives up after ten seconds
                pass
    fcntl.flock(lock, fcntl.LOCK_EX)


@contextlib.contextmanager
def _ledger(home: Path):
    f = home / "state" / "spending.json"
    f.parent.mkdir(parents=True, exist_ok=True)
    with (f.with_suffix(".lock")).open("w") as lock:
        _wait_for(lock)
        d = read(home)
        yield d
        tmp = f.with_suffix(".tmp")
        tmp.write_text(json.dumps(d))
        for left in range(100, -1, -1):
            try:
                os.replace(tmp, f)
                break
            except PermissionError:  # Windows, while another program is reading the file
                if not left:
                    raise
                time.sleep(0.05)


def read(home: Path) -> dict:
    """This month's total. A damaged file raises: a total nobody can read must stop spending, not restart it at 0."""
    f = home / "state" / "spending.json"
    d = json.loads(f.read_text()) if f.exists() else {}
    if d.get("month") != month():
        d = {"month": month(), "usd": 0.0, "by": {}, "memory_seen": d.get("memory_seen") or {}}
    return d


def add(home: Path, usd: float, what: str) -> None:
    if usd > 0:
        with _ledger(home) as d:
            d["usd"] += usd
            d["by"][what] = d["by"].get(what, 0.0) + usd


def limit(cfg: dict) -> float:
    try:
        return max(0.0, float((cfg.get("spending") or {}).get("monthly_limit") or 0))
    except (TypeError, ValueError):
        return 0.0


def why_not(home: Path, cfg: dict, name: str, priced: bool, background: bool, route: str) -> str:
    """Why a call to a pay-per-use service may not start ('' = it may)."""
    if not priced:
        if background:
            return (f"{name} bills per use and its price isn't known, so rurbot can't limit what it costs; "
                    "it isn't used for work in the background")
        if (cfg.get("spending") or {}).get("unlimited_for") != route:
            return (f"{name} bills per use and its price isn't known, so rurbot can't limit what it costs. "
                    "Choose it again in rurbot Repair and tick that you accept this")
        return ""
    most = limit(cfg)
    if not most:
        return f"{name} bills per use and no monthly limit is set. Set one in rurbot Repair (Change the AI service)"
    try:
        spent = read(home)["usd"]
    except (OSError, ValueError, KeyError, TypeError):
        return "the record of this month's spending can't be read (state/spending.json); `rurbot doctor` says more"
    if spent >= most:
        return (f"this month's limit of ${most:.2f} for pay-per-use AI services is reached (about ${spent:.2f} used). "
                "Raise it in rurbot Repair, choose another service, or wait for next month")
    return ""


def rate_cost(cfg: dict, route: str, tokens_in: float, tokens_out: float, cached: float = 0) -> float | None:
    """US dollars for tokens, from the prices saved at setup: [input, output, cached input] per million."""
    r = ((cfg.get("spending") or {}).get("prices") or {}).get(route)
    if not r or len(r) != 3:
        return None
    return (max(0.0, tokens_in - cached) * r[0] + cached * r[2] + tokens_out * r[1]) / 1e6


# ------------------------------------------------------------------------------ memory's own calls
def memory_tokens(text: str) -> dict[str, float]:
    """The engine's counters since it started: input, output, cached input, thoughts."""
    out: dict[str, float] = {}
    for line in text.splitlines():
        if line.startswith("process_start_time_seconds "):
            out["started"] = float(line.rsplit(" ", 1)[1])
        if line.startswith("hindsight_llm_tokens_"):
            name = line[len("hindsight_llm_tokens_"):].split("{")[0].split(" ")[0]
            for k in ("cached_input", "input", "output", "thoughts"):
                if name.startswith(k) and not name.endswith("_created"):
                    out[k] = out.get(k, 0.0) + float(line.rsplit(" ", 1)[1])
                    break
    return out


def count_memory(home: Path, cfg: dict) -> str:
    """Add what memory used since the last look. Returns why memory must pause ('' = it may go on)."""
    route = (cfg.get("spending") or {}).get("memory_route") or ""  # set by rurbot when memory's service is metered
    if not route:
        return ""
    port = (cfg.get("memory") or {}).get("port")
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/metrics", timeout=5) as r:
        now = memory_tokens(r.read().decode())
    with _ledger(home) as d:
        seen = d.get("memory_seen") or {}
        # a counter below the last look means the engine restarted: everything it shows is new
        fresh = any(now.get(k, 0) < seen.get(k, 0) for k in seen) or \
            now.get("started", 0) != seen.get("started", now.get("started", 0))
        new = {k: v - (0 if fresh else seen.get(k, 0)) for k, v in now.items()}
        d["memory_seen"] = now
        usd = rate_cost(cfg, route, new.get("input", 0), new.get("output", 0) + new.get("thoughts", 0),
                        new.get("cached_input", 0)) or 0.0
        d["usd"] += usd
        d["by"]["memory"] = d["by"].get("memory", 0.0) + usd
    priced = route in ((cfg.get("spending") or {}).get("prices") or {})
    return why_not(home, cfg, "memory's AI service", priced, True, route)


_memory_last = [0.0]


def _memory_check(home: Path, cfg: dict) -> None:
    if time.monotonic() - _memory_last[0] < MEMORY_CHECK and _memory_last[0]:
        return
    _memory_last[0] = time.monotonic()
    paused = (cfg.get("spending") or {}).get("memory_paused") or ""
    if paused == month():
        return

    def look():
        try:
            if count_memory(home, cfg) or paused:  # rurbot switches extraction off until next month; nothing is lost
                subprocess.run([str(home / "bin" / "rurbot"), "panel", "_memory-limit"], capture_output=True,
                               timeout=600, env={**os.environ, "RURBOT_HOME": str(home)},
                               creationflags=0x08000000 if os.name == "nt" else 0)  # no black window on Windows
        except (OSError, ValueError, subprocess.SubprocessError):
            pass  # memory isn't running, so it isn't spending either
    threading.Thread(target=look, daemon=True).start()
    later = threading.Timer(2 * MEMORY_CHECK, look)  # memory works on after the last message
    later.daemon = True
    later.start()


# ------------------------------------------------------------------------------ inside Hermes
def _real_route(cfg: dict, provider: str, model: str, base_url: str) -> tuple[str, str, str]:
    """Behind rurbot's own local gateway sits the service the user chose."""
    gw = cfg.get("model_gateway") or {}
    if gw.get("enabled") and gw.get("port") and urlsplit(base_url or "").port == gw["port"]:
        m = cfg.get("model") or {}
        s = cfg.get("spending") or {}
        return s.get("hermes_provider") or m.get("provider", ""), m.get("model", ""), s.get("base_url") or ""
    return provider or "", model or "", base_url or ""


def _price(provider: str, model: str, base_url: str):
    from agent.usage_pricing import get_pricing_entry
    try:
        e = get_pricing_entry(model, provider=provider, base_url=base_url)
    except Exception:  # noqa: BLE001
        return None
    return e if e and e.input_cost_per_million is not None and e.output_cost_per_million is not None else None


def _cost(provider: str, model: str, base_url: str, api_mode: str, usage, request, price) -> float:
    """What a call cost. Without a usage report (cut off, failed half way): its input at the full price."""
    from agent.usage_pricing import estimate_usage_cost, normalize_usage
    if usage:
        r = estimate_usage_cost(model, normalize_usage(usage, provider=provider, api_mode=api_mode),
                                provider=provider, base_url=base_url)
        if r.amount_usd is not None:
            return float(r.amount_usd)
    try:
        size = len(json.dumps(request, default=str))
    except (TypeError, ValueError):
        size = 0
    return size / 4 * float(price.input_cost_per_million) / 1e6


def _refuse(why: str):
    from hermes_cli.middleware import _DownstreamExecutionError  # a plain error would be skipped and the call made
    raise _DownstreamExecutionError(SpendingStop("rurbot stopped this: " + why + "."))


def limited_call(home_of):
    def llm_execution(request=None, next_call=None, provider="", model="", base_url="", api_mode="", platform="",
                      **_kw):
        home = home_of()
        cfg = settings(home)
        _memory_check(home, cfg)
        provider, model, base_url = _real_route(cfg, provider, model, base_url)
        if not metered(provider, base_url):
            return next_call(request)
        price = _price(provider, model, base_url)
        why = why_not(home, cfg, provider or "this service", price is not None, platform == "cron",
                      f"{provider}/{model}")
        if why:
            _refuse(why)
        if price is None:
            return next_call(request)
        usage, reached = None, False
        try:
            response = next_call(request)
            usage, reached = getattr(response, "usage", None), True
            return response
        except BaseException as exc:
            # an error answer (bad key, too many requests) costs nothing; a call cut off half way does
            original = getattr(exc, "original", exc)
            reached = getattr(original, "status_code", None) is None
            raise
        finally:
            if reached:
                add(home, _cost(provider, model, base_url, api_mode, usage, request, price), "chat")
    return llm_execution


def helper_call(home_of):
    """Hermes' small side calls (titles, summaries): it doesn't let a plugin stop these, so they are only counted."""
    def post_auxiliary_call(provider="", model="", base_url="", usage=None, **_kw):
        home = home_of()
        provider, model, base_url = _real_route(settings(home), provider, model, base_url)
        if not usage or not metered(provider, base_url):
            return
        price = _price(provider, model, base_url)
        if price:
            cached = usage.get("cache_read_tokens") or 0
            usd = ((usage.get("prompt_tokens") or 0) - cached) * float(price.input_cost_per_million)
            usd += cached * float(price.cache_read_cost_per_million or price.input_cost_per_million)
            usd += (usage.get("output_tokens") or 0) * float(price.output_cost_per_million)
            add(home, usd / 1e6, "chat")
    return post_auxiliary_call


def final_error(error_type="", error_message="", **_kw):
    """Hermes shows the reason once instead of trying again."""
    if error_type == "SpendingStop":
        return {"reason": "billing", "retryable": False, "should_fallback": False, "should_rotate_credential": False,
                "message": error_message}
    return None
