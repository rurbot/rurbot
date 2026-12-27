# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Filesystem layout under RURBOT_HOME (default ~/.rurbot, same on every OS)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def rurbot_home() -> Path:
    return Path(os.environ.get("RURBOT_HOME") or (Path.home() / ".rurbot")).expanduser()


@dataclass(frozen=True)
class Paths:
    home: Path

    @classmethod
    def default(cls) -> "Paths":
        return cls(rurbot_home())

    # top level
    @property
    def state_file(self) -> Path: return self.home / "rurbot.toml"
    @property
    def logs(self) -> Path: return self.home / "logs"
    @property
    def run(self) -> Path: return self.home / "run"
    @property
    def secrets(self) -> Path: return self.home / "secrets"
    @property
    def bin(self) -> Path: return self.home / "bin"
    @property
    def snapshots(self) -> Path: return self.home / "snapshots"
    @property
    def packs(self) -> Path: return self.home / "packs"
    @property
    def rollback(self) -> Path: return self.home / "state" / "rollback"

    # hermes
    @property
    def hermes_home(self) -> Path: return self.home / "hermes"
    @property
    def hermes_agent(self) -> Path: return self.hermes_home / "hermes-agent"
    @property
    def hermes_bin(self) -> Path:
        # Hermes' own launcher inside its checkout (the ~/.local/bin shim only execs this)
        d = self.hermes_agent / ".hermes" / "bin"
        if os.name == "nt":  # a .exe, or a .cmd when Hermes couldn't make one
            return d / ("hermes.cmd" if (d / "hermes.cmd").exists() and not (d / "hermes.exe").exists() else "hermes.exe")
        return d / "hermes"

    # hindsight
    @property
    def hindsight(self) -> Path: return self.home / "hindsight"
    @property
    def hs_venv(self) -> Path: return self.hindsight / "venv"
    @property
    def hs_env(self) -> Path: return self.hindsight / "hindsight.env"
    @property
    def hs_pgdata(self) -> Path: return self.hindsight / "pgdata"
    @property
    def hs_api_bin(self) -> Path:
        if os.name == "nt":
            return self.hs_venv / "Scripts" / "hindsight-api.exe"
        return self.hs_venv / "bin" / "hindsight-api"

    # data repo (canonical memory)
    @property
    def data(self) -> Path: return self.home / "data"
    @property
    def wiki(self) -> Path: return self.data / "wiki"
    @property
    def log(self) -> Path: return self.data / "log"
    @property
    def facts(self) -> Path: return self.data / "facts"
    @property
    def pages(self) -> Path: return self.data / "pages"
    @property
    def profile(self) -> Path: return self.data / "profile"
    @property
    def skills(self) -> Path: return self.data / "skills"
    @property
    def proposals(self) -> Path: return self.data / "proposals"
    @property
    def reviews(self) -> Path: return self.data / "reviews"
    @property
    def metrics(self) -> Path: return self.data / "metrics"

    def tool(self, name: str) -> Path:
        return self.bin / (f"{name}.exe" if os.name == "nt" else name)

    def ensure(self) -> None:
        for d in (self.home, self.logs, self.run, self.bin, self.snapshots, self.packs,
                  self.rollback, self.hermes_home, self.hindsight, self.hs_pgdata,
                  self.hindsight / "logs"):
            d.mkdir(parents=True, exist_ok=True)
        self.secrets.mkdir(parents=True, exist_ok=True)
        if os.name != "nt":
            os.chmod(self.secrets, 0o700)
            os.chmod(self.home, 0o700)
