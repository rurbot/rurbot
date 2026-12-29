# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Service entry point: load a 0600 env file, append output to a log, exec the program.

Keeps secrets out of systemd units, launchd plists and Task Scheduler XML."""

from __future__ import annotations

import contextlib
import os
import subprocess
import sys
import time
from pathlib import Path

from .files import replace_file


# The model library that memory and voice use (onnxruntime) reports usage to Microsoft unless told not to; others
# honour these too. Set for everything rurbot starts.
NO_USAGE_REPORTS = {"ORT_DISABLE_TELEMETRY": "1", "HF_HUB_DISABLE_TELEMETRY": "1", "DO_NOT_TRACK": "1"}

def read_env_file(path: Path) -> dict[str, str]:
    env: dict[str, str] = {}
    if not path.exists():
        return env
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
            v = v[1:-1]
        env[k.strip()] = v
    return env


# Who wrote what to a settings file: a change that fails restores a whole file only if nobody else wrote to it
_tracked: list[dict[Path, list[tuple[bytes | None, bytes | None]]]] = []


def _bytes(path: Path) -> bytes | None:
    return path.read_bytes() if path.exists() else None


@contextlib.contextmanager
def tracking():
    """Yields {file: [(contents before, contents after), ...]} of the writes made inside (see `writing`)."""
    log: dict[Path, list[tuple[bytes | None, bytes | None]]] = {}
    _tracked.append(log)
    try:
        yield log
    finally:
        _tracked.pop()


@contextlib.contextmanager
def writing(path: Path):
    """Wrap each write of a settings file rurbot shares with Hermes or the user."""
    before = _bytes(path) if _tracked else None
    try:
        yield
    finally:
        if _tracked:
            wrote(path, before, _bytes(path))


def wrote(path: Path, before: bytes | None, after: bytes | None) -> None:
    """Note a write another program made for us (None = no file)."""
    for log in _tracked:
        log.setdefault(path, []).append((before, after))


def write_env_file(path: Path, values: dict[str, str]) -> None:
    with writing(path):
        _write_env_file(path, values)


def _write_env_file(path: Path, values: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [f"{k}={v}" for k, v in values.items()]
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    replace_file(tmp, path)
    if os.name != "nt":
        os.chmod(path, 0o600)


def _windows(cmd: list[str], env: dict[str, str], log_file: Path | None, pid_file: Path | None) -> int:
    """Windows can't replace this program with the other one, so it stays and waits. With a pid file it also does what
    systemd does on Linux: starts a service again when it fails."""
    if pid_file:
        pid_file.write_text(str(os.getpid()))
    env = {**env, "PYTHONUTF8": "1"}  # else Python programs use the old code page, which lacks most letters
    with open(log_file or os.devnull, "ab") as out:
        while True:
            code = subprocess.call(cmd, env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=out,
                                   creationflags=subprocess.CREATE_NO_WINDOW)
            if not code or not pid_file:
                return code
            time.sleep(5)


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    env_file = log_file = pid_file = None
    while args and args[0] != "--":
        flag = args.pop(0)
        if flag == "--env-file":
            env_file = Path(args.pop(0))
        elif flag == "--log":
            log_file = Path(args.pop(0))
        elif flag == "--path":
            os.environ["PATH"] = os.pathsep.join([os.environ.get("PATH", ""), args.pop(0)])
        elif flag == "--keep":
            pid_file = Path(args.pop(0))
    if not args or args[0] != "--" or len(args) < 2:
        print("usage: python -m rurbot.runner [--env-file F] [--log F] [--path DIR] [--keep PIDFILE] -- cmd ...", file=sys.stderr)
        return 2
    cmd = args[1:]
    env = dict(os.environ)
    if env_file:
        env.update(read_env_file(env_file))
    if log_file:
        log_file.parent.mkdir(parents=True, exist_ok=True)
    if log_file and os.name != "nt":
        fd = os.open(log_file, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        os.dup2(fd, 1)
        os.dup2(fd, 2)
    if os.name == "nt":
        return _windows(cmd, env, log_file, pid_file)
    os.execvpe(cmd[0], cmd, env)
    return 127  # unreachable


if __name__ == "__main__":
    sys.exit(main())
