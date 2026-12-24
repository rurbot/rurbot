# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""One parser for the rules edited by rurbot and read by the standalone Hermes plugin."""
import re


def section(lines: list[str]) -> range:
    """The lines rurbot manages: under "# Standing rules" up to the next heading. A page without that heading
    is the user's own list of rules, so all of it counts."""
    for i, ln in enumerate(lines):
        if ln.strip().lower() == "# standing rules":
            end = next((j for j in range(i + 1, len(lines)) if re.match(r"#{1,6}\s", lines[j])), len(lines))
            return range(i + 1, end)
    return range(len(lines))


def bullets(lines: list[str]) -> list[int]:
    return [i for i in section(lines) if lines[i].startswith("- ")]
