# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Make English text speakable for a lexicon-based TTS (Kokoro skips anything not in its lexicon, e.g. digits).

Pure standard library: copied next to the voice server and unit-tested on its own."""

from __future__ import annotations

import re

_ONES = ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve",
         "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen"]
_TENS = ["", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]
_SCALES = [(10**12, "trillion"), (10**9, "billion"), (10**6, "million"), (1000, "thousand")]
_ORD = {"one": "first", "two": "second", "three": "third", "five": "fifth", "eight": "eighth", "nine": "ninth",
        "twelve": "twelfth"}


def _below_1000(n: int) -> str:
    words = []
    if n >= 100:
        words.append(f"{_ONES[n // 100]} hundred")
        n %= 100
    if n >= 20:
        words.append(_TENS[n // 10] + (f"-{_ONES[n % 10]}" if n % 10 else ""))
    elif n or not words:
        words.append(_ONES[n])
    return " ".join(words)


def number(n: int) -> str:
    if n < 0:
        return "minus " + number(-n)
    if n < 1000:
        return _below_1000(n)
    for value, name in _SCALES:
        if n >= value:
            head, rest = divmod(n, value)
            return f"{number(head)} {name}" + (f" {number(rest)}" if rest else "")
    return str(n)


def ordinal(n: int) -> str:
    words = number(n)
    last = re.split(r"([ -])", words)
    tail = last[-1]
    if tail in _ORD:
        tail = _ORD[tail]
    elif tail.endswith("y"):
        tail = tail[:-1] + "ieth"
    else:
        tail += "th"
    return "".join(last[:-1]) + tail


def year(n: int) -> str:
    hi, lo = divmod(n, 100)
    if lo == 0:
        return f"{number(hi)} hundred"
    if hi % 10 == 0 and lo < 10:          # 2005 -> two thousand five
        return number(n)
    return f"{number(hi)} {'oh ' + number(lo) if lo < 10 else number(lo)}"


def _time(m: re.Match) -> str:
    h, mi = int(m.group(1)), int(m.group(2))
    ampm = (m.group(3) or "").lower().replace(".", "")
    spoken = number(h) + (" o'clock" if mi == 0 and not ampm else "" if mi == 0 else
                          f" oh {number(mi)}" if mi < 10 else f" {number(mi)}")
    return spoken + (f" {' '.join(ampm.upper())}" if ampm else "")


def _decimal(m: re.Match) -> str:
    whole, frac = m.group(1).replace(",", ""), m.group(2)
    return f"{number(int(whole))} point {' '.join(_ONES[int(d)] for d in frac)}"


def normalize_en(text: str) -> str:
    t = text
    t = re.sub(r"\b(\d{1,2}):(\d{2})\s*([AaPp]\.?[Mm]\b)?", _time, t)
    t = re.sub(r"\b(\d{1,3}(?:,\d{3})+|\d+)\.(\d+)\b", _decimal, t)
    t = re.sub(r"\$(\d{1,3}(?:,\d{3})+|\d+)\b", lambda m: f"{number(int(m.group(1).replace(',', '')))} dollars", t)
    t = re.sub(r"\b(\d{1,3}(?:,\d{3})+|\d+)\s?%", lambda m: f"{number(int(m.group(1).replace(',', '')))} percent", t)
    t = re.sub(r"\b(\d+)(st|nd|rd|th)\b", lambda m: ordinal(int(m.group(1))), t)
    t = re.sub(r"\b(1[1-9]\d\d|20\d\d)\b(?![,.]\d)", lambda m: year(int(m.group(1))), t)
    t = re.sub(r"\b\d{1,3}(?:,\d{3})+\b", lambda m: number(int(m.group(0).replace(",", ""))), t)
    t = re.sub(r"\b\d{1,12}\b", lambda m: number(int(m.group(0))) if len(m.group(0)) < 7 or m.group(0)[0] != "0"
               else " ".join(_ONES[int(d)] for d in m.group(0)), t)
    t = t.replace("&", " and ").replace("°C", " degrees Celsius").replace("°F", " degrees Fahrenheit")
    return re.sub(r"[ \t]{2,}", " ", t)
