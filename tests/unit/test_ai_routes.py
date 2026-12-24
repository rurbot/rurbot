# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Each AI route is its own choice, every route checks what a service allows, a failed switch changes nothing."""
from __future__ import annotations

import io

import pytest

from rurbot import doctor, hermes, providers, setup, state as state_mod
from rurbot.memory import ops, server
from rurbot.paths import Paths
from rurbot.proc import RurbotError


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    paths = Paths(tmp_path / ".rurbot")
    monkeypatch.setenv("RURBOT_HOME", str(paths.home))
    paths.hermes_home.mkdir(parents=True)
    (paths.hermes_home / "config.yaml").write_text("model:\n  provider: x\n")
    st = state_mod.load(paths.state_file)
    st["user"]["name"] = "Test"
    state_mod.save(paths.state_file, st)
    monkeypatch.setattr(hermes, "model_ids", lambda p, hp: [])
    return paths


def _st(**model):
    st = state_mod.load(Paths.default().state_file)
    st["model"].update(model)
    return st


# ---------------------------------------------------------------- one eligibility rule for every route
def test_opencode_go_is_chat_only():
    go = providers.get("opencode-go")
    assert providers.route_problem(go, "chat") == ""
    assert providers.route_problem(go, "memory")
    assert "directly" in providers.route_problem(go, "gateway")
    assert "directly" in providers.route_problem(go, "worker")
    assert providers.route_problem(providers.get("deepseek"), "memory") == ""


def test_memory_route_never_uses_a_service_that_forbids_it(home):
    st = _st(provider="opencode-go", model="m")
    st["memory"]["llm_provider"] = ""  # an older install's "same as chat"
    assert server.memory_route(st)[0] is None
    st["memory"]["llm_provider"] = "opencode-go"  # even if written explicitly
    assert server.memory_route(st)[0] is None


def test_explicit_memory_provider_is_checked(home):
    opts = setup.SetupOptions(non_interactive=True, memory_provider="opencode-go", memory_model="m")
    with pytest.raises(RurbotError, match="memory"):
        setup.plan_memory(home, _st(), providers.get("deepseek"), "a", "a", "k", opts)


def test_worker_refuses_go(home):
    from rurbot.packs import evolve
    with pytest.raises(RurbotError, match="directly"):
        evolve._model_args(_st(provider="opencode-go", model="m"))


def test_gateway_refuses_go(home):
    from rurbot.packs import model_gateway
    with pytest.raises(RurbotError, match="directly"):
        model_gateway.install(home, _st(provider="opencode-go", model="m"))


# ---------------------------------------------------------------- memory consent is independent
def test_switching_chat_keeps_memory_none(home):
    st = _st(provider="deepseek", model="d")
    st["memory"]["llm_provider"] = "none"
    mem = setup.plan_memory(home, st, providers.get("anthropic"), "s", "h", "k", setup.SetupOptions(non_interactive=True))
    assert mem[0] == "none"


def test_switching_chat_keeps_memory_service(home):
    st = _st(provider="deepseek", model="d")
    st["memory"].update(llm_provider="gemini", llm_model="g")
    mem = setup.plan_memory(home, st, providers.get("anthropic"), "s", "h", "k", setup.SetupOptions(non_interactive=True))
    assert mem[:2] == ("gemini", "g") and mem[3] is None  # None = keep the saved memory key


def test_first_setup_names_memory_explicitly(home):
    mem = setup.plan_memory(home, _st(), providers.get("deepseek"), "d", "d", "k", setup.SetupOptions(non_interactive=True))
    assert mem[0] == "deepseek"


def test_migration_pins_same_as_chat(home):
    from rurbot import selfmanage as sm
    st = _st(provider="deepseek", model="d")
    state_mod.save(home.state_file, st)
    sm.migrate_legacy(home)
    assert state_mod.load(home.state_file)["memory"]["llm_provider"] == "deepseek"
    st = _st(provider="opencode-go", model="m")
    st["memory"]["llm_provider"] = ""
    state_mod.save(home.state_file, st)
    sm.migrate_legacy(home)
    got = state_mod.load(home.state_file)["memory"]
    assert got["llm_provider"] == "none" and got["unextracted_since"].startswith("1970")


def test_blank_local_memory_model_refused(home):
    opts = setup.SetupOptions(non_interactive=True, memory_provider="ollama", memory_model=" ")
    with pytest.raises(RurbotError, match="memory model"):
        setup.plan_memory(home, _st(), providers.get("deepseek"), "d", "", "k", opts)


# ---------------------------------------------------------------- keys and models
def test_new_key_beats_saved_key(home, monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    (home.hermes_home / ".env").write_text("DEEPSEEK_API_KEY=old-key\n")
    monkeypatch.setattr("sys.stdin", io.StringIO("new-key\n"))
    p = providers.get("deepseek")
    assert setup.read_key(p, setup.SetupOptions(non_interactive=True, key_stdin=True)) == "new-key"


def test_two_supplied_keys_are_consumed_in_order_even_with_environment_keys(home, monkeypatch):
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "old")
    monkeypatch.setattr(setup, "_STDIN_LINES", None)
    monkeypatch.setattr("sys.stdin", io.StringIO("chat-fixture\nmemory-fixture\n"))
    opts = setup.SetupOptions(non_interactive=True, key_stdin=True)
    assert setup.read_key(providers.get("opencode-go"), opts) == "chat-fixture"
    assert setup.read_key(providers.get("deepseek"), opts, purpose=" for memory") == "memory-fixture"


def test_rejected_saved_key_is_not_reused(home, monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    (home.hermes_home / ".env").write_text("DEEPSEEK_API_KEY=old-key\n")
    monkeypatch.setattr(providers, "check_key", lambda p, k, b="": (providers.KeyCheck.BAD, "401"))
    with pytest.raises(RurbotError, match="no key"):
        setup.read_key(providers.get("deepseek"), setup.SetupOptions(non_interactive=True))


def test_retired_default_model_loses_to_offered_one():
    assert providers.pick_model("old-model", ("nomatch",), ["new-a", "new-b"]) == "new-a"
    assert providers.pick_model("old-model", ("b",), ["new-a", "new-b"]) == "new-b"


def test_unknown_model_refused(home, monkeypatch):
    monkeypatch.setattr(hermes, "model_ids", lambda p, hp: ["real-1", "real-2"])
    with pytest.raises(RurbotError, match="doesn't offer"):
        setup.choose_models(home, providers.get("deepseek"), setup.SetupOptions(non_interactive=True, model="nope"))


def test_hermes_provider_known_in_a_fresh_process(home, monkeypatch):
    monkeypatch.setattr(hermes, "registry_entry", lambda p, hid: {"auth_type": "api_key", "label": "Acme",
                                                                   "key_env": "ACME_KEY",
                                                                   "base_url": "https://acme.example/v1"})
    setup.resolve(home, "hermes:acme")
    providers._EXTRA.clear()  # what a new process starts with
    p = providers.get("hermes:acme")
    assert p.key_env == "ACME_KEY" and p.base_url == "https://acme.example/v1"


# ---------------------------------------------------------------- a failed switch changes nothing
def test_failed_switch_puts_previous_setup_back(home, monkeypatch):
    st = _st(provider="deepseek", model="d")
    st["memory"].update(llm_provider="deepseek", llm_model="d")
    state_mod.save(home.state_file, st)
    (home.hermes_home / ".env").write_text("DEEPSEEK_API_KEY=old\n")
    home.hermes_bin.parent.mkdir(parents=True, exist_ok=True)
    home.hermes_bin.write_text("")
    monkeypatch.setattr(providers, "check_key", lambda p, k, b="": (providers.KeyCheck.OK, "ok"))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "new")

    def broken_apply(paths, st, p, *a):
        st["model"]["provider"] = p.id
        state_mod.save(paths.state_file, st)
        (paths.hermes_home / ".env").write_text("ANTHROPIC_API_KEY=new\n")
        raise RurbotError("the service is unreachable")
    monkeypatch.setattr(setup, "apply", broken_apply)
    monkeypatch.setattr(server, "ensure_running", lambda *a, **k: None)
    with pytest.raises(RurbotError, match="previous AI service setup was put back"):
        setup.run_setup(setup.SetupOptions(non_interactive=True, provider="anthropic", model="s",
                                           accept_unlimited=True))
    assert state_mod.load(home.state_file)["model"]["provider"] == "deepseek"
    assert "DEEPSEEK_API_KEY=old" in (home.hermes_home / ".env").read_text()
    assert not list(home.home.glob("setup-*"))


# ---------------------------------------------------------------- facts extracted later
class _FakeHS:
    def __init__(self, docs):
        self.docs, self.reprocessed = docs, []

    def iter_documents(self, bank):
        return iter(self.docs)

    def reprocess_document(self, bank, doc):
        self.reprocessed.append(doc)
        return "op-" + doc

    def wait_operation(self, bank, op):
        if op == "op-bad":
            raise RurbotError("failed")
        return {"status": "completed"}


def test_extract_processes_only_what_was_stored_without_extraction(home):
    st = _st(provider="deepseek", model="d")
    st["memory"].update(llm_provider="deepseek", llm_model="d", unextracted_since="2026-12-01T00:00:00+00:00")
    state_mod.save(home.state_file, st)
    hs = _FakeHS([{"id": "old", "updated_at": "2026-11-01T00:00:00+00:00"},
                  {"id": "new", "updated_at": "2026-12-05T00:00:00Z"}])
    assert ops.extract_stored(home, st, hs) == (1, [])
    assert hs.reprocessed == ["new"]
    assert "unextracted_since" not in state_mod.load(home.state_file)["memory"]


def test_extract_keeps_the_marker_when_something_failed(home):
    st = _st(provider="deepseek", model="d")
    st["memory"].update(llm_provider="deepseek", llm_model="d", unextracted_since="1970-01-01T00:00:00+00:00")
    state_mod.save(home.state_file, st)
    done, failed = ops.extract_stored(home, st, _FakeHS([{"id": "ok", "updated_at": "2026-12-05T00:00:00Z"},
                                                          {"id": "bad", "updated_at": "2026-12-05T00:00:00Z"}]))
    assert (done, failed) == (1, ["bad"])
    mem = state_mod.load(home.state_file)["memory"]
    assert "unextracted_since" not in mem and mem["unextracted_ids"] == ["bad"]
    hs = _FakeHS([{"id": "ok", "updated_at": "2026-12-05T00:00:00Z"}, {"id": "bad", "updated_at": "2026-12-05T00:00:00Z"}])
    st = state_mod.load(home.state_file)
    ops.extract_stored(home, st, hs)  # the retry sends only what failed
    assert hs.reprocessed == ["bad"]


def test_extract_needs_a_memory_service(home):
    st = _st(provider="opencode-go", model="m")
    st["memory"]["llm_provider"] = "none"
    with pytest.raises(RurbotError, match="no service"):
        ops.extract_stored(home, st, _FakeHS([]))


def test_storing_without_extraction_is_noted(home, monkeypatch):
    st = _st(provider="opencode-go", model="m")
    st["memory"]["llm_provider"] = "none"
    monkeypatch.setattr(server, "build_env", lambda *a: {"X": "1"})
    server.configure(home, st)
    assert st["memory"]["unextracted_since"]


# ---------------------------------------------------------------- doctor: configured is not answering
def test_doctor_wants_a_real_answer(home):
    import sqlite3
    from datetime import datetime, timezone
    st = _st(provider="deepseek", model="d", changed_at="2026-12-20T00:00:00+00:00")
    assert doctor.last_answer(home, st) is None
    con = sqlite3.connect(home.hermes_home / "state.db")
    con.execute("CREATE TABLE messages (role TEXT, content TEXT, timestamp REAL, finish_reason TEXT)")
    old = datetime(2026, 12, 1, tzinfo=timezone.utc).timestamp()  # before the switch: proves nothing
    con.execute("INSERT INTO messages VALUES ('assistant', 'hi', ?, 'stop')", (old,))
    con.commit()
    assert doctor.last_answer(home, st) is None
    new = datetime(2026, 12, 21, tzinfo=timezone.utc).timestamp()
    con.execute("INSERT INTO messages VALUES ('assistant', 'hi', ?, 'stop')", (new,))
    con.commit()
    con.close()
    assert doctor.last_answer(home, st).day == 21


def test_stopped_switch_puts_previous_setup_back(home, monkeypatch):
    import os
    import signal
    st = _st(provider="deepseek", model="d")
    state_mod.save(home.state_file, st)
    home.hermes_bin.parent.mkdir(parents=True, exist_ok=True)
    home.hermes_bin.write_text("")
    monkeypatch.setattr(providers, "check_key", lambda p, k, b="": (providers.KeyCheck.OK, "ok"))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "new")

    def killed_apply(paths, st, p, *a):
        st["model"]["provider"] = p.id
        state_mod.save(paths.state_file, st)
        os.kill(os.getpid(), signal.SIGTERM)  # the window was closed mid-switch
    monkeypatch.setattr(setup, "apply", killed_apply)
    monkeypatch.setattr(server, "ensure_running", lambda *a, **k: None)
    with pytest.raises(RurbotError, match="put back"):
        setup.run_setup(setup.SetupOptions(non_interactive=True, provider="anthropic", model="s",
                                           accept_unlimited=True))
    assert state_mod.load(home.state_file)["model"]["provider"] == "deepseek"


def test_doctor_sees_a_failed_reply_after_the_last_answer(home):
    """Hermes saves a failed turn as an assistant row ("Your request was not processed"): not an answer."""
    import json
    import sqlite3
    from datetime import datetime, timezone
    st = _st(provider="opencode-go", model="m", changed_at="2026-12-20T00:00:00+00:00")
    st["model"]["last_answer"] = "2026-12-21T00:00:00+00:00"
    con = sqlite3.connect(home.hermes_home / "state.db")
    con.execute("CREATE TABLE messages (role TEXT, content TEXT, timestamp REAL, finish_reason TEXT, "
                "display_kind TEXT, display_metadata TEXT)")
    t = datetime(2026, 12, 22, tzinfo=timezone.utc).timestamp()
    con.execute("INSERT INTO messages VALUES ('assistant', 'Your request was not processed.', ?, NULL, "
                "'failed_turn', ?)", (t, json.dumps({"error": "HTTP 401: Invalid credential",
                                                    "error_surface": {"layer": "auth"}})))
    con.commit()
    assert doctor.last_answer(home, st).day == 21  # the failure isn't counted as an answer
    when, why = doctor.last_failure(home, st)
    assert when.day == 22 and "key" in why
    status, detail = next((c.status, c.detail) for c in doctor.checks(home, st) if c.name == "AI service")
    assert status == "fail" and "rejected the key" in detail and "Repair" in detail
    later = datetime(2026, 12, 23, tzinfo=timezone.utc).timestamp()  # a real answer after the failure clears it
    con.execute("INSERT INTO messages VALUES ('assistant', 'hi', ?, 'stop', 'message', NULL)", (later,))
    con.commit()
    con.close()
    assert doctor.last_failure(home, st) is None


# ---------------------------------------------------------------- local services: the models come from the service
def _serve_models(ids):
    import json
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class H(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            body = json.dumps({"object": "list", "data": [{"id": i} for i in ids]}).encode()
            self.send_response(200 if self.path == "/v1/models" else 404)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass
    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_port}/v1"


def test_a_local_service_offers_what_it_has_downloaded(home):
    srv, url = _serve_models(["nomic-embed-text:latest", "qwen3:0.6b", "llama3.2:1b"])
    try:
        opts = setup.SetupOptions(non_interactive=True, base_url=url)
        agent, memory = setup.choose_models(home, providers.get("ollama"), opts)
        assert agent == "qwen3:0.6b" and memory == "qwen3:0.6b"  # an embedding model can't chat
    finally:
        srv.shutdown()


def test_a_local_service_without_models_says_what_to_do(home):
    srv, url = _serve_models(["nomic-embed-text:latest"])
    try:
        with pytest.raises(RurbotError, match="download a model in it first"):
            setup.choose_models(home, providers.get("ollama"), setup.SetupOptions(non_interactive=True, base_url=url))
    finally:
        srv.shutdown()
    with pytest.raises(RurbotError, match="isn't answering at"):
        setup.choose_models(home, providers.get("ollama"),
                            setup.SetupOptions(non_interactive=True, base_url="http://127.0.0.1:9/v1"))


def test_ollama_models_too_small_for_hermes_are_skipped(home, monkeypatch):
    from rurbot import hermes
    srv, url = _serve_models(["qwen3:0.6b", "llama3.2:1b"])
    monkeypatch.setattr(hermes, "ollama_windows", lambda p, u, ms: ({"qwen3:0.6b": 40960, "llama3.2:1b": 131072}, 64000))
    try:
        agent, _memory = setup.choose_models(home, providers.get("ollama"),
                                             setup.SetupOptions(non_interactive=True, base_url=url))
        assert agent == "llama3.2:1b"  # qwen is preferred, but Hermes can't work in 40,960 tokens
        monkeypatch.setattr(hermes, "ollama_windows", lambda p, u, ms: ({"qwen3:0.6b": 40960, "llama3.2:1b": 8192}, 64000))
        with pytest.raises(RurbotError, match="64,000") as e:
            setup.choose_models(home, providers.get("ollama"), setup.SetupOptions(non_interactive=True, base_url=url))
        assert "qwen3:0.6b (40,960)" in str(e.value) and "llama3.2" in str(e.value)
    finally:
        srv.shutdown()
