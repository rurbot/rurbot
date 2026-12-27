# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later
import pytest

from rurbot import proc


@pytest.fixture(autouse=True)
def plain_output(monkeypatch):
    """`--json` applies to the whole process, so a test that uses it would change the output of those after it."""
    monkeypatch.setattr(proc, "_JSON", False)
