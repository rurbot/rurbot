#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Generate rurbot's brand assets from one geometry: SVG logos, app icons (PNG/ICO/ICNS) and terminal art.

The mark is the name read as a face: two R's for eyes and a U for the mouth, on a paper tile. The palette
and the way the letters are built (a stem with a solid flag for the R's bowl, a square-cut U, hard angles)
take their cue from the public-domain 1920 first-edition cover of Karel Čapek's play R.U.R. (Aventinum,
Prague), which coined the word "robot". Nothing is traced from it; see src/rurbot/data/brand/SOURCES.md.
Needs a headless Chromium (to render SVG) and Pillow. Outputs go to src/rurbot/data/brand/.

    python3 tools/brand/make_brand.py [--preview DIR]
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "src" / "rurbot" / "data" / "brand"

# palette (from the 1920 cover: charcoal ground, kraft-paper squares, cream rules)
INK = "#2F2C29"      # charcoal: icon ground, letters on paper
KRAFT = "#D6C4A2"    # paper tile, wordmark on dark
CREAM = "#EADDC2"    # thin rules, light surfaces
SLATE = "#5E5850"    # muted text
UMBER = "#A9875A"    # wordmark in terminals (reads on dark and light backgrounds)
# kept names used further down
MOSS, LICHEN, PAPER, BARK, LEAF = INK, KRAFT, CREAM, INK, UMBER


def poly(pts) -> str:
    return "M" + " L".join(f"{x:g} {y:g}" for x, y in pts) + " Z"


# --------------------------------------------------------------------------- letters (cap height 100)
# Each glyph: (advance width, [subpaths]); subpaths are polygons, holes use evenodd.
LETTERS = {
    # stem, a solid flag for the bowl, and a separate slanted leg (a stencil gap between flag and leg)
    "R": (80, [poly([(0, 0), (22, 0), (22, 100), (0, 100)]),
               poly([(22, 0), (74, 3), (68, 46), (22, 48)]),
               poly([(30, 56), (54, 56), (82, 100), (57, 100)])]),
    # square cup; the right stem starts a little lower, as hand-cut letters do
    "U": (70, [poly([(0, 0), (22, 0), (22, 78), (46, 78), (46, 8), (68, 8), (68, 100), (0, 100)])]),
    "B": (76, [poly([(0, 0), (58, 0), (72, 12), (72, 38), (62, 48), (76, 60), (76, 88), (64, 100), (0, 100)]),
               poly([(22, 18), (50, 18), (50, 38), (22, 38)]),
               poly([(22, 60), (54, 60), (54, 82), (22, 82)])]),
    "O": (76, [poly([(14, 0), (62, 0), (76, 14), (76, 86), (62, 100), (14, 100), (0, 86), (0, 14)]),
               poly([(22, 22), (54, 22), (54, 78), (22, 78)])]),
    "T": (78, [poly([(0, 0), (78, 0), (70, 20), (50, 20), (50, 100), (28, 100), (28, 20), (0, 20)])]),
}
TRACK = 16


def glyph(ch: str, color: str, x: float = 0, y: float = 0, s: float = 1) -> str:
    _, paths = LETTERS[ch]
    return (f'<path transform="translate({x:g} {y:g}) scale({s:g})" fill="{color}" fill-rule="evenodd" '
            f'd="{" ".join(paths)}"/>')


def wordmark_body(color: str, text: str = "RURBOT") -> tuple[str, int]:
    x, parts = 0, []
    for ch in text:
        parts.append(glyph(ch, color, x))
        x += LETTERS[ch][0] + TRACK
    return "".join(parts), x - TRACK


def wordmark_svg(color: str, height: int = 120) -> str:
    body, width = wordmark_body(color)
    w = round(height * (width + 16) / 116)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{height}" viewBox="-8 -8 {width + 16} 116">'
            f'{body}</svg>')


# --------------------------------------------------------------------------- the mark (1024 canvas)
# a hand-cut paper tile, a little off-square, turned slightly
TILE = [(150, 168), (878, 140), (866, 868), (162, 884)]
WIDE_U = poly([(0, 0), (30, 0), (30, 52), (112, 52), (112, 8), (142, 8), (142, 84), (0, 84)])  # the mouth


def face_body(color: str) -> str:
    """Eyes: two R's; mouth: a wide U. Placed on the tile's centre."""
    return (glyph("R", color, 300, 272, 2.0) + glyph("R", color, 556, 264, 2.0)
            + f'<path transform="translate(370 612) scale(2.0)" fill="{color}" d="{WIDE_U}"/>')


def mark_svg(ground: str | None, tile: str, face: str, size: int = 1024) -> str:
    g = f'<rect x="40" y="40" width="944" height="944" rx="150" fill="{ground}"/>' if ground else ""
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{size}" height="{size}" viewBox="0 0 1024 1024">'
            f'{g}<path d="{poly(TILE)}" fill="{tile}"/>{face_body(face)}</svg>')


def face_svg(color: str, size: int = 1024) -> str:
    """The face alone (for masks and placing on any background), cropped to its own box."""
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{size}" height="{size * 548 // 452}" '
            f'viewBox="284 248 452 548">{face_body(color)}</svg>')


def lockup_svg(text_color: str, ground: str | None = INK, tile: str = KRAFT, face: str = INK,
               height: int = 256) -> str:
    words, width = wordmark_body(text_color)
    mark_h = 180  # in wordmark units (cap height 100)
    s = mark_h / 1024
    g = f'<rect x="40" y="40" width="944" height="944" rx="150" fill="{ground}"/>' if ground else ""
    mark = (f'<g transform="translate(0 {50 - mark_h / 2}) scale({s:g})">{g}<path d="{poly(TILE)}" fill="{tile}"/>'
            f'{face_body(face)}</g>')
    gap = 30
    total_w = mark_h + gap + width + 8
    vb_y, vb_h = 50 - mark_h / 2 - 4, mark_h + 8
    w = round(height * total_w / vb_h)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{height}" '
            f'viewBox="-4 {vb_y:g} {total_w + 4} {vb_h}">{mark}<g transform="translate({mark_h + gap} 0)">{words}</g></svg>')


# --------------------------------------------------------------------------- rendering
def chromium() -> str:
    for c in ("chromium", "chromium-browser", "google-chrome"):
        if shutil.which(c):
            return c
    sys.exit("needs chromium or google-chrome to render SVG")


def render(svg_file: Path, png: Path, w: int, h: int) -> None:
    with tempfile.TemporaryDirectory() as prof:
        subprocess.run([chromium(), "--headless=new", "--disable-gpu", "--no-first-run", f"--user-data-dir={prof}",
                        "--hide-scrollbars", "--default-background-color=00000000", f"--window-size={w},{h}",
                        f"--screenshot={png}", svg_file.as_uri()], check=True, capture_output=True)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    files = {
        "mark.svg": mark_svg(INK, KRAFT, INK),
        "mark-paper.svg": mark_svg(None, KRAFT, INK),
        "face.svg": face_svg(KRAFT),
        "face-mono.svg": face_svg("#000000"),
        "face-mask.svg": face_svg("#FFFFFF"),  # luminance masks (white shows)
        "wordmark.svg": wordmark_svg(INK),
        "wordmark-dark.svg": wordmark_svg(KRAFT),
        "lockup.svg": lockup_svg(INK),
        "lockup-dark.svg": lockup_svg(KRAFT, ground=None),
    }
    for name, svg in files.items():
        (OUT / name).write_text(svg + "\n")
    if "--preview" in sys.argv:
        preview(Path(sys.argv[sys.argv.index("--preview") + 1]))
        return
    rasters()
    terminal_art()
    print(f"brand assets written to {OUT.relative_to(ROOT)}")


# --------------------------------------------------------------------------- icons
def _render_svg(svg: str, w: int, h: int):
    from PIL import Image
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "a.svg"
        f.write_text(svg)
        png = Path(d) / "a.png"
        render(f, png, w, h)
        return Image.open(png).convert("RGBA").copy()


def rasters() -> None:
    from PIL import Image
    icons = OUT / "icons"
    icons.mkdir(exist_ok=True)
    big = _render_svg(mark_svg(INK, KRAFT, INK), 1024, 1024)
    light = _render_svg(mark_svg(None, KRAFT, INK), 1024, 1024)
    big.save(icons / "icon.png")
    light.save(icons / "icon-light.png")
    for s in (16, 24, 32, 48, 64, 128, 256, 512):
        big.resize((s, s), Image.LANCZOS).save(icons / f"icon-{s}.png")
    sizes = [(s, s) for s in (16, 24, 32, 48, 64, 128, 256)]
    big.save(icons / "icon.ico", sizes=sizes)
    big.save(icons / "icon.icns")
    # the desktop app's brand badge (update and first-run screens)
    big.resize((256, 256), Image.LANCZOS).save(icons / "badge.png")
    # the face alone, wide canvas, for the app's "connecting" animation (replaces a 1440x779 wing)
    face = _render_svg(face_svg(KRAFT, 440), 440, 440 * 548 // 452)
    canvas = Image.new("RGBA", (1440, 779), (0, 0, 0, 0))
    canvas.alpha_composite(face, ((1440 - face.width) // 2, (779 - face.height) // 2))
    canvas.save(icons / "face-wide.png")
    # the default agent avatar in the app (shown in a circle): kraft paper, ink face
    face = _render_svg(face_svg(INK, 150), 150, 150 * 548 // 452)
    avatar = Image.new("RGBA", (256, 256), KRAFT)
    avatar.alpha_composite(face, ((256 - face.width) // 2, (256 - face.height) // 2 + 4))
    avatar.convert("RGB").save(icons / "avatar.png")


# --------------------------------------------------------------------------- terminal art
def _hex(c):
    return "#{:02X}{:02X}{:02X}".format(*c[:3])


def _quantize(img, palette: list[str], alpha_cut: int = 110):
    """Each pixel -> index into palette, or None where (mostly) transparent."""
    pal = [tuple(int(h[i:i + 2], 16) for i in (1, 3, 5)) for h in palette]
    px = img.load()
    grid = []
    for y in range(img.height):
        row = []
        for x in range(img.width):
            r, g, b, a = px[x, y]
            if a < alpha_cut:
                row.append(None)
                continue
            row.append(min(range(len(pal)), key=lambda i: sum((v - w) ** 2 for v, w in zip((r, g, b), pal[i]))))
        grid.append(row)
    return grid


def _halfblocks(grid, palette: list[str], markup: bool = True, keep: set[int] | None = None) -> str:
    """Two pixel rows per text line with ▀/▄/█. Rich markup colours, or plain shapes when markup=False
    (then only palette indices in `keep` are drawn, so a face can show as gaps in its pebble)."""
    if len(grid) % 2:
        grid = grid + [[None] * len(grid[0])]
    lines = []
    for y in range(0, len(grid), 2):
        cells = []
        for top, bot in zip(grid[y], grid[y + 1]):
            if not markup:
                t_on = top is not None and top in keep
                b_on = bot is not None and bot in keep
                cells.append(("", "█" if t_on and b_on else "▀" if t_on else "▄" if b_on else " "))
                continue
            if top is None and bot is None:
                cells.append(("", " "))
            elif top == bot:
                cells.append((palette[top], "█"))
            elif bot is None:
                cells.append((palette[top], "▀"))
            elif top is None:
                cells.append((palette[bot], "▄"))
            else:
                cells.append((f"{palette[top]} on {palette[bot]}", "▀"))
        out, style, run = [], None, ""
        for st, ch in cells + [(None, "")]:
            if st != style:
                if run:
                    out.append(f"[{style}]{run}[/]" if style else run)
                style, run = st, ""
            run += ch
        lines.append("".join(out).rstrip())
    while lines and not lines[-1].strip():
        lines.pop()
    return "\n".join(lines)


# The face at terminal size is drawn by hand (downsampling the vector blurs the R's).
# K = paper tile, I = ink (the face), . = background. 28 x 26 pixels = 28 columns x 13 lines.
HERO = """
..KKKKKKKKKKKKKKKKKKKKKKKKK.
.KKKKKKKKKKKKKKKKKKKKKKKKKK.
.KKKKKKKKKKKKKKKKKKKKKKKKKK.
.KKKKKKKKKKKKKKKKKKKKKKKKKK.
.KKKKKKKKKKKKKKKKKKKKKKKKKK.
.KKKKIIIIIIIKKKKKIIIIIIIKKK.
.KKKKIIIIIIIKKKKKIIIIIIIKKK.
.KKKKIIIIIIKKKKKKIIIIIIKKKK.
.KKKKIIIIIIKKKKKKIIIIIIKKKK.
.KKKKIIKKKKKKKKKKIIKKKKKKKK.
.KKKKIIKIIKKKKKKKIIKIIKKKKK.
.KKKKIIKKIIKKKKKKIIKKIIKKKK.
.KKKKIIKKKIIKKKKKIIKKKIIKKK.
.KKKKIIKKKKIIKKKKIIKKKKIIKK.
.KKKKKKKKKKKKKKKKKKKKKKKKKK.
.KKKKKKKKKKKKKKKKKKKKKKKKKK.
.KKKKKKKKKKKKKKKKKKKKKKKKKK.
.KKKKKKIIKKKKKKKKKKKKKKKKKK.
.KKKKKKIIKKKKKKKKKKKIIKKKKK.
.KKKKKKIIKKKKKKKKKKKIIKKKKK.
.KKKKKKIIIIIIIIIIIIIIIKKKKK.
.KKKKKKIIIIIIIIIIIIIIIKKKKK.
.KKKKKKKKKKKKKKKKKKKKKKKKKK.
.KKKKKKKKKKKKKKKKKKKKKKKKKK.
.KKKKKKKKKKKKKKKKKKKKKKKKKK.
.KKKKKKKKKKKKKKKKKKKKKKKKK..
""".strip().splitlines()

# Pure 7-bit ASCII, for places that show only plain text (logs, code comments, old terminals).
ASCII = r"""
 .--------------.
 |   |"   |"    |
 |   |\   |\    |     R U R B O T
 |              |
 |   |______|   |
 '--------------'
""".strip("\n")


def _grid(rows: list[str], keys: dict[str, int | None]):
    return [[keys[c] for c in row] for row in rows]


def terminal_art() -> None:
    import re

    from PIL import Image
    pal = [KRAFT, INK]
    hero = _grid(HERO, {".": None, "K": 0, "I": 1})
    (OUT / "hero.txt").write_text(_halfblocks(hero, pal) + "\n")
    # banner (above the panel): the wordmark, 18 pixels tall = 9 lines
    words = wordmark_svg(UMBER, height=18 * 8)
    w = int(re.search(r'width="(\d+)"', words).group(1))
    img = _render_svg(words, w, 18 * 8).resize((round(w / 8), 18), Image.BOX)
    word_grid = _quantize(img, [UMBER])
    (OUT / "banner.txt").write_text(_halfblocks(word_grid, [UMBER]) + "\n")
    (OUT / "ascii.txt").write_text(ASCII + "\n")


def preview(tmp: Path) -> None:
    tmp.mkdir(parents=True, exist_ok=True)
    html = tmp / "sheet.html"

    def imgs(n, h):
        return f'<img src="{(OUT / n).as_uri()}" style="height:{h}px">'

    def row(bg, body):
        return f'<div style="display:flex;gap:36px;padding:30px;background:{bg};align-items:center">{body}</div>'

    html.write_text("<html><body style='margin:0'>"
                    + row("#FFFFFF", imgs("mark.svg", 240) + imgs("mark-paper.svg", 240) + imgs("mark.svg", 64)
                          + imgs("mark.svg", 32) + imgs("mark.svg", 16))
                    + row("#FFFFFF", imgs("lockup.svg", 110))
                    + row(INK, imgs("lockup-dark.svg", 110) + imgs("mark.svg", 64) + imgs("face.svg", 64))
                    + row("#1E1E1E", imgs("mark.svg", 48) + imgs("mark-paper.svg", 48) + imgs("wordmark-dark.svg", 40))
                    + "</body></html>")
    png = tmp / "sheet.png"
    render(html, png, 1400, 900)
    print(png)


if __name__ == "__main__":
    main()
