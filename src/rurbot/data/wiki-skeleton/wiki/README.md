# Wiki — your canon

Plain Markdown pages, one topic per page, in these folders:

- `me/` — who you are, your preferences, standing instructions (`identity.md` is created at install)
- `people/` — people and organisations
- `projects/` — one page per project: objective, next action, decisions, links. The assistant starts a
  project page only after you agree; rurbot gives it an id so the page can be renamed or moved
- `concepts/` — ideas and definitions you care about
- `sources/` — notes on things you read
- `synthesis/` — your conclusions across sources

Every page here is indexed into memory (`rurbot wiki sync`, also nightly) and outranks anything the
assistant inferred from conversation. The pages in `me/` are also read straight from these files at the start
of every chat, so a correction there counts even when memory is down. Each page is versioned in git (nightly,
and right before the assistant edits it), so an earlier version can always be brought back.

Optional front matter on any page:

```
---
status: active
aliases: [rurbot, the agent project]
---
```

A project page also carries `type: Project` and its `id` (for example `id: p-1a2b3c4d`); keep both when you edit it.
