<!--
SPDX-FileCopyrightText: 2026 rurbot contributors
SPDX-License-Identifier: GPL-3.0-or-later
-->
# Security

## Reporting a problem

Please report security problems privately, through
[GitHub's private vulnerability reporting](https://github.com/rurbot/rurbot/security/advisories/new), not in
public issues. Include what you found, how to reproduce it, and which version (`rurbot --version`).

You'll get an answer within a week. Fixes are released on the `stable` branch, which installs update from,
and described in [CHANGELOG.md](CHANGELOG.md) once users have had time to update.

## Supported versions

rurbot is in alpha (0.1.0a11). It has had more testing on Linux than on Windows. Only the latest release on the `stable` branch gets fixes.

## What rurbot does and doesn't protect against

**The lock.** The assistant's commands, code, file tools, browser helper and Chromium are started under a Linux
Landlock and seccomp lock (`src/rurbot/data/hermes-plugin/lock.py` and `box.py`). They can change the
assistant's `~/rurbot-files` folder, the wiki, proposals, its own scratch folder and folders the user shared.
They can read system directories, rurbot's data folder, the skills of rurbot and Hermes, the folders where Hermes keeps files
you attach to a message or send through a messenger, the assistant's own results that Hermes saved (from all chats), Hermes' tool folders, `~/.local/bin` and uv's folder. Local (Unix) sockets are refused, except for the browser helper and Chromium. The helper may also
read Hermes' own browser and tool code, and Chromium may write to `/proc`, where it sets up its own sandbox for web
pages. To show its window, Chromium may also read the key to your screen (`XAUTHORITY`) and reach sockets that have no
file, which the X screen uses. The lock needs Linux
6.2 or newer on x86_64 or ARM64; without it commands don't run. No person outside the project has
reviewed it.

**Windows has no such lock.** There the assistant's commands, code and file tools run with all the rights of your
account, as with the lock turned off on Linux. Only the approval guard below is left, and it is not a security boundary.

It does **not** cover:
- the network: internet, home network and services on this computer can be reached;
- Hermes itself, its add-ons, and the packs' own programs;
- tools that Hermes runs itself, such as those reading pictures and media. A file named outside the allowed
  folders leads to a question, which is a check of the text, not an enforced limit;
- the browser helper's local sockets. Code beyond plain page actions leads to a question, again decided by
  reading the code;
- the sites you sign in to in the assistant's browser window. Commands can't read its profile folder, but the assistant
  controls that browser, and its commands can reach the browser's control port on this computer. Reading cookies through the
  browser tool leads to a question, decided by reading the code;
- other windows, on an X11 desktop. Every program with a window there can watch them and type into them; that would include a web
  page that breaks out of Chromium's own sandbox;
- permissions and dates of files: a command can't read or change your other files, but it can change who may read
  them (`chmod`), because Linux' lock doesn't cover that;
- ending your other programs, on Linux older than 6.12 (Ubuntu 24.04 starts with 6.8);
- shared memory (`/dev/shm`), which some programs use to exchange data while they run;
- what you do later with files the assistant changed. In a folder shared for editing it could change a script or a
  git repository's settings, and your own programs would then run them;
- anything, when the user turns it off (`sandbox = "off"` under `[access]` in `rurbot.toml`, then repair).

In the wiki and the proposals folder, commands can only make ordinary files and folders, no links, because
rurbot itself reads and writes there. rurbot doesn't follow links out of its memory folder, runs its own git under
the same kind of lock, and refuses to version a git repository placed inside the wiki.

**The approval guard** reads commands and tool calls, asks before sensitive ones and refuses some. It is there
to catch mistakes and simple tricks. It is not a security boundary. A model talked into something by a hostile
web page or file can still do it within what it can reach. It can edit the memory pages and add standing rules
without a question, so such a change can carry over to later chats. With the lock off, or on Windows, anything running as you
can in the end do what you can.

- rurbot's own commands reach the assistant only through the `rurbot` tool, where each is free, asks, or is
  refused. They run outside the lock.
- Skills the assistant writes stay in Hermes' waiting list and do nothing until you agree. The question shows the beginning of
  the text. Hermes' own check then looks for dangerous patterns; it reads text and can be fooled.
- With the lock on, commands that name keys or settings lead to no question, because Linux refuses them those files.
- Other shell commands follow Hermes' "smart" approval mode, where an AI model decides whether to ask you.
- Removing secrets from memory files and logs works by pattern matching and can miss some.
- AI-service keys are stored on your computer in files only your account can read, not encrypted. Backups contain
  them, encrypted with your recovery key.
- Each install's memory database has its own random password. Older installs are changed at their next start.

## Already known

These are limits we know about; you don't need to report them, but ideas and fixes are welcome:

- the guard can be worked around by deliberately disguised commands, and the browser-code and media-file checks
  may be too;
- the lock does not limit network access;
- the coding and skill-improvement packs hand your AI key to their helper programs;
- not every library that the installed parts depend on is pinned or checksummed by rurbot.

## What counts

Problems in rurbot's own code and in how it sets up its parts, for example:
- a command, code, file tool or browser action of the assistant reading or changing a file outside what the
  lock is described to allow above;
- a way for the assistant to get past rurbot's guard **without** the user's approval in ordinary use, where the
  README ("Safety") says it asks or refuses (the guard is not meant to stop a determined attacker who already
  controls the assistant);
- data sent to an outside service that the README ("What leaves your computer") doesn't mention;
- secrets reaching memory, files, logs or git despite redaction;
- a change or an undo by rurbot altering files or settings it didn't make;
- rurbot's local services (memory server, voice server) reachable by other users or other computers;
- a pinned download that isn't checked as described, or an install that runs code from somewhere unexpected.

Problems in Hermes Agent, Hindsight or another upstream project belong to that project; tell us too if rurbot's
setup makes them worse.
