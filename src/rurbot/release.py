# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Where rurbot is published. `tools/set-repository.py OWNER/REPO` fills this in (and the same address in
install/install.sh, install/install.ps1 and README.md) before a release."""

REPOSITORY = "rurbot/rurbot"  # "owner/repo" on GitHub; empty means not published
CHANNEL = "stable"       # the branch users install and update from; it only moves when a release is made
# where "Report a problem" sends the reports of invited testers; empty: not offered
REPORTS = "https://rurbot.com/report-a-bug/"
EMAIL = "bugs@rurbot.com"  # where everybody can send a saved report; empty: not offered


def default_source() -> str:
    if not REPOSITORY:
        return "git+https://example.invalid/rurbot.git@" + CHANNEL
    return f"git+https://github.com/{REPOSITORY}.git@{CHANNEL}"


def release_url(tag: str, asset: str) -> str:
    return f"https://github.com/{REPOSITORY}/releases/download/{tag}/{asset}" if REPOSITORY else ""
