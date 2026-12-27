# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""The memory database's own password: every interruption must leave it openable."""

import os
import subprocess

import pytest

from rurbot import backup, runner, state as state_mod
from rurbot.memory import dbpass, server
from rurbot.paths import Paths
from rurbot.proc import RurbotError


class FakePg:
    """Stands in for pg0 and psql: a database that knows one password."""
    def __init__(self, password, fail_alter=False, die_after_alter=False):
        self.password, self.fail_alter, self.die_after_alter, self.argv = password, fail_alter, die_after_alter, []

    def __call__(self, args, env=None, input="", **_kw):
        self.argv += args
        if "-c" in args:
            return subprocess.CompletedProcess(args, 0, "5432\n", "")
        if env["PGPASSWORD"] != self.password:
            return subprocess.CompletedProcess(args, 2, "", "password authentication failed")
        if "alter role" in input:
            if self.fail_alter:
                return subprocess.CompletedProcess(args, 3, "", "no")
            self.password = input.split("'")[1]
            if self.die_after_alter:
                self.die_after_alter = False
                raise KeyboardInterrupt
        return subprocess.CompletedProcess(args, 0, "1\n", "")


@pytest.fixture
def home(tmp_path, monkeypatch):
    paths = Paths(tmp_path / ".rurbot")
    paths.hs_pgdata.mkdir(parents=True)
    monkeypatch.setattr(backup, "pg_bin", lambda tool: tool)
    return paths


def _use(monkeypatch, pg):
    monkeypatch.setattr(dbpass.subprocess, "run", pg)
    return pg


def _configure(paths):
    st = state_mod.load(paths.state_file)
    st["memory"]["llm_provider"] = "none"
    server.configure(paths, st)
    return server.read_env(paths)["HINDSIGHT_API_DATABASE_URL"]


def test_a_new_install_gets_a_random_password_that_stays(home, tmp_path):
    url = _configure(home)
    assert url == _configure(home) and "hindsight:hindsight@" not in url
    assert url != _configure(Paths(tmp_path / "other"))
    (home.hs_pgdata / "PG_VERSION").write_text("18")
    dbpass.remember(home)
    assert dbpass.settled(home) and dbpass.current(home) in url
    assert os.name == "nt" or (home.hs_pgdata / "rurbot.pass").stat().st_mode & 0o777 == 0o600


def test_an_older_install_is_changed_without_showing_the_password(home, monkeypatch):
    (home.hs_pgdata / "PG_VERSION").write_text("18")
    pg = _use(monkeypatch, FakePg("hindsight"))
    assert not dbpass.settled(home) and dbpass.current(home) == "hindsight"
    dbpass.settle(home)
    assert dbpass.settled(home) and dbpass.current(home) == pg.password != "hindsight"
    assert not any(pg.password in a for a in pg.argv)
    assert pg.password in _configure(home)


def test_dying_right_after_the_change_loses_nothing(home, monkeypatch):
    (home.hs_pgdata / "PG_VERSION").write_text("18")
    pg = _use(monkeypatch, FakePg("hindsight", die_after_alter=True))
    with pytest.raises(KeyboardInterrupt):
        dbpass.settle(home)
    assert not dbpass.settled(home)
    dbpass.settle(home)
    assert dbpass.current(home) == pg.password != "hindsight"


def test_a_refused_change_keeps_the_old_password_working(home, monkeypatch):
    (home.hs_pgdata / "PG_VERSION").write_text("18")
    pg = _use(monkeypatch, FakePg("hindsight", fail_alter=True))
    with pytest.raises(RurbotError):
        dbpass.settle(home)
    assert pg.password == "hindsight" == dbpass.current(home)


def test_settings_from_a_backup_never_replace_the_databases_own_password(home):
    (home.hs_pgdata / "PG_VERSION").write_text("18")
    dbpass._write(home.hs_pgdata / "rurbot.pass", "aa11")
    runner.write_env_file(home.hs_env, {"HINDSIGHT_API_DATABASE_URL": "pg0://hindsight:bb22@rurbot?data_dir=/x"})
    assert dbpass.current(home) == "aa11" and ":aa11@" in _configure(home)
