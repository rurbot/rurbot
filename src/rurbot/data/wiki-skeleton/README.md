# rurbot memory

This folder is the assistant's long-term memory as plain files. It is yours: readable, editable,
versioned with git, and portable to any future agent.

| Folder | What it holds | Who writes it |
|---|---|---|
| `wiki/` | Your canon: facts about you, people, projects, concepts. Overrides anything inferred. | you (and the assistant, when you ask) |
| `profile/USER.md` | The current working summary of you that the assistant starts each session with | rurbot, nightly, from the memory engine |
| `pages/` | Pages the memory engine keeps up to date (profile, projects, environment, procedures) | memory engine, nightly export |
| `facts/` | Every extracted fact in an engine-independent JSONL format | rurbot, nightly export |
| `log/` | Conversation log with secrets redacted | rurbot, nightly |
| `skills/` | Skills the assistant created | the assistant (reviewed by its curator) |
| `proposals/` | Suggested upgrades and skill changes; nothing here is applied without you | the assistant |
| `reviews/` | Monthly "what I learned about you" reviews | rurbot |
| `metrics/` | Is the assistant actually learning? | rurbot |

Keep secrets out of these files. Redaction and the gitleaks hook catch common patterns, not everything.
Forgetting is disabled in this alpha. Correcting a note does not erase older copies or backups.
