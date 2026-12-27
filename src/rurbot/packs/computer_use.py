# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Computer-use pack: cua-driver lets the agent see and operate desktop applications."""

from __future__ import annotations

from .. import hermes
from ._common import hermes_tool

NAME = "computer-use"
SUMMARY = "operate desktop apps (screenshots, mouse, keyboard)"
SIZE = "~60MB"
PLATFORMS = {"linux", "darwin", "windows"}
REQUIRES: list[str] = []


# from `ldd cua-driver` (cua-driver-rs 0.76.3, linux-x86_64); desktop installs already have them
LINUX_LIBS = ["libxkbcommon.so.0", "libX11.so.6", "libXi.so.6", "libXtst.so.6", "libxcb.so.1", "libXext.so.6"]


def _missing_linux_libs() -> list[str]:
    import subprocess
    cp = subprocess.run(["ldconfig", "-p"], capture_output=True, text=True)
    return [lib for lib in LINUX_LIBS if lib not in cp.stdout] if cp.returncode == 0 else []


def install(paths, st) -> None:
    from .. import platform_info
    from ..proc import RurbotError
    if platform_info.system() == "linux":
        missing = _missing_linux_libs()
        if missing:
            raise RurbotError("computer use needs a desktop session's libraries, missing: " + ", ".join(missing) +
                              "\n  Debian/Ubuntu: sudo apt install libxkbcommon0 libx11-6 libxi6 libxtst6 libxcb1 libxext6"
                              "\n  Fedora: sudo dnf install libxkbcommon libX11 libXi libXtst libxcb libXext")
    hermes.hermes(paths, "pm", "install", "cua-driver", timeout=1800)
    hermes.config_set(paths, "computer_use.cua_telemetry", False)


def verify(paths, st):
    exe = hermes_tool(paths, "cua-driver") or hermes_tool(paths, "cua-driver-rs")
    if not exe:
        return False, "cua-driver binary not found"
    import os
    import subprocess
    try:  # starting it proves its libraries are all there, not just the file
        cp = subprocess.run([str(exe), "--version"], capture_output=True, text=True, errors="replace", timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, f"{exe.name} won't start: {exc}"
    if cp.returncode != 0:
        return False, f"{exe.name} won't start: {(cp.stderr or cp.stdout or '').strip()[-200:]}"
    desktop = bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")) or os.name == "nt" \
        or __import__("platform").system() == "Darwin"
    return True, f"{cp.stdout.strip() or exe.name} starts" + ("" if desktop else " (no desktop session here; works when you log in graphically)")


def remove(paths, st) -> None:
    import shutil
    for d in (paths.hermes_home / "tools").glob("cua*"):
        shutil.rmtree(d, ignore_errors=True)
