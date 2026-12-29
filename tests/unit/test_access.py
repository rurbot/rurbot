# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Which folders the assistant gets, and which commands and tools ask the user, run or are refused."""

import datetime
import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

from rurbot import access, selfmanage as sm, state as state_mod
from rurbot.paths import Paths
from rurbot.proc import RurbotError

SRC = Path(__file__).resolve().parents[2] / "src/rurbot/data/hermes-plugin"


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    paths = Paths(tmp_path / ".rurbot")
    monkeypatch.setenv("RURBOT_HOME", str(paths.home))
    for d in ("Documents/taxes", "Pictures", ".ssh", ".config/app"):
        (tmp_path / d).mkdir(parents=True)
    (tmp_path / ".ssh/id_ed25519").write_text("PRIVATE")
    (tmp_path / "Documents/a.txt").write_text("doc")
    state_mod.save(paths.state_file, state_mod.load(paths.state_file))
    monkeypatch.setattr(sm, "_require_guard", lambda p, what: None)
    return paths


@pytest.fixture
def plug(home):
    spec = importlib.util.spec_from_file_location("rurbot_plugin_access_test", SRC / "__init__.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _run(plug, home, command):
    if plug.box.subprocess and importlib.util.find_spec("fcntl") is None:
        pytest.skip("Linux only")
    return subprocess.run([*plug.box.prefix(home.home), "sh", "-c", command], capture_output=True, text=True, timeout=30)


@pytest.mark.linux
def test_a_shared_folder_opens_and_closes_from_one_command_to_the_next(home, plug, tmp_path):
    docs = tmp_path / "Documents"
    read = f"cat {docs}/a.txt"
    assert _run(plug, home, read).returncode != 0
    sm.folder_share(home, str(docs), read_only=True)
    assert _run(plug, home, read).stdout == "doc"
    assert _run(plug, home, f"echo x > {docs}/a.txt").returncode != 0
    sm.folder_share(home, str(docs))
    assert _run(plug, home, f"echo new > {docs}/a.txt").returncode == 0
    sm.folder_remove(home, str(docs))
    assert _run(plug, home, read).returncode != 0
    assert (docs / "a.txt").read_text() == "new\n"


@pytest.mark.linux
def test_keys_and_rurbots_own_settings_are_never_reachable(home, plug, tmp_path):
    (home.home / "secrets").mkdir()
    (home.home / "secrets" / "restic.pass").write_text("PASS")
    sm.folder_share(home, str(tmp_path / "Documents"))
    for command in (f"cat {tmp_path}/.ssh/id_ed25519", f"cat {tmp_path}/.s*/id*", f"cat {home.state_file}",
                    f"cat {home.home}/secrets/restic.pass", f"echo x >> {home.state_file}",
                    f"ls {tmp_path}/.ssh", f"ln -s {tmp_path}/.ssh $HOME/k; cat $HOME/k/id_ed25519"):
        cp = _run(plug, home, command)
        assert cp.returncode != 0 and "PRIVATE" not in cp.stdout and "PASS" not in cp.stdout, command
    assert _run(plug, home, 'echo ok > "$TMPDIR/t" && cat "$TMPDIR/t"').stdout == "ok\n"


@pytest.mark.linux
def test_a_shared_folder_swapped_for_a_link_is_not_followed(home, plug, tmp_path):
    docs = tmp_path / "Documents"
    sm.folder_share(home, str(docs / "taxes"), read_only=True)
    (docs / "taxes").rmdir()
    (docs / "taxes").symlink_to(tmp_path / ".ssh")
    assert "PRIVATE" not in _run(plug, home, f"cat {docs}/taxes/id_ed25519").stdout
    (docs / "taxes").unlink()
    (docs / "taxes").mkdir()
    sm.folder_share(home, str(docs))
    with pytest.raises(RurbotError, match="already change"):
        sm.folder_share(home, str(docs / "taxes"), read_only=True)


@pytest.mark.linux
def test_a_share_ends_on_its_day(home, plug, tmp_path):
    sm.folder_share(home, str(tmp_path / "Pictures"), days=1)
    assert access.listing(state_mod.load(home.state_file))[0]["until"] == datetime.date.today().isoformat()
    assert plug.box.shared(home.home) == [("edit", str(tmp_path / "Pictures"))]
    st = state_mod.load(home.state_file)
    st["access"]["folders"] = [f"edit 2020-01-01 {tmp_path / 'Pictures'}"]
    state_mod.save(home.state_file, st)
    assert plug.box.shared(home.home) == [] and access.listing(st) == []


@pytest.mark.linux
@pytest.mark.parametrize("folder", ["~", "~/..", "/", "~/.ssh", "~/.config/app", "~/.rurbot", "~/.rurbot/secrets", "/etc",
                                    "/var/lib", "~/nothing-here", "Documents", "", "~/Documents/../.ssh", "~/link"])
def test_folders_that_cannot_be_shared(home, folder, tmp_path):
    (tmp_path / "link").symlink_to(tmp_path / "Documents")
    before = home.state_file.read_text()
    with pytest.raises(RurbotError):
        sm.folder_share(home, folder)
    assert home.state_file.read_text() == before


@pytest.mark.linux
def test_an_undo_never_changes_access(home, tmp_path):
    sm.folder_share(home, str(tmp_path / "Pictures"))
    sm.folder_share(home, str(tmp_path / "Pictures"), read_only=True)
    sm.folder_remove(home, str(tmp_path / "Pictures"))
    for e in [e for e in sm.history(home) if e.get("kind") == "access"]:
        with pytest.raises(RurbotError, match="can't be undone"):
            sm.undo(home, e["id"])
    assert access.listing(state_mod.load(home.state_file)) == []


# ------------------------------------------------------------------------------ rurbot's own commands
def _verdict(plug, *words):
    r = plug.guard("rurbot", {"args": list(words)})
    return r["action"] if r else "free"


def test_own_commands_are_free_asked_or_refused(plug):
    for words in (["self", "status"], ["self", "set", "user.name", "Ann; uninstall"], ["backup", "now"], ["doctor"],
                  ["self", "folder", "remove", "/x"], ["self", "rule", "add", "be brief"]):
        assert _verdict(plug, *words) == "free", words
    for words in (["self", "folder", "share", "/home/x/Documents"], ["self", "undo"], ["self", "pack", "add", "voice"],
                  ["self", "backup", "set", "/mnt/usb"], ["self", "backup", "key-saved"],
                  ["self", "skill", "accept", "x", "--contents", "1"], ["self", "set", "network.allow_lan", "yes"],
                  ["self", "set", "model.model", "x"]):
        assert _verdict(plug, *words) == "approve", words
    for words in (["repair"], ["self", "update", "apply"], ["panel", "start", "x"], ["restore", "--from", "x"], ["uninstall"], ["install"], ["setup"],
                  ["hermes", "config"], ["self", "forget", "Ann"], ["backup", "key"], ["update", "rollback"],
                  ["self", "update", "apply", "--source", "x"], ["self", "update", "check", "--source=x"], [], ["nonsense"]):
        assert _verdict(plug, *words) == "block", words


def test_upgrade_approval_names_the_exact_checked_commit(plug, home):
    st = state_mod.load(home.state_file)
    results = []
    for letter, version in (("a", "v2"), ("b", "v3")):
        commit = letter * 40
        st["upgrades"]["candidate"] = {"commit": commit, "version": version}
        state_mod.save(home.state_file, st)
        assert _verdict(plug, "self", "update", "apply", "--commit", "0" * 40) == "block"
        result = plug.guard("rurbot", {"args": ["self", "update", "apply", "--commit", commit]})
        assert result["action"] == "approve" and version in result["message"] and commit in result["message"]
        results.append(result["rule_key"])
    assert results[0] != results[1]


def test_an_approval_covers_only_the_same_command(plug):
    a = plug.guard("rurbot", {"args": ["self", "folder", "share", "/home/x/Documents"]})
    b = plug.guard("rurbot", {"args": ["self", "folder", "share", "/home/x/Pictures"]})
    assert "/home/x/Documents" in a["message"] and a["rule_key"] != b["rule_key"]


def test_the_tool_refuses_what_the_list_refuses_even_without_the_guard(plug, monkeypatch):
    monkeypatch.setattr(plug.box.subprocess, "run", lambda *a, **k: pytest.fail("it ran"))
    assert "Not allowed" in plug.box.run_tool({"args": ["uninstall"]})
    assert "error" in plug.box.run_tool({"args": "self status"})


# ------------------------------------------------------------------------------ the other tools
@pytest.mark.linux
def test_the_browser_asks_before_it_hands_over_sign_ins(plug):
    """The visible browser keeps its profile, so its cookies are the user's sign-ins. Cookie banners are everyday."""
    plug.BROWSER_LOCKED[0] = True
    for code in ("print(cdp('Storage.getCookies'))", "cdp('Network.getAllCookies')", "x = js('document.cookie')",
                 "cdp('Network.getCookies', urls=['https://bank.example'])", "js('cookieStore.getAll()')"):
        assert plug.guard("browser_exec", {"code": code})["action"] == "approve", code
    for code in ("js(\"document.querySelector('.cookie-accept').click()\")", "cdp('Accessibility.getFullAXTree')"):
        assert plug.guard("browser_exec", {"code": code}) is None, code


def test_a_browser_pack_added_during_a_chat_counts_at_once(plug, monkeypatch):
    """Hermes keeps "in a window or hidden", and when an idle browser closes, from its first conversation on. The pack is
    usually added in a later one, and the window would close while the user signs in."""
    import sys
    import types
    reread = []
    cloud = types.ModuleType("browser.session_cloud")
    cloud.reset_caches = lambda: reread.append(True)
    session = types.ModuleType("browser.session")
    session.BROWSER_SESSION_INACTIVITY_TIMEOUT = 120
    session._get_session_inactivity_timeout = lambda: 900
    package = types.ModuleType("browser")
    package.session_cloud, package.session = cloud, session
    monkeypatch.setitem(sys.modules, "browser", package)
    monkeypatch.setitem(sys.modules, "browser.session", session)
    monkeypatch.setitem(sys.modules, "browser.session_cloud", cloud)
    plug.guard("web_search", {"query": "x"})
    assert reread == []
    plug.guard("browser_exec", {"code": "new_tab('https://x.org')"})
    assert reread == [True] and session.BROWSER_SESSION_INACTIVITY_TIMEOUT == 900


def test_a_search_pack_added_during_a_chat_counts_at_once(plug, monkeypatch):
    """Hermes puts a new library into a new folder, and the assistant that is running keeps the old one: every search said
    "ddgs package is not installed" until rurbot restarted, though the pack had just passed its check."""
    import importlib.util
    import sys
    import types
    moved, there = [], []
    loader = types.ModuleType("hermes_cli.plugins_loader")
    loader.adopt_published_dependencies = lambda: moved.append(True)
    monkeypatch.setitem(sys.modules, "hermes_cli", types.ModuleType("hermes_cli"))
    monkeypatch.setitem(sys.modules, "hermes_cli.plugins_loader", loader)
    real = importlib.util.find_spec
    monkeypatch.setattr(importlib.util, "find_spec", lambda name, *a: (there or None) if name == "ddgs" else real(name, *a))
    plug.guard("read_file", {"path": "/tmp/x"})
    assert moved == []
    assert plug.guard("web_search", {"query": "x"}) is None and moved == [True]
    there.append("ddgs")  # nothing is missing any more: the folder stays as it is
    assert plug.guard("web_search", {"query": "x"}) is None and moved == [True]


def test_every_start_switches_hermes_own_updates_off(plug, home, monkeypatch):
    """Hermes writes a record that switches them on after an interrupted installation and after its own repair. The
    app then offers a version rurbot doesn't work with."""
    class Ctx:
        def __getattr__(self, name):
            return lambda *a, **k: None
    record = home.hermes_agent / "install-stamp.json"
    record.parent.mkdir(parents=True, exist_ok=True)
    plug.register(Ctx())  # none there: nothing to correct, and the start goes on
    record.write_text(json.dumps({"commit": "a6a7", "source": "git", "updateMechanism": "self"}))
    monkeypatch.setenv("RURBOT_INSTALLING", "1")  # Hermes' installer is running and needs the ordinary record
    plug.register(Ctx())
    assert json.loads(record.read_text())["updateMechanism"] == "self"
    monkeypatch.delenv("RURBOT_INSTALLING")
    plug.register(Ctx())
    assert json.loads(record.read_text()) == {"commit": "a6a7", "source": "commit-build", "updateMechanism": "external"}


def test_the_assistant_knows_the_user_can_help_in_the_browser_window(plug):
    said = " ".join(plug.web_section().split())
    assert "window the user can see" in said and "never try to get around" in said


def test_the_assistant_knows_how_to_search_when_the_engines_refuse(plug):
    """They refuse the search library as a robot, and answer a browser with a window."""
    said = " ".join(plug.web_section().split())
    assert "`web_search` fails or finds nothing" in said and "https://duckduckgo.com/?q=" in said
    assert "not with curl" in said  # sites refuse it, and it led to a question about rurbot's settings folder


@pytest.mark.linux
def test_everyday_browsing_never_asks(plug):
    """Real code of the assistant, which stopped in the middle of a question about the news."""
    plug.BROWSER_LOCKED[0] = True
    for code in ("import urllib.parse\nq=urllib.parse.quote('баница')\ngoto_url('https://duckduckgo.com/?q='+q)",
                 "from urllib.parse import quote_plus, urlencode\nnew_tab('https://x.org/?' + urlencode({'q': 'a b'}))",
                 "import urllib.parse as up, json\nprint(up.urljoin('https://x.org', '/a'), up.unquote('%20'))",
                 "from datetime import datetime, timedelta\nprint(datetime.now() - timedelta(days=1))",
                 "js(\"({profile: document.title})\")"):
        assert plug.guard("browser_exec", {"code": code}) is None, code
    for code in ("import urllib.request\nurllib.request.urlopen('https://x.org')", "import urllib\nurllib.parse.quote('a')",
                 "import urllib.parse\nurllib.request.urlopen('https://x.org')", "import urllib.parse as up\nup.types.CodeType",
                 "import urllib.parse as up\nx = up", "from urllib.parse import types", "from urllib import request",
                 "import urllib.parse\nurllib.parse.warnings", "import datetime as d\nd.sys.modules", "js('open(\"file:///etc\")')",
                 "goto_url('FILE:/etc/passwd')"):
        assert plug.guard("browser_exec", {"code": code})["action"] == "approve", code


@pytest.mark.linux
def test_the_browser_helper_asks_for_more_than_web_pages(plug):
    code = lambda c: plug.guard("browser_exec", {"code": c})  # noqa: E731
    assert code("new_tab('https://x.org')")["action"] == "block"  # not locked: off
    plug.BROWSER_LOCKED[0] = True
    assert code("import json\nnew_tab('https://x.org')\nwait_for_load()\nprint(js('document.title'))") is None
    for bad in ("import os", "print(open('/etc/passwd').read())", "import socket", "__import__('os')",
                "().__class__.__base__.__subclasses__()", "helpers.os.system('x')", "new_tab('file:///etc/passwd')",
                "getattr(x, 'y')", "not python at all ("):
        assert code(bad)["action"] == "approve", bad


@pytest.mark.linux
def test_tools_that_act_later_or_outside_the_lock_ask(plug, tmp_path):
    for tool, args in (("skill_manage", {"action": "create", "name": "x"}), ("computer_use", {"action": "click"}),
                       ("cronjob_manage", {"action": "create", "prompt": "x"}),
                       ("vision_analyze", {"image_url": str(tmp_path / "Pictures")}),
                       ("video_analyze", {"video_url": "~/Pictures"})):
        assert plug.guard(tool, args)["action"] == "approve", tool
    assert plug.guard("cronjob_manage", {"action": "list"}) is None
    assert plug.guard("vision_analyze", {"image_url": "https://x.org/a.png"}) is None
    assert plug.guard("web_search", {"query": "/etc is a folder"}) is None


@pytest.mark.linux
def test_rurbot_in_the_terminal_points_to_the_tool(plug):
    r = plug.guard("terminal", {"command": "rurbot self status"})
    assert r["action"] == "block" and "rurbot tool" in r["message"]
    assert plug.guard("terminal", {"command": "ls"}) is None


# ------------------------------------------------------------------------------ the coding helper
@pytest.mark.linux
def test_the_coding_helper_gets_one_key_and_only_shared_folders(home, tmp_path, monkeypatch):
    from rurbot import runner
    from rurbot.packs import coding
    st = state_mod.load(home.state_file)
    st["model"].update(provider="deepseek", model="m")
    st["spending"].update(monthly_limit=1.0, prices={"deepseek/m": [1.0, 1.0, 1.0]})
    state_mod.save(home.state_file, st)
    st["packs"]["installed"] = ["coding"]
    runner.write_env_file(home.hermes_home / ".env", {"DEEPSEEK_API_KEY": "one", "HINDSIGHT_API_KEY": "two"})
    exe = coding._opencode_bin(home)
    exe.parent.mkdir(parents=True)
    exe.write_text(f"#!/bin/sh\nenv; cat {tmp_path}/.ssh/id_ed25519; echo made > made.txt\n")
    exe.chmod(0o755)
    with pytest.raises(RurbotError, match="share it first"):
        coding.work(home, st, str(tmp_path / "Pictures"), "x")
    sm.folder_share(home, str(tmp_path / "Pictures"))
    monkeypatch.setenv("OTHER_SECRET", "three")
    cp = coding.work(home, st, str(tmp_path / "Pictures"), "x")
    assert "DEEPSEEK_API_KEY=one" in cp.stdout and (tmp_path / "Pictures/made.txt").exists()
    assert not any(s in cp.stdout for s in ("two", "three", "PRIVATE"))


def test_the_coding_helper_asks(plug):
    r = plug.guard("rurbot", {"args": ["code", "/x", "do it"]})
    assert r["action"] == "approve" and "key" in r["message"]


@pytest.mark.linux
def test_the_coding_helper_is_stopped_at_the_monthly_limit(home, tmp_path):
    from rurbot.packs import coding
    st = state_mod.load(home.state_file)
    st["model"].update(provider="deepseek", model="m")
    st["packs"]["installed"] = ["coding"]
    st["spending"].update(monthly_limit=1.0, prices={"deepseek/m": [1.0, 1.0, 1.0]})
    state_mod.save(home.state_file, st)
    exe = coding._opencode_bin(home)
    exe.parent.mkdir(parents=True)
    step = '{"type":"step_finish","part":{"type":"step-finish","tokens":{"input":600000,"output":0,"cache":{}}}}'
    exe.write_text(f"#!/bin/sh\necho '{step}'; echo '{step}'; sleep 20; echo late > late.txt\n")
    exe.chmod(0o755)
    where = plug_workspace(st)
    with pytest.raises(RurbotError, match="limit of .1.00 .* is reached"):
        coding.work(home, st, str(where), "x")
    with pytest.raises(RurbotError, match="is reached"):  # and the next one doesn't start
        coding.work(home, st, str(where), "x")
    assert not (where / "late.txt").exists()


def plug_workspace(st):
    w = access.workspace(st)
    w.mkdir(parents=True, exist_ok=True)
    return w
