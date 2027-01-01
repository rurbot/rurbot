# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Provider catalog, memory routing, the approval guard and the self-management CLI."""

import importlib.util
import json
import sys
from pathlib import Path

import pytest

from rurbot import cli, providers
from rurbot.memory import server
from rurbot.proc import RurbotError

PLUGIN = Path(__file__).resolve().parents[2] / "src" / "rurbot" / "data" / "hermes-plugin" / "__init__.py"


def _plugin():
    spec = importlib.util.spec_from_file_location("rurbot_plugin_under_test", PLUGIN)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _state(provider="opencode-go", model="deepseek-v4.1-flash", **mem):
    return {"model": {"provider": provider, "model": model, "base_url": ""},
            "memory": {"port": 1, "llm_provider": "", "llm_model": "", "llm_base_url": "", **mem},
            "user": {"timezone": ""}}


def test_catalog_has_beginner_choices_in_order():
    ids = [p.id for p in providers.beginner_list()]
    assert ids[0] == "chatgpt"
    for must in ("anthropic", "openai", "gemini", "openrouter", "deepseek", "opencode-go", "ollama", "custom"):
        assert must in ids
    chat = providers.get("chatgpt")
    assert chat.signin == "device" and chat.hermes_provider == "openai-codex" and chat.hs_signin == "chatgpt"
    assert providers.get("openai-codex").id == "chatgpt"  # alias


def test_pick_model_prefers_catalog_then_preferences():
    assert providers.pick_model("a", ("x",), []) == "a"
    assert providers.pick_model("a", ("haiku",), ["b", "a"]) == "a"
    assert providers.pick_model("gone", ("haiku",), ["claude-sonnet", "claude-haiku-5-5"]) == "claude-haiku-5-5"
    assert providers.pick_model("", (), ["first", "second"]) == "first"


def test_memory_route_same_service_and_separate_service():
    p, model, _ = server.memory_route(_state("anthropic", "claude-sonnet-5-5", llm_model="claude-haiku-5-5"))
    assert p.id == "anthropic" and model == "claude-haiku-5-5"
    p, model, base = server.memory_route(_state(llm_provider="deepseek", llm_model="deepseek-flash"))
    assert p.id == "deepseek" and model == "deepseek-flash" and base == ""
    p, _, _ = server.memory_route(_state(llm_provider="none"))
    assert p is None
    p, _, _ = server.memory_route({"model": {"provider": ""}, "memory": {}, "user": {}})
    assert p is None


def test_hindsight_env_for_each_kind():
    assert providers.hindsight_llm_env(None, "") == {"HINDSIGHT_API_LLM_PROVIDER": "none"}
    env = providers.hindsight_llm_env(providers.get("chatgpt"), "gpt-x", chatgpt_home="/h/chatgpt")
    assert env["HINDSIGHT_API_LLM_PROVIDER"] == "chatgpt"
    assert env["HINDSIGHT_API_LLM_CHATGPT_HOME"] == "/h/chatgpt"
    assert "HINDSIGHT_API_LLM_API_KEY" not in env
    env = providers.hindsight_llm_env(providers.get("xai"), "grok", api_key="k")
    assert env["HINDSIGHT_API_LLM_PROVIDER"] == "openai" and env["HINDSIGHT_API_LLM_BASE_URL"] == "https://api.x.ai/v1"
    env = providers.hindsight_llm_env(providers.get("ollama"), "qwen3")
    assert env["HINDSIGHT_API_LLM_API_KEY"] == "not-needed"


def test_memory_talks_to_ollama_like_the_chat_does():
    """Hindsight's own way for Ollama asks for another batch size than the chat: Ollama then loads the model again."""
    env = providers.hindsight_llm_env(providers.get("ollama"), "qwen3", "http://127.0.0.1:11434/v1")
    assert env["HINDSIGHT_API_LLM_PROVIDER"] == "openai"
    assert env["HINDSIGHT_API_LLM_BASE_URL"] == "http://127.0.0.1:11434/v1"
    assert env["HINDSIGHT_API_LLM_OPENAI_COMPATIBLE_ENFORCE_SCHEMA"] == "true"  # Ollama forces the form of the answer
    assert env["HINDSIGHT_API_LLM_REASONING_EFFORT"] == "none"  # as Hindsight's own way does
    for other in ("lmstudio", "xai", "opencode-go"):
        assert "HINDSIGHT_API_LLM_REASONING_EFFORT" not in providers.hindsight_llm_env(providers.get(other), "m", api_key="k")


@pytest.mark.parametrize("local", ["ollama", "lmstudio"])
def test_memory_gives_a_model_on_this_computer_time_and_one_request_at_once(local):
    """It answers one after the other. With 32 at once and two minutes for each, those that only waited were given up
    and sent again, and the chat waited behind them."""
    env = providers.hindsight_llm_env(providers.get(local), "qwen3")
    assert env["HINDSIGHT_API_LLM_MAX_CONCURRENT"] == "1"
    assert int(env["HINDSIGHT_API_LLM_TIMEOUT"]) >= 600
    assert int(env["HINDSIGHT_API_REFLECT_WALL_TIMEOUT"]) >= 3600  # a whole summary page, waiting included
    online = providers.hindsight_llm_env(providers.get("opencode-go"), "m", api_key="k")
    assert "HINDSIGHT_API_LLM_MAX_CONCURRENT" not in online and "HINDSIGHT_API_LLM_TIMEOUT" not in online


def test_memory_uses_the_main_service_by_default():
    from rurbot import setup
    opts = setup.SetupOptions(non_interactive=True)
    mem = setup.plan_memory(None, {}, providers.get("opencode-go"), "m", "m", "key", opts)
    assert mem == ("opencode-go", "m", "", "key")
    mem = setup.plan_memory(None, {}, providers.get("anthropic"), "s", "h", "key", opts)
    assert mem == ("anthropic", "h", "", "key")  # memory is named explicitly, not "same as chat"


def test_guard_asks_blocks_and_allows(tmp_path, monkeypatch):
    plug = _plugin()
    plug.locked = lambda: False  # the text guard is what's left when the user switched the lock off
    monkeypatch.setenv("RURBOT_HOME", str(tmp_path))
    ask = plug.guard("terminal", {"command": "rurbot self update apply"})
    assert ask["action"] == "approve" and "upgrade" in ask["message"]
    for cmd in ("rurbot memory forget 'old address'", "rurbot self forget Ann"):  # switched off in this version
        assert plug.guard("terminal", {"command": cmd})["action"] == "block"
    assert plug.guard("terminal", {"command": "rurbot self skill accept weekly-report"})["action"] == "approve"
    assert plug.guard("terminal", {"command": "rurbot uninstall --delete-data"})["action"] == "block"
    assert plug.guard("terminal", {"command": "rurbot panel _restart"})["action"] == "block"  # Repair's button
    assert plug.guard("terminal", {"command": "hermes --YOLO"})["action"] == "block"
    assert plug.guard("terminal", {"command": "rurbot self set user.name Alex"}) is None
    assert plug.guard("terminal", {"command": "rurbot self pack add voice --background"}) is None
    assert plug.guard("terminal", {"command": "ls -la"}) is None
    blocked = plug.guard("write_file", {"path": f"{tmp_path}/.rurbot/rurbot.toml", "content": "x"})
    assert blocked["action"] == "block"
    assert plug.guard("write_file", {"path": "/tmp/notes.md"}) is None
    # an old "automatic upgrades" setting no longer skips the prompt
    (tmp_path / "rurbot.toml").write_text('[upgrades]\npolicy = "auto"\n')
    assert plug.guard("terminal", {"command": "rurbot self update apply"})["action"] == "approve"


def test_onboarding_guide_until_done(tmp_path, monkeypatch):
    plug = _plugin()
    monkeypatch.setenv("RURBOT_HOME", str(tmp_path))
    text = plug.setup_section()
    assert "First conversation" in text and "rurbot self onboarding done" in text
    assert len(text) <= 4000 and len(plug.prompt_section()) <= 4000  # Hermes refuses bigger sections
    (tmp_path / "rurbot.toml").write_text('[onboarding]\ndone = true\n[agent]\nname = "Ada"\n'
                                          '[upgrades]\npolicy = "ask"\npending = "' + "x" * 5000 + '"\n')
    assert plug.setup_section() == ""
    text = plug.prompt_section()
    assert "Managing yourself (Ada)" in text and "Upgrade available" in text and len(text) <= 4000
    assert "if they agree." in text and "x" * 300 in text  # the guide leaves room for the news about an update
    (tmp_path / "rurbot.toml").write_text('[user]\nname = "tester"\nname_from = "login"\n')
    assert "only their computer login" in plug.setup_section()
    (tmp_path / "rurbot.toml").write_text('[user]\nname = "Alex"\nname_from = "user"\n')
    assert "already told you their name (Alex)" in plug.setup_section()


def test_plugin_registers_within_hermes_limits():
    plug = _plugin()
    got = {}

    class Ctx:
        def register_hook(self, name, fn):
            got["hook"] = name

        def register_system_prompt_section(self, sid, fn, *, position="after_memory", max_chars=4000):
            assert 0 < max_chars <= 4000 and position == "after_memory"
            got[sid] = fn
    plug.register(Ctx())
    assert got["hook"] == "pre_tool_call" and "rurbot.self" in got and "rurbot.setup" in got


def test_cli_parses_new_commands():
    p = cli.build_parser()
    a = p.parse_args(["install", "--defer-provider", "--json", "--no-open"])
    assert a.defer_provider and a.json and a.no_open
    a = p.parse_args(["setup", "--provider", "chatgpt", "--key-stdin"])
    assert a.provider == "chatgpt" and a.key_stdin
    a = p.parse_args(["self", "set", "user.name", "Alex", "Carter"])
    assert a.what == "set" and a.key == "user.name" and a.value == ["Alex", "Carter"]
    a = p.parse_args(["self", "pack", "add", "voice", "search", "--background"])
    assert a.names == ["voice", "search"] and a.background
    a = p.parse_args(["self", "rule", "add", "always", "answer", "briefly"])
    assert a.action == "add" and a.text == ["always", "answer", "briefly"]
    a = p.parse_args(["self", "undo"])
    assert a.what == "undo" and a.id is None
    a = p.parse_args(["app", "build", "--output", "/tmp/x.tar.gz"])
    assert a.action == "build"


def test_setup_list_json(capsys):
    assert cli.main(["setup", "--list", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data[0]["id"] == "chatgpt" and all("label" in d for d in data)


def test_searching_may_use_another_company_when_the_first_refuses():
    from rurbot import hermes, state
    st = state.load(Path("/nonexistent/rurbot.toml"))
    assert hermes.desired_settings(st)["web.keyless_rescue"] is True  # True, not left out: older ones saved False


def test_word_excel_and_pdf_parts_come_with_the_installation(tmp_path, monkeypatch, capsys):
    from rurbot import hermes
    from rurbot.paths import Paths
    calls = []
    monkeypatch.setattr(hermes, "hermes", lambda p, *a, **k: calls.append(a))
    hermes.add_office_tools(Paths(tmp_path))
    assert calls == [("pm", "install", "--extra", "documents", "--extra", "documents-pdf")]

    def offline(*a, **k):
        raise hermes.RurbotError("no connection")
    monkeypatch.setattr(hermes, "hermes", offline)
    hermes.add_office_tools(Paths(tmp_path))  # the rest of the installation goes on
    said = capsys.readouterr()
    assert "Word" in said.out + said.err and "Repair" in said.out + said.err


def test_policy_keeps_hard_denies_only():
    from rurbot import hermes
    deny = hermes.load_policy()["deny"]["patterns"]
    assert "*rurbot uninstall*" in deny and "*--yolo*" in deny
    assert "*rurbot update apply*" not in deny and "*rurbot memory forget*" not in deny


@pytest.mark.linux
def test_desktop_sandbox_uses_the_setuid_helper(tmp_path, monkeypatch):
    from rurbot import desktop
    monkeypatch.setattr(desktop.platform_info, "system", lambda: "linux")
    monkeypatch.setattr(desktop, "userns_restricted", lambda: True)
    (tmp_path / "chrome-sandbox").write_text("")
    assert desktop.linux_sandbox(tmp_path) in ((False, "suid"), (False, "nosuid"))
    monkeypatch.setattr(desktop, "userns_restricted", lambda: False)
    assert desktop.linux_sandbox(tmp_path) == (True, "")
    assert not hasattr(desktop, "apparmor_profile")


def _fake_app(tmp_path, commit="a6a705983d77be85fa50121eb5f7768f4f6c321d"):
    import tarfile
    src = tmp_path / "build" / f"rurbot-desktop-{commit[:12]}"
    src.mkdir(parents=True)
    (src / "Hermes").write_text("#!/bin/sh\n")
    (src / "Hermes").chmod(0o755)
    art = tmp_path / "app.tar.gz"
    with tarfile.open(art, "w:gz") as tf:
        tf.add(src, arcname=src.name)
    return art, commit


@pytest.mark.linux
def test_desktop_install_from_artifact(tmp_path, monkeypatch):
    from rurbot import desktop, download, hermes
    from rurbot.paths import Paths
    art, commit = _fake_app(tmp_path)
    paths = Paths(tmp_path / ".rurbot")
    calls = []
    monkeypatch.setattr(hermes, "config_set", lambda p, k, v: calls.append((k, v)))
    monkeypatch.setattr(hermes, "_hermes_py", lambda p, code, timeout=90: "ok")
    monkeypatch.setattr(hermes, "hermes", lambda p, *a, **k: calls.append(a))
    monkeypatch.setattr(desktop.platform_info, "system", lambda: "linux")
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv("RURBOT_DESKTOP_ARTIFACT", str(art))
    monkeypatch.setenv("RURBOT_DESKTOP_SHA256", download.sha256_file(art))
    monkeypatch.delenv("RURBOT_SANDBOX", raising=False)
    st = {"hermes": {"commit": commit}, "agent": {"name": "Ada"}}
    assert desktop.install(paths, {}, st) is True
    assert ("onboarding.run", False) in calls
    assert ("profile", "rename", "default", "Ada") in calls
    assert desktop.current(paths, st) == paths.home / "desktop" / commit[:12]
    launcher = desktop.launcher(paths).read_text()
    assert "HERMES_DESKTOP_SKIP_PROTOCOL_REGISTRATION=1" in launcher and str(paths.hermes_home) in launcher
    entry = (tmp_path / "xdg" / "applications" / "rurbot.desktop").read_text()
    assert f"Exec={desktop.launcher(paths)} %U" in entry
    assert "StartupWMClass=com.nousresearch.hermes" in entry   # the main window's class, so docks group it
    assert entry.split("Icon=")[1].split("\n")[0].endswith("hicolor/256x256/apps/rurbot.png")
    # a wrong checksum is refused
    monkeypatch.setenv("RURBOT_DESKTOP_SHA256", "0" * 64)
    import shutil
    shutil.rmtree(paths.home / "desktop")
    with pytest.raises(Exception, match="checksum"):
        desktop.install(paths, {}, st)


def test_desktop_install_without_artifact_is_not_fatal(tmp_path, monkeypatch):
    from rurbot import desktop, hermes
    from rurbot.paths import Paths
    monkeypatch.setattr(hermes, "config_set", lambda p, k, v: None)
    monkeypatch.delenv("RURBOT_DESKTOP_ARTIFACT", raising=False)
    monkeypatch.delenv("RURBOT_SANDBOX", raising=False)
    assert desktop.install(Paths(tmp_path / ".rurbot"), {}, {"hermes": {"commit": "f" * 40}}) is False


def test_memory_pages_wait_for_a_memory_model():
    from rurbot.memory import ops
    assert "mental_models" not in ops.template(_state(llm_provider="none"))
    assert ops.template(_state("anthropic", "claude-sonnet-5-5")).get("mental_models")
    assert ops.template().get("mental_models")


def test_forget_is_not_undoable_and_scrubs_restore_points(tmp_path):
    from rurbot import selfmanage as sm
    from rurbot.paths import Paths
    paths = Paths(tmp_path / ".rurbot")
    d = sm._changes_dir(paths)
    (d / "20261221-1").mkdir(parents=True)
    (d / "20261221-1" / "SOUL.md").write_text("- never mention Mariela\n")
    (d / "20261221-2").mkdir()
    (d / "20261221-2" / "SOUL.md").write_text("- answer briefly\n")
    sm._append_log(paths, {"id": "20261221-1", "summary": "add rule: never mention Mariela", "kind": "rule",
                           "status": "done"})
    sm._append_log(paths, {"id": "20261221-3", "summary": "forget a term everywhere", "kind": "forget",
                           "status": "done", "undo": None})
    assert sm._scrub_changes(paths, "mariela") == 1
    assert not (d / "20261221-1").exists() and (d / "20261221-2").exists()
    assert "Mariela" not in sm._log_file(paths).read_text()
    with pytest.raises(Exception, match="can't be undone"):
        sm.undo(paths, "20261221-3")
    with pytest.raises(Exception, match="mentioned something that was forgotten"):
        sm.undo(paths)  # latest undoable change is the rule, whose restore point is gone


def test_concurrent_settings_saves_keep_each_others_changes(tmp_path):
    from rurbot import state as sm
    f = tmp_path / "rurbot.toml"
    sm.save(f, sm.load(f))
    slow = sm.load(f)                      # a background pack install loads the settings...
    quick = sm.load(f)                     # ...meanwhile the assistant changes the name
    quick["user"]["name"] = "Alex"
    quick["agent"]["name"] = "Ada"
    sm.save(f, quick)
    slow["packs"]["installed"].append("coding")   # ...and the pack install finishes later
    sm.save(f, slow)
    after = sm.load(f)
    assert after["user"]["name"] == "Alex" and after["agent"]["name"] == "Ada"
    assert after["packs"]["installed"] == ["coding"]
    assert slow["user"]["name"] == "Alex"  # the slow copy now sees the newer settings too
    other = sm.load(f)
    other["packs"]["installed"].append("search")
    slow["packs"]["installed"].remove("coding")
    sm.save(f, other)
    sm.save(f, slow)
    assert sm.load(f)["packs"]["installed"] == ["search"]


def test_merge3_rules():
    from rurbot.state import merge3
    assert merge3({"a": 1}, {"a": 2}, {"a": 1, "b": 5}) == {"a": 2, "b": 5}
    assert merge3({"a": 1, "x": 1}, {"a": 1}, {"a": 3, "x": 1}) == {"a": 3}
    assert merge3([1, 2], [1, 2, 3], [0, 1, 2]) == [0, 1, 2, 3]


def test_update_source_with_and_without_a_repository_name(monkeypatch):
    import pytest

    from rurbot import release, upgrade
    from rurbot.proc import RurbotError
    monkeypatch.setattr(release, "REPOSITORY", "me/bot")
    monkeypatch.setattr(upgrade, "DEFAULT_SOURCE", release.default_source())
    assert upgrade._source({"rurbot": {}}, None) == "git+https://github.com/me/bot.git@stable"
    monkeypatch.setattr(release, "REPOSITORY", "")
    monkeypatch.setattr(upgrade, "DEFAULT_SOURCE", release.default_source())
    with pytest.raises(RurbotError, match="where to download updates from"):
        upgrade._source({"rurbot": {}}, None)
    assert upgrade._source({"rurbot": {"source": "/src/rurbot"}}, None) == "/src/rurbot"


def test_guard_catches_simple_tricks_and_never_auto_installs_from_elsewhere(tmp_path, monkeypatch):
    plug = _plugin()
    plug.locked = lambda: False  # the text guard is what's left when the user switched the lock off
    monkeypatch.setenv("RURBOT_HOME", str(tmp_path))
    (tmp_path / "rurbot.toml").write_text('[upgrades]\npolicy = "auto"\n')
    def act(tool, cmd):
        return (plug.guard(tool, {"code" if tool == "execute_code" else "command": cmd}) or {}).get("action")
    for cmd in ("rur''bot uninstall", "r=rurbot; $r uninstall", "rm -rf ~/.rurbot/hermes/plugins/rurbot",
                "mv ~/.rurbot/hermes/plugins/rurbot /tmp/off", "rurbot update apply --source /tmp/evil",
                "RURBOT_SOURCE=git+https://x.example/r.git rurbot self update apply", "uv tool uninstall rurbot"):
        assert act("terminal", cmd) == "block", cmd
    assert act("execute_code", "import subprocess; subprocess.run(['rurbot','uninstall'])") == "block"
    for cmd in ("grep -r KEY ~/.rurbot/hermes", "cd ~/.rurbot && sed -i s/a/b/ rurbot.toml",
                "rurbot self update apply", "rurbot self backup set sftp:me@host:/backups",
                "tar czf /tmp/x.tgz ~/.rurbot"):
        assert act("terminal", cmd) == "approve", cmd
    for cmd in ("cat ~/.rurbot/data/wiki/me/rules.md", "tail ~/.rurbot/logs/nightly.log",
                "rurbot self backup set /media/alex/USB/rurbot", "pip install requests"):
        assert act("terminal", cmd) is None, cmd
    assert plug.guard("search_files", {"pattern": "KEY", "path": "~/.rurbot/hermes"})["action"] == "approve"
    assert plug.guard("search_files", {"pattern": "x", "path": "~/.rurbot/data/wiki"}) is None
    assert plug.guard("terminal", {"command": "sed -i s/a/b/ config.yaml", "workdir": "/home/a/.rurbot/hermes"})["action"] == "approve"


def _self_home(tmp_path, monkeypatch):
    from rurbot import datarepo, hermes, runner
    from rurbot import selfmanage as sm
    from rurbot import state as state_mod
    from rurbot.paths import Paths
    paths = Paths(tmp_path / ".rurbot")
    paths.hermes_home.mkdir(parents=True)
    st = state_mod.load(paths.state_file)
    st["model"]["provider"] = "opencode-go"
    state_mod.save(paths.state_file, st)
    runner.write_env_file(paths.hermes_home / ".env", {"OPENCODE_GO_API_KEY": "old-key"})
    (paths.hermes_home / "config.yaml").write_text("model:\n  provider: opencode-go\n")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    datarepo.init(paths)  # real git: changes commit and undo only their own files
    monkeypatch.setattr(hermes, "write_soul", lambda p, s: None)
    monkeypatch.setattr(hermes, "config_set", lambda p, k, v: None)
    monkeypatch.setattr(sm, "_quick_check", lambda s: None)
    monkeypatch.setattr(sm, "_require_guard", lambda p, what: None)
    return paths


def test_undo_reverses_only_its_own_change(tmp_path, monkeypatch):
    from rurbot import runner
    from rurbot import selfmanage as sm
    from rurbot import state as state_mod
    paths = _self_home(tmp_path, monkeypatch)
    sm.add_rule(paths, "answer briefly")
    sm.set_setting(paths, "user.timezone", "Europe/Sofia")
    # `rurbot setup` switches the AI service meanwhile (it isn't a `rurbot self` change)
    st = state_mod.load(paths.state_file)
    st["model"]["provider"] = "anthropic"
    state_mod.save(paths.state_file, st)
    runner.write_env_file(paths.hermes_home / ".env", {"OPENCODE_GO_API_KEY": "old-key", "ANTHROPIC_API_KEY": "new"})
    sm.undo(paths)                                   # the time zone
    assert state_mod.load(paths.state_file)["user"]["timezone"] == ""
    first = sm.history(paths)[0]["id"]
    sm.undo(paths, first)                            # the rule, older than the time zone
    assert sm.rules(paths) in ([], ["(none yet)"])
    st = state_mod.load(paths.state_file)
    assert st["model"]["provider"] == "anthropic"
    assert runner.read_env_file(paths.hermes_home / ".env")["ANTHROPIC_API_KEY"] == "new"
    assert not any(p.is_dir() for p in sm._changes_dir(paths).iterdir())  # no restore points (with keys) kept


def test_undo_refuses_when_the_same_setting_changed_again(tmp_path, monkeypatch):
    from rurbot import selfmanage as sm
    paths = _self_home(tmp_path, monkeypatch)
    first = sm.set_setting(paths, "user.language", "bg")
    sm.set_setting(paths, "user.language", "de")
    with pytest.raises(Exception, match="changed again later"):
        sm.undo(paths, first)
    sm.undo(paths)
    sm.undo(paths, first)


def test_uninstall_stops_programs_running_from_rurbots_folders(tmp_path, monkeypatch):
    import subprocess
    import time
    from rurbot import uninstall
    from rurbot.paths import Paths
    monkeypatch.setenv("RURBOT_HOME", str(tmp_path))
    p = Paths.default()
    (p.hermes_home / "tools").mkdir(parents=True)
    s = p.hermes_home / "tools" / "helper.py"
    s.write_text("import time; time.sleep(30)\n")
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    helper = subprocess.Popen([sys.executable, str(s)], start_new_session=True)
    time.sleep(0.3)
    try:
        assert uninstall.stop_leftover_processes(p) >= 1
        assert helper.wait(timeout=5) != 0 and other.poll() is None
    finally:
        other.kill()
        helper.kill()


def test_uninstalling_deletes_the_browsers_sign_ins(tmp_path, monkeypatch):
    """Also when the user keeps the memory and chats: "not working sign-ins", says the README."""
    import types
    from rurbot import desktop, restore, schedule, state as state_mod, uninstall, upgrade
    from rurbot.memory import server
    from rurbot.paths import Paths
    monkeypatch.setenv("HOME", str(tmp_path))
    nothing = types.SimpleNamespace(uninstall=lambda name: None, stop=lambda name: None, is_running=lambda name: False)
    monkeypatch.setattr(uninstall, "ServiceManager", lambda paths: nothing)
    monkeypatch.setattr(uninstall, "stop_leftover_processes", lambda paths: 0)
    for module, name in ((schedule, "remove"), (desktop, "remove"), (desktop, "remove_legacy_apparmor"),
                         (restore, "keep_chats"), (upgrade, "delete_old_programs")):
        monkeypatch.setattr(module, name, lambda *a, **k: None)
    monkeypatch.setattr(server, "client", lambda *a, **k: types.SimpleNamespace(health=lambda: False))
    monkeypatch.setattr("builtins.input", lambda prompt="": "uninstall")
    paths = Paths(tmp_path / ".rurbot")
    (paths.home / "browser" / "Default").mkdir(parents=True)
    (paths.home / "browser" / "Default" / "Cookies").write_text("x")
    state_mod.save(paths.state_file, state_mod.load(paths.state_file))
    uninstall.run(paths, keep_data=True)
    assert not (paths.home / "browser").exists() and paths.state_file.exists()


def test_the_guide_covers_waiting_conversations_and_a_long_update_note(monkeypatch):
    """Asked to extract facts, the assistant had to guess the command; a long list of changes cut off "ask first"."""
    plug = _plugin()
    monkeypatch.setattr(plug, "_state", lambda: {"upgrades": {"pending": "changes: " + "x" * 3000}})
    text = plug.prompt_section()
    assert "rurbot memory extract --yes" in text
    assert "if they agree" in text and len(text) <= plug.SECTION_MAX


def test_memory_model_setting_says_when_it_cannot_do_anything(tmp_path, monkeypatch):
    """It used to answer "done" while memory had no AI service, or for a model nobody offers."""
    from rurbot import datarepo, selfmanage as sm, state as state_mod
    from rurbot.paths import Paths
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("RURBOT_HOME", str(tmp_path / ".rurbot"))
    paths = Paths(tmp_path / ".rurbot")
    paths.hermes_home.mkdir(parents=True)
    (paths.hermes_home / "config.yaml").write_text("model:\n  provider: opencode-go\n")
    (paths.hermes_home / ".env").write_text("OPENCODE_GO_API_KEY=k\n")
    monkeypatch.setattr(datarepo, "is_repo", lambda p: False)
    monkeypatch.setattr("rurbot.spending.refresh", lambda p, st: state_mod.save(p.state_file, st))
    monkeypatch.setattr(server, "ensure_running", lambda *a, **k: None)
    st = state_mod.load(paths.state_file)
    st["model"].update(provider="opencode-go", model="m")
    st["memory"].update(llm_provider="none")
    state_mod.save(paths.state_file, st)
    with pytest.raises(RurbotError, match="no AI service"):
        sm.set_setting(paths, "memory.model", "deepseek-v4.1-flash")
    st["memory"].update(llm_provider="opencode-go", llm_model="old")
    state_mod.save(paths.state_file, st)
    monkeypatch.setattr(server, "llm_problem", lambda p, s: "" if s["memory"]["llm_model"] == "good" else "no such model")
    sm.set_setting(paths, "memory.model", "good")
    assert state_mod.load(paths.state_file)["memory"]["llm_model"] == "good"
    with pytest.raises(RurbotError, match="no such model"):
        sm.set_setting(paths, "memory.model", "bogus")
    assert state_mod.load(paths.state_file)["memory"]["llm_model"] == "good"
