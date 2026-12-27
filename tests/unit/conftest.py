# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later
import sys

import pytest

from rurbot import proc


def pytest_collection_modifyitems(items):
    """@pytest.mark.linux: about the file lock, systemd, menu entries, shell scripts and links as Linux has them."""
    for item in items:
        if sys.platform == "win32" and item.get_closest_marker("linux"):
            item.add_marker(pytest.mark.skip(reason="only on Linux"))


@pytest.fixture(autouse=True)
def plain_output(monkeypatch):
    """`--json` applies to the whole process, so a test that uses it would change the output of those after it."""
    monkeypatch.setattr(proc, "_JSON", False)


@pytest.fixture(autouse=True)
def own_user_folder(monkeypatch, tmp_path):
    """Tests set HOME, which Windows' Python doesn't look at: without this they would use the real user folder there."""
    if sys.platform == "win32":
        monkeypatch.setenv("USERPROFILE", str(tmp_path))
