# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

import os
import sys
import time
import xml.dom.minidom
from pathlib import Path

import pytest

from rurbot import runner, service
from rurbot.paths import Paths

SPEC = service.ServiceSpec(name="memory", command=["/opt/hs/bin/hindsight-api", "--flag", "a b"],
                           env_file=Path("/home/u/.rurbot/hindsight/hindsight.env"),
                           log_file=Path("/home/u/.rurbot/hindsight/logs/api.log"), description="memory server")
JOB = service.JobSpec(name="nightly", command=["/home/u/.local/bin/rurbot", "nightly"], hour=3, minute=30)


@pytest.mark.linux
def test_systemd_unit_has_no_secrets_and_runs_runner():
    unit = service.render_systemd_service(SPEC)
    assert "rurbot.runner" in unit and "--env-file /home/u/.rurbot/hindsight/hindsight.env" in unit
    assert '"a b"' in unit
    assert "Restart=on-failure" in unit and "WantedBy=default.target" in unit
    svc, tmr = service.render_systemd_timer(JOB)
    assert "OnCalendar=*-*-* 03:30:00" in tmr and "Persistent=true" in tmr
    assert "Type=oneshot" in svc


def test_launchd_and_task_xml_are_well_formed():
    for doc in (service.render_launchd_service(SPEC), service.render_launchd_job(JOB)):
        xml.dom.minidom.parseString(doc.encode())
    assert "<key>Hour</key><integer>3</integer>" in service.render_launchd_job(JOB)
    for doc in (service.render_task_service(SPEC), service.render_task_job(JOB)):
        xml.dom.minidom.parseString(doc.replace('encoding="UTF-16"', 'encoding="UTF-8"').encode())
    assert "LogonTrigger" in service.render_task_service(SPEC)
    assert "T03:30:00" in service.render_task_job(JOB)


def test_env_file_roundtrip_and_perms(tmp_path):
    f = tmp_path / "x.env"
    runner.write_env_file(f, {"A": "1", "KEY": "s3cret value"})
    assert runner.read_env_file(f) == {"A": "1", "KEY": "s3cret value"}
    if os.name != "nt":
        assert oct(f.stat().st_mode)[-3:] == "600"


def test_detached_backend_start_stop(tmp_path):
    p = Paths(tmp_path)
    p.ensure()
    mgr = service.ServiceManager(p, backend="detached")
    marker = tmp_path / "out.txt"
    spec = service.ServiceSpec(name="dummy",
                               command=[sys.executable, "-c",
                                        f"import os,time; open({str(marker)!r},'w').write(os.environ['GREETING']); time.sleep(60)"],
                               env_file=tmp_path / "d.env", log_file=tmp_path / "d.log")
    runner.write_env_file(spec.env_file, {"GREETING": "hello"})
    mgr.install(spec)
    for _ in range(50):
        if marker.exists() and marker.read_text() == "hello":
            break
        time.sleep(0.1)
    assert marker.read_text() == "hello"
    assert mgr.is_running("dummy")
    mgr.uninstall("dummy")
    time.sleep(0.3)
    assert not mgr.is_running("dummy")
