# Where rurbot's look comes from

rurbot's name points back to *R.U.R. (Rossumovi Univerzální Roboti)*, Karel Čapek's 1920 play that
gave the world the word "robot". The logo, icons and terminal art in this folder were drawn new for
rurbot. Their palette and the way their letters are built take their cue from the first Czech edition
of the play, and nothing was traced or copied from it.

## Inspiration (public domain)

| Source | Published | Why it is public domain |
|---|---|---|
| Cover of the first edition, *R.U.R.*, Aventinum, Prague ([Wikimedia Commons](https://commons.wikimedia.org/wiki/File:Rosumovi_Univerz%C3%A1ln%C3%AD_Roboti_1920.jpg)) | 1920 | Published before 1931, so public domain in the United States. Commons lists the author as unknown. The cover is commonly credited to Josef Čapek, who died in 1945. EU protection ends 70 years after an anonymous publication, or 70 years after the author's death, so it ended by 2016 at the latest. |
| R.U.R. title mark from the same 1920 Aventinum edition ([Wikimedia Commons](https://commons.wikimedia.org/wiki/File:RUR_logo_(Aventinum_1920).jpg)) | 1920 | Same as above. |

**What rurbot takes:**
- **The cover's two tones:** a charcoal ground (`#2F2C29`) and kraft-paper squares (`#D6C4A2`), with cream (`#EADDC2`) for the thin rules.
- **The way its display letters are built:** an R made of a straight stem, a solid flag for its bowl and a separate slanted leg; a square-cut U; hard angles; a hand-cut, slightly off-square paper tile behind the letters.

**What rurbot does not take:**
- the cover's diagonal staircase layout
- the globe of the title mark
- any of its actual letter shapes: every rurbot letter is drawn from scratch in `tools/brand/make_brand.py`

rurbot's own idea is the face: two R's for eyes and a U for the mouth, so the mark reads as "RUR" and as a
robot's face at the same time.

## Considered and not used
- **Later posters and editions** (for example 1933 and 1939): too recent to be safely public domain everywhere.
- **The 1922 New York Times drawing by Edwin Marcus:** he died in 1961, so it's still protected in the EU.
- **The 1930s Federal Art Project poster.**
- **Production photographs and stage designs.** Even the early public-domain ones were left out, so that the only inspiration is the book itself.

## Files
- `mark.svg`: the app icon (charcoal frame, paper tile, ink face).
- `mark-paper.svg`: the tile without the frame.
- `face*.svg`: the face alone (`face-mask.svg` is white, for masks).
- `wordmark*.svg`, `lockup*.svg`: the name, alone and next to the mark.
- `icons/`: rendered PNG, ICO and ICNS files.
- `banner.txt`, `hero.txt`: terminal art in Rich markup, used by the rurbot skin.
- `ascii.txt`: plain 7-bit ASCII.

Regenerate everything with `python3 tools/brand/make_brand.py` (needs Chromium and Pillow).

## License

The files in this folder are shared under CC BY-SA 4.0 (`LICENSES/CC-BY-SA-4.0.txt`). Credit them as
"rurbot logo by the rurbot contributors, CC BY-SA 4.0". The name "rurbot" and this logo also work as the
project's marks, and [TRADEMARKS.md](../../../../TRADEMARKS.md) says how to use them.
