<!--
SPDX-FileCopyrightText: 2026 rurbot contributors
SPDX-License-Identifier: GPL-3.0-or-later
-->
# Changelog

## 0.1.0a13

Released on 2 January 2027.

- **Much shorter waits when Ollama does both chat and memory.** After each pause, memory made Ollama load the model a second time, and
  your next message had to wait until the whole conversation was read again. That no longer happens. On a computer without a good
  graphics card, the first message after a pause can still take several minutes.
- **Memory is patient with a model on your own computer** (Ollama, LM Studio). It sends one request at a time and waits up to 15
  minutes for the answer. Before, it gave up after two minutes and started again.
- **The README explains the one setting that Ollama needs:** a larger context window. Without it, Ollama leaves out a large part of
  the assistant's instructions.
- **A problem report says how long each step of the installation took**, so that we can see where a slow one lost its time.

## 0.1.0a12

Released on 1 January 2027.

- **The installer shows how far it is.** A line at the bottom of the window has a bar, the percentage of the whole installation, what is
  being done now and a running clock. Before, it could stand still for many minutes while it downloaded the memory or the assistant.
  It also says at the start that about 2.5 GB are downloaded, and that you can go on using your computer.

## 0.1.0a11

Released on 30 December 2026.

- **Quicker answers from memory.** Looking something up takes much less time, above all once your memory has grown large, and
  the assistant has less to read before it answers.
- **What memory brings fits the message you just sent.** Before, from the second message of a chat on, it was looked up for the
  message before.
- **The assistant finds exact words in old chats sooner.** Its search in old chats was hidden behind extra steps; now it is
  shown directly. When a fact isn't in memory, it looks there before it says that it doesn't know.
- **Safer saving.** The memory database now waits until your data is really on the disk, so a power cut can't damage it as easily.
- Summary pages about you and your projects are finished with AI models that think before they write. Some stayed empty before.
- Before a new Hermes or Hindsight goes into rurbot, `rurbot sandbox` now also checks that it still knows every setting rurbot uses.
- `rurbot sandbox` runs its tests on computers with a screen again. It stopped before them, because it missed the desktop app that
  it leaves out on purpose.
- On Windows, removing rurbot with all its data and `rurbot sandbox` now also delete files with very long paths.

## 0.1.0a10

Released on 29 December 2026.

- **Hermes 1.1.2 and Hindsight 1.4.1** (before: 1.0.8 and 1.3.3).
- **The assistant learns.** When it works out how to do a task you repeat, it writes that down as a skill. The skill waits until
  you say yes; the question shows what it says. Before, everything it learned by itself was thrown away without a word.
- **Files you attach can be opened by programs** (Linux). The lock hid them, so Word, Excel and PDF files in a chat couldn't be
  read. The assistant can read them now, but not change them. The same goes for the skills that come with Hermes, whose
  programs didn't run before.
- **The assistant can open its own saved results again**: pictures it made, long web pages, long command results. So it can put
  a picture it made into a document. On Linux the lock hid them; on Windows it asked first.
- The parts for Word, Excel, PowerPoint and PDF files are installed with rurbot.
- **Searching goes on when DuckDuckGo refuses.** Hermes then tries Exa, Parallel, Firecrawl or Keenable, without an account.
- Python programs that use several processes work inside the lock (Linux).
- Fewer questions: rurbot no longer asks where Hermes asks by itself or where the lock already decides.
- **Your own changes to a memory page are saved again before the assistant edits that page** (Linux). In 0.1.0a9 this failed
  without a message, so only the nightly version was there.
- Updates that change Hermes or the memory engine stop the old programs first. Such an update can't be started from a chat;
  rurbot Repair does it.
- Going back to the version before no longer stops halfway on Windows.

## 0.1.0a9

Released on 29 December 2026.

- **The app no longer offers Hermes' own updates.** Under "About & Updates" it could offer a newer Hermes, and that update left
  rurbot unable to start. Hermes now changes only together with rurbot. If an update already did this, "Repair the
  installation" in rurbot Repair brings it back.
- An installation of Hermes that was interrupted is finished by the next installation or repair. Until then it could switch
  Hermes' own updates on. The health check now notices both.
- **The assistant's browser opens in a window** (`browser` pack). Some sites, such as olx.bg, refuse a hidden browser. It has
  its own profile, separate from your browser: you can sign in or answer a check there, and it remembers. The assistant can use
  every site you sign in to in that window. Without a screen the browser still works hidden.
- **Searching works right after you add the `search` pack.** Before, an assistant that was already running didn't find the new
  search program until rurbot was restarted.
- Search engines often refuse the search program. The assistant then searches at DuckDuckGo in its browser window.
- Fewer questions while it browses: turning words into web addresses, for example, no longer needs your approval.
- rurbot asks you before the assistant's browser code reads cookies.

## 0.1.0a8

Released on 28 December 2026.

- **Report a problem.** rurbot Repair, the "Health & backup" page and `rurbot report` make a text with the version, your
  system, the health check and the end of the logs. Conversations and memory stay out. You see and can change it before you
  save it, take it to GitHub or send it by email to bugs@rurbot.com.
- **For invited testers:** with a personal code, they send a report straight to the maintainers. This isn't a public feature
  yet.
- The installer says how large the app's download is on Windows (180 MB).
- On Windows, rurbot Repair could show a connection error instead of saying why it refused something.
- On Windows, an update that brings a new app no longer fails while the app is open. Going back to the version before asks you
  to close the app first.

## 0.1.0a7

Released on 27 December 2026.

- **Windows 11.** rurbot installs with one line in PowerShell, without administrator rights, and has the same app, memory,
  backups, updates, packs and Repair page as on Linux. Windows has no lock like the one on Linux: the assistant can reach
  every file your account can. So far it was tested on one virtual computer; see "Known limits" in the README.
- Backups are much smaller: they leave out the app, voice models and other programs that can be downloaded again.
- A file that can't be read no longer makes a whole backup fail. The rest is backed up, the backup is marked incomplete,
  and rurbot names the file.
- The always-on pack also installs while the app is open, and says when it takes over.
- rurbot Repair says where the app is when it opens behind the browser.
- Bringing back a backup no longer asks you to close the app when it is closed already. After the assistant had used its
  browser, one of its helper programs was taken for an open chat.

## 0.1.0a6

Released on 27 December 2026.

- **The English voice no longer leaves out words.** It skipped words that aren't in its word list, such as "GitHub", "USB",
  "GPU" or many names, and words next to a quotation mark, a bracket or a slash; sometimes a word beside them too. eSpeak
  NG now tells it how to say them. Updating corrects a voice pack you already have.
- The voice also reads amounts such as "$1,234.50" and "12.5%" in full, and names such as "x86" and "IPv4".

## 0.1.0a5

Released on 27 December 2026.

- rurbot Repair always has a "Restart rurbot" button, whether the app is open or closed. It closes the app, restarts
  everything that runs in the background and opens the app again. Before, only the app's window was restarted: the
  assistant itself went on in the background with the version from before an update, until the computer restarted.
- When a button in Repair can't be used, a message says why and when it works again.
- An update made with the app closed replaces that background program by itself, also with the always-on pack. If the
  app or a chat is using it, rurbot says to choose "Restart rurbot".
- **Voice pack:** installs again. The English voice was replaced where rurbot downloads it, so its check refused the
  file. It now comes from an address whose files can't change, like the speech recognition since 0.1.0a3. A voice pack
  you already have isn't affected.

## 0.1.0a4

Released on 25 December 2026.

- Dictation and voice chat work with the voice pack, on your computer and without an OpenAI key. Before, the assistant
  could speak but not listen, and voice chat tried OpenAI first. Updating corrects a voice pack you already have.
- rurbot Repair has "Restart the app" when the app is open, so an update takes effect. Before, "Open the app" only
  brought the old version to the front.
- Updating again after going back from 0.1.0a3 to 0.1.0a2 no longer waits 15 minutes for the memory server and then
  gives up.
- The assistant knows how to extract facts from conversations that were stored without an AI service for memory.
- A long list of changes in an update no longer hides from the assistant that it must ask you first.

## 0.1.0a3

Released on 25 December 2026. Fixes for what the first people who installed rurbot reported.

- **Memory uses your main AI service**, OpenCode Go included, without a second key. Setup tries it, and offers another
  service, a local model or none only if it doesn't work. If your memory has no AI service now, choose one in rurbot
  Repair under "Memory uses"; `rurbot memory extract` then processes what was stored meanwhile.
- **Browser pack:** the browser starts on Linux Mint and other systems where it sets up its own sandbox. rurbot's lock
  used to get in its way, and in the way of the helper that controls the browser. Adding the pack now tests the browser
  exactly as the assistant uses it.
- **Voice pack:** installs again. The speech recognition model is downloaded from an address whose files can't change.
- **Search pack:** the assistant can read the pages it finds. An update corrects this for installed packs.
- **Updates and memory snapshots** wait for conversations that are still being processed, so their facts are included.
  Before, an update could be refused because a fact arrived at the wrong moment.
- `rurbot memory extract` processes only what was stored while memory had no AI service, and doesn't send later
  conversations a second time.
- When one of several packs can't be added, the others still are, and the message says why.
- `rurbot self set memory.model` says so when memory has no AI service, or when the model doesn't work.
- Choosing the same AI service again keeps the model you use, and a new key for it reaches the memory too.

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
