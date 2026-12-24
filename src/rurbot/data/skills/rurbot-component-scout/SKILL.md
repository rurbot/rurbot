---
name: rurbot-component-scout
description: Research whether a better open-source project exists for one of rurbot's swappable parts and write a proposal (never install or change anything).
---
# Component scout

Use when the user asks "is there something better for X", when a monthly review is due, or when a
component keeps failing. You **propose**; the user decides; rurbot's conformance suite verifies.

1. Read the swap points: `rurbot` ships them in `swap-points.toml` (run `python -c "import rurbot,os;print(os.path.join(os.path.dirname(rurbot.__file__),'data','swap-points.toml'))"` to find the file). Pick ONE swap point.
2. Research current options (web search, GitHub releases, changelogs, security advisories, issue
   trackers). For each candidate record: licence, last release date, maintainers, stars trend,
   security history, platform support, and how it meets every `must` item of that swap point.
3. Be sceptical: prefer evidence (benchmarks, reproducible reports) over announcements. Note
   lookalike or typo-squatted repositories.
4. Write `proposals/components/<YYYY-MM-DD>-<swap-point>.md` in the rurbot memory repository with:
   current component, candidates table, recommendation (or "keep current"), risks, and the exact
   bundle change that would be tested (`rurbot sandbox <candidate-bundle.toml>`).
5. Tell the user the proposal exists. Do NOT run `rurbot sandbox`, `rurbot update apply`, or edit
   any configuration — those are the user's decisions.
