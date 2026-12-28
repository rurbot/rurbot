# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Redaction gate: applied to everything rurbot writes into the data repo or its logs.

Hindsight's Memory Defense guards the memory engine; this guards rurbot's own files.
gitleaks runs as a pre-commit hook behind it as a final net."""

from __future__ import annotations

import re

_TOKEN_PATTERNS: list[tuple[str, str]] = [
    ("anthropic_key", r"sk-ant-[A-Za-z0-9_-]{20,}"),
    ("openai_key", r"sk-(?:proj-|admin-|svcacct-)?[A-Za-z0-9_-]{20,}"),
    ("google_api_key", r"AIza[0-9A-Za-z_-]{35}"),
    ("google_oauth", r"ya29\.[0-9A-Za-z_-]{20,}"),
    ("xai_key", r"xai-[A-Za-z0-9]{40,}"),
    ("groq_key", r"gsk_[A-Za-z0-9]{20,}"),
    ("huggingface", r"hf_[A-Za-z0-9]{30,}"),
    ("replicate", r"r8_[A-Za-z0-9]{30,}"),
    ("perplexity", r"pplx-[A-Za-z0-9]{40,}"),
    ("aws_key", r"(?:AKIA|ASIA)[0-9A-Z]{16}"),
    ("github_token", r"(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{36}"),
    ("github_pat", r"github_pat_[A-Za-z0-9_]{60,}"),
    ("gitlab_pat", r"glpat-[A-Za-z0-9_-]{20,}"),
    ("slack_token", r"xox[abprs]-[0-9A-Za-z-]{10,}"),
    ("stripe_key", r"(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{20,}"),
    ("npm_token", r"npm_[A-Za-z0-9]{30,}"),
    ("pypi_token", r"pypi-AgEIcHlwaS5vcmc[A-Za-z0-9_-]{20,}"),
    ("hindsight_key", r"hsk_(?:sys_)?[0-9a-f]{32}(?:_[0-9a-f]{8,})?"),
    ("jwt", r"eyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),
    ("rurbot_tester", r"rurbot-tester-[a-z2-7]{24}"),
    ("telegram_bot", r"\b\d{8,10}:AA[A-Za-z0-9_-]{33}\b"),
]

_TOKEN_RE = re.compile("|".join(f"(?P<{name}>(?<![A-Za-z0-9_-]){pat})" for name, pat in _TOKEN_PATTERNS))

_PEM_RE = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?-----END [A-Z0-9 ]*PRIVATE KEY-----", re.S)

_SECRET_WORDS = (r"pass(?:word|wd|phrase)?|pwd|secret|token|api[_-]?key|apikey|access[_-]?key|"
                 r"private[_-]?key|client[_-]?secret|auth[_-]?key|recovery[_-]?code")

# KEY=value, key: value, "key": "value"  (variable names may carry prefixes like OPENCODE_GO_API_KEY)
_ASSIGN_RE = re.compile(
    rf"(?P<key>\b[A-Za-z0-9_]*(?:{_SECRET_WORDS})[A-Za-z0-9_]*\"?\s*[:=]\s*)(?P<q>[\"']?)(?P<val>(?!\[REDACTED)[^\s\"',;]{{4,}})",
    re.I)

# natural language: "password is X", "passphrase: X Y Z" (up to 4 words)
_PHRASE_RE = re.compile(
    rf"(?P<key>\b(?:{_SECRET_WORDS})\s+(?:is|was|=|:)\s+)(?P<val>(?!\[REDACTED)[^\s,;.]{{3,}}(?:\s+(?!and\b|but\b|so\b)[a-z0-9][^\s,;.]*){{0,3}})",
    re.I)

_BEARER_RE = re.compile(r"(?P<key>\bBearer\s+)(?P<val>(?!\[REDACTED)[A-Za-z0-9._~+/=-]{16,})")

_URL_CRED_RE = re.compile(r"(?P<key>\b[a-z][a-z0-9+.-]*://[^\s:/@]+:)(?P<val>(?!\[REDACTED)[^\s@/]+)(?=@)", re.I)

_COUNT_KEY = re.compile(r"tokens|token_?(count|limit|usage|budget)|max_?token|num_?token", re.I)
# a single word of 8+ characters mixing letters with digits or symbols
_CREDENTIAL_LIKE = re.compile(r"(?=[^\s]*[A-Za-z])(?=[^\s]*[\d_\-+/=!@#$%^&*])[^\s]{8,}")

# words that look like assignments but are not secrets ("password manager is KeePassXC")
_BENIGN_FOLLOWERS = re.compile(r"^(?:manager|managers|policy|reset|field|prompt|less|protected)\b", re.I)


def _tok(m: re.Match) -> str:
    return f"[REDACTED:{m.lastgroup}]"


def redact(text: str) -> str:
    if not text:
        return text
    out = _PEM_RE.sub("[REDACTED:private_key]", text)
    out = _TOKEN_RE.sub(_tok, out)
    out = _URL_CRED_RE.sub(lambda m: m.group("key") + "[REDACTED:url_password]", out)
    out = _BEARER_RE.sub(lambda m: m.group("key") + "[REDACTED:bearer]", out)
    def _assign(m: re.Match) -> str:
        # token counts and limits (max_tokens: 4096, token_count=1532) are numbers, not secrets
        if m.group("val").isdigit() and _COUNT_KEY.search(m.group("key")):
            return m.group(0)
        return m.group("key") + m.group("q") + "[REDACTED:assignment]"
    out = _ASSIGN_RE.sub(_assign, out)

    def _phrase(m: re.Match) -> str:
        key = m.group("key")
        word = key.split()[0]
        # "password manager is X" never reaches here (the regex needs is/was right after the
        # word); this guards "token is a JWT"-style prose with a tiny allow-list.
        if _BENIGN_FOLLOWERS.match(m.group("val")) or m.group("val").lower() in ("a", "an", "the", "not", "stored", "saved", "kept", "set", "required"):
            return m.group(0)
        # "Ivan's secret is chocolate cake" is a personal fact; "the token is 9f3k2Lx8Qp" is a credential
        if word.lower() in ("secret", "token") and not _CREDENTIAL_LIKE.fullmatch(m.group("val").split()[0]):
            return m.group(0)
        return key + "[REDACTED:" + word.lower() + "]"

    out = _PHRASE_RE.sub(_phrase, out)
    return out


def contains_secret(text: str) -> bool:
    return redact(text) != text
