# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""English text as the sounds the voice model (Kokoro) reads: numbers become words, words are looked up in its word
list, and eSpeak NG says the ones that aren't there. The speech engine itself would leave those out.

Pure standard library: copied next to the voice server and unit-tested on its own."""

from __future__ import annotations

import re
import unicodedata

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
    t = re.sub(r"\b(\d+)(st|nd|rd|th)\b", lambda m: ordinal(int(m.group(1))), t)
    t = re.sub(r"(?<=[^\W\d])(?=\d)|(?<=\d)(?=[^\W\d])", " ", t)  # x86, 16GB
    t = re.sub(r"\$(\d+(?:,\d{3})*(?:\.\d+)?)", r"\1 dollars", t)
    t = re.sub(r"(?<=\d)\s?%", " percent", t)
    t = re.sub(r"\b(\d{1,3}(?:,\d{3})+|\d+)\.(\d+)\b", _decimal, t)
    t = re.sub(r"\b(1[1-9]\d\d|20\d\d)\b(?![,.]\d)", lambda m: year(int(m.group(1))), t)
    t = re.sub(r"\b\d{1,3}(?:,\d{3})+\b", lambda m: number(int(m.group(0).replace(",", ""))), t)
    t = re.sub(r"\b\d{1,12}\b", lambda m: number(int(m.group(0))) if len(m.group(0)) < 7 or m.group(0)[0] != "0"
               else " ".join(_ONES[int(d)] for d in m.group(0)), t)
    t = t.replace("&", " and ").replace("°C", " degrees Celsius").replace("°F", " degrees Fahrenheit")
    return re.sub(r"[ \t]{2,}", " ", t)


WORD = re.compile(r"[^\W\d_]+(?:['’-][^\W\d_]+)*")
MARKS = ' ;:,.!?—…"()“”'  # what the voice model reads as pauses and tone


def sounds(text: str, words: dict[str, str], say=None) -> list[str]:
    """The sounds of normalized text, one string per sentence. `say` pronounces a word that isn't in `words`;
    without it the word is spelled."""
    def word(w: str) -> str:
        w = w.replace("’", "'")
        plain = "".join(c for c in unicodedata.normalize("NFKD", w) if not unicodedata.combining(c))
        for known in (w.lower(), plain.lower()):
            if known in words:
                return words[known]
        if "-" in w:
            return " ".join(word(part) for part in w.split("-"))
        if not re.search("[A-Za-z]", plain):
            return ""  # another alphabet
        return say(w) if say else " ".join(words[c] for c in plain.lower() if c in words)

    out = []
    for sentence in re.split(r"(?<=[.!?…])\s+|\n+", unicodedata.normalize("NFC", text)):
        read = "".join(word(part) if WORD.fullmatch(part) else "".join(c if c in MARKS else " " for c in part)
                       for part in re.split(f"({WORD.pattern})", sentence))
        if read.strip(MARKS):
            out.append(" ".join(read.split()))
    return out


# SPDX-SnippetBegin
# SPDX-SnippetCopyrightText: 2025 hexgrad (misaki, https://github.com/hexgrad/misaki); changed by rurbot contributors
# SPDX-License-Identifier: Apache-2.0
_ESPEAK = [("ʔˌn\u0329", "ʔn"), ("ʔn\u0329", "ʔn"), ("a^ɪ", "I"), ("a^ʊ", "W"), ("d^ʒ", "ʤ"), ("e^ɪ", "A"), ("t^ʃ", "ʧ"),
           ("ɔ^ɪ", "Y"), ("ə^l", "ᵊl"), ("ʲo", "jo"), ("ʲə", "jə"), ("ʲ", ""), ("ɚ", "əɹ"), ("r", "ɹ"), ("x", "k"), ("ç", "k"),
           ("ɐ", "ə"), ("ɬ", "l"), ("e", "A"), ("\u0303", ""), ("o^ʊ", "O"), ("ɜːɹ", "ɜɹ"), ("ɜː", "ɜɹ"), ("ɪə", "iə"),
           ("ː", ""), ("o", "ɔ"), ("ɾ", "T"), ("ʔ", "t")]


def from_espeak(ipa: str) -> str:
    """eSpeak's American English (with ^ inside a double sound) in the alphabet Kokoro learned."""
    ipa = re.sub("(\\S)\u0329", "ᵊ\\1", _replace(ipa, _ESPEAK[:2]))
    return _replace(ipa, _ESPEAK[2:]).replace("^", "").strip()
# SPDX-SnippetEnd


def _replace(text: str, pairs: list[tuple[str, str]]) -> str:
    for old, new in pairs:
        text = text.replace(old, new)
    return text
