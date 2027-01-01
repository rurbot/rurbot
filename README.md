<p align="center"><img src="src/rurbot/data/brand/lockup.svg" alt="rurbot" height="120"></p>

# rurbot

A personal AI assistant that you install on your own computer. It keeps a memory of your conversations and
notes there. You talk with it in a desktop app or in a terminal. Optional add-ons ("packs")
add web search, a browser, voice, coding help and looking after computers.

The assistant and its memory run on your computer. The thinking is usually done by an AI service you choose, over
the internet, so it is **not** an offline program unless you use a local model. See
[What leaves your computer](#what-leaves-your-computer).

rurbot is a thin layer over open-source parts:
- [Hermes Agent](https://github.com/NousResearch/hermes-agent): the assistant itself, its tools and skills.
- [Hindsight](https://github.com/vectorize-io/hindsight): long-term memory.
- A memory folder you own: plain text files with their history in git.

> **Early test version (0.1.0a13).** Try it with data you can afford to lose, and don't rely on it as
> your only copy of anything. Reviews before this release found ways to lose data and incomplete recovery. The ones
> we know of are fixed or the feature is switched off, but there may be more. On Linux it got its full tests
> in fresh containers, on Windows on one virtual computer. The installation was also tried on several other Linux and
> Windows computers (see [Known limits](#known-limits)).

## Install

### Linux

Open a terminal, paste one of these lines and press Enter:

```bash
curl -fsSL https://raw.githubusercontent.com/rurbot/rurbot/stable/install/install.sh | bash
# no curl:
wget -qO- https://raw.githubusercontent.com/rurbot/rurbot/stable/install/install.sh | bash
```

You can also install from a copy of the source code:

```bash
git clone https://github.com/rurbot/rurbot.git rurbot && cd rurbot
bash install/install.sh --source "$PWD"
```

Run it as your normal user, not with `sudo`. If you installed from a folder, keep it: later update checks look
there.

The installer asks which AI service to use. You then paste an API key (it is checked right away), approve a code
in your browser (ChatGPT plan), or point it at a model on your computer. If `git` or `curl` is missing, it offers
to install them, which asks for your password. Ubuntu also asks for it once, to switch on the app's
protection. Nothing else in the installation needs administrator rights. If you can't use `sudo` on your computer,
ask whoever manages it to install `git` and `curl` first (Linux Mint comes without `git`).

The first conversation asks the rest: what to call you and the assistant, what you'll use it for, your rules, how
to handle updates, and whether to set up a backup. You can change these later by asking.

### Windows 11

Windows support is new and has had far less testing than Linux. **Windows has no file lock like the one on Linux: the
assistant can reach every file your account can** (see [Safety](#on-windows)).

Open **Terminal** or **PowerShell** from the Start menu, normally and *not* as administrator. Paste this line and
press Enter:

```powershell
irm https://raw.githubusercontent.com/rurbot/rurbot/stable/install/install.ps1 | iex
```

From a copy of the source code:

```powershell
powershell -ExecutionPolicy Bypass -File install\install.ps1 -Source "$PWD"
```

It needs no administrator rights and asks for no password. It brings its own Git and Microsoft's C++ runtime. At the
end you find **rurbot** and **rurbot Repair** in the Start menu. The app isn't signed, so Windows may warn about an
unknown publisher when it first opens.

### What you need
- **Linux** on a normal PC (x86_64). Tested on Ubuntu 24.04, and used on Linux Mint 27. ARM64 has download entries but is untested.
  It needs Linux version 6.2 or newer (the "kernel"; `uname -r` shows it). On an older one the assistant can talk,
  but it cannot run any commands.
- **or Windows 11**, version 22H2 or newer, on an Intel or AMD processor. Windows 10 and ARM computers are not
  supported.
- 8 GB of free disk space (about 6 GB if you leave out the voice pack). A repair of an existing install needs 2 GB.
- An internet connection, and an AI service: a subscription, a paid or free API key, or a local model (with Ollama,
  [change one setting first](#if-you-use-ollama)). The installation downloads about 2.5 GB. It shows how far it is, in
  percent.

**The desktop app** is installed too (a download of about 150 MB on Linux and 180 MB on Windows). The first time it
opens on Linux, your system may ask for your password once, so that the app can run with its protection switched on.
Without a screen, or if you say no, you chat with `rurbot` in a terminal. **rurbot Repair** (a page in your web browser)
is for setup and fixes.

rurbot keeps its files in `~/.rurbot`. It also puts the `rurbot` command in `~/.local/bin`, keeps its database
program in `~/.pg0`, and adds a nightly job and menu entries. The assistant's own working folder is
`rurbot-files` in your home folder. A Hermes you already had in `~/.hermes` is left alone.

### If you use Ollama

**Make Ollama's context window larger before you choose it in rurbot.** The window is how much text the AI can read at
once. rurbot needs at least 64,000 tokens. Ollama sets 4,096 on most PCs, and 32,768 with a graphics card of 24 GB. With
a window that is too small, Ollama leaves out a large part of the assistant's instructions and memories without telling
you, and the answers make little sense.

- **In the Ollama app** (Windows): open its settings and move the slider "Context length" to at least 64k.
- **On Linux**, where Ollama runs in the background, enter this in a terminal. It asks for your password:

  ```bash
  sudo mkdir -p /etc/systemd/system/ollama.service.d
  printf '[Service]\nEnvironment="OLLAMA_CONTEXT_LENGTH=65536"\n' | sudo tee /etc/systemd/system/ollama.service.d/context.conf
  sudo systemctl daemon-reload && sudo systemctl restart ollama
  ```

To check it, ask rurbot something and then enter `ollama ps` in a terminal: the column `CONTEXT` must show 64000 or more.

A larger window needs more memory. If Ollama becomes very slow or the model doesn't start, choose a smaller model. The
model itself must be able to read that much too; rurbot tells you if it can't. Without a good graphics card, the first
answer after a pause can take several minutes.

### For technical users

Run these from the source folder. API keys come from the environment or standard input, never the command line:

```bash
bash install/install.sh --source "$PWD" --advanced    # ask the first-conversation questions up front
OPENCODE_GO_API_KEY=... bash install/install.sh --source "$PWD" --non-interactive --provider opencode-go \
    --packs search,browser,coding
bash install/install.sh --source "$PWD" --non-interactive --defer-provider   # choose the service later
```

The memory uses the same AI service as the assistant. Setup tries it, and offers another service, a local model or
`none` only if it doesn't work. To choose yourself, add `--memory-provider deepseek --memory-key-env DEEPSEEK_API_KEY`,
or `--memory-provider none` to keep conversations without extracting facts from them. Later, change it in rurbot
Repair under "Memory uses".

OpenCode says its Go plan is designed for coding agents and similar requests, and doesn't say whether a memory may use
its chat models. If OpenCode ever objects, choose another service for the memory.

## Use

Just talk to it: "Call me Alex", "add the voice pack", "always answer briefly", "undo that".

After the install you don't need a terminal for upkeep. **rurbot Repair** in the menu works without the app and
without the AI: it checks and fixes the installation, changes the AI service, restores a backup, installs updates,
goes back from one, opens the app, restarts rurbot and makes a problem report. In a chat, `/rurbot` shows the status
without using the AI. The
desktop app also has a **Health & backup** page.

```text
rurbot                        talk in the terminal
rurbot app                    open the desktop app (if installed)
rurbot setup                  change the AI service
rurbot doctor                 check that everything works
rurbot repair                 check and fix in your web browser
rurbot report                 make a problem report, to read, save and pass on
rurbot self log               what the assistant changed about rurbot itself
rurbot self undo ID           undo one of those changes
rurbot self folder list       show the folders you shared with the assistant
rurbot self folder share F    share a folder (--read-only, --days 7)
rurbot self folder remove F   take it back
rurbot backup init LOCATION   set up encrypted backups
rurbot backup now | list | check
rurbot restore --from LOCATION
rurbot update check | apply | rollback
rurbot pack list | install NAME | remove NAME
rurbot uninstall              keeps your memory and chats (--delete-data removes them)
```

Uninstalling leaves your `rurbot-files` folder where it is. Even with `--delete-data`, the assistant's scratch
folder `~/.rurbot/assistant` also stays, and so do the `rurbot` command and the database program in `~/.pg0`
(about 90 MB, none of your data). Delete them yourself if you don't want them; `uv tool uninstall rurbot` removes the
command.

Every command has `--help`.

### Packs

Nothing here is installed unless you choose it. The assistant may install a pack in the background once you agree
in the conversation.

| Pack | Adds | How far it was tested |
|---|---|---|
| `search` | Web search without a search account, or your own SearXNG (`RURBOT_SEARXNG_URL`) | containers, real searches |
| `browser` | A browser the assistant uses for web pages, in a window of its own | containers |
| `voice` | Speech recognition (25 languages) and an English voice, both on your computer | containers, simulated microphone |
| `lang-bg` | Bulgarian voice; needs `voice` | containers, no microphone |
| `coding` | A coding worker (OpenCode) in separate git worktrees, on Linux under the same folder lock | containers, one AI service |
| `sysadmin` | Help with looking after computers: it checks what it can read, and gives you the exact commands for the rest (`sudo`, services, logs, SSH) | containers, install check |
| `computer-use` | Operating desktop apps | installs; never used on a real desktop |
| `local-models` | Use Ollama, LM Studio or llama.cpp | little; Ollama itself was tried during setup |
| `model-gateway` | A local LiteLLM gateway for model calls (not with OpenCode Go or a ChatGPT plan) | never with a real AI service |
| `always-on` | Keeps scheduled tasks and messaging running in the background | a virtual computer: after logging out and a restart |
| `evolve` | Suggests improvements to skills; costs extra model calls | install check only |

## What leaves your computer

| What | Goes to | When |
|---|---|---|
| Your messages, plus what the assistant recalls about you and what its tools read | your AI service | every time it answers |
| Conversations and wiki pages | the memory's AI service (the same one unless you chose another; `none` sends nothing for this) | after chats and in the nightly job |
| Search words and page addresses | search engines, search and page-reading services, and the sites visited | when it searches or reads the web |
| Text to be read aloud, **without the voice pack** | Microsoft's online Edge voice service (Hermes' default) | when you have a reply spoken |
| Encrypted backups | the location you chose | when you set one up, then daily and on request |
| Messages | the messaging service (such as Telegram) | only if you connect one |
| A problem report, as you saw it on the screen | the maintainers' private inbox (rurbot.com, then a private GitHub repository) | only for invited testers, each time they press "Send as a tester" |
| Requests for programs and models | GitHub, PyPI, npm, Hugging Face and similar | at install, when adding packs and on updates |
| Requests for update and model lists | where you installed from, your AI service and public model catalogs | update check nightly; model lists during setup and model choice |

- **Web search:** with the `search` pack, searches go through DuckDuckGo-style engines (the `ddgs` library) or your
  SearXNG. If that search refuses or fails, Hermes tries Exa, Parallel, Firecrawl or Keenable, and those companies then see the
  search words. If nothing is found, the assistant can search at DuckDuckGo in its own browser window (`browser` pack).
  Pages are read through Firecrawl's free public service, which sees their addresses; the `browser` pack opens
  pages directly.
  Without the pack, Hermes picks a free public service itself (such as Exa, Parallel, Firecrawl or Keenable).
- **Downloads:** the main parts are pinned to tested versions, and several are checked against checksums. Not
  every library they pull in is pinned by rurbot.
- **Privacy terms** of each service you use apply. rurbot cannot take back what was already sent.
- **Usage data:** rurbot sends none of its own. Hermes' optional metrics are off by default and rurbot doesn't
  turn them on. The library that runs the memory models (Microsoft's onnxruntime) would report usage; rurbot
  switches that off.
- **Cost:** a plan with a fixed price or a model on your own computer costs nothing extra. For services that bill
  per use you set a monthly limit, and rurbot does not use them without one. It adds up what your chats, memory and
  the coding helper cost, using the service's published prices, and stops at the limit until the next month. The
  sum is an estimate, and calls already running can go a little over. Hermes' small side calls (titles, summaries)
  are counted but not stopped. If a price isn't known, rurbot can't limit it: it asks you first, and never uses that
  service in the background. The `evolve` pack isn't counted; it asks before it starts. Set a limit on the
  service's own website as well.

## Safety

### On Windows

**Nothing on Windows limits which files the assistant can reach.** Its commands, code and file tools run as you, so
they can read, change and delete whatever your account can. rurbot still tells it to work in `rurbot-files`, asks you
before sensitive actions, and refuses some, but those checks read text and can be wrong. Sharing folders does nothing
there. Use it on a computer without files you can't afford to lose or show, or keep a backup of them. `rurbot doctor`
reminds you of this.

### What the assistant can reach on Linux

Linux itself locks the commands and code the assistant runs, its file tools, and the helper and browser it uses
for web pages.

- **It can read and change:** its own `rurbot-files` folder, your memory pages, its own scratch folder, and
  folders you share with it.
- **It can only read:** system programs and system settings, rurbot's memory folder, files you attach to a message or send
  through a messenger, its own saved results (pictures it made, long web pages, long command results, also from earlier
  chats), the skills that come with Hermes, and programs you installed in `~/.local/bin` or with `uv`.
- **It cannot open** the rest of your files. That includes your SSH keys and rurbot's settings and AI keys.
- It cannot use `sudo`, and it cannot control system services or Docker.
- **The browser window** has its own profile, apart from your own browser. The assistant can use every site you sign in to
  there, so sign in only where you want its help. The window closes after 15 minutes without use. The profile is part of
  your encrypted backup.
- It cannot use your open terminals, and commands that need a terminal of their own (`tmux`, `script`) don't work.

To share a folder, ask the assistant. It shows a question that you have to approve. You can allow only reading,
or set a number of days. You can't share your whole home folder, a hidden folder, a system folder or rurbot's
own folder. You can take a folder back at any time. That counts from the next command; a program that is
already running keeps what it had.

**What the lock does not do:**
- **It does not block the internet.** Anything the assistant can read, it could also send somewhere. It can
  also reach services on your computer and home network.
- **The assistant program itself (Hermes) is not locked**, and neither are the packs' own programs.
- **Pictures, video and sound** are opened by Hermes itself. So it asks you first when a tool names a file
  outside your shared folders. This check may not catch every way of naming a file.
- **The browser helper** still has local connections that could be used to get around the lock. So it asks you
  before running code that does more than use web pages. That check reads the code and could be fooled.
- **No person outside the project has reviewed it.** It has automatic tests, and passed a test with the whole
  program installed.

Run `rurbot doctor` to see whether the lock works.

**Turning the lock off.** There is no button or command for this. In the file `~/.rurbot/rurbot.toml`, under
`[access]`, change `sandbox = "on"` to `sandbox = "off"`. Then choose "Repair the installation" in rurbot
Repair. After that the assistant can read, change and delete whatever your user account can. Don't do this
unless you accept that.

### Questions before it acts

- **It asks you first** for things such as: installing an update, turning on a skill it wrote, a task that
  runs later (a reminder you ask for yourself, which only writes to you, may be saved without a question), a new connection
  or add-on, seeing your screen and using mouse and keyboard, adding or removing a
  pack, sharing a folder, changing where backups go, undoing a change, and starting a project page. No answer
  counts as "no".
- **It does this without asking:** saving names, language, time zone, voice, your rules, the backup time and
  how you hear about updates; making and checking backups; checking its health; giving back a shared folder. It
  can also edit your memory pages.
- **It cannot do these at all, only you can:** uninstall or reinstall rurbot, change the AI service, restore a
  backup, go back to an earlier version, or switch off approvals.
- "Always allow" for new scheduled tasks or for seeing or using your screen covers all later actions of that kind. For a skill
  and for rurbot's own commands it covers only the exact same one.
- For ordinary commands, Hermes' "smart" mode lets an AI model decide whether to ask you.
- **The questions catch mistakes. They are not a wall.** A hostile web page, email or file could still try to
  talk the assistant into harm with what it can reach. Be careful about what you let it read.

### Other things to know

- **Don't type passwords or keys into the chat.** rurbot blanks out what looks like a secret in its own memory
  files and blocks them from git, but that can miss things, and chat history keeps what you typed.
- **Undo covers changes to rurbot itself** (its settings, rules, packs) made with `rurbot self`. It does not undo
  what the assistant did to your files or on the web. It refuses if the same files changed since. Sharing a
  folder is not undone this way; take the folder back instead.
- **Forgetting is switched off.** It matched words, so it could delete information about the wrong person or
  thing. You can ask the assistant to correct or replace information.
- **Updates** require your approval for the checked Git commit. Check first, then approve the version in
  Repair or confirm it in the terminal. Local update sources must be clean Git checkouts.

## Backups

Backups are **off until you set them up.** Put them on a USB drive or another computer: a folder on the same disk
is lost with the computer.

- **What's inside:** the rurbot folder without its programs, the memory database and chat history, and your
  **AI-service keys and sign-ins**. Your own documents and projects outside `~/.rurbot` are **not** included.
  That includes the assistant's `rurbot-files` folder and the folders you shared.
- **Encrypted** with [restic](https://github.com/restic/restic). rurbot writes the recovery key to
  `rurbot-backup-recovery-key.txt` in your home folder. Save it in a password manager or print it, then tell
  rurbot you saved it, and the file is deleted.
- **If you lose the recovery key and the computer, the backups cannot be opened by anyone**, including rurbot.
  While the computer still works, `rurbot backup key` writes the key file again.
- Anyone with both the backup and the key gets your memories and your AI keys. rurbot also keeps a copy of the key
  on this computer so that it can back up every day.
- **Restore:** install rurbot, then choose "Bring back from a backup" in rurbot Repair, or run
  `rurbot restore --from LOCATION`. It was tested with a folder, from one container to another with a different
  user name. A real USB drive, SFTP, cloud storage, a different processor type and a newer memory engine have not
  been tested.
- **If a backup is incomplete** (for example the memory was not running), restore says what is missing and
  changes nothing. You can choose to bring back the rest: tick "Bring back an incomplete backup" in Repair, or
  add `--partial`. This computer then keeps its own memory or chats for the missing part.
- **After restoring:** folder sharing, the web tool’s local-network setting and the update source stay with
  this computer. Reinstall missing packs; if the model gateway is missing, choose your service again.
  The larger known spending total for this month is kept, not added twice. The smaller monthly cap applies.
  On a fresh computer, set the cap in Repair before using metered services. Check your provider’s bill first:
  the backup can’t know about later spending. Permission to use an unpriced model is not restored.
- If the database import fails, your current memory isn't replaced. If a later check fails after the swap,
  stop and follow Repair's recovery message. The previous files are kept in a `before-restore-…` folder.
- **Uninstalling and keeping data** keeps memories and chats, not working sign-ins or pack programs. Sign in
  again on reinstall. This differs from bringing back an encrypted backup.

## Known limits

**On Linux** rurbot was tested with Ubuntu 24.04 in throwaway containers, the app on a virtual screen. Live AI tests used
OpenCode Go (DeepSeek) for chat and a small Ollama model; the other services in the list were not tried with real
accounts.

One user has rurbot on a physical computer with Linux Mint 27: the installation, the app and the chat worked, and the
problems reported from there have been fixed (see the [changelog](CHANGELOG.md)). The fixes themselves were tested in
containers. 0.1.0a8 also worked on another physical Linux computer, with a ChatGPT account.

On **Windows 11** the installation was tried on several computers. Everything else was tested on one virtual computer:
updating, going back to the version before, uninstalling, the app, memory, backup and restore, the nightly job, restarting
the computer, rurbot Repair, and the packs `search`, `browser`, `voice`, `lang-bg`, `coding`, `sysadmin` and `always-on`.
`computer-use` was only installed. Not tried there: a microphone, `local-models`, `model-gateway`, `evolve`, and antivirus
programs other than Windows' own.

**Not tested on Linux:** the app's password prompt, the nightly job and a restart on a physical computer (they were tested on a
virtual one, with the XFCE desktop), GNOME and Wayland, a microphone, other Linux distributions, ARM64, and first-time users working alone.

- Linux and Windows 11 only. There is macOS code, but it is untested; the installer refuses to run there unless a
  tester overrides it.
- Use it on a computer where only you have an account. The memory database only accepts connections from this
  computer, and each install has its own random password. Other shared-computer risks have not been tested.
- One memory for everything. Projects are pages in it; private, separate project memories don't exist yet.
- The coding and skill-improvement packs hand your AI key to their helper programs. The coding helper gets only that
  one key and on Linux runs under the folder lock, but it can use the internet.
- The desktop app is Hermes' app with rurbot's name and look, for x86_64 only. Hermes' own cloud
  services inside it keep their own names and terms.
- The voice pack speaks English (and Bulgarian with `lang-bg`). It may say unusual names
  and words from other languages the English way, and leaves out other alphabets.

## Look

The logo is a robot face whose eyes are two R's and whose mouth is a U, so it reads "RUR". Its colours and letter
shapes take their cue from the public-domain cover of the 1920 first edition of Karel Čapek's *R.U.R.*, the play
that gave us the word "robot". The logo is newly drawn (provenance in `src/rurbot/data/brand/SOURCES.md`).

## Help and feedback

This is a test version, so reports help a lot. Open rurbot Repair and choose "Report a problem", or type `rurbot report`
in a terminal. It makes a text with rurbot's version, your system, the health check and the end of the logs. Your
conversations and memory stay out, and names, addresses and keys are hidden where rurbot recognises them. Look it over
before you pass it on.

You can add it to [an issue](https://github.com/rurbot/rurbot/issues) on GitHub, where everyone can read it, or save it as a
file and send it by email to [bugs@rurbot.com](mailto:bugs@rurbot.com), which only the maintainers read. Report security
problems privately, see [SECURITY.md](SECURITY.md).

Repair also has a part "For invited testers": with a personal code, they send a report straight to the maintainers. That
isn't a public feature yet. We're trying it out with a few people we invited.

## Develop

```bash
uv sync && uv run pytest                 # unit tests
```

See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

rurbot is free software. You can use, study, share and change it under the [GNU General Public License](LICENSE),
version 3 or (at your option) any later version. The logo artwork is shared under
[CC BY-SA 4.0](LICENSES/CC-BY-SA-4.0.txt).

The name "rurbot" and its logo are trademarks of the project, as with most free software. You can use them to talk
about rurbot, to share it, and to package it for an operating system. A modified version needs a name and logo of
its own. See [TRADEMARKS.md](TRADEMARKS.md).

[NOTICE.md](NOTICE.md) lists the projects rurbot installs and their licenses.