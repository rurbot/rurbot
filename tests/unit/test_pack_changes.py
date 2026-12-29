# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""A pack puts back exactly what it changed, keeps what the user changed since, and a
background install always ends as installed or failed with the reason, never stuck as "installing"."""

import json
import os
import sys
import types
from pathlib import Path

import pytest
import yaml

from rurbot import hermes, packs, selfmanage as sm, state as state_mod
from rurbot.paths import Paths
from rurbot.proc import RurbotError


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    paths = Paths(tmp_path / ".rurbot")
    paths.hermes_home.mkdir(parents=True)
    (paths.hermes_home / "config.yaml").write_text("web:\n  search_backend: firecrawl\nstt:\n  provider: openai\n")
    state_mod.save(paths.state_file, state_mod.load(paths.state_file))

    def fake_hermes(p, *args, **kw):  # Hermes' own `config set/unset`, on the real file
        f = p.hermes_home / "config.yaml"
        cfg = yaml.safe_load(f.read_text()) or {}
        verb, key = args[1], args[2]
        *parents, leaf = key.split(".")
        cur = cfg
        for part in parents:
            cur = cur.setdefault(part, {})
        if verb == "set":
            cur[leaf] = yaml.safe_load(args[3])
        else:
            cur.pop(leaf, None)
        f.write_text(yaml.safe_dump(cfg))
    monkeypatch.setattr(hermes, "hermes", fake_hermes)
    return paths


@pytest.fixture
def fakepack(monkeypatch):
    """A pack that changes two existing settings and adds a new one, and on removal writes fixed defaults
    (what the real search and voice packs do)."""
    m = types.ModuleType("fakepack")
    m.NAME, m.SUMMARY, m.SIZE, m.PLATFORMS, m.REQUIRES = "fake", "test", "0", {"linux", "macos", "windows"}, []
    m.install = lambda p, st: [hermes.config_set(p, "web.search_backend", "searxng"),
                               hermes.config_set(p, "stt.provider", "local"),
                               hermes.config_set(p, "web.extract_backend", "native")]
    m.verify = lambda p, st: (True, "ok")
    m.remove = lambda p, st: [hermes.config_set(p, "web.search_backend", ""), hermes.config_set(p, "stt.provider", "local")]
    real = packs.load
    monkeypatch.setattr(packs, "load", lambda n: m if n == "fake" else real(n))
    monkeypatch.setitem(packs.MODULES, "fake", "fake")
    return m


def _cfg(paths):
    return yaml.safe_load((paths.hermes_home / "config.yaml").read_text())


def test_removing_a_pack_puts_back_what_was_there(home, fakepack):
    st = state_mod.load(home.state_file)
    assert packs.install(home, st, "fake")
    assert _cfg(home)["web"]["search_backend"] == "searxng"
    packs.remove(home, state_mod.load(home.state_file), "fake")
    cfg = _cfg(home)
    assert cfg["web"]["search_backend"] == "firecrawl"  # the user's own choice, not ""
    assert cfg["stt"]["provider"] == "openai"
    assert "extract_backend" not in cfg["web"]  # a setting the pack added is taken away again
    assert "fake" not in (state_mod.load(home.state_file)["packs"].get("settings") or {})


def test_a_setting_the_user_changed_after_installing_is_kept(home, fakepack):
    packs.install(home, state_mod.load(home.state_file), "fake")
    hermes.config_set(home, "stt.provider", "groq")  # the user's later choice
    packs.remove(home, state_mod.load(home.state_file), "fake")
    cfg = _cfg(home)
    assert cfg["stt"]["provider"] == "groq"  # kept, although the pack's removal wrote "local"
    assert cfg["web"]["search_backend"] == "firecrawl"


def test_reinstalling_keeps_the_original_value(home, fakepack):
    packs.install(home, state_mod.load(home.state_file), "fake")
    packs.install(home, state_mod.load(home.state_file), "fake")  # a repair or a second request
    packs.remove(home, state_mod.load(home.state_file), "fake")
    assert _cfg(home)["web"]["search_backend"] == "firecrawl"


def test_a_failed_install_does_not_stay_installing(home, fakepack, monkeypatch):
    monkeypatch.setattr(sm, "change", lambda paths, summary, fn, **kw: fn(state_mod.load(paths.state_file)))
    fakepack.verify = lambda p, st: (False, "the search engine didn't answer")
    sm._status_note(home, "packs_installing", {"names": ["fake"], "pid": os.getpid()})
    with pytest.raises(RurbotError):
        sm.pack_add(home, ["fake"])
    s = sm.status(home)
    assert "packs_installing" not in s
    assert s["packs_last"]["ok"] is False and "didn't answer" in s["packs_last"]["reason"]


def test_a_background_install_that_died_is_reported(home):
    import subprocess
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()
    sm._status_note(home, "packs_installing", {"names": ["voice"], "pid": gone.pid, "log": "/tmp/x.log"})
    s = sm.status(home)
    assert "packs_installing" not in s
    assert s["packs_last"]["ok"] is False and "stopped before it finished" in s["packs_last"]["reason"]
    assert json.loads((home.home / "state" / "self-status.json").read_text())["packs_last"]["names"] == ["voice"]


def _always_on(home, monkeypatch, linger_before):
    import subprocess
    from rurbot.packs import always_on
    calls = []

    def run(cmd, **kw):
        calls.append(cmd[1])
        out = f"Linger={'yes' if linger_before else 'no'}" if cmd[1] == "show-user" else ""
        return subprocess.CompletedProcess(cmd, 0, out, "")

    class Mgr:
        backend = "systemd"

        def __init__(self, p):
            pass

        def install(self, spec, start):
            calls.append("service-install")

        def uninstall(self, name):
            calls.append("service-uninstall")

        def start(self, name):
            calls.append("service-restart")

        def is_running(self, name):
            return True
    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(always_on, "ServiceManager", Mgr)
    monkeypatch.setattr(hermes, "env", lambda p: {"OPENCODE_GO_API_KEY": "old-key"})
    return always_on, calls


def test_always_on_turns_off_keep_running_only_if_it_turned_it_on(home, monkeypatch):
    always_on, calls = _always_on(home, monkeypatch, linger_before=False)
    st = state_mod.load(home.state_file)
    always_on.install(home, st)
    always_on.remove(home, st)
    assert "enable-linger" in calls and "disable-linger" in calls
    always_on, calls = _always_on(home, monkeypatch, linger_before=True)  # the user had it on already
    st = state_mod.load(home.state_file)
    always_on.install(home, st)
    always_on.remove(home, st)
    assert "enable-linger" not in calls and "disable-linger" not in calls


def test_always_on_follows_a_new_ai_key(home, monkeypatch):
    from rurbot import runner, setup
    always_on, calls = _always_on(home, monkeypatch, linger_before=True)
    st = state_mod.load(home.state_file)
    always_on.install(home, st)
    st["packs"]["installed"] = ["always-on"]
    monkeypatch.setattr(hermes, "env", lambda p: {"OPENCODE_GO_API_KEY": "new-key"})
    setup._refresh_dependents(home, st)
    assert runner.read_env_file(home.secrets / "gateway.env")["OPENCODE_GO_API_KEY"] == "new-key"
    assert "service-restart" in calls


@pytest.mark.parametrize("app_open", [False, True])
def test_always_on_takes_over_from_the_service_the_app_started(home, monkeypatch, app_open):
    """Hermes starts only one background service per computer; a second one ends at once."""
    from rurbot import desktop, restore
    always_on, calls = _always_on(home, monkeypatch, linger_before=True)
    monkeypatch.setattr(always_on.ServiceManager, "is_running", lambda self, name: False)
    monkeypatch.setattr(desktop, "_running", lambda p: app_open)
    monkeypatch.setattr(restore, "inside_background", lambda p: False)
    monkeypatch.setattr(restore, "_stop_background", lambda p: calls.append("other-stopped"))
    monkeypatch.setattr(restore, "_hermes_processes", lambda p: [(7, "python -m hermes_cli.main gateway run")])
    monkeypatch.setattr(always_on, "WAIT", 0)
    monkeypatch.setattr(hermes, "hermes", lambda *a, **k: type("R", (), {"stdout": "", "stderr": ""})())
    st = state_mod.load(home.state_file)
    always_on.install(home, st)
    if app_open:  # it is in use: nothing is cut off, and the pack says what is left to do
        assert "other-stopped" not in calls
        good, said = always_on.verify(home, st)
        assert good and "Restart rurbot" in said
    else:
        assert calls.index("other-stopped") < calls.index("service-install")


def test_browser_check_explains_missing_system_libraries(home, monkeypatch, tmp_path):
    import subprocess
    from rurbot.packs import _common, browser
    monkeypatch.setattr(hermes, "_hermes_py", lambda p, code, timeout=0: json.dumps(
        {"ok": False, "text": "libglib-2.0.so.0: cannot open shared object file"}))
    monkeypatch.setattr(_common, "hermes_tool", lambda p, n: tmp_path / "chrome")
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(
        a, 0, "\tlibglib-2.0.so.0 => not found\n\tlibc.so.6 => /lib/libc.so.6\n", ""))
    good, detail = browser.verify(home, {})
    assert not good and "libglib-2.0.so.0" in detail and "sudo apt install libnss3" in detail
    assert "hermes tools" not in detail  # Hermes' own advice names a command rurbot users don't have


def test_browser_check_reads_the_title_line_only():
    from rurbot.packs import browser
    assert browser.page_read('{"output": "<p>x</p>\\nTITLE=\U0001f434 BROWSER-OK\\n"}')  # Hermes' marked tab
    assert browser.page_read("TITLE=BROWSER-OK\n")
    assert not browser.page_read("new_tab('data:text/html,<title>BROWSER-OK</title>') TITLE=None")  # code echo


def test_search_check_needs_real_results(home, monkeypatch):
    from rurbot.packs import search
    monkeypatch.setattr(hermes, "_hermes_py", lambda p, code, timeout=0: json.dumps(
        {"search": {"ok": True, "n": 0, "first": "", "error": ""}, "read": {"ok": True}}))
    good, detail = search.verify(home, {})
    assert not good and "found nothing" in detail
    monkeypatch.setattr(hermes, "_hermes_py", lambda p, code, timeout=0: json.dumps(
        {"search": {"ok": True, "n": 3, "first": "https://kernel.org", "error": ""}, "read": {"ok": True}}))
    good, detail = search.verify(home, {})
    assert good and "found 3 results" in detail


def test_an_install_killed_halfway_is_taken_back_on_the_next_change(home, fakepack, monkeypatch, capsys):
    """The process dies after the pack changed a setting: the next change runs the pack's own removal and puts
    the user's setting back (the recording was saved as it happened, not only at the end)."""
    from rurbot import datarepo
    monkeypatch.setattr(datarepo, "is_repo", lambda p: False)
    monkeypatch.setattr(sm, "_quick_check", lambda s: None)
    removed = []
    real_remove = fakepack.remove
    fakepack.remove = lambda p, st: (removed.append(True), real_remove(p, st))

    def dies(p, st):
        hermes.config_set(p, "web.search_backend", "searxng")
        raise SystemExit("killed")  # stands in for the process being killed: nothing after this line runs
    fakepack.install = dies
    cid = sm._new_id()
    tx = sm._begin(home, cid, "add the fake pack", undo={"pack_remove": "fake"})
    with pytest.raises(SystemExit):
        packs.install(home, state_mod.load(home.state_file), "fake")
    assert _cfg(home)["web"]["search_backend"] == "searxng"
    assert tx  # the journal stays behind, as when the process dies
    sm._recover_interrupted(home)
    assert removed and _cfg(home)["web"]["search_backend"] == "firecrawl"
    assert "taken away again" in capsys.readouterr().err


def test_keys_a_pack_wrote_are_taken_out_or_put_back_without_storing_them(home, fakepack):
    from rurbot import runner
    env = home.hermes_home / ".env"
    runner.write_env_file(env, {"SEARXNG_URL": "http://my-own-searx:8080", "OTHER": "x"})
    fakepack.install = lambda p, st: hermes.write_env_values(p, {"SEARXNG_URL": "http://127.0.0.1:8888",
                                                                "VOICE_TOOLS_OPENAI_KEY": "secret-123"})
    fakepack.remove = lambda p, st: None
    packs.install(home, state_mod.load(home.state_file), "fake")
    assert "secret-123" not in home.state_file.read_text() and "my-own-searx" not in home.state_file.read_text()
    packs.remove(home, state_mod.load(home.state_file), "fake")
    cur = runner.read_env_file(env)
    assert cur == {"SEARXNG_URL": "http://my-own-searx:8080", "OTHER": "x"}  # the user's own, back; the new one gone
    assert not list(home.secrets.glob("pack-before-*"))  # the private copy is gone with the pack


def test_a_second_background_install_waits_for_the_first(home, monkeypatch):
    sm._status_note(home, "packs_installing", {"names": ["voice"], "pid": os.getpid()})
    started = []
    monkeypatch.setattr(sm.subprocess, "Popen", lambda *a, **k: started.append(a))
    msg = sm.pack_add(home, ["search"], background=True)
    assert "voice is still installing" in msg and not started
    assert sm._status_notes(home)["packs_installing"]["names"] == ["voice"]


def test_overlapping_requests_install_a_pack_once_and_keep_the_other_note(home, fakepack, monkeypatch):
    calls = []
    fakepack.install = lambda p, st: calls.append("install")
    # this request waited while another added the same pack: by its turn the pack is already there
    def change(paths, summary, fn, **kw):
        st = state_mod.load(paths.state_file)
        st["packs"]["installed"] = ["fake"]
        fn(st)
    monkeypatch.setattr(sm, "change", change)
    sm._status_note(home, "packs_installing", {"names": ["voice"], "pid": 999999999})
    sm.pack_add(home, ["fake"])
    assert calls == []
    assert sm._status_notes(home)["packs_installing"]["names"] == ["voice"]  # not ours to clear


def test_skill_check_asks_hermes_not_the_disk(home, monkeypatch):
    from rurbot.packs import _common, sysadmin
    monkeypatch.setattr(hermes, "_hermes_py", lambda p, code, timeout=90: json.dumps(
        {"linux-admin": "ok", "windows-admin": "ok", "ssh-inventory": "not listed"}))
    hermes.config_set(home, "approvals.smart_policy", sysadmin.POLICY)
    good, detail = sysadmin.verify(home, state_mod.load(home.state_file))
    assert not good and "2 of 3" in detail and "ssh-inventory not listed" in detail
    monkeypatch.setattr(hermes, "_hermes_py", lambda p, code, timeout=90: "")
    assert _common.skills_loadable(home, ["x"]) == ([], "x not checked")


def test_evolve_check_says_when_the_ai_service_cannot_run_it(home, monkeypatch):
    from rurbot import providers
    from rurbot.packs import evolve
    monkeypatch.setattr(evolve, "run", lambda *a, **k: types.SimpleNamespace(returncode=0, stdout="--skill", stderr=""))
    monkeypatch.setattr(evolve, "venv", lambda p, n: "py")
    st = state_mod.load(home.state_file)
    good, detail = evolve.verify(home, st)
    assert not good and "no AI service" in detail
    agents_only = next(p for p in providers.PROVIDERS.values() if p.agents_only)
    st["model"].update(provider=agents_only.id, model="m")
    good, detail = evolve.verify(home, st)
    assert not good and "may only be called directly" in detail


def test_a_pack_whose_dependency_fails_is_not_installed(home, fakepack, monkeypatch):
    dep = types.ModuleType("dep")
    dep.NAME, dep.SUMMARY, dep.SIZE, dep.PLATFORMS, dep.REQUIRES = "dep", "t", "0", fakepack.PLATFORMS, []
    dep.install = lambda p, st: None
    dep.verify = lambda p, st: (False, "the voice server didn't start")
    ran = []
    fakepack.REQUIRES = ["dep"]
    fakepack.install = lambda p, st: ran.append("fake")
    real = packs.load
    monkeypatch.setattr(packs, "load", lambda n: dep if n == "dep" else real(n))
    st = state_mod.load(home.state_file)
    assert packs.install(home, st, "fake") is False
    assert ran == [] and packs.installed(state_mod.load(home.state_file)) == []
    assert "didn't start" in st["packs"]["last_check"]  # the reason is the dependency's


def test_a_pack_that_fails_its_check_takes_its_files_away(home, fakepack, monkeypatch):
    """`self pack add` says everything was put back: that has to include the pack's own downloads."""
    from rurbot import datarepo
    monkeypatch.setattr(datarepo, "is_repo", lambda p: False)
    files = home.packs / "fake" / "venv"

    def install(p, st):
        files.mkdir(parents=True)
        hermes.config_set(p, "web.search_backend", "searxng")
    fakepack.install = install
    fakepack.verify = lambda p, st: (False, "no AI service is chosen yet")
    fakepack.remove = lambda p, st: __import__("shutil").rmtree(home.packs / "fake")
    with pytest.raises(RurbotError, match="everything it changed was put back"):
        sm.pack_add(home, ["fake"])
    assert not files.exists()
    assert _cfg(home)["web"]["search_backend"] == "firecrawl"
    assert "fake" not in packs.installed(state_mod.load(home.state_file))


def test_a_needed_pack_is_added_as_its_own_change(home, fakepack, monkeypatch):
    dep = types.ModuleType("dep")
    dep.NAME, dep.SUMMARY, dep.SIZE, dep.PLATFORMS, dep.REQUIRES = "dep", "t", "0", fakepack.PLATFORMS, []
    dep.install, dep.verify, dep.remove = (lambda p, st: None), (lambda p, st: (True, "ok")), (lambda p, st: None)
    fakepack.REQUIRES = ["dep"]
    fakepack.verify = lambda p, st: (False, "broken")
    real = packs.load
    monkeypatch.setattr(packs, "load", lambda n: dep if n == "dep" else real(n))
    monkeypatch.setitem(packs.MODULES, "dep", "dep")
    summaries = []

    def change(paths, summary, fn, **kw):
        summaries.append(summary)
        st = state_mod.load(paths.state_file)
        fn(st)
    monkeypatch.setattr(sm, "change", change)
    with pytest.raises(RurbotError):
        sm.pack_add(home, ["fake"])
    assert summaries == ["add the dep pack", "add the fake pack"]
    assert packs.installed(state_mod.load(home.state_file)) == ["dep"]  # the failure doesn't undo what it needed


def test_an_update_gives_installed_packs_the_new_instructions(home):
    from rurbot import packs
    from rurbot.packs import _common
    st = state_mod.load(home.state_file)
    st["packs"]["installed"] = ["sysadmin"]
    _common.write_skill(home, "sysadmin", "linux-admin", "old")
    packs.refresh_installed(home, st)
    base = home.home / "skills-packs"
    from rurbot.packs import sysadmin
    assert (base / "sysadmin/linux-admin/SKILL.md").read_text() == sysadmin.SKILLS["linux-admin"]
    assert not (base / "coding").exists()


# ---------------------------------------------------------------- found by the first person who installed it
@pytest.fixture
def several(home, monkeypatch):
    """Packs a, bad, needs-bad and b."""
    from rurbot import datarepo
    monkeypatch.setattr(datarepo, "is_repo", lambda p: False)
    real, made = packs.load, {}
    for name, good, needs in (("a", True, []), ("bad", False, []), ("needs-bad", True, ["bad"]), ("b", True, [])):
        m = types.ModuleType(name)
        m.NAME, m.SUMMARY, m.SIZE, m.PLATFORMS, m.REQUIRES = name, "t", "0", {"linux", "darwin", "windows"}, needs
        m.install = m.remove = lambda p, st: None
        m.verify = lambda p, st, good=good: (good, "fine" if good else "the browser crashed")
        made[name] = m
        monkeypatch.setitem(packs.MODULES, name, name)
    monkeypatch.setattr(packs, "load", lambda n: made.get(n) or real(n))
    return home


def test_one_pack_that_fails_does_not_stop_the_others(several):
    with pytest.raises(RurbotError) as e:
        sm.pack_add(several, ["a", "bad", "needs-bad", "b"])
    assert packs.installed(state_mod.load(several.state_file)) == ["a", "b"]
    text = str(e.value)
    assert "installed: a, b" in text and "the browser crashed" in text and "needs the bad pack" in text
    last = sm._status_notes(several)["packs_last"]
    assert last["ok"] is False and last["installed"] == ["a", "b"] and set(last["failed"]) == {"bad", "needs-bad"}


def test_nothing_more_is_added_when_a_failed_pack_could_not_be_put_back(several, monkeypatch):
    monkeypatch.setattr(sm, "_put_back", lambda paths, tx: ["config.yaml"])
    with pytest.raises(RurbotError, match="could not be put back"):
        sm.pack_add(several, ["bad", "b"])
    assert packs.installed(state_mod.load(several.state_file)) == []


def test_a_browser_that_crashes_says_so_at_the_start(home, monkeypatch):
    from rurbot.packs import browser
    said = ("The local browser could not be started: Chromium exited with code -6 during startup.\n"
            + "#1 0x55d0 trace\n" * 80 + " trp: 0000000000000000 msk: 0000000000000000\n[end of stack trace] Run `hermes tools`")
    monkeypatch.setattr(hermes, "_hermes_py", lambda p, code, timeout=0: json.dumps({"text": said}))
    monkeypatch.setattr(browser, "_missing_libraries", lambda p: [])
    good, detail = browser.verify(home, {})
    assert not good and "exited with code -6" in detail and "trace" not in detail


def test_the_browser_check_runs_inside_the_lock_like_real_use(home, monkeypatch):
    """Without it the check said "works" on a computer where the assistant's own browser then crashed."""
    from rurbot.packs import browser
    ran = []
    monkeypatch.setattr(hermes, "_hermes_py", lambda p, code, timeout=0: ran.append(code) or json.dumps({"text": "TITLE=BROWSER-OK"}))
    assert browser.verify(home, {})[0]
    assert ran[0].index("discover_plugins()") < ran[0].index("browser_exec(")


def test_the_browser_check_does_not_wait_for_the_chat_ai(home, monkeypatch):
    """Started from the app, Hermes had its AI judge rurbot's own test page: no AI, no browser."""
    from rurbot.packs import browser
    ran = []
    monkeypatch.setattr(hermes, "_hermes_py", lambda p, code, timeout=0: ran.append(code) or json.dumps({"text": "TITLE=BROWSER-OK"}))
    browser.verify(home, {})
    for flag in ("HERMES_GATEWAY_SESSION", "HERMES_EXEC_ASK"):
        assert flag in ran[0].split("discover_plugins")[0]


@pytest.mark.parametrize("key", ["stt", "tts"])
def test_voice_model_files_come_from_an_address_that_cannot_change(home, monkeypatch, key):
    import hashlib
    import re
    from rurbot.packs import voice
    m = voice.MODELS[key]
    assert re.search(r"huggingface\.co/[^/]+/[^/]+/resolve/[0-9a-f]{40}$", m["url"])
    body = b"model"
    monkeypatch.setitem(voice.MODELS, key, {**m, "files": dict.fromkeys(m["files"], hashlib.sha256(body).hexdigest())})
    got = []

    def fetch(url, dest, sha, timeout=0):
        got.append(url)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(body)
    monkeypatch.setattr(voice, "fetch", fetch)
    d = voice._model(home, key)
    assert sorted(f.name for f in d.iterdir()) == sorted(m["files"]) and all(u.startswith(m["url"]) for u in got)
    (d / "tokens.txt").write_bytes(b"cut off")  # a damaged or older file is fetched again, a good one isn't
    got.clear()
    voice._model(home, key)
    assert [u.rsplit("/", 1)[-1] for u in got] == ["tokens.txt"]


def test_search_pack_names_a_page_reader_hermes_has(home, monkeypatch):
    from rurbot.packs import search
    monkeypatch.delenv("RURBOT_SEARXNG_URL", raising=False)
    st = state_mod.load(home.state_file)
    search.install(home, st)
    assert _cfg(home)["web"]["extract_backend"] == "firecrawl"
    answers = {"search": {"ok": True, "n": 3, "first": "https://kernel.org"}, "read": {"ok": False, "error": "no such reader"}}
    monkeypatch.setattr(hermes, "_hermes_py", lambda p, code, timeout=0: json.dumps(answers))
    good, detail = search.verify(home, st)
    assert good and "no such reader" in detail  # searching works; that reading doesn't is said


def test_an_update_repairs_the_page_reader_of_an_installed_search_pack(home, monkeypatch):
    st = state_mod.load(home.state_file)
    st["packs"]["installed"] = ["search"]
    st["packs"]["settings"] = {"search": {"web.extract_backend": {"old_absent": True, "new": "native"}}}
    state_mod.save(home.state_file, st)
    hermes.config_set(home, "web.extract_backend", "native")
    packs.refresh_installed(home, st)
    assert _cfg(home)["web"]["extract_backend"] == "firecrawl"
    monkeypatch.setattr(packs.load("search"), "remove", lambda p, st: None)
    packs.remove(home, state_mod.load(home.state_file), "search", quiet=True)
    assert "extract_backend" not in _cfg(home)["web"]  # still the pack's setting, so it leaves with it
    hermes.config_set(home, "web.extract_backend", "tavily")  # the user's own choice is left alone
    st = state_mod.load(home.state_file)
    st["packs"]["installed"] = ["search"]
    packs.refresh_installed(home, st)
    assert _cfg(home)["web"]["extract_backend"] == "tavily"


def _voice_as_in_a3(home, base="http://127.0.0.1:18890/v1"):
    """What 0.1.0a3 set up: rurbot's own key under the name Hermes reads as an OpenAI key."""
    from rurbot import runner
    from rurbot.packs import voice
    voice.root(home).mkdir(parents=True)
    voice.save_config(home, {"api_key": "local-key"})
    for k in ("stt", "tts"):
        hermes.config_set(home, f"{k}.provider", "openai")
        hermes.config_set(home, f"{k}.openai.base_url", base)
    runner.write_env_file(home.hermes_home / ".env", {"VOICE_TOOLS_OPENAI_KEY": "local-key", "OTHER": "x"})
    st = state_mod.load(home.state_file)
    st["packs"]["installed"] = ["voice"]
    st["voice"] = {"port": 18890}
    return st


def test_an_update_makes_an_installed_voice_pack_listen_locally(home):
    """0.1.0a3: Hermes sent "not-needed" to rurbot's speech server (401), and voice chat took rurbot's key for an
    OpenAI key and called OpenAI."""
    from rurbot import runner
    from rurbot.packs import voice
    st = _voice_as_in_a3(home)
    packs.refresh_installed(home, st)
    cfg, env = _cfg(home), runner.read_env_file(home.hermes_home / ".env")
    assert env == {voice.KEY: "local-key", "OTHER": "x"}
    assert cfg["stt"]["openai"]["api_key"] == cfg["tts"]["openai"]["api_key"] == "${%s}" % voice.KEY
    assert cfg["voice"]["voice_chat_mode"] == "chained" and cfg["voice"]["client_direct"] is False
    assert cfg["voice"]["streaming_stt"] in ("off", False)
    assert "local-key" not in home.state_file.read_text() + (home.hermes_home / "config.yaml").read_text()


def test_an_update_leaves_the_users_own_voice_choices(home):
    from rurbot import runner
    st = _voice_as_in_a3(home, base="https://api.openai.com/v1")
    runner.write_env_file(home.hermes_home / ".env", {"VOICE_TOOLS_OPENAI_KEY": "the-users-own"})
    hermes.config_set(home, "voice.voice_chat_mode", "gpt-live")
    packs.refresh_installed(home, st)
    cfg = _cfg(home)
    assert runner.read_env_file(home.hermes_home / ".env")["VOICE_TOOLS_OPENAI_KEY"] == "the-users-own"
    assert "api_key" not in cfg["stt"]["openai"] and cfg["voice"]["voice_chat_mode"] == "gpt-live"


def test_an_update_gives_an_installed_voice_pack_the_new_speech_server(home, monkeypatch):
    from rurbot.packs import voice
    st = _voice_as_in_a3(home)
    (voice.root(home) / "server.py").write_text("the version before")
    did = []
    monkeypatch.setattr(voice, "pip_install", lambda p, py, *specs: did.append(specs))
    monkeypatch.setattr(voice, "restart", lambda p: did.append("restart"))
    monkeypatch.setattr(voice, "wait_health", lambda st: True)
    packs.refresh_installed(home, st)
    assert did == [(voice.ESPEAK,), "restart"]
    for name, source in voice.SERVER_FILES.items():
        assert (voice.root(home) / name).read_bytes() == Path(voice.__file__).with_name(source).read_bytes()
    packs.refresh_installed(home, st)
    assert len(did) == 2  # nothing new: speech isn't interrupted


def test_a_speech_server_that_doesnt_start_after_an_update_is_put_back(home, monkeypatch, capsys):
    from rurbot.packs import voice
    st = _voice_as_in_a3(home)
    (voice.root(home) / "server.py").write_text("the version before")
    monkeypatch.setattr(voice, "pip_install", lambda p, py, *specs: None)
    monkeypatch.setattr(voice, "restart", lambda p: None)
    monkeypatch.setattr(voice, "wait_health", lambda st: False)
    packs.refresh_installed(home, st)
    assert (voice.root(home) / "server.py").read_text() == "the version before"
    assert "the one from before is back" in capsys.readouterr().err


def test_an_update_without_espeak_goes_on(home, monkeypatch, capsys):
    """No connection to the package server: unknown words are spelled, and the update isn't undone for that."""
    from rurbot.packs import voice
    st = _voice_as_in_a3(home)
    (voice.root(home) / "server.py").write_text("the version before")

    def offline(*a):
        raise RurbotError("no route to host")
    monkeypatch.setattr(voice, "pip_install", offline)
    monkeypatch.setattr(voice, "restart", lambda p: None)
    monkeypatch.setattr(voice, "wait_health", lambda st: True)
    packs.refresh_installed(home, st)
    assert (voice.root(home) / "server.py").read_text() != "the version before"
    assert "spelled" in capsys.readouterr().err


def test_the_voice_check_listens_through_hermes(home, monkeypatch):
    """Asking rurbot's own server directly passed while Hermes couldn't use it."""
    from rurbot.packs import voice
    monkeypatch.setattr(voice, "roundtrip", lambda st, text: ("Hello, this is your assistant, 3 PM", 1.0, 0.1))
    monkeypatch.setattr(voice, "speak", lambda st, text: b"RIFF")
    said = {"error": "OpenAI STT error (HTTP 401): missing or wrong key"}
    monkeypatch.setattr(hermes, "_hermes_py", lambda p, code, timeout=0: json.dumps(said))
    good, detail = voice.verify(home, {})
    assert not good and "HTTP 401" in detail
    said = {"text": "Hello, this is your assistant"}
    assert voice.verify(home, {})[0]


def test_the_admin_skills_know_which_computer_they_run_on():
    from rurbot.packs import sysadmin
    linux, windows = sysadmin.skills(False), sysadmin.skills(True)
    assert "You run on Linux" in linux["windows-admin"] and "locked space" in linux["linux-admin"]
    assert "locked" not in str(windows) and "You run on Linux" not in str(windows)
    assert "administrator" in windows["windows-admin"] and windows.keys() == linux.keys()


def test_the_browser_is_visible_and_keeps_its_own_profile(home, monkeypatch):
    """Sites such as olx.bg refuse a hidden browser. The profile isn't in a folder the assistant can read."""
    from rurbot.packs import browser
    monkeypatch.setattr(browser, "verify", lambda p, st: (True, "ok"))
    fake = hermes.hermes
    monkeypatch.setattr(hermes, "hermes", lambda p, *a, **k: None if a[0] == "pm" else fake(p, *a, **k))
    st = state_mod.load(home.state_file)
    packs.install(home, st, "browser")
    cfg = hermes.read_config(home)["browser"]
    # Hermes closes an idle browser after 2 minutes: too short for someone who is signing in to a site in it
    assert cfg == {"headed": True, "user_data_dir": (home.home / "browser").as_posix(), "inactivity_timeout": 900}
    profile = home.home / "browser"
    profile.mkdir()
    (profile / "Cookies").write_text("x")
    packs.remove(home, st, "browser")
    assert not profile.exists() and not hermes.read_config(home).get("browser")


def test_a_browser_profile_from_another_computer_is_found_again(home):
    """The settings come back with a restore, and the user's name there can be another one."""
    st = state_mod.load(home.state_file)
    st["packs"]["installed"] = ["browser"]
    hermes.config_set(home, "browser.user_data_dir", "/home/somebody-else/.rurbot/browser")
    packs.refresh_installed(home, st)
    assert hermes.read_config(home)["browser"] == {"user_data_dir": (home.home / "browser").as_posix()}
    own = home.home.parent / "my-profile"
    hermes.config_set(home, "browser.user_data_dir", str(own))  # the user's own choice stays
    packs.refresh_installed(home, st)
    assert hermes.read_config(home)["browser"]["user_data_dir"] == str(own)


def test_an_update_makes_an_installed_browser_visible_once(home):
    st = state_mod.load(home.state_file)
    st["packs"]["installed"] = ["browser"]
    packs.refresh_installed(home, st)
    assert hermes.read_config(home)["browser"]["headed"] is True
    hermes.config_set(home, "browser.headed", False)  # the user wants it hidden
    packs.refresh_installed(home, st)
    assert hermes.read_config(home)["browser"]["headed"] is False
