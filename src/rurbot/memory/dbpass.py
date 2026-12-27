# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""The memory database's own password. Hindsight's embedded Postgres listens on 127.0.0.1 with the same password on
every install, and its accounts may run programs: any program on the computer, the assistant's locked commands
included, could read the memory or leave the lock through it. So each install gets a random one.

It is kept inside the database's folder (only the user can read it), so it always belongs to that database: after a
restore, a rollback or an uninstall that kept the database."""

from __future__ import annotations

import os
import re
import secrets
import subprocess
from pathlib import Path

from .. import windows
from ..paths import Paths
from ..proc import RurbotError

SHARED = "hindsight"  # what every install starts with upstream


def _file(paths: Paths) -> Path:
    return paths.hs_pgdata / "rurbot.pass"


def _write(f: Path, value: str) -> None:
    fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(value + "\n")
        fh.flush()
        os.fsync(fh.fileno())


def _read(f: Path) -> str:
    return f.read_text().strip() if f.exists() else ""


def _from_settings(paths: Paths) -> str:
    from . import server
    m = re.match(r"pg0://hindsight:([0-9a-f]+)@", server.read_env(paths).get("HINDSIGHT_API_DATABASE_URL", ""))
    return m.group(1) if m else ""


def current(paths: Paths) -> str:
    """The password to use now; a new one when there is no database yet."""
    if _read(_file(paths)):
        return _read(_file(paths))
    if (paths.hs_pgdata / "PG_VERSION").exists():
        return _from_settings(paths) or SHARED
    return _from_settings(paths) or secrets.token_hex(24)


def settled(paths: Paths) -> bool:
    return not (paths.hs_pgdata / "PG_VERSION").exists() or bool(_read(_file(paths)))


def remember(paths: Paths) -> None:
    """After a new database was created with the password in the settings."""
    if not settled(paths) and _from_settings(paths):
        _write(_file(paths), _from_settings(paths))


def settle(paths: Paths) -> None:
    """Find the password this database has and replace the shared one. The memory server must be stopped.
    Safe to repeat: the new password is on disk before the database gets it."""
    from ..backup import pg_bin
    from . import server
    new_f = _file(paths).with_suffix(".new")
    tries = dict.fromkeys(p for p in (_read(new_f), _from_settings(paths), SHARED) if p)
    py = str(server.venv_python(paths))
    name = server.pg0_instance(paths)
    # the password goes in through the environment, never a command line other programs can see
    code = (f"import os, pg0\ni = pg0.info({name!r})\n"
            f"i = i if i.running else pg0.Pg0(name={name!r}, username='hindsight', password=os.environ['PGPASSWORD'], "
            f"database='hindsight', data_dir={windows.plain(paths.hs_pgdata).as_posix()!r}).start()\nprint(i.port)")
    why = ""
    try:
        for pw in tries:
            env = {**os.environ, "PGPASSWORD": pw}
            cp = subprocess.run([py, "-c", code], env=env, capture_output=True, text=True, errors="replace", timeout=180)
            port = (cp.stdout.strip().splitlines() or [""])[-1]
            if cp.returncode or not port.isdigit():
                why = cp.stderr[-300:]
                continue
            sql = [pg_bin("psql"), "-q", "-v", "ON_ERROR_STOP=1", "-h", "127.0.0.1", "-p", port, "-U", "hindsight",
                   "-d", "hindsight", "-At"]
            cp = subprocess.run(sql, env=env, input="select 1", capture_output=True, text=True, errors="replace", timeout=60)
            if cp.returncode:
                why = cp.stderr[-300:]
                continue
            if pw == SHARED:
                pw = _read(new_f) or secrets.token_hex(24)
                _write(new_f, pw)
                cp = subprocess.run([*sql, "--single-transaction"], env=env, capture_output=True, text=True, errors="replace", timeout=60,
                                    input=f"alter role hindsight password '{pw}'; alter role postgres password '{pw}';")
                if cp.returncode:
                    raise RurbotError("the memory database didn't accept its new password: " + cp.stderr[-200:])
            _write(_file(paths), pw)
            new_f.unlink(missing_ok=True)
            return
        raise RurbotError(f"the memory database can't be opened with any password rurbot knows ({why.strip()})")
    finally:
        subprocess.run([py, "-c", f"import pg0; pg0.stop({name!r})"], capture_output=True, timeout=120)
