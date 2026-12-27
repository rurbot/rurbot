# Licenses and credits

## rurbot

Copyright (C) 2026 rurbot contributors.

| What | License |
|---|---|
| The code, scripts, tests and documentation | [GPL-3.0-or-later](LICENSE): the GNU General Public License, version 3 or (at your option) any later version |
| The logo artwork and terminal art in [`src/rurbot/data/brand/`](src/rurbot/data/brand/) | [CC BY-SA 4.0](LICENSES/CC-BY-SA-4.0.txt). Credit it as "rurbot logo by the rurbot contributors, CC BY-SA 4.0". |
| The name "rurbot" and the logo, as marks | [TRADEMARKS.md](TRADEMARKS.md) |

Every file carries its license as an SPDX tag, either in a header or through [REUSE.toml](REUSE.toml),
following the [REUSE](https://reuse.software) specification. The full texts are in [LICENSES/](LICENSES/).
CC BY-SA 4.0 is one-way compatible with GPLv3, so the artwork can ship inside the GPL'd program.

The look takes its cue from the 1920 first edition of Karel Čapek's *R.U.R.*, which is in the public
domain. Nothing was traced from it; see [SOURCES.md](src/rurbot/data/brand/SOURCES.md).

`src/rurbot/desktop_brand.py` searches the Hermes Agent desktop source for a few one-line snippets and
replaces them. Those snippets come from Hermes Agent: MIT, Copyright (c) 2025 Nous Research.

The table in `src/rurbot/packs/voice_text.py` that turns eSpeak's sounds into the voice model's comes from
[misaki](https://github.com/hexgrad/misaki) by hexgrad: [Apache-2.0](LICENSES/Apache-2.0.txt).

## What rurbot installs

rurbot doesn't contain any of the software below. It downloads it from the official sources at install
time, at pinned versions, and runs each one as its own program under its own license.

| Component | Version | License | When |
|---|---|---|---|
| [Hermes Agent](https://github.com/NousResearch/hermes-agent), the agent engine and desktop app | v1.0.8 (a6a705983d77) | MIT ¹ | always |
| [Hindsight](https://github.com/vectorize-io/hindsight), long-term memory (`hindsight-api-slim`) | 1.3.3 | MIT | always |
| [multilingual-e5-small](https://huggingface.co/intfloat/multilingual-e5-small) and [hs-rerank-1](https://huggingface.co/hindsight-ai/hs-rerank-1), memory models fetched by Hindsight | | MIT | always |
| [uv](https://github.com/astral-sh/uv), the Python installer | 0.14.0 | MIT or Apache-2.0 | always |
| [gitleaks](https://github.com/gitleaks/gitleaks), secret scanning for the memory repository | 8.30.1 | MIT | always |
| [restic](https://github.com/restic/restic), backups | 0.20.0 | BSD-2-Clause | always |
| [Git for Windows](https://github.com/git-for-windows/git) (portable) | 2.56.1 | GPL-2.0-only and others | on Windows without Git |
| Microsoft's Visual C++ runtime, from the [msvc-runtime](https://pypi.org/project/msvc-runtime/) package | 14.51.36231 | Microsoft's terms for redistributable files (not open source) | on Windows |
| rurbot's Python libraries: httpx, httpcore, h11, anyio, idna, PyYAML, tomli-w, typing-extensions, certifi, git-filter-repo | see `uv.lock` | BSD-3-Clause, MIT, PSF-2.0, MPL-2.0 | always |
| [LiteLLM](https://github.com/BerriAI/litellm) proxy | 1.114.2 | MIT ² | model-gateway pack |
| [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx), speech engine | 2.0.4 | Apache-2.0 | voice pack |
| [Parakeet TDT 0.6B v3](https://huggingface.co/nvidia/parakeet-tdt-0.6b-v3) by NVIDIA, speech recognition (ONNX conversion by sherpa-onnx) | | CC BY 4.0 | voice pack |
| [Kokoro 82M](https://huggingface.co/hexgrad/Kokoro-82M) v1.0 by hexgrad, English voice (packaged by sherpa-onnx) | | Apache-2.0 | voice pack |
| [eSpeak NG](https://github.com/espeak-ng/espeak-ng) 1.52, pronunciation, packaged as [espeakng-loader](https://github.com/thewh1teagle/espeakng-loader) | 0.2.4 | GPL-3.0-or-later (packaging: MIT) | voice pack |
| [Piper](https://github.com/OHF-Voice/piper1-gpl), voices for other languages | 1.9.2 | GPL-3.0-or-later | language packs |
| [Piper voices](https://huggingface.co/rhasspy/piper-voices): bg_BG dimitar (trained on a CC0 dataset) | | MIT | Bulgarian pack |
| [OpenCode](https://github.com/sst/opencode), coding worker | 1.19.6 | MIT | coding pack |
| [hermes-agent-self-evolution](https://github.com/NousResearch/hermes-agent-self-evolution) | fb6d752c915b | MIT | evolve pack |
| [cua-driver](https://github.com/trycua/cua), desktop control, installed by Hermes' package manager | | MIT | computer-use pack |
| Chromium, installed by Hermes' package manager (Playwright's build) | | BSD-3-Clause and others | browser pack |

¹ Hermes' LICENSE adds a fork notice. Redistributions must not reuse Nous Research's Google OAuth
client ID. rurbot doesn't: its desktop build contains no Google client ID.

² LiteLLM's `[proxy]` extra also pulls in `litellm-enterprise`, which is proprietary and may be used in
production only with a paid subscription. The proxy runs without it, so rurbot leaves it out
(`EXCLUDE` in `src/rurbot/packs/model_gateway.py`).

rurbot can also talk to programs you run yourself, such as SearXNG, Ollama, LM Studio or llama.cpp.
It only connects to them; it doesn't install or ship them.

## The desktop app download

The prebuilt desktop app is the Hermes Agent desktop app (MIT), built from the pinned Hermes source
with rurbot's look applied. Because rurbot's changes and artwork are inside it, it's shared under the
GPL. Each download carries its own license folder:

| File | What it covers |
|---|---|
| `ABOUT-LICENSES.txt` | an overview of the licenses below |
| `LICENSE.rurbot.txt` | the GPL |
| `LICENSE.rurbot-artwork.txt` | the CC BY-SA 4.0 license for the artwork |
| `TRADEMARKS.md` | how the name and logo may be used |
| `LICENSE.hermes.txt` | Hermes Agent's MIT license |
| `THIRD-PARTY-NOTICES.txt` | the licenses of the JavaScript libraries built into the app |
| `LICENSE.electron.txt`, `LICENSES.chromium.html` | Electron and Chromium |

The Windows app also holds `conpty.dll` and `OpenConsole.exe` from
[Windows Terminal](https://github.com/microsoft/terminal), as its terminal library node-pty ships them: MIT, Copyright (c)
Microsoft Corporation.

The build also writes a matching `-source.tar.gz`: the full Hermes source at the pinned commit plus
rurbot's source. Publish it next to the app, so everyone who gets the app can get its source.
