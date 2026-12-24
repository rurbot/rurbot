#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Pin a desktop app build in the bundle: its download address (a GitHub release file) and checksum.

    python3 tools/pin-desktop.py dist/rurbot-desktop-<commit12>-linux-x86_64.tar.gz v0.1.0-alpha.1

Upload the same file to that release, with the same name. Installs and updates then download it and
refuse it if a single byte differs; an install with an older build of the app replaces it."""
import hashlib
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
from rurbot import release  # noqa: E402

BUNDLE = ROOT / "src/rurbot/data/bundle.toml"


def main() -> int:
    if len(sys.argv) != 3:
        print(__doc__)
        return 2
    art, tag = Path(sys.argv[1]), sys.argv[2]
    m = re.fullmatch(r"rurbot-desktop-[0-9a-f]{12}-(linux|darwin|windows)-(x86_64|arm64)\.tar\.gz", art.name)
    if not m or not art.is_file():
        print(f"✗ {art}: not a desktop build made by tools/build-desktop.sh")
        return 1
    if not release.REPOSITORY:
        print("✗ run tools/set-repository.py OWNER/REPO first")
        return 1
    sha = hashlib.sha256(art.read_bytes()).hexdigest()
    key = f"{m.group(1)}-{m.group(2)}"
    section = (f"[desktop.{key}]\n"
               f'url = "{release.release_url(tag, art.name)}"\n'
               f'sha256 = "{sha}"\n')
    text = BUNDLE.read_text()
    pat = re.compile(rf"^\[desktop\.{re.escape(key)}\]\n(?:[^\[\n].*\n|\n)*", re.M)
    text = pat.sub(section + "\n", text, count=1) if pat.search(text) else text.rstrip("\n") + "\n\n" + section
    BUNDLE.write_text(text)
    print(f"✓ bundle.toml: desktop {key} -> {release.release_url(tag, art.name)} ({sha[:12]}…)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
