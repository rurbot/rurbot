# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Pay-per-use services stop at the monthly limit; what can't be limited isn't used in the background."""

import json
import sys
import types
from types import SimpleNamespace as NS

import pytest

from rurbot import providers, spending, state as state_mod
from rurbot.memory import server
from rurbot.paths import Paths
from rurbot.proc import RurbotError


class _Down(Exception):
    def __init__(self, original):
        super().__init__(str(original))
        self.original = original


@pytest.fixture
def home(tmp_path, monkeypatch):
    paths = Paths(tmp_path / ".rurbot")
    st = state_mod.load(paths.state_file)
    st["model"].update(provider="deepseek", model="m")
    st["spending"].update(monthly_limit=1.0, prices={"deepseek/m": [1.0, 2.0, 0.1]})
    state_mod.save(paths.state_file, st)
    pricing = types.ModuleType("agent.usage_pricing")
    entry = NS(input_cost_per_million=1.0, output_cost_per_million=2.0, cache_read_cost_per_million=0.1)
    pricing.get_pricing_entry = lambda model, provider="", base_url="": entry if model == "m" else None
    pricing.normalize_usage = lambda usage, **kw: usage
    pricing.estimate_usage_cost = lambda model, u, **kw: NS(amount_usd=(u.i * 1.0 + u.o * 2.0) / 1e6)
    middleware = types.ModuleType("hermes_cli.middleware")
    middleware._DownstreamExecutionError = _Down
    for name, mod in (("agent", types.ModuleType("agent")), ("agent.usage_pricing", pricing),
                      ("hermes_cli", types.ModuleType("hermes_cli")), ("hermes_cli.middleware", middleware)):
        monkeypatch.setitem(sys.modules, name, mod)
    return paths


def _set(paths, **kw):
    st = state_mod.load(paths.state_file)
    st["spending"].update(kw)
    state_mod.save(paths.state_file, st)


def _call(paths, usage=(500_000, 0), provider="deepseek", model="m", base_url="https://api.deepseek.com/v1", **kw):
    made = []

    def next_call(request):
        made.append(request)
        if isinstance(usage, Exception):
            raise usage
        return NS(usage=NS(i=usage[0], o=usage[1]) if usage else None)
    c = spending.core()
    try:
        c.limited_call(lambda: paths.home)(request={"messages": ["x" * 400]}, next_call=next_call, provider=provider,
                                           model=model, base_url=base_url, **kw)
        return len(made), ""
    except _Down as exc:
        assert type(exc.original).__name__ == "SpendingStop"
        return len(made), str(exc)


def _used(paths):
    return spending.core().read(paths.home)["usd"]


def test_calls_add_up_and_stop_at_the_limit(home):
    assert _call(home)[0] == _call(home)[0] == 1
    assert _used(home) == pytest.approx(1.0)
    made, why = _call(home)
    assert made == 0 and "limit of $1.00" in why
    _set(home, monthly_limit=2.0)
    assert _call(home)[0] == 1


def test_a_new_month_starts_at_zero(home):
    _call(home, usage=(2_000_000, 0))
    f = home.home / "state" / "spending.json"
    d = json.loads(f.read_text())
    f.write_text(json.dumps({**d, "month": "2020-01"}))
    assert _call(home)[0] == 1 and _used(home) == pytest.approx(0.5)


def test_no_limit_and_an_unreadable_record_stop_calls(home):
    _set(home, monthly_limit=0.0)
    assert _call(home) == (0, _call(home)[1]) and "no monthly limit is set" in _call(home)[1]
    _set(home, monthly_limit=5.0)
    (home.home / "state").mkdir(exist_ok=True)
    (home.home / "state" / "spending.json").write_text("{half")
    made, why = _call(home)
    assert made == 0 and "can't be read" in why
    assert spending.summary(home, state_mod.load(home.state_file))[0] == "fail"


def test_unconfirmed_memory_budget_stays_paused_across_months(home):
    _set(home, memory_route="deepseek/m", monthly_limit=0, memory_paused="2020-01")
    assert spending.memory_paused(state_mod.load(home.state_file))


def test_restore_can_finish_while_spending_is_blocked(home, monkeypatch):
    monkeypatch.setenv("RURBOT_RESTORING", "1")
    spending.core().add(home.home, 1, "chat")
    assert spending.summary(home, state_mod.load(home.state_file))[0] == "warn"
    assert _call(home)[0] == 0


def test_plans_and_local_models_are_not_limited(home):
    _set(home, monthly_limit=0.0)
    for provider, url in (("openai-codex", "https://chatgpt.com/x"), ("opencode-go", "https://opencode.ai/zen/go/v1"),
                          ("custom", "http://127.0.0.1:11434/v1"), ("lmstudio", "http://localhost:1234/v1")):
        assert _call(home, provider=provider, base_url=url) == (1, "")
    assert _used(home) == 0
    for url in ("https://127.0.0.1.evil.example/v1", "https://api.example.com", ""):
        assert _call(home, provider="custom", base_url=url)[0] == 0


def test_an_unknown_price_needs_a_yes_and_never_runs_in_the_background(home):
    assert "tick that you accept" in _call(home, model="new")[1]
    _set(home, unlimited_for="deepseek/new")
    assert _call(home, model="new")[0] == 1
    assert _call(home, model="new", platform="cron")[0] == 0
    assert _call(home, model="other")[0] == 0  # the yes was for one model


def test_a_call_cut_off_half_way_still_counts_but_an_error_answer_does_not(home):
    with pytest.raises(ConnectionError):
        _call(home, usage=ConnectionError())
    cut = _used(home)
    assert cut > 0
    refused = RuntimeError("401")
    refused.status_code = 401
    with pytest.raises(RuntimeError):
        _call(home, usage=refused)
    assert _used(home) == cut


def test_the_local_gateway_does_not_hide_a_paid_service(home):
    st = state_mod.load(home.state_file)
    st["model_gateway"] = {"enabled": True, "port": 4555}
    st["spending"].update(hermes_provider="deepseek", base_url="https://api.deepseek.com/v1", monthly_limit=0.0)
    state_mod.save(home.state_file, st)
    assert _call(home, provider="custom", base_url="http://127.0.0.1:4555/v1")[0] == 0


def test_side_calls_are_counted(home):
    spending.core().helper_call(lambda: home.home)(provider="deepseek", model="m", base_url="https://api.deepseek.com/v1",
        usage={"prompt_tokens": 1_000_000, "cache_read_tokens": 500_000, "output_tokens": 100_000})
    assert _used(home) == pytest.approx(0.5 + 0.05 + 0.2)


METRICS = """# HELP hindsight_llm_tokens_input_tokens_total x
hindsight_llm_tokens_input_tokens_total{model="m",scope="retain"} %d
hindsight_llm_tokens_output_tokens_total{model="m"} %d
hindsight_llm_tokens_cached_input_tokens_total{model="m"} 0
hindsight_llm_tokens_input_tokens_created{model="m"} 1.7e9
"""


def test_memory_counts_too_pauses_at_the_limit_and_comes_back(home, monkeypatch):
    import io
    import urllib.request
    seen = [METRICS % (300_000, 100_000)]
    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: io.BytesIO(seen[0].encode()))
    restarts = []
    docs = [{"id": "in the pause", "updated_at": "2999-01-01T00:00:00Z"}]
    hs = type("HS", (), {"health": lambda self: True, "iter_documents": lambda self, bank: iter(docs)})()
    monkeypatch.setattr(server, "ensure_running", lambda *a, **k: restarts.append(1) or hs)
    _set(home, memory_route="deepseek/m")
    st = state_mod.load(home.state_file)
    st["memory"].update(llm_provider="deepseek", llm_model="m")
    state_mod.save(home.state_file, st)
    assert spending.check_memory(home) == "running" and _used(home) == pytest.approx(0.5)
    assert spending.check_memory(home) == "running" and _used(home) == pytest.approx(0.5)  # nothing counted twice
    seen[0] = METRICS % (600_000, 100_000)
    assert spending.check_memory(home) == "running" and _used(home) == pytest.approx(0.8)
    server.configure(home, st, llm_api_key="memory-fixture")
    seen[0] = METRICS % (200_000, 0)  # the engine restarted: its counters began again
    assert spending.check_memory(home) == "paused" and _used(home) == pytest.approx(1.0)
    st = state_mod.load(home.state_file)
    assert server.memory_route(st)[0] is None and server.chosen_route(st)[0].id == "deepseek"
    assert st["memory"]["llm_provider"] == "deepseek" and restarts == [1]
    _set(home, monthly_limit=5.0)
    assert spending.check_memory(home) == "running"
    assert server.memory_route(state_mod.load(home.state_file))[0].id == "deepseek"
    assert server.read_env(home)["HINDSIGHT_API_LLM_API_KEY"] == "memory-fixture"
    from rurbot.memory import ops
    docs.append({"id": "after the pause", "updated_at": "2999-02-01T00:00:00Z"})  # not to be paid for twice
    assert ops.unextracted(hs, state_mod.load(home.state_file)) == ["in the pause"]


def test_setup_asks_for_a_limit_before_anything_changes(home, monkeypatch):
    st = state_mod.load(home.state_file)
    st["spending"] = {}
    known = {"deepseek/m": [1.0, 2.0, 0.1]}
    monkeypatch.setattr(spending, "look_up", lambda paths, routes: {k: v for k, v in known.items()
                                                                    if k in {f"{p}/{m}" for p, m, _ in routes}})
    p = providers.get("deepseek")
    mem = ("deepseek", "m", "", "k")
    with pytest.raises(RurbotError, match="monthly-limit"):
        spending.prepare(home, st, p, "m", "", mem, "", False)
    assert spending.prepare(home, st, p, "m", "", mem, "7.5", False) == mem and st["spending"]["monthly_limit"] == 7.5
    with pytest.raises(RurbotError, match="accept-unlimited"):
        spending.prepare(home, st, p, "new", "", ("none", "", "", ""), "5", False)
    # memory works in the background: an unknown price means no paid extraction, whatever was accepted for chat
    assert spending.prepare(home, st, p, "new", "", ("deepseek", "new", "", "k"), "5", True)[0] == "none"
    assert st["spending"]["unlimited_for"] == "deepseek/new" and not st["spending"]["memory_route"]
    with pytest.raises(RurbotError, match="choose another model"):
        spending.prepare(home, st, p, "m", "", ("deepseek", "new", "", "k"), "5", False, None, True)
    local = providers.get("ollama")
    assert spending.prepare(home, {"spending": {}}, local, "x", "", ("ollama", "x", "", ""), "", False)[0] == "ollama"


@pytest.mark.parametrize("bad", ["", "0", "-3", "lots", "nan", "inf", "1e9"])
def test_a_limit_is_a_sensible_amount(bad):
    with pytest.raises(RurbotError):
        spending.parse_limit(bad)
    assert spending.parse_limit("$12.50") == 12.5


def test_the_plugin_knows_which_services_have_a_fixed_price():
    fixed = {p.hermes_provider for p in providers.PROVIDERS.values() if p.group == "subscription"} | {"opencode-go"}
    assert spending.core().PLANS == fixed
