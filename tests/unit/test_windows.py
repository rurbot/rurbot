# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

import os
import sys
from pathlib import Path

import pytest

from rurbot import windows
from rurbot.paths import Paths
from rurbot.proc import RurbotError


def test_rurbot_reads_and_writes_utf8_on_windows(monkeypatch):
    # Windows' own code page can't hold most languages, nor the marks rurbot prints
    started = []
    monkeypatch.setattr(windows, "WINDOWS", True)
    monkeypatch.setattr(windows, "_utf8", lambda: False)
    monkeypatch.setattr(sys, "argv", ["rurbot.exe", "doctor", "--x"])
    monkeypatch.setattr(windows.subprocess, "call", lambda cmd, **kw: started.append((cmd, os.environ["PYTHONUTF8"])) or 7)
    monkeypatch.setenv("PYTHONUTF8", "0")
    with pytest.raises(SystemExit) as e:
        windows.start()
    assert e.value.code == 7 and started == [([sys.executable, "-m", "rurbot", "doctor", "--x"], "1")]


def test_nothing_is_started_again_in_utf8_or_on_other_systems(monkeypatch):
    monkeypatch.setattr(windows, "_in_code_page", lambda text: True)
    monkeypatch.setattr(windows.subprocess, "call", lambda *a, **k: pytest.fail("started again"))
    monkeypatch.setattr(windows, "WINDOWS", True)
    monkeypatch.setattr(windows, "_utf8", lambda: True)
    monkeypatch.setattr(windows, "find_git", lambda paths: None)
    windows.start()
    monkeypatch.setattr(windows, "WINDOWS", False)
    monkeypatch.setattr(windows, "_utf8", lambda: False)
    windows.start()


def test_the_git_that_the_installer_brought_is_found(tmp_path, monkeypatch):
    paths = Paths(tmp_path / "rb")
    for v in ("git-2.9.0+1-win32-x64", "git-2.56.1+1-win32-x64"):
        d = paths.hermes_home / "tools" / v / "cmd"
        d.mkdir(parents=True)
        (d / "git.exe").write_text("")
    monkeypatch.setenv("PATH", "before")
    monkeypatch.setattr(windows.shutil, "which", lambda n: None)
    windows.find_git(paths)
    assert os.environ["PATH"] == os.pathsep.join([str(paths.hermes_home / "tools" / "git-2.56.1+1-win32-x64" / "cmd"), "before"])


def test_the_users_own_git_comes_first(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", "before")
    monkeypatch.setattr(windows.shutil, "which", lambda n: "C:/Program Files/Git/cmd/git.exe")
    windows.find_git(Paths(tmp_path))
    assert os.environ["PATH"] == "before"


def test_from_the_start_menu_there_is_one_hidden_console_for_everything(monkeypatch):
    monkeypatch.setattr(windows, "_in_code_page", lambda text: True)
    started = []
    monkeypatch.setattr(windows, "WINDOWS", True)
    monkeypatch.setattr(windows, "_utf8", lambda: False)
    monkeypatch.setattr(sys, "argv", ["x", "app"])
    monkeypatch.setattr(sys, "executable", os.path.join("tool", "pythonw.exe"))
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(windows.subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    monkeypatch.setattr(windows.subprocess, "call", lambda cmd, **kw: started.append((cmd, kw)) or 0)
    monkeypatch.setenv("PYTHONUTF8", "0")
    monkeypatch.setenv("RURBOT_FROM_MENU", "")
    with pytest.raises(SystemExit):
        windows.start()
    assert started == [([os.path.join("tool", "python.exe"), "-m", "rurbot", "app"], {"creationflags": 0x08000000})]
    monkeypatch.setattr(windows, "_utf8", lambda: True)
    monkeypatch.setattr(windows, "find_git", lambda paths: None)
    monkeypatch.setattr(windows, "_from_menu", False)
    windows.start()
    assert windows.from_menu() and "RURBOT_FROM_MENU" not in os.environ


@pytest.mark.skipif(os.name != "nt", reason="needs the Windows shell")
def test_start_menu_entries_in_any_alphabet(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path / "Данни"))
    paths = Paths(tmp_path / "rb")
    windows.menu_entry(paths, "app", 'Роби: "2"', "about")
    windows.menu_entry(paths, "repair", "rurbot Repair", "about")
    menu = tmp_path / "Данни" / "Microsoft" / "Windows" / "Start Menu" / "Programs"
    assert sorted(f.name for f in menu.iterdir()) == ["rurbot Repair.lnk", "Роби   2.lnk"]
    windows.menu_entry(paths, "app", "Ann", "about")
    assert sorted(f.name for f in menu.iterdir()) == ["Ann.lnk", "rurbot Repair.lnk"]
    windows.remove_menu_entries(paths)
    assert not list(menu.iterdir())


@pytest.mark.skipif(os.name == "nt", reason="the rest of the name rules")
def test_a_menu_entry_gets_a_name_windows_accepts(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    monkeypatch.setattr(windows, "_shortcut", lambda file, *a: file.write_text(""))
    windows.menu_entry(Paths(tmp_path / "rb"), "app", "a/b:c?", "about")
    assert [f.name for f in (tmp_path / "Microsoft" / "Windows" / "Start Menu" / "Programs").iterdir()] == ["a b c.lnk"]


def _plugin(monkeypatch, tmp_path, windows_):
    from rurbot import bundle, selfmanage  # noqa: F401
    import importlib.util
    f = bundle.data_file("hermes-plugin") / "__init__.py"
    spec = importlib.util.spec_from_file_location("rurbot_guard_win", f, submodule_search_locations=[str(f.parent)])
    mod = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "rurbot_guard_win", mod)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, "WINDOWS", windows_)
    monkeypatch.setenv("RURBOT_HOME", str(tmp_path))
    return mod


@pytest.mark.parametrize("command", [
    r'Get-Content "C:\Users\ann\.rurbot\secrets\tenant.key"',
    r"cat C:\\Users\\ann\\.rurbot\\hermes\\.env",
    r"type %USERPROFILE%\.rurbot\hermes\auth.json",
    "cat ~/.rurbot/sec\\rets/x",  # in Git Bash a backslash is an escape
    r"rg -r key C:\Users\ann\.rurbot\hermes",
])
def test_the_guard_reads_windows_paths(tmp_path, monkeypatch, command):
    plug = _plugin(monkeypatch, tmp_path, True)
    assert plug.guard("terminal", {"command": command})["action"] == "approve"
    assert plug.guard("terminal", {"command": r"dir C:\Users\ann\Documents"}) is None


def test_the_assistant_isnt_told_that_windows_locks_files(tmp_path, monkeypatch):
    text = _plugin(monkeypatch, tmp_path, True).prompt_section()
    assert "folder share" not in text and "nothing stops you" in text and len(text) <= 4000
    assert "folder share" in _plugin(monkeypatch, tmp_path, False).prompt_section()


def test_windows_says_there_is_no_lock(tmp_path, monkeypatch):
    from rurbot import access, state
    from rurbot.proc import RurbotError
    monkeypatch.setattr(access, "LOCKS_HERE", False)
    st = state.load(tmp_path / "none.toml")
    assert not access.on(st) and access.settings(st)["terminal.backend"] == "local"
    good, why = access.works(Paths(tmp_path), st)
    assert not good and "no file lock on Windows" in why
    with pytest.raises(RurbotError, match="nothing to share"):
        access.share(Paths(tmp_path), st, str(tmp_path), False, None)


def test_the_cpp_runtime_comes_along_and_can_be_replaced_while_in_use(tmp_path, monkeypatch):
    import zipfile
    from rurbot import bundle
    paths = Paths(tmp_path / "rb")

    def fetch(url, dest, sha):
        dest.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(dest, "w") as z:
            z.writestr("x.data/data/msvcp140.dll", "twice")
            z.writestr("x.data/data/Scripts/msvcp140.dll", url)
            z.writestr("x.dist-info/RECORD", "")
        return dest
    monkeypatch.setattr(windows.download, "fetch", fetch)
    monkeypatch.setattr(windows.bundle, "tool_asset", lambda b, t: b["tools"][t]["assets"]["windows-x86_64"])
    b = bundle.load()
    windows.install_runtime(paths, b)
    windows.install_runtime(paths, {"tools": {"vc-runtime": {"version": "2", "assets": {
        "windows-x86_64": {"url": "new", "sha256": ""}}}}})
    d = windows.runtime(paths)
    assert (d / "msvcp140.dll").read_text() == "new" and "msvc_runtime" in (d / "msvcp140.dll.old").read_text()


def test_every_environment_finds_the_runtime(tmp_path, monkeypatch):
    monkeypatch.setattr(windows, "WINDOWS", True)
    site = tmp_path / "venv" / "Lib" / "site-packages"
    site.mkdir(parents=True)
    windows.python_finds_runtime(Paths(tmp_path / "rb"), tmp_path / "venv" / "Scripts" / "python.exe")
    line = (site / "rurbot-runtime.pth").read_text()
    exec(line)  # Python runs it at every start, also before the runtime is there
    assert "vc-runtime" in line and line.count("\n") == 1


def test_the_assistants_folder_is_made_where_no_lock_makes_it(tmp_path, monkeypatch):
    from rurbot import access, hermes, state
    monkeypatch.setattr(access, "LOCKS_HERE", False)
    monkeypatch.setattr(hermes, "config_set", lambda *a: None)
    paths = Paths(tmp_path / "rb")
    paths.ensure()
    st = state.load(tmp_path / "none.toml")
    st["access"]["workspace"] = str(tmp_path / "rurbot-files")
    hermes.configure(paths, st, None, "k")
    assert (tmp_path / "rurbot-files").is_dir()


@pytest.mark.parametrize("answer, zone", [("Europe/Sofia\n", "Europe/Sofia"), ("FLE Standard Time\n", ""), ("", "")])
def test_the_time_zone_has_its_usual_name(monkeypatch, answer, zone):
    import subprocess
    monkeypatch.setattr(windows, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, answer, ""))
    assert windows.timezone() == zone


def test_the_check_of_key_files_doesnt_claim_linux_permissions(monkeypatch):
    from rurbot import doctor
    monkeypatch.setattr(doctor.os, "name", "nt")
    assert "0600" not in doctor.private_files() and "Windows" in doctor.private_files()


def test_another_programs_strange_letters_dont_stop_rurbot():
    """Windows' own programs print in the old code page of its language."""
    from rurbot import proc
    code = "import sys; sys.stdout.buffer.write('Готово'.encode('cp866')); sys.stderr.buffer.write(b'\\xff')"
    assert proc.run([sys.executable, "-c", code], capture=True).stdout


@pytest.mark.parametrize("answer, said", [("1", "on"), ("2", "off"), ("8", "off"), ("3", "unknown"), ("", "unknown")])
def test_disk_encryption_is_asked_without_administrator_rights(monkeypatch, answer, said):
    import subprocess
    from rurbot import platform_info
    monkeypatch.setattr(platform_info, "system", lambda: "windows")
    asked = []
    monkeypatch.setattr(subprocess, "run", lambda cmd, **k: asked.append(cmd) or subprocess.CompletedProcess(cmd, 0, answer + "\n", ""))
    assert platform_info.disk_encryption_status() == said and asked[0][0] == "powershell"


def test_an_app_that_doesnt_start_is_remembered_on_windows(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from rurbot import desktop
    monkeypatch.setattr(desktop.platform_info, "system", lambda: "windows")
    monkeypatch.setattr(desktop, "launch", lambda *a: SimpleNamespace(returncode=5, poll=lambda: 5))
    monkeypatch.setattr(desktop, "_running", lambda p: False)
    paths = Paths(tmp_path)
    assert desktop.open_app(paths) == "failed" and desktop.failed_start(paths)["code"] == 5
    monkeypatch.setattr(desktop, "wait_ready", lambda *a: "ready")
    assert desktop.open_app(paths) == "ready" and desktop.failed_start(paths) is None


def test_hermes_launcher_is_a_program_not_a_script(tmp_path, monkeypatch):
    """Hermes makes hermes.exe, and hermes.cmd only when it can't. A .cmd would change the settings passed to it."""
    from rurbot import paths as paths_mod
    paths = Paths(tmp_path)
    monkeypatch.setattr(paths_mod.os, "name", "nt")
    assert paths.hermes_bin.name == "hermes.exe"
    d = paths.hermes_bin.parent
    d.mkdir(parents=True)
    (d / "hermes.cmd").write_text("")
    assert paths.hermes_bin.name == "hermes.cmd"
    (d / "hermes.exe").write_text("")
    assert paths.hermes_bin.name == "hermes.exe"


def test_the_npm_command_that_works_is_chosen(tmp_path, monkeypatch):
    """npm carries a copy of its own batch file inside it, which only works where it is copied to."""
    from rurbot.packs import _common
    monkeypatch.setattr(_common.sys, "platform", "win32")
    paths = Paths(tmp_path)
    node = paths.hermes_home / "tools" / "node-1-win32-x64"
    for f in (node / "node_modules" / "npm" / "bin" / "npm.cmd", node / "npm.cmd"):
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("")
        f.chmod(0o755)
    assert _common.hermes_tool(paths, "npm") == node / "npm.cmd"


def test_a_web_search_doesnt_bring_up_the_firewall_question(tmp_path, monkeypatch):
    """The search library looks up names over a port open to every network, unless told to leave that to Windows."""
    import subprocess
    import types
    plug = _plugin(monkeypatch, tmp_path, True)
    provider = types.ModuleType("plugins.web.ddgs.provider")
    provider._spawn_worker = lambda env: env["PYTHONPATH"]
    ddgs = types.ModuleType("plugins.web.ddgs")
    ddgs.provider = provider
    for name, mod in (("plugins", types.ModuleType("plugins")), ("plugins.web", types.ModuleType("plugins.web")),
                      ("plugins.web.ddgs", ddgs), ("plugins.web.ddgs.provider", provider)):
        monkeypatch.setitem(sys.modules, name, mod)
    plug._search_quietly()
    plug._search_quietly()  # Hermes may load its add-ons again
    (tmp_path / "primp.py").write_text("def Client(**k): return k\n")
    path = provider._spawn_worker({"PYTHONPATH": str(tmp_path)})
    out = subprocess.run([sys.executable, "-c", "import primp; print(primp.Client(proxy=None))"], capture_output=True,
                         text=True, env={**os.environ, "PYTHONPATH": path}).stdout
    assert "'dns_resolver': 'system'" in out and path.count(os.pathsep) == 1


def test_the_database_stops_with_the_memory_server(tmp_path, monkeypatch):
    """On Windows it goes on by itself, and its folder can't be moved or deleted then."""
    from types import SimpleNamespace
    from rurbot import backup
    from rurbot.memory import server
    paths, ran = Paths(tmp_path), []
    paths.hs_pgdata.mkdir(parents=True)
    monkeypatch.setattr(server.sys, "platform", "win32")
    monkeypatch.setattr(server, "ServiceManager", lambda p: SimpleNamespace(stop=ran.append))
    monkeypatch.setattr(backup, "pg_bin", lambda tool: tool)
    monkeypatch.setattr(server, "run", lambda cmd, **k: ran.append([str(c) for c in cmd]))
    server.stop(paths)
    assert ran == [server.SERVICE]  # it isn't running
    (paths.hs_pgdata / "postmaster.pid").write_text("1")
    server.stop(paths)
    assert ran[2][:2] == ["pg_ctl", "stop"] and str(paths.hs_pgdata) in ran[2]


def test_uninstalling_also_ends_programs_named_with_other_slashes(tmp_path, monkeypatch):
    from rurbot import processes, uninstall
    paths = Paths(tmp_path)
    left = processes.Program(4242, 1, ["postgres.exe", "-D", str(paths.hs_pgdata).replace(os.sep, "/")])
    windows_left = processes.Program(4243, 1, [str(paths.hermes_home).replace("/", "\\") + "\\python.exe"])
    other = processes.Program(4244, 1, ["C:/Users/ann/other/hermes/x.exe"])
    ended = []
    monkeypatch.setattr(processes, "running", lambda: [left, windows_left, other])
    monkeypatch.setattr(processes, "alive", lambda pid: False)
    monkeypatch.setattr(os, "kill", lambda pid, sig: ended.append(pid))
    uninstall.stop_leftover_processes(paths)
    assert set(ended) == {4242, 4243}


def test_a_backup_is_read_back_the_way_restic_names_folders():
    from pathlib import PurePosixPath, PureWindowsPath
    from rurbot import backup
    assert backup.inside(PureWindowsPath("C:\\Users\\ann\\.rurbot\\state")) == "/C/Users/ann/.rurbot/state"
    assert backup.inside(PurePosixPath("/home/ann/.rurbot/state")) == "/home/ann/.rurbot/state"


def test_a_restore_on_windows_unpacks_only_rurbots_folder(tmp_path, monkeypatch):
    """With C:\\Users around it, restic also brings that folder's rights along, which only administrators may set."""
    import json
    import subprocess
    from rurbot import backup
    ran = []

    def run(cmd, **kw):
        ran.append([str(c) for c in cmd][1:])
        found = [{"id": "aaa", "time": "2026-01", "paths": ["/home/ann/.rurbot"]},
                 {"id": "abc123", "time": "2026-02", "paths": ["C:\\Users\\ann\\.rurbot"]}]
        return subprocess.CompletedProcess(cmd, 0, json.dumps(found if "latest" in cmd else found[:1]), "")
    monkeypatch.setattr(backup, "run", run)
    monkeypatch.setattr(backup, "WINDOWS", True)
    st = {"backup": {"repo": "x"}}
    backup.extract(Paths(tmp_path), st, tmp_path / "to", key="k")
    assert ran[-1] == ["restore", "abc123:/C/Users/ann/.rurbot", "--target", str(tmp_path / "to")]
    assert "complete" in ran[-2]
    backup.extract(Paths(tmp_path), st, tmp_path / "to", snapshot="aa", key="k")
    assert ran[-1][1] == "aaa:/home/ann/.rurbot" and "aa" in ran[-2]


def test_a_file_in_use_is_said_in_words(tmp_path, monkeypatch, capsys):
    from rurbot import cli
    monkeypatch.setenv("RURBOT_HOME", str(tmp_path))

    def fail(a):
        exc = PermissionError(13, "The process cannot access the file", "C:\\x\\notes.md")
        exc.winerror = 32
        raise exc
    monkeypatch.setattr(cli, "cmd_doctor", fail)
    assert cli.main(["doctor"]) == 1
    said = capsys.readouterr().err
    assert "notes.md" in said and "another program" in said and "Traceback" not in said


def test_repair_shows_a_place_for_backups_as_this_system_writes_it(tmp_path, monkeypatch):
    from rurbot import repair
    s = repair.Session(Paths(tmp_path))
    monkeypatch.setattr(repair, "WINDOWS", True)
    assert b"E:\\rurbot-backup" in repair.page(s)
    monkeypatch.setattr(repair, "WINDOWS", False)
    assert b"/media/you/USB/rurbot-backup" in repair.page(s) and b"{{" not in repair.page(s)


def test_a_copy_installed_from_a_folder_says_how_it_is_updated(tmp_path):
    from rurbot import upgrade
    from rurbot.proc import RurbotError
    with pytest.raises(RurbotError, match="run the installer of a newer copy"):
        upgrade._checkout(str(tmp_path), tmp_path / "x")


def test_the_other_language_voice_gets_its_text_in_utf8(tmp_path):
    """Its program reads what it should say in the system's old code page unless it is told otherwise."""
    import subprocess
    import tempfile
    from pathlib import Path
    from rurbot.packs import voice
    src = Path(voice.__file__).with_name("voice_server.py").read_text(encoding="utf-8")
    ns = {"subprocess": subprocess, "tempfile": tempfile, "Path": Path, "os": os}
    exec("class V:\n" + src[src.index("    def piper"):src.index("def make_handler")], ns)
    say = tmp_path / "say.py"
    say.write_text("import os, sys\nopen(sys.argv[sys.argv.index('-f') + 1], 'w').write(os.environ.get('PYTHONUTF8', ''))\n")
    v = ns["V"]()
    v.cfg = {"piper": sys.executable}
    real = subprocess.run
    ns["subprocess"] = type("S", (), {"run": staticmethod(lambda a, **k: real([a[0], str(say), *a[1:]], **k))})
    assert v.piper("Здравей", {"model": "x"}, 1.0) == b"1"


def test_uninstalling_deletes_the_programs_updates_set_aside(tmp_path, monkeypatch):
    from rurbot import upgrade
    monkeypatch.setattr(upgrade.sys, "platform", "win32")
    monkeypatch.setattr(upgrade, "_tool_dir", lambda: tmp_path / "uv" / "tools")
    old = tmp_path / "uv" / "rurbot-old-program" / "20261227" / "rurbot"
    old.mkdir(parents=True)
    upgrade.delete_old_programs()
    assert not old.exists()
    monkeypatch.setattr(upgrade, "_tool_dir", lambda: None)
    upgrade.delete_old_programs()


def test_the_users_own_path_is_as_it_was_after_hermes_installs(monkeypatch):
    """Hermes' installer puts its command first there: a Hermes the user already has would no longer be found."""
    import types
    old = ("%USERPROFILE%\\tools;C:\\mine", 2)
    stored = {"Path": old}

    class Key:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass

    def query(key, name):
        if name not in stored:
            raise FileNotFoundError(name)
        return stored[name]
    reg = types.SimpleNamespace(HKEY_CURRENT_USER=0, KEY_READ=1, KEY_WRITE=2, OpenKey=lambda *a: Key(), QueryValueEx=query,
                                SetValueEx=lambda k, name, _r, kind, value: stored.update({name: (value, kind)}),
                                DeleteValue=lambda k, name: stored.pop(name))
    monkeypatch.setitem(sys.modules, "winreg", reg)
    monkeypatch.setattr(windows, "WINDOWS", True)
    before = windows.user_path()
    stored["Path"] = ("C:\\Users\\ann\\.rurbot\\hermes\\bin;C:\\Users\\ann\\tools;C:\\mine", 1)
    windows.restore_user_path(before, "C:\\Users\\ann\\.rurbot\\hermes\\bin")
    assert stored["Path"] == old
    stored["Path"] = ("C:\\new;C:\\mine", 1)  # somebody else's change stays
    windows.restore_user_path(before, "C:\\Users\\ann\\.rurbot\\hermes\\bin")
    assert stored["Path"] == ("C:\\new;C:\\mine", 1)
    stored.clear()  # no PATH of their own at all
    before = windows.user_path()
    stored["Path"] = ("C:\\Users\\ann\\.rurbot\\hermes\\bin;", 1)
    windows.restore_user_path(before, "C:\\Users\\ann\\.rurbot\\hermes\\bin")
    assert not stored


def test_the_runtime_is_found_for_a_user_name_in_other_letters(tmp_path, monkeypatch):
    """Python reads this file in Windows' old code page, which may not have those letters."""
    monkeypatch.setattr(windows, "WINDOWS", True)
    (tmp_path / "venv" / "Lib" / "site-packages").mkdir(parents=True)
    windows.python_finds_runtime(Paths(tmp_path / "Иван Петров"), tmp_path / "venv" / "Scripts" / "python.exe")
    line = (tmp_path / "venv" / "Lib" / "site-packages" / "rurbot-runtime.pth").read_bytes().decode("ascii")
    seen = []
    monkeypatch.setattr(os.path, "isdir", lambda d: True)
    monkeypatch.setattr(os, "add_dll_directory", seen.append, raising=False)
    exec(line)
    assert seen == [str(windows.runtime(Paths(tmp_path / "Иван Петров")))]


def test_a_background_program_also_reads_and_writes_utf8(monkeypatch):
    from rurbot import runner
    got = {}
    monkeypatch.setattr(runner.subprocess, "CREATE_NO_WINDOW", 0, raising=False)
    monkeypatch.setattr(runner.subprocess, "call", lambda cmd, env, **kw: got.update(env) or 0)
    runner._windows(["x"], {"A": "1"}, None, None)
    assert got == {"A": "1", "PYTHONUTF8": "1"}


@pytest.fixture
def odd_home(tmp_path, monkeypatch):
    """A user folder in letters that Windows' old code page doesn't have, and the short names Windows gives folders."""
    monkeypatch.setattr(windows, "WINDOWS", True)
    monkeypatch.setattr(windows, "_in_code_page", lambda text: text.isascii())
    monkeypatch.setattr(windows, "_short_name", lambda p: Path(str(p).replace("Иван Петров", "12A0~1")))
    home = tmp_path / "Иван Петров"
    home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: home)
    p = Paths(home / ".rurbot")
    p.ensure()
    return p


def test_postgres_gets_folder_names_it_can_read(odd_home, tmp_path):
    f = odd_home.home / "state" / "memory.dump"  # not there yet
    assert windows.plain(f) == tmp_path / "12A0~1" / ".rurbot" / "state" / "memory.dump"
    assert windows.plain(tmp_path) == tmp_path  # what it can read stays as it is


def test_the_memory_server_starts_postgres_with_such_names(odd_home, tmp_path):
    from rurbot import state
    from rurbot.memory import server
    env = server.build_env(odd_home, state.load(odd_home.state_file), "", "k")
    short = (tmp_path / "12A0~1").as_posix()
    assert f"data_dir={short}/.rurbot/hindsight/pgdata" in env["HINDSIGHT_API_DATABASE_URL"]
    assert Path(env["PG0_INSTALLATION_DIR"]).as_posix() == f"{short}/.pg0/installation"
    assert (tmp_path / "Иван Петров" / ".pg0" / "installation").is_dir()  # a folder has a short name once it exists


def test_nothing_changes_for_ordinary_names(tmp_path, monkeypatch):
    from rurbot import state
    from rurbot.memory import server
    for here in (True, False):
        monkeypatch.setattr(windows, "WINDOWS", here)
        monkeypatch.setattr(windows, "_in_code_page", lambda text: True)
        p = Paths(tmp_path / "rb")
        p.ensure()
        env = server.build_env(p, state.load(p.state_file), "", "k")
        assert "PG0_INSTALLATION_DIR" not in env and p.hs_pgdata.as_posix() in env["HINDSIGHT_API_DATABASE_URL"]


def test_without_short_names_the_installer_says_so_at_once(odd_home, monkeypatch):
    monkeypatch.setattr(windows, "_short_name", lambda p: p)
    with pytest.raises(RurbotError, match="letters"):
        windows.check_names(odd_home)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' limit of 260 characters for a path")
def test_a_folder_with_very_long_paths_is_deleted_completely(tmp_path):
    from rurbot import files
    deep = "\\\\?\\" + str(tmp_path / "trial")
    for _ in range(4):
        deep += "\\" + "a" * 80
    os.makedirs(deep)
    with open(deep + "\\file.txt", "w") as f:
        f.write("x")
    files.delete_folder(tmp_path / "trial")
    assert not (tmp_path / "trial").exists()
