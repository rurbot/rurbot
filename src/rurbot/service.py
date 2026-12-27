# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Long-running user services and scheduled jobs on every supported OS.

Backends: systemd --user (Linux), launchd (macOS), Task Scheduler (Windows), and a
detached-process fallback for systems without a user service manager (containers, WSL1)."""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import time
import sys
from dataclasses import dataclass, field, replace
from pathlib import Path
from xml.sax.saxutils import escape

from . import platform_info, processes, windows
from .paths import Paths
from .proc import RurbotError, run

LABEL_PREFIX = "ai.rurbot"


def runner_start() -> list[str]:
    if os.name != "nt":
        return [sys.executable, "-m", "rurbot.runner"]
    # the Python without a window: with the other one a black window would stay open for each background program
    return [str(Path(sys.executable).with_name("pythonw.exe")), "-X", "utf8", "-m", "rurbot.runner"]


@dataclass
class ServiceSpec:
    name: str                      # e.g. "memory", "voice"
    command: list[str]             # program + args (no secrets)
    env_file: Path | None = None
    log_file: Path | None = None
    workdir: Path | None = None
    description: str = ""
    path: Path | None = None  # a folder to look for programs' parts in, after all others
    pid_file: Path | None = None   # Windows: Task Scheduler doesn't say which program it started, nor start it again

    def runner_argv(self) -> list[str]:
        argv = runner_start()
        if self.env_file:
            argv += ["--env-file", str(self.env_file)]
        if self.log_file:
            argv += ["--log", str(self.log_file)]
        if self.path:
            argv += ["--path", str(self.path)]
        if self.pid_file:
            argv += ["--keep", str(self.pid_file)]
        return argv + ["--", *self.command]


@dataclass
class JobSpec:
    name: str                      # e.g. "nightly"
    command: list[str]
    hour: int = 3
    minute: int = 30
    log_file: Path | None = None
    description: str = ""
    extra: dict = field(default_factory=dict)

    def runner_argv(self) -> list[str]:
        argv = runner_start()
        if self.log_file:
            argv += ["--log", str(self.log_file)]
        return argv + ["--", *self.command]


# ------------------------------------------------------------------ rendering (pure, testable)
def _q(arg: str) -> str:
    """Quote one argument for a systemd ExecStart line."""
    if arg and all(c.isalnum() or c in "/._-=:+,@%" for c in arg):
        return arg
    return '"' + arg.replace("\\", "\\\\").replace('"', '\\"') + '"'


def render_systemd_service(spec: ServiceSpec) -> str:
    wd = f"WorkingDirectory={spec.workdir}\n" if spec.workdir else ""
    return (f"[Unit]\nDescription=rurbot {spec.name}: {spec.description}\nAfter=network-online.target\n\n"
            f"[Service]\nType=simple\n{wd}ExecStart={' '.join(_q(a) for a in spec.runner_argv())}\n"
            "Restart=on-failure\nRestartSec=5\nTimeoutStopSec=30\n\n[Install]\nWantedBy=default.target\n")


def render_systemd_timer(job: JobSpec) -> tuple[str, str]:
    service = (f"[Unit]\nDescription=rurbot {job.name}: {job.description}\n\n"
               f"[Service]\nType=oneshot\nExecStart={' '.join(_q(a) for a in job.runner_argv())}\n")
    timer = (f"[Unit]\nDescription=rurbot {job.name} timer\n\n[Timer]\n"
             f"OnCalendar=*-*-* {job.hour:02d}:{job.minute:02d}:00\nPersistent=true\nRandomizedDelaySec=300\n\n"
             "[Install]\nWantedBy=timers.target\n")
    return service, timer


def _plist(label: str, argv: list[str], extra: str) -> str:
    args = "".join(f"\n      <string>{escape(a)}</string>" for a in argv)
    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
            f'<plist version="1.0">\n<dict>\n  <key>Label</key><string>{escape(label)}</string>\n'
            f"  <key>ProgramArguments</key>\n    <array>{args}\n    </array>\n{extra}</dict>\n</plist>\n")


def render_launchd_service(spec: ServiceSpec) -> str:
    return _plist(f"{LABEL_PREFIX}.{spec.name}", spec.runner_argv(),
                  "  <key>RunAtLoad</key><true/>\n  <key>KeepAlive</key>\n  <dict><key>SuccessfulExit</key><false/></dict>\n")


def render_launchd_job(job: JobSpec) -> str:
    return _plist(f"{LABEL_PREFIX}.{job.name}", job.runner_argv(),
                  f"  <key>StartCalendarInterval</key>\n  <dict><key>Hour</key><integer>{job.hour}</integer>"
                  f"<key>Minute</key><integer>{job.minute}</integer></dict>\n")


def windows_user() -> str:
    return "\\".join(filter(None, (os.environ.get("USERDOMAIN"), os.environ.get("USERNAME"))))


def _task_xml(argv: list[str], trigger: str, description: str) -> str:
    exe, args = argv[0], subprocess.list2cmdline(argv[1:])
    return ('<?xml version="1.0" encoding="UTF-16"?>\n'
            '<Task version="1.4" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">\n'
            f"  <RegistrationInfo><Description>{escape(description)}</Description></RegistrationInfo>\n"
            f"  <Triggers>{trigger}</Triggers>\n"
            "  <Principals><Principal id=\"Author\"><LogonType>InteractiveToken</LogonType>"
            "<RunLevel>LeastPrivilege</RunLevel></Principal></Principals>\n"
            "  <Settings><MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>"
            "<DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries><StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>"
            "<ExecutionTimeLimit>PT0S</ExecutionTimeLimit><StartWhenAvailable>true</StartWhenAvailable>"
            "<RestartOnFailure><Interval>PT1M</Interval><Count>3</Count></RestartOnFailure><Hidden>true</Hidden></Settings>\n"
            f'  <Actions Context="Author"><Exec><Command>{escape(exe)}</Command>'
            f"<Arguments>{escape(args)}</Arguments></Exec></Actions>\n</Task>\n")


def render_task_service(spec: ServiceSpec) -> str:
    # only an administrator may make a task that starts when anyone logs in, so it names this user
    return _task_xml(spec.runner_argv(), f"<LogonTrigger><Enabled>true</Enabled><UserId>{escape(windows_user())}</UserId>"
                     "</LogonTrigger>", f"rurbot {spec.name}")


def render_task_job(job: JobSpec) -> str:
    trig = (f"<CalendarTrigger><StartBoundary>2026-01-01T{job.hour:02d}:{job.minute:02d}:00</StartBoundary>"
            "<Enabled>true</Enabled><ScheduleByDay><DaysInterval>1</DaysInterval></ScheduleByDay></CalendarTrigger>")
    return _task_xml(job.runner_argv(), trig, f"rurbot {job.name}")


# ------------------------------------------------------------------ backend detection
def detect_backend() -> str:
    forced = os.environ.get("RURBOT_SERVICE_BACKEND")
    if forced:
        return forced
    s = platform_info.system()
    if s == "darwin":
        return "launchd"
    if s == "windows":
        return "schtasks"
    if shutil.which("systemctl"):
        try:
            cp = subprocess.run(["systemctl", "--user", "is-system-running"], capture_output=True, text=True, timeout=10)
            if cp.stdout.strip() in ("running", "degraded", "starting", "initializing"):
                return "systemd"
        except (OSError, subprocess.SubprocessError):
            pass
    return "detached"


def _systemd_dir() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "systemd" / "user"


def _launch_agents() -> Path:
    return Path.home() / "Library" / "LaunchAgents"


# ------------------------------------------------------------------ service manager
def instance_suffix(paths: Paths) -> str:
    """'' for the default ~/.rurbot; a short stable suffix for any other home (sandboxes, tests)."""
    import hashlib
    if paths.home.resolve() == (Path.home() / ".rurbot").resolve():
        return ""
    return "-" + hashlib.sha1(str(paths.home.resolve()).encode()).hexdigest()[:6]


class ServiceManager:
    def __init__(self, paths: Paths, backend: str | None = None):
        self.paths = paths
        self.backend = backend or detect_backend()
        self.sfx = instance_suffix(paths)

    def unit(self, name: str) -> str:
        return f"rurbot-{name}{self.sfx}"

    def label(self, name: str) -> str:
        return f"{LABEL_PREFIX}.{name}{self.sfx}"

    def task(self, name: str) -> str:
        # tasks belong to the whole computer, so two people's rurbots need different names
        return f"rurbot\\{os.environ.get('USERNAME', '')}-{name}{self.sfx}"

    # ---- pidfile fallback
    def _pidfile(self, name: str) -> Path:
        return self.paths.run / f"{name}.pid"

    def _pid_alive(self, name: str) -> int | None:
        pf = self._pidfile(name)
        if not pf.exists():
            return None
        try:
            pid = int(pf.read_text().strip())
        except ValueError:
            return None
        if os.name == "nt":  # Windows soon gives a number out again
            return pid if any(p.pid == pid and "rurbot.runner" in p.argv for p in processes.running()) else None
        try:
            os.waitpid(pid, os.WNOHANG)  # reap it if we started it in this process (no zombie "alive")
        except ChildProcessError:
            pass
        try:
            os.kill(pid, 0)
        except OSError:
            return None
        return pid

    # ---- long-running services
    def install(self, spec: ServiceSpec, start: bool = True) -> None:
        b = self.backend
        if b == "systemd":
            unit = _systemd_dir() / f"{self.unit(spec.name)}.service"
            unit.parent.mkdir(parents=True, exist_ok=True)
            unit.write_text(render_systemd_service(spec))
            run(["systemctl", "--user", "daemon-reload"], quiet=True)
            run(["systemctl", "--user", "enable", f"{self.unit(spec.name)}.service"], quiet=True)
        elif b == "launchd":
            plist = _launch_agents() / f"{self.label(spec.name)}.plist"
            plist.parent.mkdir(parents=True, exist_ok=True)
            plist.write_text(render_launchd_service(spec))
        elif b == "schtasks":
            spec = replace(spec, pid_file=self._pidfile(spec.name), path=windows.runtime(self.paths))
            xml = self.paths.run / f"{spec.name}.task.xml"
            xml.write_text(render_task_service(spec), encoding="utf-16")
            run(["schtasks", "/Create", "/F", "/TN", self.task(spec.name), "/XML", str(xml)], quiet=True)
        (self.paths.run / f"{spec.name}.spec").write_text("\0".join(spec.runner_argv()))
        if start:
            self.start(spec.name)

    def start(self, name: str) -> None:
        """(Re)start a service so its current spec and config are in effect."""
        b = self.backend
        if b == "systemd":
            run(["systemctl", "--user", "restart", f"{self.unit(name)}.service"], quiet=True)
        elif b == "launchd":
            plist = _launch_agents() / f"{self.label(name)}.plist"
            uid = os.getuid()
            subprocess.run(["launchctl", "bootout", f"gui/{uid}", str(plist)], capture_output=True)
            run(["launchctl", "bootstrap", f"gui/{uid}", str(plist)], quiet=True)
        elif b == "schtasks":
            self.stop(name)
            run(["schtasks", "/Run", "/TN", self.task(name)], quiet=True)
            for _ in range(60):  # until it has written down its process id
                if self._pid_alive(name):
                    break
                time.sleep(0.25)
        else:
            if self._pid_alive(name):  # start means (re)start on every backend, so new config takes effect
                self.stop(name)
            spec_file = self.paths.run / f"{name}.spec"
            if not spec_file.exists():
                raise RurbotError(f"service {name} is not installed")
            argv = spec_file.read_text().split("\0")
            kw: dict = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
            proc = subprocess.Popen(argv, **kw, **processes.detached())
            self._pidfile(name).write_text(str(proc.pid))

    def stop(self, name: str) -> None:
        b = self.backend
        if b == "systemd":
            subprocess.run(["systemctl", "--user", "stop", f"{self.unit(name)}.service"], capture_output=True)
        elif b == "launchd":
            subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{self.label(name)}"], capture_output=True)
        pid = self._pid_alive(name)
        if pid:
            try:
                if os.name == "nt":
                    subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
                else:
                    os.killpg(pid, signal.SIGTERM)
                    for _ in range(40):  # wait up to 20 s so ports and locks are released
                        if not self._pid_alive(name):
                            break
                        time.sleep(0.5)
                    else:
                        os.killpg(pid, signal.SIGKILL)
            except OSError:
                pass
        if b == "schtasks":  # after its programs: ending the task alone would leave them running
            subprocess.run(["schtasks", "/End", "/TN", self.task(name)], capture_output=True)
        self._pidfile(name).unlink(missing_ok=True)

    def is_running(self, name: str) -> bool:
        b = self.backend
        if b == "systemd":
            cp = subprocess.run(["systemctl", "--user", "is-active", f"{self.unit(name)}.service"], capture_output=True, text=True)
            return cp.stdout.strip() == "active"
        if b == "launchd":
            cp = subprocess.run(["launchctl", "print", f"gui/{os.getuid()}/{self.label(name)}"], capture_output=True, text=True)
            return "state = running" in cp.stdout
        return self._pid_alive(name) is not None  # Task Scheduler gives its answer in the language of Windows

    def uninstall(self, name: str) -> None:
        self.stop(name)
        b = self.backend
        if b == "systemd":
            subprocess.run(["systemctl", "--user", "disable", f"{self.unit(name)}.service"], capture_output=True)
            (_systemd_dir() / f"{self.unit(name)}.service").unlink(missing_ok=True)
            subprocess.run(["systemctl", "--user", "daemon-reload"], capture_output=True)
        elif b == "launchd":
            (_launch_agents() / f"{self.label(name)}.plist").unlink(missing_ok=True)
        elif b == "schtasks":
            subprocess.run(["schtasks", "/Delete", "/F", "/TN", self.task(name)], capture_output=True)
        (self.paths.run / f"{name}.spec").unlink(missing_ok=True)

    # ---- scheduled jobs
    def install_job(self, job: JobSpec) -> str:
        b = self.backend
        if b == "systemd":
            svc, tmr = render_systemd_timer(job)
            d = _systemd_dir()
            d.mkdir(parents=True, exist_ok=True)
            (d / f"{self.unit(job.name)}.service").write_text(svc)
            (d / f"{self.unit(job.name)}.timer").write_text(tmr)
            run(["systemctl", "--user", "daemon-reload"], quiet=True)
            run(["systemctl", "--user", "enable", "--now", f"{self.unit(job.name)}.timer"], quiet=True)
            return "systemd-timer"
        if b == "launchd":
            plist = _launch_agents() / f"{self.label(job.name)}.plist"
            plist.parent.mkdir(parents=True, exist_ok=True)
            plist.write_text(render_launchd_job(job))
            uid = os.getuid()
            subprocess.run(["launchctl", "bootout", f"gui/{uid}", str(plist)], capture_output=True)
            run(["launchctl", "bootstrap", f"gui/{uid}", str(plist)], quiet=True)
            return "launchd"
        if b == "schtasks":
            xml = self.paths.run / f"{job.name}.task.xml"
            xml.write_text(render_task_job(job), encoding="utf-16")
            run(["schtasks", "/Create", "/F", "/TN", self.task(job.name), "/XML", str(xml)], quiet=True)
            return "schtasks"
        if shutil.which("crontab"):
            line = f"{job.minute} {job.hour} * * * {' '.join(_q(a) for a in job.runner_argv())} # rurbot:{job.name}{self.sfx}"
            cur = subprocess.run(["crontab", "-l"], capture_output=True, text=True).stdout
            kept = [ln for ln in cur.splitlines() if f"# rurbot:{job.name}{self.sfx}" not in ln]
            subprocess.run(["crontab", "-"], input="\n".join(kept + [line]) + "\n", text=True, check=True)
            return "crontab"
        return "none"

    def remove_job(self, name: str) -> None:
        b = self.backend
        if b == "systemd":
            subprocess.run(["systemctl", "--user", "disable", "--now", f"{self.unit(name)}.timer"], capture_output=True)
            for ext in ("timer", "service"):
                (_systemd_dir() / f"{self.unit(name)}.{ext}").unlink(missing_ok=True)
            subprocess.run(["systemctl", "--user", "daemon-reload"], capture_output=True)
        elif b == "launchd":
            plist = _launch_agents() / f"{self.label(name)}.plist"
            subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}", str(plist)], capture_output=True)
            plist.unlink(missing_ok=True)
        elif b == "schtasks":
            subprocess.run(["schtasks", "/Delete", "/F", "/TN", self.task(name)], capture_output=True)
        elif shutil.which("crontab"):
            cur = subprocess.run(["crontab", "-l"], capture_output=True, text=True).stdout
            kept = [ln for ln in cur.splitlines() if f"# rurbot:{name}{self.sfx}" not in ln]
            subprocess.run(["crontab", "-"], input="\n".join(kept) + "\n", text=True)

    def job_installed(self, name: str) -> bool:
        b = self.backend
        if b == "systemd":
            cp = subprocess.run(["systemctl", "--user", "is-enabled", f"{self.unit(name)}.timer"], capture_output=True, text=True)
            return cp.stdout.strip() == "enabled"
        if b == "launchd":
            return (_launch_agents() / f"{self.label(name)}.plist").exists()
        if b == "schtasks":
            return subprocess.run(["schtasks", "/Query", "/TN", self.task(name)], capture_output=True).returncode == 0
        if shutil.which("crontab"):
            return f"# rurbot:{name}{self.sfx}" in subprocess.run(["crontab", "-l"], capture_output=True, text=True).stdout
        return False
