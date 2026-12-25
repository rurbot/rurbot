# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""rurbot Repair's server: the opening link works once, other hosts and other pages are refused, changes need
the page's own token and origin, and keys never reach a command line."""
import http.client
import json
import threading
from pathlib import Path
from http.server import ThreadingHTTPServer

import pytest

from rurbot import panel, repair, state as state_mod
from rurbot.paths import Paths


@pytest.fixture
def srv(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    p = Paths(tmp_path / ".rurbot")
    monkeypatch.setenv("RURBOT_HOME", str(p.home))
    p.hermes_home.mkdir(parents=True)
    state_mod.save(p.state_file, state_mod.load(p.state_file))
    s = repair.Session(p)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), repair.make_handler(s))
    s.port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield s
    httpd.shutdown()


def req(s, method, path, headers=None, body=None, host=None):
    c = http.client.HTTPConnection("127.0.0.1", s.port, timeout=10)
    h = {"Host": host or f"127.0.0.1:{s.port}", **(headers or {})}
    c.request(method, path, body=json.dumps(body) if body is not None else None, headers=h)
    r = c.getresponse()
    return r.status, dict(r.getheaders()), r.read()


def login(s):
    code = s.link_code
    status, h, _ = req(s, "GET", f"/?c={code}")
    assert status == 303
    return h["Set-Cookie"].split(";")[0]


def test_link_works_once_and_gives_a_private_cookie(srv):
    code = srv.link_code
    status, h, _ = req(srv, "GET", f"/?c={code}")
    assert status == 303 and "HttpOnly" in h["Set-Cookie"] and "SameSite=Strict" in h["Set-Cookie"]
    assert req(srv, "GET", f"/?c={code}")[0] == 403  # the same link again
    cookie = h["Set-Cookie"].split(";")[0]
    status, h, body = req(srv, "GET", "/", {"Cookie": cookie})
    assert status == 200 and srv.csrf.encode() in body and "frame-ancestors 'none'" in h["Content-Security-Policy"]


def test_without_the_cookie_nothing_is_shown(srv):
    assert req(srv, "GET", "/")[0] == 403
    assert req(srv, "GET", "/api/overview")[0] == 403
    assert req(srv, "GET", "/?c=guess")[0] == 403


def test_other_host_names_are_refused(srv):
    cookie = login(srv)
    assert req(srv, "GET", "/api/job", {"Cookie": cookie}, host="evil.example:80")[0] == 403


def test_changes_need_origin_and_token(srv, monkeypatch):
    cookie = login(srv)
    started = []
    monkeypatch.setattr(panel, "start", lambda *a: started.append(a) or {"action": a[1], "state": "running"})
    origin = f"http://127.0.0.1:{srv.port}"
    body = {"action": "restore", "arg": "/media/usb/bk", "key": "s3cret key"}
    for headers in ({"Cookie": cookie, "X-Rurbot-Token": srv.csrf},                       # no origin
                    {"Cookie": cookie, "Origin": "http://evil.example", "X-Rurbot-Token": srv.csrf},
                    {"Cookie": cookie, "Origin": origin, "X-Rurbot-Token": "wrong"},
                    {"Origin": origin, "X-Rurbot-Token": srv.csrf}):                       # no cookie
        assert req(srv, "POST", "/api/start", headers, body)[0] == 403
    assert started == []
    status, _, out = req(srv, "POST", "/api/start", {"Cookie": cookie, "Origin": origin, "X-Rurbot-Token": srv.csrf},
                         body)
    assert status == 200 and json.loads(out)["state"] == "running"
    paths, action, arg, where, key, extra = started[0]
    assert (action, arg, where, key, extra) == ("restore", "/media/usb/bk", "repair", "s3cret key", None)


def test_overview_offers_services_and_marks_memory_limits(srv):
    cookie = login(srv)
    status, _, out = req(srv, "GET", "/api/overview", {"Cookie": cookie})
    o = json.loads(out)
    assert status == 200 and o["checks"] and "app_open" in o
    assert "opencode-go" in [x["id"] for x in o["services"]]  # the page offers every service for memory too
    assert "memory_allowed" not in (Path(repair.__file__).parent / "data/repair.html").read_text()


def test_setup_action_checks_every_value():
    assert panel.command("setup", "anthropic", {"model": "claude-x", "memory": "none"})[-6:] == \
        ["--provider", "anthropic", "--model", "claude-x", "--memory-provider", "none"]
    for arg, extra in [("nope", None), ("anthropic; rm", None), ("anthropic", {"model": "--yolo"}),
                       ("anthropic", {"memory": "evil"}), ("anthropic", {"model": "a b"})]:
        with pytest.raises(Exception):
            panel.command("setup", arg, extra)


def test_repair_forwards_secondary_model_and_keeps_keys_off_argv(srv, monkeypatch):
    cookie = login(srv)
    started = []
    monkeypatch.setattr(panel, "start", lambda *a: started.append(a) or {"action": a[1]})
    status, _, _ = req(srv, "POST", "/api/start", {"Cookie": cookie, "Origin": f"http://127.0.0.1:{srv.port}",
                       "X-Rurbot-Token": srv.csrf}, {"action": "setup", "arg": "opencode-go", "key": "chat-fixture",
                       "memory_key": "memory-fixture", "extra": {"memory": "deepseek", "memory_model": "test-model"}})
    assert status == 200
    _, action, provider, _, keys, extra = started[0]
    assert keys.splitlines() == ["chat-fixture", "memory-fixture"]
    args = panel.command(action, provider, extra)
    assert args[args.index("--memory-model") + 1] == "test-model" and not any("fixture" in a for a in args)
    with pytest.raises(Exception):
        panel.command(action, provider, {"memory": "ollama", "memory_model": "--bad"})


def test_close_stops_the_session(srv):
    cookie = login(srv)
    req(srv, "POST", "/api/close", {"Cookie": cookie, "Origin": f"http://127.0.0.1:{srv.port}",
                                    "X-Rurbot-Token": srv.csrf}, {})
    assert srv.stop.is_set()


@pytest.mark.parametrize("terminal", [False, True])
def test_the_opening_link_never_goes_into_a_log(tmp_path, monkeypatch, capsys, terminal):
    """Started from the menu or the app, Repair's output is a log file: the link is only in a private file, gone
    when Repair closes. In a terminal it is shown, as before."""
    import re
    import sys
    import time
    monkeypatch.setenv("HOME", str(tmp_path))
    p = Paths(tmp_path / ".rurbot")
    monkeypatch.setenv("RURBOT_HOME", str(p.home))
    made = []

    class Quick(repair.Session):
        def __init__(self, paths):
            super().__init__(paths)
            made.append(self)
    monkeypatch.setattr(repair, "Session", Quick)
    if terminal:
        monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    t = threading.Thread(target=repair.serve, args=(p,), kwargs={"open_browser": False, "section": "ai"}, daemon=True)
    t.start()
    f = repair.link_file(p)
    end = time.monotonic() + 10
    while not f.exists() and time.monotonic() < end:
        time.sleep(0.02)
    link = f.read_text().strip()
    assert re.fullmatch(r"http://127\.0\.0\.1:\d+/\?c=\S+&s=ai", link) and f.stat().st_mode & 0o777 == 0o600
    made[0].stop.set()
    t.join(15)
    out = capsys.readouterr()
    assert not t.is_alive() and not f.exists()
    assert (made[0].port and (link in out.out)) is terminal
    if not terminal:
        assert "?c=" not in out.out + out.err and str(f) in out.out
    assert not any("?c=" in x.read_text(errors="ignore") for x in p.home.rglob("*") if x.is_file())


def test_a_missing_browser_does_not_put_the_link_in_a_log(tmp_path):
    """The desktop's opener prints the address it couldn't open; Repair's output is a log file."""
    import subprocess
    import sys
    opener = tmp_path / "opener"
    opener.write_text('#!/bin/sh\necho "no way to open $1"; echo "no way to open $1" >&2; exit 3\n')
    opener.chmod(0o755)
    code = ("from rurbot import repair\nprint('before', flush=True)\n"
            "repair._open_browser('http://127.0.0.1:1/?c=SECRET')\nprint('after', flush=True)")
    import os
    cp = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=30,
                        env={**os.environ, "BROWSER": str(opener)})
    assert cp.stdout.split() == ["before", "after"] and "SECRET" not in cp.stdout + cp.stderr


@pytest.mark.parametrize("quits", [True, False])
def test_an_open_app_is_restarted_not_only_shown(srv, monkeypatch, quits):
    """"Open the app" only brought the open one to the front, so after an update the old version went on running."""
    from rurbot import desktop
    head = {"Cookie": login(srv), "Origin": f"http://127.0.0.1:{srv.port}", "X-Rurbot-Token": srv.csrf}
    st = state_mod.load(srv.paths.state_file)
    st["model"]["provider"] = "opencode-go"
    state_mod.save(srv.paths.state_file, st)
    done = []
    monkeypatch.setattr(desktop, "quit_app", lambda p: done.append("quit") or quits)
    monkeypatch.setattr(desktop, "open_first_conversation", lambda p, st: done.append("open") or "ready")
    code, _, body = req(srv, "POST", "/api/open-app", head, {"restart": True})
    assert done == (["quit", "open"] if quits else ["quit"])
    assert (b"still open" in body) is not quits and (code == 200) is quits
    done.clear()
    req(srv, "POST", "/api/open-app", head, {})
    assert done == ["open"]
