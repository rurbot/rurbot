# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""A problem report says what is wrong with rurbot and nothing about the person: one text, shown as it is sent."""
import re
import io
import threading
import os
import http.server
import json
import urllib.parse

import pytest

from rurbot import doctor, progress, release, report, state as state_mod
from rurbot.paths import Paths
from rurbot.proc import RurbotError

KEY = "sk-" + "a1B2" * 8


@pytest.fixture
def paths(tmp_path, monkeypatch):
    home = tmp_path / "home" / "mariya"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setattr(report, "_account", lambda: ("mariya", "mariya-laptop"))
    p = Paths(home / ".rurbot")
    p.logs.mkdir(parents=True)
    (p.hermes_home / "logs").mkdir(parents=True)
    st = state_mod.load(p.state_file)
    st["user"]["name"] = "Mariya Petrova"
    st["backup"]["repo"] = "sftp:box.example.net:/private"
    state_mod.save(p.state_file, st)
    monkeypatch.setattr(doctor, "checks", lambda p, s: [
        doctor.Check("tools", "ok", "gitleaks, restic"),
        doctor.Check("backup", "fail", "sftp:box.example.net:/private can't be reached")])
    return p


def build(paths, said=""):
    return report.build(paths, said)


def test_a_report_has_the_version_system_health_and_the_end_of_the_logs(paths):
    from rurbot import __version__
    (paths.logs / "install.log").write_text("\n".join(f"line {n}" for n in range(500)))
    text = build(paths, "The app stays grey")
    assert "The app stays grey" in text and f"rurbot {__version__}" in text
    assert "✗ backup" in text and "✓ tools" in text
    assert "line 499" in text and "line 100\n" not in text


def test_a_slow_installation_shows_how_long_each_step_took(paths):
    def run(day, seconds):
        return [f"{day}T10:0{n}:00Z progress: {name} added {n}00 MB in {seconds + n} s"
                for n, name in enumerate(progress.STEPS)]
    log = [*run("2026-12-30", 10), *run("2027-01-01", 900), "2027-01-01T10:08:00Z progress: my diary added 1 MB in 1 s today"]
    log += ["2027-01-01T10:09:00Z what an installer wrote"] * 8_000  # far more than the end that is read of other logs
    (paths.logs / "install.log").write_text("\n".join(log))
    part = report._section(build(paths), "How long each step of the installation took")
    assert part.splitlines() == run("2027-01-01", 900)  # the newest installation, and nothing that only looks like it


def test_without_an_installation_log_there_are_no_step_times(paths):
    assert "How long each step" not in build(paths)


def test_it_leaves_out_names_places_addresses_and_keys(paths):
    home = paths.home.parent
    (paths.logs / "install.log").write_text("\n".join([
        f"copied {home}/Documents/a.txt", "copied /home/ivan/x", r"copied C:\Users\Ivan Petrov\x",
        r'{"at": "C:\\Users\\ivan\\y"}', "hello Mariya Petrova", "host mariya-laptop, account mariya",
        "mail someone@example.org", "router 192.168.1.7, server 127.0.0.1:18888", f"key {KEY}",
        "from sftp:box.example.net:/private"]))
    text = build(paths)
    for private in ("mariya", "Mariya", "Petrov", "ivan", "Ivan", "example.org", "192.168.1.7", KEY, "box.example.net"):
        assert private not in text, private
    assert "~/Documents/a.txt" in text and "127.0.0.1:18888" in text


def test_addresses_go_and_times_stay(paths):
    st = state_mod.load(paths.state_file)
    kept = "at 10:00:01: started, 12:30, ::1, version 2.56.1, 127.0.0.1"
    assert report.clean(kept, st) == kept
    for address in ("fe80::1c2d:3e4f", "2001:db8:1:2:3:4:5:6", "a4:5e:60:c1:22:0b", "10.1.2.3"):
        assert report.clean(f"from {address} now", st) == "from [address] now"


def test_an_account_named_like_the_program_does_not_garble_the_report(paths, monkeypatch):
    monkeypatch.setattr(report, "_account", lambda: ("rurbot", "PC"))
    # the inbox knows a report by this line
    assert re.match(r"rurbot problem report, \d{4}-\d\d-\d\d \d\d:\d\d UTC\n", build(paths))


def test_conversations_and_sign_in_codes_stay_out(paths):
    logs = paths.hermes_home / "logs"
    (logs / "agent.log").write_text("INFO conversation turn: msg='my divorce'\n")
    (logs / "errors.log").write_text(
        "2026-12-27 10:00:00,000 WARNING [s1] agent.tool_executor: Tool terminal failed: cat divorce.txt\n"
        "2026-12-27 10:00:01,000 WARNING approval.gate: approval: rm divorce.txt\n"
        "Traceback (most recent call last):\n"
        '  File "/x/agent/tool.py", line 12, in run\n'
        "    open(name)\n"
        "FileNotFoundError: divorce.txt\n"
        "2026-12-27 10:00:02,000 ERROR gateway.run: No adapter could start\n")
    (paths.logs / "self.log").write_text("call the user Divorced Dan\n")
    (paths.logs / "setup.log").write_text("[signin] code ABCD-1234\nsetup failed: HTTP 401\n")
    text = build(paths)
    assert "divorce" not in text.lower() and "ABCD-1234" not in text
    assert "agent.tool_executor" in text and "FileNotFoundError" in text and "tool.py" in text
    assert "No adapter could start" in text and "HTTP 401" in text


def test_the_last_failed_action_is_in_it_and_a_successful_one_only_by_name(paths):
    job = paths.home / "state" / "panel-job.json"
    job.parent.mkdir(exist_ok=True)
    (paths.logs / "panel-job.log").write_text("no space left on device\n")
    job.write_text(json.dumps({"action": "repair", "label": "Repair the installation", "state": "failed"}))
    assert "Repair the installation: failed" in build(paths) and "no space left" in build(paths)
    job.write_text(json.dumps({"action": "repair", "label": "Repair the installation", "state": "done"}))
    assert "Repair the installation: done" in build(paths) and "no space left" not in build(paths)


def test_it_is_made_even_when_parts_of_rurbot_are_broken(paths, monkeypatch):
    def broken(*a):
        raise OSError("bundle.toml is damaged")
    monkeypatch.setattr(doctor, "checks", broken)
    (paths.logs / "install.log").write_bytes(b"\xff\xfe broken letters")
    assert "bundle.toml is damaged" in build(paths, "x")
    paths.state_file.write_text("this is [ not a settings file")
    assert "== System" in build(paths)


def test_a_report_never_grows_beyond_what_the_inbox_takes(paths):
    (paths.logs / "install.log").write_text("x" * 300_000)
    assert len(build(paths, "y" * 100_000)) <= report.MAX


def test_saving_puts_a_readable_file_in_the_home_folder(paths):
    f = report.save("the report")
    assert f.parent == paths.home.parent and f.name.startswith("rurbot-report-") and f.suffix == ".txt"
    assert f.read_text(encoding="utf-8") == "the report"
    assert report.save("another") != f and f.read_text(encoding="utf-8") == "the report"  # never replaces one


def test_the_github_link_fills_the_form_and_stays_short(paths):
    url = report.github_url("ж" * 9000, build(paths))
    q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
    assert url.startswith(f"https://github.com/{release.REPOSITORY}/issues/new?") and len(url) <= 7000
    assert q["template"] == ["bug.yml"] and q["what"][0].startswith("жжж") and "✗ backup" in q["doctor"][0]
    assert q["system"][0]


class Answer(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


CODE = "rurbot-tester-" + "abcdefghijkl234567abcdef"


@pytest.fixture
def inbox(monkeypatch):
    """What was sent to a made-up inbox, and what it answers: bytes, an error to raise, or (status, bytes)."""
    import urllib.error
    box = type("Inbox", (), {"sent": [], "answer": b'{"id": "R-1042"}'})()

    def reply(r, timeout):
        box.sent.append(r)
        if isinstance(box.answer, Exception):
            raise box.answer
        if isinstance(box.answer, tuple):
            raise urllib.error.HTTPError(r.full_url, box.answer[0], "x", {}, io.BytesIO(box.answer[1]))
        return Answer(box.answer)
    monkeypatch.setattr(release, "REPORTS", "https://reports.example/")
    monkeypatch.setattr(report, "_open", reply)
    return box


def test_an_invited_tester_enters_the_code_once(paths, inbox):
    assert report.tester_code(paths) == ""
    assert report.send(paths, f"my key is {KEY}, my code is {CODE}", f" {CODE}\n") == "R-1042"
    assert inbox.sent[0].get_header("X-rurbot-tester") == CODE and inbox.sent[0].full_url == "https://reports.example/"
    text = json.loads(inbox.sent[0].data)["text"]
    assert KEY not in text and CODE not in text  # the code goes beside the report, never in it
    assert report.tester_code(paths) == CODE
    if os.name != "nt":
        assert (paths.secrets / "tester-code").stat().st_mode & 0o777 == 0o600
    assert report.send(paths, "again") == "R-1042" and inbox.sent[1].get_header("X-rurbot-tester") == CODE


@pytest.mark.parametrize("code", ["", "hello", CODE + "x", CODE.upper()])
def test_without_a_tester_code_nothing_is_sent(paths, inbox, code):
    with pytest.raises(RurbotError, match="invited testers|tester code"):
        report.send(paths, "text", code)
    assert inbox.sent == [] and report.tester_code(paths) == ""


def test_a_code_that_was_cancelled_is_forgotten_and_one_mistake_is_not_kept(paths, inbox):
    report.send(paths, "text", CODE)
    inbox.answer = (403, b"<html>the hosting company's own refusal</html>")
    with pytest.raises(RurbotError):
        report.send(paths, "text")
    assert report.tester_code(paths) == CODE
    inbox.answer = (403, b'{"error": "This tester code isn\'t valid.", "tester": false}')
    with pytest.raises(RurbotError, match="This tester code isn't valid.*Save it as a file"):
        report.send(paths, "text")
    assert report.tester_code(paths) == ""
    with pytest.raises(RurbotError):
        report.send(paths, "text", CODE)
    assert report.tester_code(paths) == ""


@pytest.mark.parametrize("answer", [b"<html>parked</html>", b'{"id": "<b>"}', b"[]", OSError("no network")])
def test_when_sending_fails_it_says_so_and_nothing_is_claimed(paths, inbox, answer):
    inbox.answer = answer
    with pytest.raises(RurbotError, match="Save it as a file"):
        report.send(paths, "text", CODE)


def test_the_code_is_never_passed_on_to_another_address(paths, monkeypatch):
    seen = []

    class Moved(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):  # noqa: N802
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(302)
            self.send_header("Location", "/elsewhere")
            self.end_headers()

        def do_GET(self):  # noqa: N802
            seen.append(self.headers.get("X-Rurbot-Tester"))
            self.send_response(200)
            self.end_headers()
    srv = http.server.HTTPServer(("127.0.0.1", 0), Moved)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setattr(release, "REPORTS", f"http://127.0.0.1:{srv.server_address[1]}/")
    with pytest.raises(RurbotError):
        report.send(paths, "text", CODE)
    srv.shutdown()
    assert seen == [] and report.tester_code(paths) == ""


def test_without_an_inbox_nothing_is_sent(paths, inbox, monkeypatch):
    monkeypatch.setattr(release, "REPORTS", "")
    with pytest.raises(RurbotError):
        report.send(paths, "text", CODE)
    assert inbox.sent == []


def test_the_command_saves_a_report_and_says_where(paths, monkeypatch, capsys):
    from rurbot import cli
    monkeypatch.setenv("RURBOT_HOME", str(paths.home))
    monkeypatch.setattr("sys.stdin", io.StringIO(""))  # no terminal: nothing is asked, nothing is sent
    monkeypatch.setattr(report, "send", lambda *a: pytest.fail("sent"))
    assert cli.main(["report"]) == 0
    f = next(paths.home.parent.glob("rurbot-report-*.txt"))
    assert str(f) in capsys.readouterr().out and "✗ backup" in f.read_text(encoding="utf-8")


@pytest.mark.parametrize(("tester", "answers", "sent"), [(True, ["it froze", "y"], True), (True, ["it froze", "n"], False),
                                                         (True, ["it froze", ""], False), (False, ["it froze"], False)])
def test_the_command_offers_sending_to_invited_testers_only(paths, monkeypatch, capsys, tester, answers, sent):
    from rurbot import cli
    monkeypatch.setenv("RURBOT_HOME", str(paths.home))
    monkeypatch.setattr(release, "REPORTS", "https://reports.example/")
    monkeypatch.setattr(cli, "_terminal", lambda: True)
    monkeypatch.setattr(release, "EMAIL", "bugs@example.org")
    monkeypatch.setattr(report, "tester_code", lambda p: CODE if tester else "")
    left = list(answers)
    monkeypatch.setattr("builtins.input", lambda *a: left.pop(0))
    went = []
    monkeypatch.setattr(report, "send", lambda p, text: went.append(text) or "R-9")
    assert cli.main(["report"]) == 0
    out = capsys.readouterr().out
    assert ("R-9" in out) is sent and len(went) == sent and left == []
    assert ("isn't public yet" in out) is not tester  # everybody else is told why there is no question about sending
    assert sent or ("bugs@example.org" in out and "github.com" in out)  # and what they can do instead
    assert not sent or "it froze" in went[0]


@pytest.mark.parametrize("terminal", [True, False])
def test_a_command_that_fails_says_how_to_report_it(paths, monkeypatch, capsys, terminal):
    from rurbot import cli
    monkeypatch.setenv("RURBOT_HOME", str(paths.home))
    monkeypatch.setattr(cli, "_terminal", lambda: terminal)
    monkeypatch.setattr(cli, "cmd_doctor", lambda a: (_ for _ in ()).throw(RurbotError("broken")))
    assert cli.main(["doctor"]) == 1
    assert ("rurbot report" in capsys.readouterr().err) is terminal


def test_a_refusal_is_passed_on_in_the_inbox_own_words(paths, inbox):
    inbox.answer = (429, b'{"error": "Too many reports today."}')
    with pytest.raises(RurbotError, match="Too many reports today.*Save it as a file"):
        report.send(paths, "text", CODE)


def test_texts_given_to_commands_and_names_of_memory_pages_stay_out(paths):
    (paths.logs / "install.log").write_text(
        "2026-12-28T10:00:00Z $ git ls-files -z\n"
        "2026-12-28T10:00:00Z wiki/people/divorce.md\nwiki/divorce-lawyer.md\n"
        "2026-12-28T10:00:01Z $ /usr/bin/git commit -q -m divorce plans --only\n"
        "2026-12-28T10:00:01Z $ git -C /x commit -m divorce plans\n"
        "2026-12-28T10:00:01Z $ /x/python -I -S /x/hermes-plugin/lock.py --ro / -- git status -m divorce\n"
        "2026-12-28T10:00:01Z ?? wiki/people/divorce.md\n"
        "2026-12-28T10:00:02Z $ /x/hermes -z Tell me about\nthe divorce\n"
        "2026-12-28T10:00:03Z $ /x/python -m playwright install chromium\n"
        "2026-12-28T10:00:04Z Downloading\nE: no space left on device\n"
        "2026-12-28T10:00:05Z → checking the memory folder\n"
        "2026-12-28T10:00:06Z $ psql -c x\n2026-12-28T10:00:06Z divorce\n2026-12-28T10:00:07Z WARN the browser is missing\n")
    text = build(paths)
    assert "divorce" not in text
    for needed in ("$ git ls-files", "/x/hermes -z", "playwright install chromium", "no space left on device",
                   "→ checking the memory folder", "WARN the browser is missing"):
        assert needed in text, needed


def test_a_long_log_that_starts_in_the_middle_of_an_answer_gives_nothing_away(paths):
    (paths.logs / "install.log").write_text("2026-12-28T10:00:00Z $ git ls-files\n" + "wiki/divorce.md\n" * 20_000
                                            + "2026-12-28T10:00:05Z → done\n")
    text = build(paths)
    assert "divorce" not in text and "→ done" in text


def test_the_kind_of_screen_is_named_only_on_linux(paths, monkeypatch):
    from rurbot import platform_info
    monkeypatch.setenv("XDG_SESSION_TYPE", "wayland")
    monkeypatch.setattr(platform_info, "system", lambda: "linux")
    assert "screen: wayland" in build(paths)
    monkeypatch.setattr(platform_info, "system", lambda: "windows")
    assert "screen:" not in build(paths)


def test_the_inbox_is_reached_without_a_redirect():
    assert release.REPORTS.startswith("https://") and release.REPORTS.endswith("/")  # a redirect is refused, for the code's sake
