# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

import pytest

from rurbot.packs.voice_text import normalize_en, number, ordinal, year


@pytest.mark.parametrize("n,words", [(0, "zero"), (7, "seven"), (21, "twenty-one"), (100, "one hundred"),
                                     (1234, "one thousand two hundred thirty-four"), (2_000_005, "two million five")])
def test_number(n, words):
    assert number(n) == words


def test_ordinal_and_year():
    assert [ordinal(n) for n in (1, 2, 3, 12, 20, 21)] == ["first", "second", "third", "twelfth", "twentieth",
                                                           "twenty-first"]
    assert year(2026) == "twenty twenty-six" and year(1900) == "nineteen hundred" and year(2005) == "two thousand five"


@pytest.mark.parametrize("text,expect", [
    ("The server rebooted at 3:45 PM.", "The server rebooted at three forty-five P M."),
    ("Disk is 85% full", "Disk is eighty-five percent full"),
    ("pi is 3.14", "pi is three point one four"),
    ("It costs $1,200", "It costs one thousand two hundred dollars"),
    ("on the 21st of May 2026", "on the twenty-first of May twenty twenty-six"),
    ("port 8080 is open", "port eight thousand eighty is open"),
    ("meet at 9:05", "meet at nine oh five"),
])
def test_normalize(text, expect):
    assert normalize_en(text) == expect
    assert not any(c.isdigit() for c in normalize_en(text))
