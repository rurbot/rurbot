# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""The nightly maintenance job, registered with the OS scheduler."""

from __future__ import annotations

import sys

from .paths import Paths
from .service import JobSpec, ServiceManager

JOB = "nightly"


def job_spec(paths: Paths) -> JobSpec:
    """Daily at `backup.time` (default 03:30)."""
    from . import state as state_mod
    when = "03:30"
    if paths.state_file.exists():
        when = state_mod.load(paths.state_file).get("backup", {}).get("time") or when
    hour, minute = (int(x) for x in when.split(":"))
    return JobSpec(name=JOB, command=[sys.executable, "-m", "rurbot", "nightly"], hour=hour, minute=minute,
                   log_file=paths.logs / "nightly.log", description="memory export, snapshot, backup")


def install(paths: Paths) -> str:
    return ServiceManager(paths).install_job(job_spec(paths))


def remove(paths: Paths) -> None:
    ServiceManager(paths).remove_job(JOB)


def installed(paths: Paths) -> bool:
    return ServiceManager(paths).job_installed(JOB)
