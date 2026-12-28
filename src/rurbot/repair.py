# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""rurbot Repair: a page in the web browser that checks and fixes rurbot when the app won't start, the AI is
unavailable or a bigger step needs the app closed (restore, updates, the AI service).

It is served by rurbot's own Python (standard library only) on 127.0.0.1, for this one session:
- a one-time code in the opening link is swapped for a cookie, so a copy of the link can't be reused; the link is
  shown only in a terminal, never written to a log, and kept while Repair runs in a file only the user can read;
- requests must name this server as their host (no DNS-rebinding), changes must come from the page itself
  (same origin plus a per-session token), and nothing is reachable from other computers;
- it stops on "Close", or after 30 idle minutes when nothing is running.
Actions are `panel`'s fixed list; this module adds only the page and the server.
"""
from __future__ import annotations

import json
import os
import secrets
import shutil
import sys
import tempfile
import threading
import time
import webbrowser
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from . import bundle as bundle_mod
from . import panel, providers, release, report, state as state_mod
from .files import replace_file
from .paths import Paths
from .proc import RurbotError, say

IDLE = 30 * 60
COOKIE = "rurbot_repair"
SECTIONS = ("ai", "restore", "report")  # parts of the page a link can open at


class Session:
    def __init__(self, paths: Paths):
        self.paths = paths
        self.link_code = secrets.token_urlsafe(24)   # in the opening link; used once
        self.cookie = secrets.token_urlsafe(32)      # what the browser shows afterwards
        self.csrf = secrets.token_urlsafe(24)        # sent by the page's own script with each change
        self.last = time.monotonic()
        self.port = 0
        self.stop = threading.Event()
        # read once: after an update the file belongs to the new version, this server still to the old one
        self.html = bundle_mod.data_file("repair.html").read_text(encoding="utf-8")


def services() -> list[dict[str, Any]]:
    """The AI services the page offers, with what each needs."""
    from . import spending
    return [{"id": p.id, "label": p.label, "blurb": p.blurb, "group": p.group, "signin": p.signin,
             "needs_key": p.needs_key, "key_url": p.key_url,
             "local": p.local, "metered": spending.is_metered(p)}
            for p in providers.beginner_list() if p.group != "advanced"]


WINDOWS = os.name == "nt"


def page(s: Session) -> bytes:
    place = "E:\\rurbot-backup" if WINDOWS else "/media/you/USB/rurbot-backup"
    return s.html.replace("{{CSRF}}", s.csrf).replace("{{PLACE}}", place).encode()


def make_handler(s: Session):
    class Handler(BaseHTTPRequestHandler):
        server_version = "rurbot-repair"

        def log_message(self, *a):  # quiet: no request lines (they would carry the link code) in any log
            pass

        def _host_ok(self) -> bool:
            return self.headers.get("Host", "") in (f"127.0.0.1:{s.port}", f"localhost:{s.port}")

        def _cookie_ok(self) -> bool:
            c = cookies.SimpleCookie(self.headers.get("Cookie", ""))
            return COOKIE in c and secrets.compare_digest(c[COOKIE].value, s.cookie)

        def _send(self, code: int, body: bytes, ctype: str = "application/json", extra: dict | None = None):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'unsafe-inline'; "
                             "style-src 'unsafe-inline'; img-src data:; frame-ancestors 'none'")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj: Any, code: int = 200):
            self._send(code, json.dumps(obj).encode())

        def do_GET(self):  # noqa: N802
            if not self._host_ok():
                return self._send(403, b"wrong host", "text/plain")
            s.last = time.monotonic()
            path, _, query = self.path.partition("?")
            q = dict(x.split("=", 1) for x in query.split("&") if "=" in x)
            if path == "/" and q.get("c") and s.link_code and secrets.compare_digest(q["c"], s.link_code):
                s.link_code = ""  # one use only
                where = "/#" + q["s"] if q.get("s") in SECTIONS else "/"
                return self._send(303, b"", "text/plain", {
                    "Location": where, "Set-Cookie": f"{COOKIE}={s.cookie}; HttpOnly; SameSite=Strict; Path=/"})
            if not self._cookie_ok():
                return self._send(403, "This repair link was already used or has expired. Open “rurbot Repair” "
                                  "from the menu again.".encode(), "text/plain; charset=utf-8")
            if path == "/":
                return self._send(200, page(s), "text/html; charset=utf-8")
            if path == "/api/overview":
                from . import desktop
                st = state_mod.load(s.paths.state_file)
                o = panel.overview(s.paths, st)
                o["services"] = services()
                o["ai"] = {"provider": (st.get("model") or {}).get("provider", ""),
                           "model": (st.get("model") or {}).get("model", ""),
                           "memory": (st.get("memory") or {}).get("llm_provider", ""),
                           "limit": (st.get("spending") or {}).get("monthly_limit") or ""}
                o["app_open"] = desktop._running(s.paths)
                o["can_send_report"] = bool(release.REPORTS)
                o["report_email"] = release.EMAIL
                o["is_tester"] = bool(report.tester_code(s.paths))
                # the installed version does the restart, and "go back" may have put an older one there
                installed = Path(panel.__file__)
                o["can_restart"] = installed.is_file() and "def restart(" in installed.read_text(encoding="utf-8")
                return self._json(o)
            if path == "/api/job":
                return self._json(panel.job(s.paths))
            return self._send(404, b"not found", "text/plain")

        def do_POST(self):  # noqa: N802
            # read before any refusal: Windows cuts a connection that is closed with a part unread
            try:
                n = min(max(int(self.headers.get("Content-Length", "0")), 0), 400_000)  # a report, as the user changed it
            except ValueError:
                n = 0
            raw = self.rfile.read(n)
            if not self._host_ok() or not self._cookie_ok():
                return self._send(403, b"forbidden", "text/plain")
            origin = self.headers.get("Origin", "")
            if origin not in (f"http://127.0.0.1:{s.port}", f"http://localhost:{s.port}") or \
                    not secrets.compare_digest(self.headers.get("X-Rurbot-Token", ""), s.csrf):
                return self._send(403, b"forbidden", "text/plain")
            s.last = time.monotonic()
            try:
                body = json.loads(raw or b"{}")
            except ValueError:
                return self._json({"error": "unreadable request"}, 400)
            path = self.path
            try:
                if path == "/api/start":
                    fields = ("model", "memory", "memory_model", "partial", "limit", "unlimited")
                    extra = {k: str(v) for k, v in (body.get("extra") or {}).items() if k in fields}
                    key = str(body.get("key", "")).strip()
                    if body.get("action") == "setup" and body.get("memory_key"):
                        key += "\n" + str(body["memory_key"]).strip()
                    j = panel.start(s.paths, str(body.get("action", "")), str(body.get("arg", "")), "repair",
                                    key, extra or None)
                    return self._json(j)
                if path == "/api/report":
                    return self._json({"text": report.build(s.paths, str(body.get("said", "")))})
                if path == "/api/report-send":
                    return self._json({"number": report.send(s.paths, str(body.get("text", "")), str(body.get("code", "")))})
                if path == "/api/report-save":
                    return self._json({"file": str(report.save(str(body.get("text", ""))))})
                if path == "/api/report-github":
                    return self._json({"url": report.github_url(str(body.get("said", "")), str(body.get("text", "")))})
                if path == "/api/open-app":
                    from . import desktop
                    st = state_mod.load(s.paths.state_file)
                    if not (st.get("model") or {}).get("provider"):
                        return self._json({"error": "choose the AI service first (above)"}, 400)
                    how = desktop.open_first_conversation(s.paths, st)  # starts the first conversation if due
                    return self._json({"opened": how in ("ready", "handed"), "how": how})
                if path == "/api/close":
                    self._json({"closed": True})
                    s.stop.set()
                    return None
            except RurbotError as exc:
                return self._json({"error": str(exc)}, 400)
            return self._send(404, b"not found", "text/plain")
    return Handler


def link_file(paths: Paths) -> Path:
    return paths.run / "repair-link"


def _write_link(paths: Paths, url: str) -> None:
    f = link_file(paths)
    f.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=f.parent)  # created readable by the user only
    with os.fdopen(fd, "w") as fh:
        fh.write(url + "\n")
    replace_file(tmp, f)


def _open_browser(url: str) -> None:
    """Quietly: without a browser, the desktop's opener prints an error with the one-time link into our log."""
    kept = [os.dup(1), os.dup(2)]
    null = os.open(os.devnull, os.O_WRONLY)
    try:
        sys.stdout.flush()
        os.dup2(null, 1)
        os.dup2(null, 2)
        webbrowser.open(url)
    finally:
        for fd, old in zip((1, 2), kept):
            os.dup2(old, fd)
            os.close(old)
        os.close(null)


def leave_service(paths: Paths, cgroup: Path = Path("/proc/self/cgroup")) -> None:
    """Opened from the app's page, Repair may start inside the always-on service, and systemd ends everything in a
    service that restarts. So Repair starts again on its own."""
    from .packs import always_on
    from .service import ServiceManager
    unit = ServiceManager(paths, "systemd").unit(always_on.SERVICE)
    run = shutil.which("systemd-run")
    if run and cgroup.is_file() and f"/{unit}.service" in cgroup.read_text():
        os.execv(run, [run, "--user", "--scope", "--quiet", "--collect", sys.executable, "-m", "rurbot", *sys.argv[1:]])


def serve(paths: Paths, open_browser: bool = True, section: str = "") -> int:
    s = Session(paths)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(s))
    httpd.daemon_threads = True
    s.port = httpd.server_address[1]
    url = f"http://127.0.0.1:{s.port}/?c={s.link_code}" + (f"&s={section}" if section in SECTIONS else "")
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    _write_link(paths, url)
    say("rurbot Repair is open in your web browser.")
    if sys.stdout.isatty():
        print(f"If it didn't appear, open this link (it works once):\n  {url}", flush=True)  # not say(): it logs
    else:  # output goes to a log, where the link must not stay
        say(f"If it didn't appear, the link (it works once) is in {link_file(paths)}")
    if open_browser:
        _open_browser(url)
    try:
        while not s.stop.wait(5):
            idle = time.monotonic() - s.last > IDLE
            if idle and panel.job(paths).get("state") != "running":
                say("rurbot Repair closed after 30 minutes without use.")
                break
    except KeyboardInterrupt:
        pass
    finally:
        f = link_file(paths)
        if f.exists() and f.read_text().strip() == url:  # a second Repair may have written its own
            f.unlink()
    httpd.shutdown()
    return 0
