# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""The memory's settings: facts for the current message, quick lookups, safe saving, and old chats within reach."""

import json

import pytest

from rurbot import conformance, hermes, state as state_mod
from rurbot.memory import server
from rurbot.paths import Paths


@pytest.fixture
def home(tmp_path):
    paths = Paths(tmp_path / ".rurbot")
    paths.hs_pgdata.mkdir(parents=True)
    st = state_mod.load(paths.state_file)
    st["memory"].update(llm_provider="none", reranker="onnx", port=18888)
    return paths, st


def test_lookups_stay_quick_and_summary_pages_get_room_to_finish(home):
    env = server.build_env(*home, "", "t")
    assert [env[f"HINDSIGHT_API_RERANKER_MAX_CANDIDATES_{x}"] for x in ("LOW", "MID", "HIGH")] == ["30", "60", "150"]
    assert env["HINDSIGHT_API_RERANKER_ONNX_BATCH_SIZE"] == "4"
    assert env["HINDSIGHT_API_REFLECT_MAX_COMPLETION_TOKENS"] == "32768"


def test_the_database_waits_until_its_data_is_on_the_disk(home):
    assert server.build_env(*home, "", "t")["HINDSIGHT_API_DATABASE_URL"].endswith("pgdata&fsync=on")


def test_facts_are_looked_up_for_the_current_message(home):
    cfg = hermes.plugin_config(*home)
    assert cfg["recall_sync"] is True and cfg["recall_min_scores"] == {"reranker": 0.01}


def test_no_lowest_score_without_the_model_that_gives_scores(home):
    """The plain sorting has only ranks: Hindsight would drop facts by a number that says nothing about them."""
    paths, st = home
    st["memory"]["reranker"] = "rrf"
    assert "recall_min_scores" not in hermes.plugin_config(paths, st)


def test_the_lowest_score_follows_a_change_of_the_sorting(home):
    paths, st = home
    server.configure(paths, st)
    f = hermes.plugin_settings_file(paths)
    assert not f.exists()  # a first installation: the plugin comes later and writes it
    f.parent.mkdir(parents=True)
    hermes.write_plugin_config(paths, st)
    st["memory"]["reranker"] = "rrf"
    assert server.configure(paths, st) and "recall_min_scores" not in json.loads(f.read_text())
    st["memory"]["reranker"] = "onnx"
    assert server.configure(paths, st) and json.loads(f.read_text())["recall_min_scores"]
    # a change that failed is undone: hindsight.env is put back first and then needs no change
    st["memory"]["reranker"] = "rrf"
    server.configure(paths, st)
    f.write_text('{"recall_min_scores": {"reranker": 0.01}}')
    assert not server.configure(paths, st) and "recall_min_scores" not in json.loads(f.read_text())


@pytest.mark.parametrize("running,options,asked,stopped", [
    (True, '/x/postgres "-D" "/d" "-F" "-c" "work_mem=64MB"', True, True),
    (True, '/x/postgres "-D" "/d" "-F" "-c" "fsync=on"', True, False),
    (False, '/x/postgres "-D" "/d" "-F"', True, False),
    (True, '/x/postgres "-D" "/d" "-F"', False, False),  # settings of an older version, after going back to it
])
def test_a_database_started_without_safe_saving_is_started_again(home, monkeypatch, running, options, asked, stopped):
    """Restarting only the memory server goes on with the running database and its old settings."""
    paths, st = home
    (paths.hs_pgdata / "PG_VERSION").write_text("18")
    (paths.hs_pgdata / "rurbot.pass").write_text("ab12\n")
    (paths.hs_pgdata / "postmaster.opts").write_text(options + "\n")
    if running:
        (paths.hs_pgdata / "postmaster.pid").write_text("1\n")
    server.configure(paths, st)
    if not asked:
        paths.hs_env.write_text(paths.hs_env.read_text().replace("&fsync=on", ""))
    calls = []

    class Service:
        def __init__(self, *_a): pass
        def is_running(self, _n): return not calls
        def start(self, _n): calls.append("start")
        def stop(self, _n): calls.append("stop")
        def install(self, *_a, **_k): pass

    class Client:
        def health(self): return not calls
        def wait_healthy(self, timeout=0): return True
    monkeypatch.setattr(server, "ServiceManager", Service)
    monkeypatch.setattr(server, "client", lambda *_a, **_k: Client())
    monkeypatch.setattr(server, "stop_database", lambda _p: calls.append("database"))
    server.ensure_running(paths, st)
    assert calls == (["stop", "database", "start"] if stopped else [])


def test_the_old_chats_are_within_reach(home):
    paths, st = home
    hidden = hermes.desired_settings(st)["tools.tool_search.defer"]
    assert "session_search" not in hidden and "image_generate" in hidden  # the rest stays as Hermes has it
    text = hermes.soul_section(paths, st)
    assert "`session_search`" in text and "Only then say" in text


def test_a_setting_that_hindsight_no_longer_reads_is_named(home, monkeypatch, tmp_path):
    """Hindsight ignores a setting it doesn't know without a word, so a new version could switch one off unnoticed."""
    import sys
    paths, st = home
    api = tmp_path / "lib" / "hindsight_api"
    api.mkdir(parents=True)
    (api / "__init__.py").write_text("")
    known = [k for k in server.build_env(paths, st, "", "t") if k.startswith("HINDSIGHT_") and not k.endswith("BATCH_SIZE")]
    (api / "config.py").write_text(
        "import os\nclass HindsightConfig:\n    @classmethod\n    def from_env(cls):\n"
        f"        [os.getenv(k) for k in {[k for k in known if not k.endswith('_MID')]!r}]\n        return cls()\n"
        "    def reranker_chain(self):\n        return os.getenv('HINDSIGHT_API_RERANKER_' + 'ONNX_BATCH_SIZE')\n")
    monkeypatch.setenv("PYTHONPATH", str(api.parent))
    monkeypatch.setattr(server, "venv_python", lambda _p: sys.executable)
    server.configure(paths, st)
    assert conformance.unread_by_hindsight(paths) == ["HINDSIGHT_API_RERANKER_MAX_CANDIDATES_MID"]
    (api / "config.py").write_text("import os\nclass HindsightConfig:\n    @classmethod\n    def from_env(cls):\n        dict(os.environ.items())\n"
                                  "        return cls()\n    def reranker_chain(self): pass\n")
    with pytest.raises(Exception, match="can't tell"):  # it reads everything there is: this check would see nothing
        conformance.unread_by_hindsight(paths)


def test_a_setting_that_hermes_no_longer_knows_is_named(home, monkeypatch, tmp_path):
    import sys
    paths, st = home
    cli = tmp_path / "lib" / "hermes_cli"
    cli.mkdir(parents=True)
    paths.hermes_agent.mkdir(parents=True)
    (cli / "__init__.py").write_text("")
    own = [*hermes.HIDDEN_TOOLS, "session_search"]
    config = ("def _validate_config_key(k): return (k != 'web.keyless_rescue', '')\n"
              "DEFAULT_CONFIG = {'tools': {'tool_search': {'defer': %r}}}\n")
    (cli / "config.py").write_text(config % own)
    monkeypatch.setenv("PYTHONPATH", str(cli.parent))
    monkeypatch.setattr(hermes, "hermes_python", lambda _p: sys.executable)
    assert conformance.unknown_to_hermes(paths, st) == ["web.keyless_rescue"]
    (cli / "config.py").write_text(config % [*own[1:], "new_tool"])  # a new version hides other tools: follow it
    found = conformance.unknown_to_hermes(paths, st)
    assert found[0] == "web.keyless_rescue" and own[0] in found[1] and "new_tool" in found[1]


def test_a_setting_that_the_plugin_no_longer_reads_is_named(home):
    paths, st = home
    plugin = paths.hermes_home / "plugins" / "hindsight"
    plugin.mkdir(parents=True)
    keys = [k for k in hermes.plugin_config(paths, st) if k != "recall_sync"]
    (plugin / "__init__.py").write_text("\n".join(f'cfg.get("{k}")' for k in keys) + '\n# recall_sync is gone\n')
    assert conformance.unread_by_plugin(paths, st) == ["recall_sync"]


def test_the_models_arrive_where_the_progress_can_be_seen(home):
    """Hugging Face's Xet downloader writes a file only at its end: the installer stood at one number for minutes."""
    assert server.build_env(*home, "", "t")["HF_HUB_DISABLE_XET"] == "1"
