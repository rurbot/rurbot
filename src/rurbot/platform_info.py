# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Platform detection, the support matrix and preflight probes."""

from __future__ import annotations

import ctypes.util
import platform
import shutil
import socket
import sys
from pathlib import Path


def system() -> str:
    s = platform.system().lower()
    return {"darwin": "darwin", "windows": "windows"}.get(s, "linux" if s == "linux" else s)


def arch() -> str:
    m = platform.machine().lower()
    if m in ("x86_64", "amd64"):
        return "x86_64"
    if m in ("arm64", "aarch64"):
        return "arm64"
    return m


def platform_key() -> str:
    return f"{system()}-{arch()}"


def supported() -> tuple[bool, str]:
    """Stage 1 matrix: Linux x86_64/arm64, macOS 13+ on Apple Silicon, Windows 11 22H2+ x64."""
    s, a = system(), arch()
    if s == "linux":
        if a not in ("x86_64", "arm64"):
            return False, f"unsupported CPU architecture {a}"
        return True, "Linux"
    if s == "darwin":
        if a != "arm64":
            return False, "Intel Macs are not supported (Apple Silicon only)"
        major = int((platform.mac_ver()[0] or "0").split(".")[0])
        if major < 13:
            return False, f"macOS {platform.mac_ver()[0]} is too old (13 Ventura or newer)"
        return True, f"macOS {platform.mac_ver()[0]}"
    if s == "windows":
        build = sys.getwindowsversion().build if hasattr(sys, "getwindowsversion") else 0
        if build < 22621:
            return False, f"Windows build {build} is not supported (Windows 11 22H2, build 22621, or newer)"
        if a != "x86_64":
            return False, "only x64 Windows is supported"
        return True, f"Windows build {build}"
    return False, f"unsupported OS {s}"


def has_libatomic() -> bool:
    """Hermes' bundled Node needs libatomic.so.1 on Linux."""
    if system() != "linux":
        return True
    if ctypes.util.find_library("atomic"):
        return True
    for d in ("/usr/lib", "/usr/lib64", "/lib", "/lib64", "/usr/lib/x86_64-linux-gnu",
              "/usr/lib/aarch64-linux-gnu", "/lib/x86_64-linux-gnu", "/lib/aarch64-linux-gnu"):
        if Path(d, "libatomic.so.1").exists():
            return True
    return False


def libatomic_hint() -> str:
    for mgr, cmd in (("apt-get", "sudo apt-get install -y libatomic1"),
                     ("dnf", "sudo dnf install -y libatomic"),
                     ("pacman", "sudo pacman -S --needed gcc-libs"),
                     ("zypper", "sudo zypper install -y libatomic1")):
        if shutil.which(mgr):
            return cmd
    return "install your distribution's libatomic package"


def disk_free_gb(path: Path) -> float:
    p = path
    while not p.exists():
        p = p.parent
    return shutil.disk_usage(p).free / 1e9


def port_free(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind((host, port))
        except OSError:
            return False
    return True


def pick_port(preferred: int, span: int = 200) -> int:
    for p in range(preferred, preferred + span):
        if port_free(p):
            return p
    raise RuntimeError(f"no free port in {preferred}-{preferred + span}")


def disk_encryption_status() -> str:
    """Best-effort: 'on', 'off' or 'unknown'. Only ever a warning, never a blocker."""
    import subprocess
    s = system()
    try:
        if s == "darwin":
            out = subprocess.run(["fdesetup", "status"], capture_output=True, text=True, timeout=10).stdout
            return "on" if "On" in out else "off"
        if s == "windows":
            # what Explorer knows about the drive: manage-bde wants an administrator and speaks Windows' language
            ask = ("(New-Object -ComObject Shell.Application).NameSpace($env:SystemDrive).Self"
                   ".ExtendedProperty('System.Volume.BitLockerProtection')")
            out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ask],
                                 capture_output=True, text=True, errors="replace", timeout=60).stdout
            # 8: encrypted, but the key lies open beside it until someone signs in with a Microsoft account
            return {"1": "on", "6": "on", "2": "off", "5": "off", "8": "off"}.get(out.strip(), "unknown")
        if s == "linux":
            home = Path.home().resolve()
            out = subprocess.run(["lsblk", "-o", "TYPE,MOUNTPOINTS", "-r"], capture_output=True,
                                 text=True, timeout=10).stdout
            if " crypt" in out or out.startswith("crypt") or "\ncrypt" in out:
                return "on"
            if Path("/home/.ecryptfs").exists() or (home / ".Private").exists():
                return "on"
            return "off" if out else "unknown"
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    return "unknown"
