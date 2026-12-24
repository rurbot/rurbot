#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Write the public repository's name everywhere it's needed, once, before the first release.

    python3 tools/set-repository.py OWNER/REPO

Sets where `rurbot update` and the installers download from (the `stable` branch of
github.com/OWNER/REPO), and replaces the OWNER/REPO placeholder in the docs."""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOCS = ["README.md", "SECURITY.md", "CONTRIBUTING.md", "TRADEMARKS.md", "CHANGELOG.md",
        ".github/ISSUE_TEMPLATE/config.yml"]


def main() -> int:
    if len(sys.argv) != 2 or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}", sys.argv[1]):
        print(__doc__)
        return 2
    repo = sys.argv[1]
    edits = [
        ("src/rurbot/release.py", r'^REPOSITORY = "[^"]*"', f'REPOSITORY = "{repo}"'),
        ("install/install.sh", r'^REPOSITORY="[^"]*"', f'REPOSITORY="{repo}"'),
        ("install/install.ps1", r'^\$Repository = "[^"]*"', f'$Repository = "{repo}"'),
    ]
    for rel, pat, new in edits:
        f = ROOT / rel
        text, n = re.subn(pat, new.replace("\\", "\\\\"), f.read_text(), count=1, flags=re.M)
        if n != 1:
            print(f"✗ {rel}: the REPOSITORY line wasn't found")
            return 1
        f.write_text(text)
        print(f"✓ {rel}")
    for rel in DOCS:
        f = ROOT / rel
        if f.exists() and "OWNER/REPO" in f.read_text():
            f.write_text(f.read_text().replace("OWNER/REPO", repo))
            print(f"✓ {rel}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
