# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Disk space: checked before anything is downloaded, with the measured figure, and smaller for a repair."""
import subprocess
from pathlib import Path

import pytest

from rurbot import install, platform_info
from rurbot.proc import RurbotError
from rurbot.paths import Paths

INSTALL_SH = Path(__file__).resolve().parents[2] / "install" / "install.sh"


@pytest.fixture
def paths(tmp_path, monkeypatch):
    monkeypatch.setattr(platform_info, "has_libatomic", lambda: True)
    return Paths(tmp_path / ".rurbot")


def test_a_new_install_needs_the_measured_space_and_says_how_much_to_free(paths, monkeypatch):
    monkeypatch.setattr(platform_info, "disk_free_gb", lambda p: 4.1)
    with pytest.raises(RurbotError) as e:
        install.preflight(paths)
    assert "needs 8 GB" in str(e.value) and "Free up 3.9 GB" in str(e.value)


def test_a_repair_needs_much_less(paths, monkeypatch):
    paths.state_file.parent.mkdir(parents=True)
    paths.state_file.write_text("")
    monkeypatch.setattr(platform_info, "disk_free_gb", lambda p: 4.1)
    install.preflight(paths)  # an installed rurbot on a fullish disk can still be repaired


def test_the_shell_installer_uses_the_same_figures():
    text = INSTALL_SH.read_text()
    assert f"need={install.MIN_DISK_GB:.0f}" in text and f"need={install.MIN_DISK_REPAIR_GB:.0f}" in text


@pytest.mark.linux
def test_the_shell_installer_stops_before_downloading(tmp_path):
    fake = tmp_path / "bin"
    fake.mkdir()
    (fake / "df").write_text("#!/bin/sh\necho 'Filesystem 1024-blocks Used Available Capacity Mounted'\n"
                             "echo 'x 9999999 0 4299161 1% /'\n")  # 4.1 GB free
    (fake / "df").chmod(0o755)
    cp = subprocess.run(["bash", str(INSTALL_SH), "--source", str(tmp_path)], capture_output=True, text=True,
                        env={"PATH": f"{fake}:/usr/bin:/bin", "HOME": str(tmp_path)})
    assert cp.returncode == 1 and "only 4.1 GB free" in cp.stderr and "Free up 3.9 GB" in cp.stderr
    assert not (tmp_path / ".local").exists()  # nothing was downloaded or installed


@pytest.mark.parametrize("kept,asks", [(b"the same file", False), (b"another version", True)])
def test_a_file_that_is_already_here_and_checked_isnt_downloaded_again(tmp_path, monkeypatch, kept, asks):
    """An update stopped because GitHub refused (HTTP 429) an installer that lay in the cache with the right checksum."""
    import hashlib

    from rurbot import download
    asked = []
    monkeypatch.setattr(download, "_fetch_once", lambda url, dest, *a: asked.append(url) or dest)
    dest = tmp_path / "installer.ps1"
    dest.write_bytes(kept)
    want = hashlib.sha256(b"the same file").hexdigest()
    assert download.fetch("https://example.org/i.ps1", dest, want.upper()) == dest
    assert bool(asked) == asks
    download.fetch("https://example.org/i.ps1", dest)  # nothing to check it against: always fresh
    assert len(asked) == asks + 1
