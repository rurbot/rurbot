# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

import pytest

from rurbot.packs.voice_text import from_espeak, normalize_en, number, ordinal, sounds, year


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
    ("It costs $1,234.50", "It costs one thousand two hundred thirty-four point five zero dollars"),
    ("It costs $1,200, or $5.", "It costs one thousand two hundred dollars, or five dollars."),
    ("12.5% more", "twelve point five percent more"),
    ("an x86 build, IPv4, 16GB", "an x eighty-six build, IPv four, sixteen GB"),  # digits next to letters
])
def test_normalize(text, expect):
    assert normalize_en(text) == expect
    assert not any(c.isdigit() for c in normalize_en(text))


WORDS = {"she": "SHE", "said": "SAID", "good": "GOOD", "morning": "MORNING", "settings": "SETTINGS", "cafe": "CAFE",
         "don't": "DONT", "well-known": "WELLKNOWN", "g": "G", "p": "P", "u": "U"}


@pytest.mark.parametrize("text,expect", [
    ('She said "good morning"', 'SHE SAID "GOOD MORNING"'),     # the engine skipped a word that touches a mark
    ("(good) [good] good/morning", "(GOOD) GOOD GOOD MORNING"),
    ("Don’t", "DONT"),
    ("Café, well-known", "CAFE, WELLKNOWN"),
    ("good-morning", "GOOD MORNING"),
    ("She outwits Kubernetes.", "SHE <outwits> <Kubernetes>."),  # not in the word list: eSpeak says it
    ("Müller’s", "<Müller's>"),
    ("good 你好 Здравей 👍 morning", "GOOD MORNING"),            # nothing an English voice could say
])
def test_no_word_is_left_out(text, expect):
    assert sounds(text, WORDS, lambda w: f"<{w}>") == [expect]


def test_words_are_spelled_without_espeak():
    assert sounds("good GPU", WORDS) == ["GOOD G P U"]


def test_one_string_of_sounds_per_sentence():
    assert sounds("She said. Good morning!\n\nSettings", WORDS) == ["SHE SAID.", "GOOD MORNING!", "SETTINGS"]
    assert sounds("👍\n", WORDS) == []


@pytest.mark.parametrize("espeak,kokoro", [
    ("kˌuːbɚnˈɛɾiːz", "kˌubəɹnˈɛTiz"), ("a^ʊtwˈɪts", "Wtwˈɪts"), ("ɹˈɜːbɑːt", "ɹˈɜɹbɑt"), ("d^ʒˌiːpˌiːjˈuː", "ʤˌipˌijˈu"),
    ("lˈo^ʊkɐlhˌo^ʊst", "lˈOkəlhˌOst"), ("kˈʌzn\u0329", "kˈʌzᵊn"), ("bˈʌʔn\u0329", "bˈʌtn")])
def test_espeaks_sounds_in_kokoros_alphabet(espeak, kokoro):
    assert from_espeak(espeak) == kokoro
