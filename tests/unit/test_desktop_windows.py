# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""The Windows app is built on Linux, so nothing may slip in from the machine that built it."""
import struct
import tarfile

import pytest

from rurbot import desktop, desktop_notices, hermes, state as state_mod
from rurbot.paths import Paths
from rurbot.proc import RurbotError

COMMIT = "a6a705983d77be85fa50121eb5f7768f4f6c321d"


def pe(machine=0x8664):
    head = bytearray(b"MZ" + bytes(62))
    struct.pack_into("<I", head, 0x3C, 64)
    return bytes(head) + b"PE\0\0" + struct.pack("<H", machine) + bytes(18)


@pytest.fixture
def app(tmp_path):
    d = tmp_path / "win-unpacked"
    (d / "resources").mkdir(parents=True)
    (d / "Hermes.exe").write_bytes(pe())
    (d / "resources" / "pty.node").write_bytes(pe())
    (d / "resources" / "app.asar").write_bytes(b"not a program")
    return d


def test_a_windows_x64_folder_passes(app):
    from rurbot import desktop_windows

    assert desktop_windows.check_app(app) == 2


@pytest.mark.parametrize("name,content", [
    ("resources/linux.node", b"\x7fELF" + bytes(60)),
    ("resources/helper", b"\x7fELF" + bytes(60)),  # no suffix: still a Linux program
    ("resources/mac.node", b"\xcf\xfa\xed\xfe" + bytes(60)),
    ("resources/x86.dll", pe(0x014C)),
    ("resources/arm.exe", pe(0xAA64)),
    ("resources/broken.dll", b"MZ"),
])
def test_anything_else_is_refused(app, name, content):
    from rurbot import desktop_windows

    (app / name).write_bytes(content)
    with pytest.raises(RurbotError, match=name.rsplit("/", 1)[1]):
        desktop_windows.check_app(app)


def test_the_program_must_be_at_the_top(app):
    from rurbot import desktop_windows

    (app / "Hermes.exe").rename(app / "resources" / "Hermes.exe")
    with pytest.raises(RurbotError, match="Hermes.exe"):
        desktop_windows.check_app(app)


def test_artifact_name_follows_the_target():
    assert desktop.artifact_name(COMMIT, "windows-x86_64") == "rurbot-desktop-a6a705983d77-windows-x86_64.tar.gz"


def test_build_packs_the_windows_folder(app, tmp_path, monkeypatch):
    from rurbot import desktop_brand, desktop_windows

    paths = Paths(tmp_path / ".rurbot")
    st = state_mod.load(paths.state_file)
    st["hermes"]["commit"] = COMMIT
    monkeypatch.setattr(desktop.shutil, "which", lambda tool: f"/usr/bin/{tool}")
    monkeypatch.setattr(desktop_brand, "apply", lambda d: {"assets": 0, "edits": 0, "words": 0, "missing": []})
    monkeypatch.setattr(desktop_brand, "restore", lambda d: None)
    monkeypatch.setattr(desktop_windows, "pack", lambda p: app)
    monkeypatch.setattr(hermes, "hermes", lambda *a, **k: pytest.fail("the Linux build ran"))
    monkeypatch.setattr(desktop_notices, "write_license_folder", lambda *a: 1)
    out = desktop.build(paths, st, target="windows-x86_64")
    assert out.name == "rurbot-desktop-a6a705983d77-windows-x86_64.tar.gz"
    with tarfile.open(out) as tf:
        assert "rurbot-desktop-a6a705983d77/Hermes.exe" in tf.getnames()


def test_an_unknown_target_is_refused(tmp_path):
    paths = Paths(tmp_path / ".rurbot")
    with pytest.raises(RurbotError, match="darwin-arm64"):
        desktop.build(paths, state_mod.load(paths.state_file), target="darwin-arm64")
