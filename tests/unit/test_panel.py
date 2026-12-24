# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""The shared core of the rurbot page, /rurbot and the Repair page: a fixed list of actions, checked arguments,
one job at a time, honest job outcomes, and an overview that opens even when parts are broken."""
import json

import pytest

from rurbot import panel, state as state_mod
from rurbot.paths import Paths
from rurbot.proc import RurbotError


@pytest.fixture
def paths(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    p = Paths(tmp_path / ".rurbot")
    monkeypatch.setenv("RURBOT_HOME", str(p.home))
    p.hermes_home.mkdir(parents=True)
    state_mod.save(p.state_file, state_mod.load(p.state_file))
    return p


def test_only_listed_actions_with_checked_details():
    assert panel.command("backup") == ["backup", "now"]
    assert panel.command("undo", "20261223-101500-123")[-1] == "20261223-101500-123"
    assert panel.command("restore", "/media/usb/bk")[-1] == "/media/usb/bk"
    for action, arg in [("rm", ""), ("undo", "; rm -rf ~"), ("undo", ""), ("restore", "--key=x"),
                        ("restore", ""), ("backup", "extra")]:
        with pytest.raises(RurbotError):
            panel.command(action, arg)


@pytest.mark.parametrize("action", ["repair", "update-apply", "rollback"])
def test_actions_that_replace_the_app_only_from_repair(paths, action):
    with pytest.raises(RurbotError, match="close the app"):
        panel.start(paths, action)


def test_repair_updates_reach_the_worker_and_refuse_stale_actions(paths, tmp_path, monkeypatch):
    from rurbot import cli, upgrade
    from test_upgrade import _source
    src = _source(tmp_path)
    st = state_mod.load(paths.state_file)
    upgrade.check(paths, st, str(src))
    commit = st["upgrades"]["candidate"]["commit"]
    with pytest.raises(RurbotError, match="changed"):
        panel.start(paths, "update-apply", "b" * 40, where="repair")
    assert cli.main(["panel", "start", "rollback", "--where", "repair"]) != 0
    assert cli.main(["update", "rollback"]) != 0  # plain non-interactive CLI stays closed
    (src / "extra.txt").write_text("moved")
    panel.start(paths, "update-apply", commit, where="repair")
    j = panel.wait_job(paths, 20)
    assert j["state"] == "failed" and "changed since" in j["output"] and not paths.rollback.exists()
    panel.start(paths, "rollback", where="repair")
    j = panel.wait_job(paths, 20)
    assert j["state"] == "failed" and "no rollback points" in j["output"]


def test_restore_needs_a_key(paths):
    with pytest.raises(RurbotError, match="key"):
        panel.start(paths, "restore", "/media/usb/bk", where="repair")


def test_a_job_runs_in_the_background_and_reports_its_outcome(paths, monkeypatch):
    monkeypatch.setitem(panel.ACTIONS, "check", ("Check everything", "app", ["--version"]))
    j = panel.start(paths, "check")
    assert j["state"] == "running" and j["label"] == "Check everything"
    done = panel.wait_job(paths, timeout=60)
    assert done["state"] == "done" and done["code"] == 0 and "rurbot" in done["output"]
    monkeypatch.setitem(panel.ACTIONS, "check", ("Check everything", "app", ["no-such-command"]))
    panel.start(paths, "check")
    assert panel.wait_job(paths, timeout=60)["state"] == "failed"


def test_one_job_at_a_time(paths):
    import subprocess
    import sys
    busy = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        f = paths.home / "state" / "panel-job.json"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps({"action": "backup", "label": "Back up now", "state": "running", "pid": busy.pid,
                                 "started": "2026-12-23T10:00:00+00:00"}))
        with pytest.raises(RurbotError, match="still running"):
            panel.start(paths, "check")
    finally:
        busy.kill()
        busy.wait()


def test_a_job_whose_process_vanished_is_not_left_running(paths):
    f = paths.home / "state" / "panel-job.json"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps({"action": "backup", "label": "Back up now", "state": "running", "pid": 2 ** 22 + 7,
                             "started": "2026-12-23T10:00:00+00:00"}))
    j = panel.job(paths)
    assert j["state"] == "failed" and "without finishing" in j["message"]


def test_overview_still_opens_when_the_health_check_breaks(paths, monkeypatch):
    from rurbot import doctor

    def broken(p, st):
        raise RuntimeError("state.db is gone")
    monkeypatch.setattr(doctor, "checks", broken)
    o = panel.overview(paths, state_mod.load(paths.state_file))
    assert o["checks"][0]["status"] == "fail" and o["checks"][0]["fix"] == "repair"
    assert o["backup"]["on"] is False and o["update"]["available"] is False


def test_failing_checks_point_to_their_fix(paths, monkeypatch):
    from rurbot import doctor
    monkeypatch.setattr(doctor, "checks", lambda p, st: [doctor.Check("memory server", "fail", "not running"),
                                                         doctor.Check("backup", "ok", "fine")])
    o = panel.overview(paths, state_mod.load(paths.state_file))
    assert [(c["name"], c["fix"]) for c in o["checks"]] == [("memory server", "memory-start"), ("backup", None)]
    assert "memory server: not running" in panel.text(paths, state_mod.load(paths.state_file))


def test_chat_command_refuses_unknown_words(paths):
    assert "don't know" in panel.chat_command(paths, "format-disk")


def test_restore_command_reads_its_key_from_stdin_without_a_terminal(paths, monkeypatch):
    from rurbot import cli, restore
    seen = {}
    monkeypatch.setattr(restore, "restore", lambda p, loc, key, snap, partial=False: seen.update(loc=loc, key=key) or
                        {"about": {"created": "x"}, "counts": {}, "aside": "a"})
    monkeypatch.setattr("sys.stdin", __import__("io").StringIO("my key\n"))
    cli.main(["restore", "--from", "/media/usb/bk", "--key-stdin"])
    assert seen == {"loc": "/media/usb/bk", "key": "my key"}


def test_pages_show_plain_details_and_only_working_buttons(paths, monkeypatch):
    from rurbot import doctor
    monkeypatch.setattr(doctor, "checks", lambda p, st: [
        doctor.Check("AI service", "warn", "not chosen yet — run `rurbot setup`"),
        doctor.Check("backup", "warn", "UNPROTECTED: no encrypted backup configured (`rurbot backup init <location>`)")])
    o = panel.overview(paths, state_mod.load(paths.state_file))
    assert [(c["detail"], c["fix"]) for c in o["checks"]] == [
        ("not chosen yet", "setup"), ("UNPROTECTED: no encrypted backup configured", None)]  # no backup to make yet


def test_cli_gives_the_pages_json_and_runs_jobs_through_the_wrapper(paths, monkeypatch, capsys):
    from rurbot import cli
    assert cli.main(["panel", "status", "--json"]) == 0
    o = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert "checks" in o and "backup" in o
    seen = {}
    monkeypatch.setattr(panel, "run_job", lambda p, args: seen.update(args=args) or 0)
    assert cli.main(["panel", "_job", "--", "install", "--non-interactive", "--no-open"]) == 0
    assert seen["args"] == ["install", "--non-interactive", "--no-open"]
    monkeypatch.setattr(panel, "chat_command", lambda p, raw: seen.update(chat=raw) or "ok")
    cli.main(["panel", "chat", "--", "undo", "20261223-101500-123"])
    assert seen["chat"] == "undo 20261223-101500-123"


def test_two_jobs_started_at_the_same_moment(paths, monkeypatch):
    """The app and the chat command can ask together: exactly one job starts, the other hears why."""
    import io
    import os
    import threading
    import time
    real_job, started, outcomes = panel.job, [], []

    def slow_job(p):
        j = real_job(p)
        time.sleep(0.3)  # widens the gap between looking and starting
        return j

    class Proc:
        pid = os.getpid()

        def __init__(self, *a, **k):
            started.append(a)
            self.stdin = io.BytesIO()
    monkeypatch.setattr(panel, "job", slow_job)
    monkeypatch.setattr(panel.subprocess, "Popen", Proc)

    def go(action):
        try:
            panel.start(paths, action)
            outcomes.append("started")
        except Exception as exc:  # noqa: BLE001
            outcomes.append(str(exc))
    threads = [threading.Thread(target=go, args=(a,)) for a in ("check", "backup")]
    for t in threads:
        t.start()
    for t in threads:
        t.join(20)
    assert len(started) == 1 and outcomes.count("started") == 1
    assert any("still running" in o for o in outcomes)
