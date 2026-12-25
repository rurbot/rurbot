# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Voice pack: GPT-voice-mode-like conversation, fully local.

Parakeet TDT 0.6B v3 (speech recognition, 25 European languages) + Kokoro (English voice) served by a
small OpenAI-compatible server on 127.0.0.1; Hermes' STT/TTS point at it, so no audio or text leaves
the computer."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tarfile
import tempfile
import time
from pathlib import Path

import httpx

from .. import hermes, platform_info
from ..download import fetch, sha256_file
from ..proc import RurbotError, ok, step, warn
from ..service import ServiceManager, ServiceSpec
from ._common import hermes_tool, pip_install, venv

NAME = "voice"
SUMMARY = "talk and listen: local speech recognition (Parakeet) + natural English voice (Kokoro)"
SIZE = "~1.1GB"
PLATFORMS = {"linux", "darwin", "windows"}
REQUIRES: list[str] = []

SHERPA_VERSION = "2.0.4"
REL = "https://github.com/k2-fsa/sherpa-onnx/releases/download"
MODELS = {
    # One fixed revision of sherpa-onnx's own Hugging Face page: the file of the same name among its GitHub
    # releases is replaced now and then, and then no longer matches a checksum.
    "stt": {"name": "sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8",
            "url": "https://huggingface.co/csukuangfj/sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8/resolve/"
                   "1b9656b62082e659d631466eedad15e7fa75b2e0",
            "files": {
                "encoder.int8.onnx": "75746d7d8c3c386eb12e4a853f97bc821c577f2635aba078777ed3466c5dfd2f",
                "decoder.int8.onnx": "0222a86147299d4dee90edf95b6d13827edb42ad8b7c9cf0b2582f030937c0b5",
                "joiner.int8.onnx": "cbd02f3696e9944970111fb439d9c3fd365a80374565f13f2b9c7007d253fc98",
                "tokens.txt": "d58544679ea4bc6ac563d1f545eb7d474bd6cfa467f0a6e2c1dc1c7d37e3c35d"}},
    # Kokoro v1.0 int8 (multi-language build; rurbot uses its English voices and US-English lexicon).
    # The English-only v0.19 build cannot tokenize text in sherpa-onnx 2.x (no lexicon).
    "tts": {"url": f"{REL}/tts-models/kokoro-int8-multi-lang-v1_0.tar.bz2",
            "sha256": "72c347230107ef8a31098ec4d468a605244beef5f1ed00db97efa13518800653"},
}
# English voices of Kokoro v1.0, ids from the model's own metadata (id2speaker)
KOKORO_SPEAKERS = {name: i for i, name in enumerate(
    "af_alloy af_aoede af_bella af_heart af_jessica af_kore af_nicole af_nova af_river af_sarah af_sky "
    "am_adam am_echo am_eric am_fenrir am_liam am_michael am_onyx am_puck am_santa "
    "bf_alice bf_emma bf_isabella bf_lily bm_daniel bm_fable bm_george bm_lewis".split())}
DEFAULT_VOICE = "af_heart"
PORT = 18890
# Not under Hermes' name for it, VOICE_TOOLS_OPENAI_KEY: its voice chat takes that for an OpenAI key and calls OpenAI.
KEY = "RURBOT_VOICE_KEY"
# Hermes' defaults (second value) prefer an online voice, a live stream, and calls from the app's window. This server
# offers none of them, so the app records, Hermes transcribes here, and the reply is spoken here.
LOCAL_CHAT = {"voice.voice_chat_mode": ("chained", "auto"), "voice.streaming_stt": ("off", "auto"),
              "voice.client_direct": (False, True)}


def root(paths) -> Path:
    return paths.packs / "voice"


def config_file(paths) -> Path:
    return root(paths) / "voice.json"


def load_config(paths) -> dict:
    f = config_file(paths)
    return json.loads(f.read_text()) if f.exists() else {}


def save_config(paths, cfg: dict) -> None:
    f = config_file(paths)
    fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(json.dumps(cfg, indent=2))
    os.chmod(f, 0o600)


def _auth() -> dict[str, str]:
    from ..paths import Paths
    key = load_config(Paths.default()).get("api_key", "")
    return {"Authorization": f"Bearer {key}"} if key else {}


def _extract(archive: Path, dest: Path) -> Path:
    dest.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive, "r:bz2") as tf:
        top = {m.name.split("/", 1)[0] for m in tf.getmembers()}
        tf.extractall(dest, filter="data")
    return dest / sorted(top)[0]


def _model(paths, key: str) -> Path:
    m = MODELS[key]
    if "files" in m:
        target = root(paths) / "models" / m["name"]
        for name, sha in m["files"].items():
            if not ((target / name).exists() and sha256_file(target / name) == sha):
                step(f"downloading {m['name']}/{name} (checksum-verified)")
                fetch(f"{m['url']}/{name}", target / name, sha, timeout=3600)
        return target
    archive = paths.home / "cache" / m["url"].rsplit("/", 1)[-1]
    if not (archive.exists() and sha256_file(archive) == m["sha256"]):
        step(f"downloading {archive.name} (checksum-verified)")
        fetch(m["url"], archive, m["sha256"], timeout=3600)
    name = archive.name.removesuffix(".tar.bz2")
    target = root(paths) / "models" / name
    if not target.exists():
        _extract(archive, root(paths) / "models")
    return target


def _one(d: Path, pattern: str) -> str:
    hits = sorted(d.glob(pattern))
    if not hits:
        raise RurbotError(f"model file {pattern} missing in {d}")
    return str(hits[0])


def url(st) -> str:
    return f"http://127.0.0.1:{st.get('voice', {}).get('port', PORT)}"


def _connect(paths, st) -> None:
    """Hermes uses this server, with its key, for whatever still points at it; the user's own choices stay."""
    from .. import runner
    from . import _put_back_keys
    key, old = load_config(paths)["api_key"], "VOICE_TOOLS_OPENAI_KEY"
    env_f = paths.hermes_home / ".env"
    if env_f.exists() and runner.read_env_file(env_f).get(old) == key:  # as versions up to 0.1.0a3 set it
        rec = st["packs"].get("settings", {}).get(NAME, {}).pop(f"env:{old}", None)
        _put_back_keys(paths, NAME, {f"env:{old}": {**(rec or {}), "env": True,
                                                    "new_sha": hashlib.sha256(key.encode()).hexdigest()}})
    hermes.write_env_values(paths, {KEY: key})
    cfg = hermes.read_config(paths)
    for part in ("stt", "tts"):
        if hermes.get_key(cfg, f"{part}.openai.base_url") == f"{url(st)}/v1":
            hermes.config_set(paths, f"{part}.openai.api_key", "${%s}" % KEY)  # Hermes fills it in from .env
    for name, (value, default) in LOCAL_CHAT.items():
        if hermes.get_key(cfg, name) in (None, default):
            hermes.config_set(paths, name, value)


def after_update(paths, st) -> None:
    if config_file(paths).exists():
        _connect(paths, st)


def restart(paths) -> None:
    ServiceManager(paths).start(NAME)


def wait_health(st, timeout: float = 180) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            if httpx.get(f"{url(st)}/health", timeout=3).status_code == 200:
                return True
        except httpx.HTTPError:
            pass
        time.sleep(2)
    return False


def install(paths, st) -> None:
    py = venv(paths, NAME)
    step(f"installing sherpa-onnx {SHERPA_VERSION}")
    pip_install(paths, py, f"sherpa-onnx=={SHERPA_VERSION}", "numpy")
    stt, tts = _model(paths, "stt"), _model(paths, "tts")
    server = root(paths) / "server.py"
    shutil.copy2(Path(__file__).with_name("voice_server.py"), server)
    shutil.copy2(Path(__file__).with_name("voice_text.py"), root(paths) / "voice_text.py")
    cfg = load_config(paths)
    cfg.update({
        "threads": max(2, min(6, (os.cpu_count() or 4) // 2)),
        "ffmpeg": str(hermes_tool(paths, "ffmpeg") or ""),
        "stt": {"encoder": _one(stt, "encoder*.onnx"), "decoder": _one(stt, "decoder*.onnx"),
                "joiner": _one(stt, "joiner*.onnx"), "tokens": _one(stt, "tokens.txt")},
        "tts": {"model": _one(tts, "model*.onnx"), "voices": _one(tts, "voices.bin"), "tokens": _one(tts, "tokens.txt"),
                "lexicon": _one(tts, "lexicon-us-en.txt"), "dict_dir": str(tts / "dict"), "lang": "en-us",
                "data_dir": str(tts / "espeak-ng-data"), "speakers": KOKORO_SPEAKERS, "default_voice": DEFAULT_VOICE},
    })
    cfg.setdefault("languages", {})
    cfg.setdefault("api_key", __import__("secrets").token_urlsafe(24))  # only Hermes and rurbot may use it
    save_config(paths, cfg)
    v = st.setdefault("voice", {})
    if not v.get("port"):
        v["port"] = platform_info.pick_port(PORT)
        from .. import state as state_mod
        state_mod.save(paths.state_file, st)  # keep the port stable even if verification fails
    spec = ServiceSpec(name=NAME, command=[str(py), str(server), "--config", str(config_file(paths)),
                                           "--port", str(v["port"])],
                       log_file=root(paths) / "server.log", workdir=root(paths), description="local speech server")
    ServiceManager(paths).install(spec, start=True)
    if not wait_health(st):
        log = root(paths) / "server.log"
        raise RurbotError("voice server did not start:\n" + (log.read_text()[-1500:] if log.exists() else ""))
    base = f"{url(st)}/v1"
    for k, val in {"stt.enabled": True, "stt.provider": "openai", "stt.openai.base_url": base,
                   "stt.openai.model": "parakeet-tdt-0.6b-v3", "stt.language": "",
                   "tts.provider": "openai", "tts.openai.base_url": base, "tts.openai.model": "kokoro",
                   "tts.openai.voice": DEFAULT_VOICE}.items():
        hermes.config_set(paths, k, val)
    _connect(paths, st)
    # microphone/speaker access for Hermes' `/voice on` conversation mode
    hermes.hermes(paths, "pm", "install", "--extra", "audio-io", timeout=1800)
    if platform_info.system() == "linux" and not _has_portaudio():
        warn("for talking through the microphone install PortAudio: sudo apt install libportaudio2 "
             "(Fedora: sudo dnf install portaudio)")
    ok(f"voice server on 127.0.0.1:{v['port']}; Hermes speech set to local. In a chat, type /voice on to talk.")


def _has_portaudio() -> bool:
    import subprocess
    cp = subprocess.run(["ldconfig", "-p"], capture_output=True, text=True)
    return cp.returncode != 0 or "libportaudio.so" in cp.stdout


def speak(st, text: str) -> bytes:
    r = httpx.post(f"{url(st)}/v1/audio/speech", json={"input": text, "response_format": "wav"}, headers=_auth(), timeout=120)
    r.raise_for_status()
    return r.content


def roundtrip(st, text: str) -> tuple[str, float, float]:
    t0 = time.monotonic()
    audio = speak(st, text)
    t1 = time.monotonic()
    r2 = httpx.post(f"{url(st)}/v1/audio/transcriptions", files={"file": ("a.wav", audio, "audio/wav")},
                    data={"model": "parakeet-tdt-0.6b-v3"}, headers=_auth(), timeout=120)
    r2.raise_for_status()
    return r2.json().get("text", ""), t1 - t0, time.monotonic() - t1


def _hermes_hears(paths, st) -> str:
    """What stops Hermes itself from listening through this server, as the app's microphone does ('' = nothing)."""
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "check.wav"
        f.write_bytes(speak(st, "Hello, this is your assistant."))
        code = ("import json\nfrom hermes_cli.env_loader import load_hermes_dotenv\nload_hermes_dotenv()\n"
                "from speech.voice.mode import transcribe_recording\n"
                f"r = transcribe_recording({str(f)!r})\n"
                "print(json.dumps({'text': r.get('transcript') or '', 'error': str(r.get('error') or '')[:200]}))")
        try:
            r = json.loads(hermes._hermes_py(paths, code, timeout=120) or "{}")
        except ValueError:
            r = {}
    return "" if "hello" in (r.get("text") or "").lower() else r.get("error") or "it understood nothing"


def verify(paths, st):
    try:
        heard, tts_s, stt_s = roundtrip(st, "Hello, this is your assistant speaking. It is 3:45 PM.")
    except Exception as exc:
        return False, f"voice server round trip failed: {exc}"
    low = heard.lower()
    good = "hello" in low and "assistant" in low and ("three" in low or "3" in low)
    problem = _hermes_hears(paths, st) if good else ""
    if problem:
        return False, f"the voice server works, but Hermes can't listen through it: {problem}"
    return good, f"spoke and heard back '{heard}' (speech {tts_s:.1f}s, recognition {stt_s:.1f}s)"


def remove(paths, st) -> None:
    ServiceManager(paths).uninstall(NAME)
    for k, val in {"stt.provider": "local", "tts.provider": "piper"}.items():
        hermes.config_set(paths, k, val)
    shutil.rmtree(root(paths), ignore_errors=True)
    st.pop("voice", None)
