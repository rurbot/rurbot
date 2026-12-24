<!--
SPDX-FileCopyrightText: 2026 rurbot contributors
SPDX-License-Identifier: GPL-3.0-or-later
-->
# Changelog

## 0.1.0a2 (first public release, Linux)

An early test version, released on 24 December 2026. What it does:

**Install and everyday use**

- One command installs it on Linux and asks which AI service to use. The assistant asks the rest in
  the first conversation.
- Talk with it in a desktop app (Hermes' app with rurbot's name and look) or in a terminal.
- **rurbot Repair**, a page in your web browser, works without the app and without the AI. It checks and fixes the
  installation, changes the AI service, restores a backup, installs updates and goes back from one.
- The assistant manages its own settings, rules, packs and backups. `rurbot self undo` reverses one of those changes
  and leaves your other edits alone.

**Memory**

- Long-term memory with Hindsight, plus a memory folder you own: plain text pages with their history in git.
- Your own pages count for more than what the AI concluded, and reach the assistant even while the memory server
  is down.
- A project is one page, started only after you agree.
- You choose separately which AI service extracts facts for the memory, or `none`.

**Safety**

- A Linux lock limits what the assistant's commands, code, file tools and browser helper can reach: its own folder,
  your memory pages and folders you share. It needs Linux 6.2 or newer. It does not block the internet, and it does
  not cover Hermes itself or the packs' own programs.
- The assistant asks before sensitive actions. Restoring, uninstalling, changing the AI service and going back a
  version are yours only.
- AI services that bill per use need a monthly limit, and rurbot stops at it.

**Backups and updates**

- Encrypted backups with a recovery key, and restore on another computer.
- Updates install exactly the version you approved, are checked afterwards, and can be rolled back.

**Packs you can add:** web search, browser, voice, Bulgarian voice, coding, Linux administration, computer use,
local models, model gateway, always-on and skill improvement.

**Not in this version**

- Forgetting is switched off, because it could delete the wrong things.
- There is one memory for everything; separate project memories don't exist yet.
- Linux only. See [Known limits](README.md#known-limits) for what hasn't been tested.
