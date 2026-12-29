# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""The shared core of the rurbot page, /rurbot and the Repair page: a fixed list of actions, checked arguments,
one job at a time, honest job outcomes, and an overview that opens even when parts are broken."""
import json
import os
import subprocess
import sys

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


@pytest.fixture
def running(paths, monkeypatch):
    """Two real background programs, and an app and a memory server that only write down what happens to them."""
    import sys
    from rurbot import desktop, restore
    from rurbot.memory import server
    from rurbot.service import ServiceManager, ServiceSpec
    monkeypatch.setenv("RURBOT_SERVICE_BACKEND", "detached")
    st = state_mod.load(paths.state_file)
    st["model"]["provider"] = "opencode-go"
    state_mod.save(paths.state_file, st)
    paths.run.mkdir(parents=True, exist_ok=True)
    mgr = ServiceManager(paths)
    for name in ("gateway", "voice"):
        mgr.install(ServiceSpec(name=name, command=[sys.executable, "-c", "import time; time.sleep(60)"],
                                log_file=paths.logs / f"{name}.log"))
    (paths.run / "memory.spec").write_text("not started here")
    done = []
    monkeypatch.setattr(desktop, "_running", lambda p: "app closed" not in done)
    monkeypatch.setattr(desktop, "quit_app", lambda p: done.append("app closed") or True)
    monkeypatch.setattr(restore, "_stop_background", lambda p: done.append("Hermes' gateway stopped"))
    monkeypatch.setattr(desktop, "open_first_conversation", lambda p, st: done.append("app opened") or "ready")
    monkeypatch.setattr(desktop, "open_app", lambda p: done.append("app opened without a chat") or "ready")
    monkeypatch.setattr(server, "ensure_running", lambda p, st, **k: done.append(("memory", k.get("restart"))))
    yield done, lambda: [mgr._pid_alive(n) for n in ("gateway", "voice")]
    for name in ("gateway", "voice"):
        mgr.uninstall(name)


def test_restart_closes_the_app_restarts_all_background_programs_and_opens_the_app(paths, running):
    done, pids = running
    before = pids()
    assert panel.restart(paths, state_mod.load(paths.state_file)) == 0
    # the app starts a gateway of its own that outlives it: with one running, neither the always-on service nor
    # the new app would start another, and the old one would go on
    assert done == ["app closed", "Hermes' gateway stopped", ("memory", True), "app opened"]
    assert all(before) and all(pids()) and not set(before) & set(pids())  # new processes, both running


def test_restart_removes_the_app_that_was_open_during_an_update(paths, running):
    from rurbot import desktop
    commit = state_mod.load(paths.state_file)["hermes"].get("commit") or "a" * 40
    st = state_mod.load(paths.state_file)
    st["hermes"]["commit"] = commit
    old, new = desktop.root(paths) / commit[:12], desktop.root(paths) / f"{commit[:12]}-2"
    for i, d in enumerate((old, new)):
        d.mkdir(parents=True)
        desktop.app_binary(d).write_text("")
        (d / ".rurbot-sha256").write_text(str(i))
        os.utime(d / ".rurbot-sha256", (i, i))
    assert panel.restart(paths, st) == 0
    assert new.exists() and not old.exists()


def test_restart_changes_nothing_while_the_app_stays_open(paths, running, monkeypatch):
    from rurbot import desktop
    done, pids = running
    before = pids()
    monkeypatch.setattr(desktop, "quit_app", lambda p: False)
    with pytest.raises(RurbotError, match="still open.*nothing was restarted"):
        panel.restart(paths, state_mod.load(paths.state_file))
    assert done == [] and pids() == before


def test_restart_opens_the_app_again_and_says_what_did_not_start(paths, running, monkeypatch):
    from rurbot.memory import server

    def broken(*a, **k):
        raise RurbotError("no space left")
    monkeypatch.setattr(server, "ensure_running", broken)
    (paths.run / "voice.spec").write_text("/no/such/program")
    done, _ = running
    with pytest.raises(RurbotError, match="voice.*memory.*no space left"):
        panel.restart(paths, state_mod.load(paths.state_file))
    assert done == ["app closed", "Hermes' gateway stopped", "app opened"]


def test_restart_opens_the_app_again_when_the_old_gateway_does_not_stop(paths, running, monkeypatch):
    from rurbot import restore

    def stuck(p):
        raise RurbotError("Hermes' background service didn't stop")
    monkeypatch.setattr(restore, "_stop_background", stuck)
    done, _ = running
    with pytest.raises(RurbotError, match="didn't stop"):
        panel.restart(paths, state_mod.load(paths.state_file))
    assert done == ["app closed", ("memory", True), "app opened"]


def test_restart_says_when_the_app_did_not_open(paths, running, monkeypatch):
    from rurbot import desktop
    monkeypatch.setattr(desktop, "open_first_conversation", lambda p, st: "failed")
    with pytest.raises(RurbotError, match="the app didn't open"):
        panel.restart(paths, state_mod.load(paths.state_file))


@pytest.mark.parametrize("was_open", [True, False])
def test_restart_works_before_an_ai_service_is_chosen(paths, running, monkeypatch, was_open):
    """open_first_conversation would open a second Repair page here."""
    from rurbot import desktop
    done, _ = running
    monkeypatch.setattr(desktop, "_running", lambda p: was_open)
    st = state_mod.load(paths.state_file)
    st["model"]["provider"] = ""
    assert panel.restart(paths, st) == 0
    assert ("memory", True) in done and "app opened" not in done
    assert ("app opened without a chat" in done) is was_open


def test_the_restart_button_runs_the_restart(paths, monkeypatch):
    from rurbot import cli
    called = []
    monkeypatch.setattr(panel, "restart", lambda p, st: called.append(p.home) or 0)
    assert cli.main(panel.command("restart")) == 0 and called == [paths.home]
    with pytest.raises(RurbotError, match="Repair"):
        panel.start(paths, "restart")  # the app would close itself


@pytest.fixture
def updated(paths, monkeypatch):
    """After an update; (what happened, the app is open, the update runs inside the gateway)."""
    from rurbot import desktop, restore
    from rurbot.packs import always_on
    done, now = [], {"open": False, "inside": False}
    monkeypatch.setattr(desktop, "_running", lambda p: now["open"])
    monkeypatch.setattr(restore, "inside_background", lambda p: now["inside"])
    monkeypatch.setattr(restore, "_stop_background", lambda p: done.append("old gateway stopped"))
    monkeypatch.setattr(always_on, "refresh", lambda p, st: done.append("always-on started"))
    paths.run.mkdir(parents=True, exist_ok=True)
    return done, now


def test_after_an_update_the_old_gateway_does_not_go_on(paths, updated):
    done, _ = updated
    st = state_mod.load(paths.state_file)
    panel.after_update(paths, st)
    assert done == ["old gateway stopped"]  # the app starts a new one
    (paths.run / "gateway.spec").write_text("x")  # the always-on pack is set up on this computer
    panel.after_update(paths, st)
    assert done[1:] == ["old gateway stopped", "always-on started"]


@pytest.mark.parametrize("used_by", ["open", "inside"])
def test_an_update_never_stops_the_gateway_somebody_uses(paths, updated, used_by):
    """An update asked for in a chat runs inside the gateway: stopping that would end the update halfway."""
    done, now = updated
    now[used_by] = True
    (paths.run / "gateway.spec").write_text("x")
    panel.after_update(paths, state_mod.load(paths.state_file))
    assert done == []


def test_a_gateway_never_goes_on_over_the_files_of_another_hermes(paths, updated):
    """Hermes 1.0.8 went on over the files of 1.1.2: the open app got no answers any more, and the update's own check hung."""
    done, now = updated
    now["open"] = True
    (paths.run / "gateway.spec").write_text("x")
    panel.after_update(paths, state_mod.load(paths.state_file), replaced=True)
    assert done == ["old gateway stopped", "always-on started"]  # the open app starts a new one


def test_a_gateway_that_does_not_restart_is_no_reason_to_undo_an_update(paths, updated, monkeypatch, capsys):
    from rurbot.packs import always_on

    def broken(p, st):
        raise RurbotError("unit is masked")
    monkeypatch.setattr(always_on, "refresh", broken)
    (paths.run / "gateway.spec").write_text("x")
    panel.after_update(paths, state_mod.load(paths.state_file))
    out = capsys.readouterr()
    assert "unit is masked" in out.out + out.err and "Restart rurbot" in out.out + out.err


RUN_JOB = """
import subprocess, sys
from pathlib import Path
from rurbot import panel, paths


def run(*_a, **_k):
    print("rurbot.selfmanage" in sys.modules)
    sys.exit()


subprocess.run = run
panel.run_job(paths.Paths(Path(sys.argv[1])), ["update", "apply"])
"""


def test_an_update_job_has_loaded_what_it_needs_afterwards(paths):
    """The job is an update when the files change; writing down how it ended must still work."""
    (paths.home / "logs").mkdir(parents=True, exist_ok=True)
    cp = subprocess.run([sys.executable, "-c", RUN_JOB, paths.home], capture_output=True, text=True, input="")
    assert cp.stdout.strip() == "True", cp.stderr
