# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

import shutil
import subprocess
import sys

import pytest

from rurbot import schedule, service
from rurbot.paths import Paths

pytestmark = pytest.mark.skipif(not shutil.which("systemd-analyze"), reason="needs systemd-analyze")


def test_rendered_units_pass_systemd_analyze_verify(tmp_path):
    paths = Paths(tmp_path / "home")
    paths.ensure()
    (paths.secrets / "x.env").write_text("A=1\n")
    mgr = service.ServiceManager(paths, backend="systemd")
    spec = service.ServiceSpec(name="memory", command=[sys.executable, "-c", "pass"], env_file=paths.secrets / "x.env",
                               log_file=paths.logs / "m.log", workdir=paths.home, description="memory server")
    files = {f"{mgr.unit('memory')}.service": service.render_systemd_service(spec)}
    svc, tmr = service.render_systemd_timer(schedule.job_spec(paths))
    files[f"{mgr.unit(schedule.JOB)}.service"] = svc
    files[f"{mgr.unit(schedule.JOB)}.timer"] = tmr
    for name, text in files.items():
        f = tmp_path / name
        f.write_text(text)
        cp = subprocess.run(["systemd-analyze", "--user", "verify", str(f)], capture_output=True, text=True)
        assert cp.returncode == 0 and not cp.stderr.strip(), (name, cp.stderr)
