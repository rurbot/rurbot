# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""What only Windows needs."""

from __future__ import annotations

import os
import re
import shutil
import signal
import subprocess
import sys
import uuid
import zipfile
from pathlib import Path
from typing import Any

from . import bundle, download
from .paths import Paths
from .proc import RurbotError, run

WINDOWS = os.name == "nt"


def _utf8() -> bool:
    return bool(sys.flags.utf8_mode)


def start() -> None:
    """First thing in every rurbot command. Python uses Windows' old code page for files and for what other programs
    print unless it was started in UTF-8 mode, so rurbot starts itself again in it."""
    if not WINDOWS:
        return
    if not _utf8():
        os.environ["PYTHONUTF8"] = "1"  # also for everything rurbot starts
        signal.signal(signal.SIGINT, signal.SIG_IGN)  # Ctrl+C is for the other one
        # From the Start menu there is no console. Programs we start would each open a black window, so there is one, hidden.
        python, hidden = sys.executable, {}
        if sys.stdout is None:
            python, hidden = str(Path(python).with_name("python.exe")), {"creationflags": subprocess.CREATE_NO_WINDOW}
            os.environ["RURBOT_FROM_MENU"] = "1"
        sys.exit(subprocess.call([python, "-m", "rurbot", *sys.argv[1:]], **hidden))
    global _from_menu
    _from_menu = bool(os.environ.pop("RURBOT_FROM_MENU", ""))  # not for the programs we start
    find_git(Paths.default())
    find_runtime(Paths.default())
    os.environ.update(postgres_env())


_from_menu = False


def from_menu() -> bool:
    return _from_menu


def find_git(paths: Paths) -> None:
    """Without a Git of the user's own, the one the installer put among Hermes' tools."""
    if shutil.which("git"):
        return
    found = [p.parent for p in (paths.hermes_home / "tools").glob("git-*/cmd/git.exe")]
    if found:
        newest = max(found, key=lambda d: [int(n) for n in re.findall(r"\d+", d.parent.name)])
        os.environ["PATH"] = os.pathsep.join([str(newest), os.environ.get("PATH", "")])


def _environment():
    import winreg
    return winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_READ | winreg.KEY_WRITE)


def user_path() -> tuple[str, int] | None:
    """The user's own PATH with its type, None when there is none (or on another system)."""
    if not WINDOWS:
        return None
    import winreg
    with _environment() as key:
        try:
            return winreg.QueryValueEx(key, "Path")
        except FileNotFoundError:
            return None


def restore_user_path(before: tuple[str, int] | None, folder: str) -> None:
    """Hermes' installer puts its folder first on the user's PATH, where it would hide a Hermes they already have."""
    now = user_path()
    if not now or now == before or not now[0].startswith(folder + ";"):
        return
    import winreg
    with _environment() as key:
        if before is None:
            winreg.DeleteValue(key, "Path")
        else:
            winreg.SetValueEx(key, "Path", 0, before[1], before[0])


def timezone() -> str:
    """The usual name ("Europe/Sofia"); Windows has names of its own, but one part of it knows both."""
    cp = run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
              "[Windows.Globalization.Calendar,Windows.Globalization,ContentType=WindowsRuntime]::new().GetTimeZone()"],
             capture=True, check=False, timeout=60)
    name = (cp.stdout or "").strip()
    return name if cp.returncode == 0 and re.fullmatch(r"[\w+-]+(/[\w+-]+)+", name) else ""


# ------------------------------------------------------------------------------ Microsoft's C++ runtime
def runtime(paths: Paths) -> Path:
    return paths.bin / "vc-runtime"


def install_runtime(paths: Paths, b: dict[str, Any]) -> None:
    want, d = b["tools"]["vc-runtime"]["version"], runtime(paths)
    if (d / want).exists():
        return
    asset = bundle.tool_asset(b, "vc-runtime")
    archive = download.fetch(asset["url"], paths.home / "cache" / "vc-runtime.zip", asset["sha256"])
    d.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(archive) as z:
        for name in z.namelist():
            if name.endswith(".dll") and "/Scripts/" in name:  # they are in it twice, the second time complete
                set_aside(d / Path(name).name).write_bytes(z.read(name))
    (d / want).touch()
    archive.unlink()


def set_aside(f: Path) -> Path:
    """Windows doesn't replace a program file in use, but lets it be renamed."""
    for n in range(100):
        old = f.with_name(f"{f.name}.old{n or ''}")
        try:
            old.unlink(missing_ok=True)  # an earlier one may still be in use as well
        except PermissionError:
            continue
        if f.exists():
            f.rename(old)
        break
    return f


def find_runtime(paths: Paths) -> None:
    """For the programs rurbot starts. Python looks for the parts of its packages elsewhere: `python_finds_runtime`."""
    os.environ["PATH"] = os.pathsep.join([os.environ.get("PATH", ""), str(runtime(paths))])


def python_finds_runtime(paths: Paths, python: Path) -> None:
    if WINDOWS:  # Python reads this file in the old code page, so it holds only plain letters (!a)
        (python.parent.parent / "Lib" / "site-packages" / "rurbot-runtime.pth").write_text(
            f"import os; d = {str(runtime(paths))!a}; os.path.isdir(d) and os.add_dll_directory(d)\n", encoding="utf-8")


# ------------------------------------------------------------------------------ user folders in other letters
def _in_code_page(text: str) -> bool:
    try:
        return bool(text.encode("mbcs"))
    except UnicodeEncodeError:
        return False


def _short_name(p: Path) -> Path:
    import ctypes
    out = ctypes.create_unicode_buffer(1024)
    return Path(out.value) if ctypes.windll.kernel32.GetShortPathNameW(str(p), out, len(out)) else p


def plain(p: Path) -> Path:
    """Postgres' programs know only the letters of Windows' old code page, so a user folder like C:\\Users\\Иван is
    lost on them in many countries. Windows also gives folders a short name in plain letters (C:\\Users\\12A0~1)."""
    if not WINDOWS or _in_code_page(str(p)):
        return p
    there = next((d for d in (p, *p.parents) if d.exists()), p)
    return _short_name(there) / p.relative_to(there)


def postgres_env() -> dict[str, str]:
    """Where the memory engine keeps Postgres' programs (by itself in ~/.pg0), when its own idea of it won't do."""
    d = Path.home() / ".pg0" / "installation"
    if not WINDOWS or _in_code_page(str(d)):
        return {}
    d.mkdir(parents=True, exist_ok=True)
    return {"PG0_INSTALLATION_DIR": str(plain(d))}


def check_names(paths: Paths) -> None:
    for d in (paths.home, Path.home()) if WINDOWS else ():
        if not _in_code_page(str(plain(d))):
            raise RurbotError(f"the folder {d} has letters the memory database can't read, and this drive has no short "
                              "names for folders. rurbot needs a Windows account whose user folder is in English letters.")


# ------------------------------------------------------------------------------ the Start menu
def _menu() -> Path:
    return Path(os.environ["APPDATA"]) / "Microsoft" / "Windows" / "Start Menu" / "Programs"


def _entries(paths: Paths) -> Path:
    """Which Start menu entries are ours: one "command<tab>file" per line."""
    return paths.home / "state" / "start-menu"


def _known(paths: Paths) -> dict[str, str]:
    f = _entries(paths)
    return dict(line.split("\t", 1) for line in f.read_text(encoding="utf-8").splitlines() if "\t" in line) if f.exists() else {}


def _shortcut(file: Path, target: Path, arguments: str, icon: Path, about: str) -> None:
    """Straight through Windows' own interface: its script tool loses letters outside the system's old code page."""
    import ctypes
    from ctypes import wintypes

    def guid(text: str):
        return (ctypes.c_byte * 16).from_buffer_copy(uuid.UUID(text).bytes_le)

    def call(this, index: int, *args) -> None:
        table = ctypes.cast(this, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, *(type(a) for a in args))(table[index])(this, *args)
    text, ole = wintypes.LPCWSTR, ctypes.OleDLL("ole32")
    ctypes.windll.ole32.CoInitialize(None)
    link, storage = ctypes.c_void_p(), ctypes.c_void_p()
    ole.CoCreateInstance(guid("00021401-0000-0000-C000-000000000046"), None, 1,
                         guid("000214F9-0000-0000-C000-000000000046"), ctypes.byref(link))  # IShellLinkW
    call(link, 20, text(str(target)))
    call(link, 11, text(arguments))
    call(link, 17, text(str(icon)), ctypes.c_int(0))
    call(link, 9, text(str(Path.home())))
    call(link, 7, text(about))
    call(link, 0, ctypes.pointer(guid("0000010B-0000-0000-C000-000000000046")), ctypes.pointer(storage))  # IPersistFile
    call(storage, 6, text(str(file)), wintypes.BOOL(True))
    for this in (storage, link):
        table = ctypes.cast(this, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(table[2])(this)  # Release


def menu_entry(paths: Paths, command: str, name: str, about: str) -> None:
    """A Start menu entry that runs `rurbot <command>` without a black window. An entry under an older name goes."""
    icon = paths.bin / "rurbot.ico"
    icon.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(bundle.data_file("brand") / "icons" / "icon.ico", icon)
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", name).strip(" .") or "rurbot"
    _menu().mkdir(parents=True, exist_ok=True)
    final = _menu() / f"{name}.lnk"
    _shortcut(final, Path(sys.executable).with_name("pythonw.exe"), f"-m rurbot {command}", icon, about)
    known = _known(paths)
    old = known.get(command)
    if old and Path(old) != final:
        Path(old).unlink(missing_ok=True)
    known[command] = str(final)
    _entries(paths).parent.mkdir(parents=True, exist_ok=True)
    _entries(paths).write_text("".join(f"{k}\t{v}\n" for k, v in known.items()), encoding="utf-8")


def remove_menu_entries(paths: Paths) -> None:
    for f in _known(paths).values():
        Path(f).unlink(missing_ok=True)
    _entries(paths).unlink(missing_ok=True)
