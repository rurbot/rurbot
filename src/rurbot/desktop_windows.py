# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Build the Windows x64 desktop app on Linux, from the same Hermes source and the same look as the Linux app.

Hermes itself expects a Windows build to run on Windows; data/desktop/win-pack.mjs runs its build steps for
the Windows target instead. Nothing in Hermes is patched. The result is checked file by file, so no program
built for this computer can end up in the download."""

from __future__ import annotations

import shutil
import struct
from pathlib import Path

from . import bundle as bundle_mod, hermes, platform_info
from .paths import Paths
from .proc import RurbotError, run

TARGET = "windows-x86_64"
AMD64 = 0x8664
NATIVE_SUFFIXES = {".exe", ".dll", ".node"}
FOREIGN = (b"\x7fELF", b"\xfe\xed\xfa\xce", b"\xfe\xed\xfa\xcf", b"\xce\xfa\xed\xfe", b"\xcf\xfa\xed\xfe",
           b"\xca\xfe\xba\xbe")

# Runs in Hermes' own Python: its pnpm and Node, its pinned dependencies, then the packaging script.
BOOTSTRAP = """
import shutil, subprocess, sys
from pathlib import Path
from hermes_cli.source_build import prepare_source_dependencies, source_build_env
repo = Path(sys.argv[1])
env = source_build_env(explicit=True)
prepare_source_dependencies(repo, ("ui-tui", "web", "apps/desktop"), env=env, explicit=True)
subprocess.run([shutil.which("node", path=env["PATH"]), sys.argv[2], str(repo)], cwd=repo, env=env, check=True)
"""


def _machine(f: Path) -> int | None:
    """The CPU a Windows program file is for; None when it isn't a whole one."""
    with f.open("rb") as fh:
        head = fh.read(64)
        if len(head) < 64 or head[:2] != b"MZ":
            return None
        fh.seek(struct.unpack_from("<I", head, 0x3C)[0])
        sig = fh.read(6)
    return struct.unpack_from("<H", sig, 4)[0] if len(sig) == 6 and sig[:4] == b"PE\0\0" else None


def check_app(folder: Path) -> int:
    """Refuse a folder that isn't a complete Windows x64 app. Returns how many program files it holds."""
    if not (folder / "Hermes.exe").is_file():
        raise RurbotError(f"no Hermes.exe at the top of {folder}")
    bad, count = [], 0
    for f in sorted(folder.rglob("*")):
        if not f.is_file():
            continue
        with f.open("rb") as fh:
            foreign = fh.read(4) in FOREIGN
        native = f.suffix.lower() in NATIVE_SUFFIXES
        if foreign or (native and _machine(f) != AMD64):
            bad.append(f.relative_to(folder).as_posix())
        elif native:
            count += 1
    if bad:
        raise RurbotError("not Windows x64 program files in the app: " + ", ".join(bad))
    return count


def pack(paths: Paths) -> Path:
    """Build the unpacked Windows app from the (already rebranded) pinned Hermes and return its folder."""
    if platform_info.system() != "linux" or platform_info.arch() != "x86_64":
        raise RurbotError("the Windows desktop app is built on Linux x86_64 (tools/build-desktop.sh --windows)")
    if shutil.which("mcs") is None:
        raise RurbotError("building the Windows app needs mcs (Debian/Ubuntu: sudo apt install mono-mcs "
                          "libmono-system-windows-forms4.0-cil)")
    py = hermes.hermes_python(paths)
    if py is None:
        raise RurbotError("rurbot's Hermes isn't installed; run the installer first")
    run([py, "-c", BOOTSTRAP, paths.hermes_agent, bundle_mod.data_file("desktop") / "win-pack.mjs"],
        env=hermes.env(paths), cwd=paths.hermes_agent, timeout=3600)
    return paths.hermes_agent / "apps" / "desktop" / "build" / "rurbot-windows" / "win-unpacked"
