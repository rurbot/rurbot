---
name: rurbot-memory-wiki
description: Write or update a page in the user's wiki (their authoritative long-term canon) when they state a durable fact, preference, project detail or person.
---
# Memory wiki

The wiki is Markdown in git inside the rurbot memory repository (`wiki/`). It outranks anything
inferred from conversation and is indexed into memory nightly (or immediately with `rurbot wiki`).

When to use: the user states something durable ("I always…", "my server X runs…", "project Y is
now…", "Maria is my accountant"), corrects you, or asks you to remember something important.

1. Ask once: "Should I add that to your wiki?" unless the user already asked you to remember it.
2. Choose the folder: `me/` (identity, preferences, standing instructions), `people/`, `projects/`,
   `concepts/`, `sources/`, `synthesis/`. One topic per page; file names in kebab-case.
3. Update an existing page rather than creating a near-duplicate. Keep the front matter
   (`type`, `status`, `aliases`) and write plain, dated bullet points for changes.
4. Never write secrets (passwords, keys, tokens, recovery codes). Write where the secret is kept instead.
5. Run `rurbot wiki` so the change is indexed now, and tell the user which page you changed.
