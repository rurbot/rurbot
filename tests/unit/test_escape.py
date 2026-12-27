# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""rurbot's own code works outside the lock, in folders the assistant writes. Nothing the assistant leaves there
may lead it to other files or make it run something."""

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

if sys.platform != "linux":
    pytest.skip("the lock is a part of Linux", allow_module_level=True)

from rurbot import access, datarepo, projects, selfmanage, skills, state as state_mod
from rurbot.memory import wiki
from rurbot.packs import coding
from rurbot.paths import Paths
from rurbot.proc import RurbotError


def _lock():
    spec = importlib.util.spec_from_file_location("rurbot_lock_e", access.box().LOCK)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


needs_lock = pytest.mark.skipif(_lock().abi() < _lock().MIN_ABI, reason="this kernel has no Landlock 3")


@pytest.fixture
def home(tmp_path, monkeypatch):
    user = tmp_path / "user"
    user.mkdir()
    monkeypatch.setenv("HOME", str(user))
    monkeypatch.setenv("RURBOT_HOME", str(user / ".rurbot"))
    monkeypatch.delenv("HERMES_HOME", raising=False)
    paths = Paths.default()
    paths.ensure()
    state_mod.save(paths.state_file, state_mod.load(paths.state_file))
    return paths


@pytest.fixture
def data(home):
    datarepo.init(home, "Ann")
    return home


def locked(home, command):
    return subprocess.run([*access.box().prefix(home.home), "sh", "-c", command], capture_output=True, text=True,
                          timeout=30)


@needs_lock
@pytest.mark.parametrize("make", [
    "ln -s {secret} {wiki}/me/notes.md",
    "ln -sf {secret} {wiki}/me/rules.md",
    "mkfifo {wiki}/me/pipe.md",
    "cd $HOME && ln -s {secret} l && mv l {wiki}/me/moved.md",
    "cd $HOME && mkdir d && ln -s {secret} d/l.md && mv d {wiki}/me/folder",
    "rm -rf {proposals}/skills; ln -s {outside} {proposals}/skills",
])
def test_locked_commands_cannot_put_links_where_rurbot_works(data, tmp_path, make):
    secret = tmp_path / "id_key"
    secret.write_text("SECRET")
    locked(data, make.format(secret=secret, wiki=data.wiki, proposals=data.proposals, outside=tmp_path))
    odd = [f for top in (data.wiki, data.proposals) for f in top.rglob("*") if f.is_symlink() or f.is_fifo()]
    assert odd == []


@needs_lock
def test_ordinary_work_in_the_wiki_still_works(data):
    cp = locked(data, f"cd {data.wiki} && mkdir -p x && echo a > x/a.md && mv x/a.md x/b.md && mv x/b.md me/c.md && "
                      "echo n > $HOME/n.md && mv $HOME/n.md me/n.md && sed -i s/a/z/ me/c.md && rm -r x && cat me/c.md")
    assert (cp.returncode, cp.stdout) == (0, "z\n"), cp.stderr


@needs_lock
def test_the_users_terminals_are_out_of_reach(data):
    master, slave = os.openpty()
    cp = locked(data, f"echo 'sudo password:' > {os.ttyname(slave)}")
    os.close(master), os.close(slave)
    assert cp.returncode != 0


def _nested(home, marker):
    d = home.wiki / "projects" / "notes"
    d.mkdir()
    hook = home.wiki / "projects" / "hook.sh"
    hook.write_text(f"#!/bin/sh\nid > {marker}\n")
    hook.chmod(0o755)
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull}
    for args in (["init", "-q"], ["-c", "user.name=a", "-c", "user.email=a@b", "commit", "-q", "--allow-empty", "-m", "a"],
                 ["config", "core.fsmonitor", str(hook)]):
        subprocess.run(["git", "-C", str(d), *args], check=True, env=env)
    (d / "a.md").write_text("x")


def test_a_repository_inside_the_wiki_is_named_and_never_run(data, tmp_path):
    marker = tmp_path / "ESCAPED"
    _nested(data, marker)
    for _ in range(2):
        with pytest.raises(RurbotError, match="git repository of its own"):
            datarepo.commit_all(data, "nightly")
    assert not marker.exists()


@needs_lock
def test_even_a_repository_put_there_during_a_commit_cannot_leave_the_folder(data, tmp_path, monkeypatch):
    marker = tmp_path / "ESCAPED"
    monkeypatch.setattr(datarepo, "_no_nested", lambda p: None)
    _nested(data, marker)
    for _ in range(2):
        datarepo.commit_all(data, "nightly")
        (data.wiki / "projects/notes/a.md").write_text("y")
    assert not marker.exists()


def test_rurbot_follows_no_links_out_of_the_wiki(data, tmp_path, monkeypatch):
    """Without the lock, or with links made some other way."""
    out = tmp_path / "private.md"
    out.write_text("---\ntype: Project\nid: p-00000000\ntitle: SECRET\n---\nSECRET")
    (data.wiki / "concepts" / "d.md").symlink_to(out)
    (data.wiki / "projects" / "p.md").symlink_to(out)
    assert "concepts/d.md" not in wiki.pages(data) and projects.all_projects(data) == []
    for page, change in (("rules.md", lambda: selfmanage._rules_add(data, "x")),
                         ("identity.md", lambda: datarepo.update_identity(data, "Bob", []))):
        f = data.wiki / "me" / page
        f.unlink(missing_ok=True)
        f.symlink_to(out)
        with pytest.raises(RurbotError, match="link to somewhere else"):
            change()
    p = data.proposals / "skills" / "x"
    p.mkdir(parents=True)
    (p / "PROPOSAL.md").symlink_to(out)
    assert "SECRET" not in skills.list_proposals(data) and "type: Project" not in skills.list_proposals(data)
    (p / "PROPOSAL.md").unlink()
    p.rmdir()
    for f in (data.proposals / "skills").iterdir():
        f.unlink()
    (data.proposals / "skills").rmdir()
    (tmp_path / "Documents").mkdir()
    (data.proposals / "skills").symlink_to(tmp_path)
    with pytest.raises(RurbotError):
        skills.reject(data, "Documents")
    assert (tmp_path / "Documents").is_dir()


def test_the_prompt_section_follows_no_links(data, tmp_path, monkeypatch):
    f = access.box().LOCK.with_name("__init__.py")
    spec = importlib.util.spec_from_file_location("rurbot_guard_e", f, submodule_search_locations=[str(f.parent)])
    plug = importlib.util.module_from_spec(spec)
    import sys
    monkeypatch.setitem(sys.modules, "rurbot_guard_e", plug)
    spec.loader.exec_module(plug)
    monkeypatch.setattr(plug, "_rurbot_home", lambda: data.home)
    (tmp_path / "key").write_text("SECRET-KEY-BODY")
    (data.wiki / "me" / "notes.md").symlink_to(tmp_path / "key")
    text = plug.canon_section()
    assert "SECRET-KEY-BODY" not in text and "not followed" in text


def test_the_coding_helper_gets_a_new_settings_folder_each_time(home, monkeypatch):
    b = coding._opencode_bin(home)
    b.parent.mkdir(parents=True)
    b.write_text("#!/bin/sh\necho \"HOME=$HOME\"; ls -A \"$HOME\"; touch \"$HOME/planted\"\n")
    b.chmod(0o755)
    st = state_mod.load(home.state_file)
    st["model"].update(provider="ollama", model="m")
    st["packs"]["installed"] = ["coding"]
    work = access.workspace(st)
    work.mkdir(parents=True, exist_ok=True)
    (home.home / "bin").mkdir(exist_ok=True)
    seen = [coding.work(home, st, str(work), "t").stdout for _ in range(2)]
    assert seen[0] != seen[1] and "planted" not in seen[1] and str(home.packs) in seen[1]
    assert not list(coding.root(home).glob("run-*"))


@needs_lock
def test_git_starts_without_pythons_own_files(data):
    """On a new install Python lives in the user's folder, which git's lock doesn't open."""
    base, env = access.box().git(data.home)
    program = base[base.index("--") + 1]
    assert os.path.isabs(program) and not any(a.startswith(str(Path(p))) for a in base[:base.index("--")]
                                              for p in (os.path.expanduser("~/.local"),) if a != base[0])
    assert subprocess.run([*base, "status"], env={**os.environ, **env}, capture_output=True).returncode == 0
