#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""rurbot voice server: OpenAI-compatible speech endpoints on 127.0.0.1, fully local.

STT: NVIDIA Parakeet TDT 0.6B v3 (25 European languages, auto-detected) via sherpa-onnx.
TTS: Kokoro (English) via sherpa-onnx, with eSpeak NG for words that aren't in its word list; extra languages
through the Piper CLI (language packs).

Runs from the voice pack's own virtualenv (stdlib + numpy + sherpa-onnx + espeakng-loader). Endpoints:
  GET  /health   GET /v1/models
  POST /v1/audio/transcriptions   (multipart: file, [language], [response_format])
  POST /v1/audio/speech           (json: input, [voice], [speed], [response_format])
"""

from __future__ import annotations

import argparse
import ctypes
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import wave
from email.parser import BytesParser
from email.policy import default as email_policy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import numpy as np
import sherpa_onnx
from voice_text import from_espeak, normalize_en, sounds

# OpenAI voice names -> Kokoro voices, so clients that only know OpenAI names still work
OPENAI_ALIASES = {"alloy": "af_alloy", "nova": "af_nova", "echo": "am_echo", "onyx": "am_onyx",
                  "fable": "bm_fable", "shimmer": "af_sky", "coral": "af_heart", "sage": "af_sarah",
                  "ash": "am_adam", "ballad": "bm_george", "verse": "am_michael"}

CONTENT_TYPES = {"wav": "audio/wav", "mp3": "audio/mpeg", "opus": "audio/ogg", "flac": "audio/flac",
                 "aac": "audio/aac", "pcm": "audio/pcm"}


def to_wav_bytes(samples: np.ndarray, rate: int) -> bytes:
    pcm = (np.clip(samples, -1.0, 1.0) * 32767).astype("<i2")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm.tobytes())
    return buf.getvalue()


def read_wav(data: bytes) -> tuple[np.ndarray, int] | None:
    try:
        with wave.open(io.BytesIO(data), "rb") as w:
            if w.getsampwidth() != 2:
                return None
            frames = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(np.float32) / 32768.0
            ch = w.getnchannels()
            if ch > 1:
                frames = frames.reshape(-1, ch).mean(axis=1)
            return frames, w.getframerate()
    except (wave.Error, EOFError):
        return None


def resample(x: np.ndarray, src: int, dst: int) -> np.ndarray:
    if src == dst or len(x) == 0:
        return x
    n = int(round(len(x) * dst / src))
    return np.interp(np.linspace(0, len(x) - 1, n), np.arange(len(x)), x).astype(np.float32)


def espeak():
    """A function that pronounces one English word, or None without eSpeak NG. Not safe for two threads at once."""
    try:
        import espeakng_loader
        lib = ctypes.CDLL(espeakng_loader.get_library_path())
        # 2: no sound output; 0x8000: report an error instead of ending this process
        if lib.espeak_Initialize(2, 0, espeakng_loader.get_data_path().encode(), 0x8000) < 0 \
                or lib.espeak_SetVoiceByName(b"en-us") != 0:
            raise RuntimeError("it doesn't find its data")
    except Exception as exc:
        print(f"unknown words are spelled; eSpeak NG can't be used: {exc}", flush=True)
        return None
    to_phonemes = lib.espeak_TextToPhonemes
    to_phonemes.restype = ctypes.c_char_p
    to_phonemes.argtypes = [ctypes.POINTER(ctypes.c_char_p), ctypes.c_int, ctypes.c_int]

    def say(word: str) -> str:
        left, out = ctypes.c_char_p(word.encode()), []
        while left.value:  # eSpeak moves the pointer on; 1: UTF-8; 0x82: IPA, with ^ inside a double sound
            out.append((to_phonemes(ctypes.byref(left), 1, 0x82 | ord("^") << 8) or b"").decode())
        return from_espeak(" ".join(out))
    return say


class Voice:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.ffmpeg = cfg.get("ffmpeg") or shutil.which("ffmpeg")
        threads = int(cfg.get("threads", 4))
        s = cfg["stt"]
        self.asr = sherpa_onnx.OfflineRecognizer.from_transducer(
            encoder=s["encoder"], decoder=s["decoder"], joiner=s["joiner"], tokens=s["tokens"],
            num_threads=threads, model_type="nemo_transducer", decoding_method="greedy_search")
        t = cfg["tts"]
        self.tts = sherpa_onnx.OfflineTts(sherpa_onnx.OfflineTtsConfig(
            model=sherpa_onnx.OfflineTtsModelConfig(
                kokoro=sherpa_onnx.OfflineTtsKokoroModelConfig(
                    model=t["model"], voices=t["voices"], tokens=t["tokens"]),
                num_threads=threads),
            max_num_sentences=1))
        with open(t["lexicon"], encoding="utf-8") as f:  # "word s ˈ ɑ u n d z"
            self.words = {w: s.replace(" ", "") for w, _, s in (ln.rstrip("\n").partition(" ") for ln in f)}
        self.espeak = espeak()
        self.speakers: dict[str, int] = t.get("speakers", {})
        self.default_voice = t.get("default_voice", "")
        self.asr_lock = threading.Lock()
        self.tts_lock = threading.Lock()

    # ---------------------------------------------------------------- audio io
    def decode(self, data: bytes) -> np.ndarray:
        got = read_wav(data)
        if got is None:
            if not self.ffmpeg:
                raise ValueError("only 16-bit WAV is accepted without ffmpeg")
            cp = subprocess.run([self.ffmpeg, "-nostdin", "-loglevel", "error", "-i", "pipe:0", "-f", "wav",
                                 "-acodec", "pcm_s16le", "-ac", "1", "-ar", "16000", "pipe:1"],
                                input=data, capture_output=True, timeout=120)
            if cp.returncode != 0:
                raise ValueError("could not decode audio: " + cp.stderr.decode(errors="replace")[-300:])
            got = read_wav(cp.stdout)
            if got is None:
                raise ValueError("audio conversion failed")
        samples, rate = got
        return resample(samples, rate, 16000)

    def encode(self, wav: bytes, fmt: str) -> bytes:
        if fmt in ("wav", ""):
            return wav
        if fmt == "pcm":
            got = read_wav(wav)
            return (np.clip(got[0], -1, 1) * 32767).astype("<i2").tobytes() if got else wav
        if not self.ffmpeg:
            return wav
        codec = {"mp3": ["-f", "mp3"], "opus": ["-c:a", "libopus", "-f", "ogg"], "flac": ["-f", "flac"],
                 "aac": ["-c:a", "aac", "-f", "adts"]}.get(fmt, ["-f", "mp3"])
        cp = subprocess.run([self.ffmpeg, "-nostdin", "-loglevel", "error", "-i", "pipe:0", *codec, "pipe:1"],
                            input=wav, capture_output=True, timeout=120)
        return cp.stdout if cp.returncode == 0 and cp.stdout else wav

    # ---------------------------------------------------------------- stt / tts
    def transcribe(self, data: bytes) -> str:
        samples = self.decode(data)
        with self.asr_lock:
            stream = self.asr.create_stream()
            stream.accept_waveform(16000, samples)
            self.asr.decode_stream(stream)
            return stream.result.text.strip()

    def language_of(self, text: str) -> str:
        langs = self.cfg.get("languages", {})
        best, score = "en", 0
        for code, info in langs.items():
            pat = info.get("detect")
            if not pat:
                continue
            n = len(re.findall(pat, text))
            if n > score:
                best, score = code, n
        return best

    def speak(self, text: str, voice: str = "", speed: float = 1.0) -> bytes:
        lang = self.language_of(text)
        info = self.cfg.get("languages", {}).get(lang)
        if lang != "en" and info:
            return self.piper(text, info, speed)
        voice = OPENAI_ALIASES.get(voice, voice)
        sid = self.speakers.get(voice, self.speakers.get(self.default_voice, 0))
        config = sherpa_onnx.GenerationConfig()
        config.sid, config.speed = sid, float(speed or 1.0)
        with self.tts_lock:
            read = sounds(normalize_en(text), self.words, self.espeak)
            if not read:  # an emoji, say
                return to_wav_bytes(np.zeros(2400, dtype=np.float32), 24000)
            config.phoneme_codepoints = [[ord(c) for c in s] for s in read]
            audio = self.tts.generate("", config)
        return to_wav_bytes(np.asarray(audio.samples, dtype=np.float32), audio.sample_rate)

    def piper(self, text: str, info: dict, speed: float) -> bytes:
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "out.wav"
            args = [self.cfg["piper"], "-m", info["model"], "-f", str(out)]
            if speed and abs(float(speed) - 1.0) > 0.01:
                args += ["--length-scale", f"{1.0 / float(speed):.3f}"]
            cp = subprocess.run(args, input=text.encode(), capture_output=True, timeout=300,
                                env={**os.environ, "PYTHONUTF8": "1"})  # else it reads Windows' old code page
            if cp.returncode != 0 or not out.exists():
                raise RuntimeError("piper failed: " + cp.stderr.decode(errors="replace")[-300:])
            return out.read_bytes()


def make_handler(v: Voice):
    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):  # keep transcripts out of logs
            sys.stderr.write("%s %s\n" % (self.command, self.path))

        def _send(self, code: int, body: bytes, ctype: str = "application/json") -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code: int, obj) -> None:
            self._send(code, json.dumps(obj).encode())

        def _allowed(self) -> bool:
            """Only callers that know the key, addressing this computer by name (a web page that rebinds
            its own name to 127.0.0.1 is refused by the Host check)."""
            host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]").lower()
            if host not in ("127.0.0.1", "localhost", "::1"):
                self._json(403, {"error": {"message": "forbidden host"}})
                return False
            key = v.cfg.get("api_key")
            if key and self.headers.get("Authorization", "") != f"Bearer {key}":
                self._json(401, {"error": {"message": "missing or wrong key"}})
                return False
            return True

        def do_GET(self):
            if self.path == "/health":
                return self._json(200, {"status": "ok"})
            if not self._allowed():
                return None
            if self.path == "/v1/models":
                return self._json(200, {"object": "list", "data": [
                    {"id": "parakeet-tdt-0.6b-v3", "object": "model"}, {"id": "kokoro", "object": "model"}]})
            return self._json(404, {"error": "not found"})

        def do_POST(self):
            if not self._allowed():
                return None
            n = int(self.headers.get("Content-Length") or 0)
            if n > 64 << 20:
                return self._json(413, {"error": {"message": "too large"}})
            body = self.rfile.read(n) if n else b""
            try:
                if self.path.rstrip("/") == "/v1/audio/transcriptions":
                    msg = BytesParser(policy=email_policy).parsebytes(
                        b"Content-Type: " + self.headers["Content-Type"].encode() + b"\r\n\r\n" + body)
                    fields, audio = {}, None
                    for part in msg.iter_parts():
                        name = part.get_param("name", header="content-disposition")
                        if name == "file":
                            audio = part.get_payload(decode=True)
                        elif name:
                            fields[name] = part.get_content().strip() if part.get_content_maintype() == "text" \
                                else (part.get_payload(decode=True) or b"").decode()
                    if not audio:
                        return self._json(400, {"error": {"message": "file is required"}})
                    text = v.transcribe(audio)
                    fmt = fields.get("response_format", "json")
                    if fmt == "text":
                        return self._send(200, text.encode(), "text/plain; charset=utf-8")
                    return self._json(200, {"text": text})
                if self.path.rstrip("/") == "/v1/audio/speech":
                    req = json.loads(body or b"{}")
                    text = (req.get("input") or "").strip()
                    if not text:
                        return self._json(400, {"error": {"message": "input is required"}})
                    fmt = req.get("response_format", "mp3")
                    audio = v.encode(v.speak(text, req.get("voice", ""), req.get("speed", 1.0)), fmt)
                    return self._send(200, audio, CONTENT_TYPES.get(fmt, "audio/mpeg"))
                return self._json(404, {"error": "not found"})
            except Exception as exc:  # report, never crash the server
                return self._json(500, {"error": {"message": str(exc)[:500]}})
    return H


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", required=True)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, required=True)
    a = ap.parse_args()
    v = Voice(json.loads(Path(a.config).read_text()))
    srv = ThreadingHTTPServer((a.host, a.port), make_handler(v))
    print(f"rurbot voice server on {a.host}:{a.port}", flush=True)
    srv.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
