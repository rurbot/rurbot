# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""AI services: how one user choice maps onto Hermes, Hindsight (memory) and OpenCode (coding).

The beginner list lives in data/providers.toml. Technical users can also name any provider Hermes
knows as `hermes:<id>` (an API-key provider from Hermes' registry, routed OpenAI-compatibly)."""

from __future__ import annotations

import json
import tomllib
import urllib.error
import urllib.request
from dataclasses import dataclass, field

from . import bundle as bundle_mod
from .proc import RurbotError


@dataclass(frozen=True)
class Provider:
    id: str
    label: str
    group: str                      # subscription | key | local | advanced
    hermes_provider: str            # Hermes `model.provider`
    signin: str = "key"             # key | device | none
    blurb: str = ""
    key_env: str = ""               # env var holding the key (Hermes .env)
    key_url: str = ""
    key_check: str = "openai"       # how to test a key without Hermes: openai | anthropic | gemini | none
    base_url: str = ""              # OpenAI-compatible endpoint (coding, self-improvement, custom routes)
    hs_provider: str = ""           # Hindsight provider for memory extraction
    hs_signin: str = ""             # "" | chatgpt
    memory_note: str = ""           # told once when memory starts using this service
    agent_model: str = ""
    memory_model: str = ""
    agent_prefer: tuple[str, ...] = ()
    memory_prefer: tuple[str, ...] = ()
    opencode: str = ""
    opencode_signin: str = ""
    litellm: str = ""
    local: bool = False
    agents_only: bool = False       # its terms allow only agents that call it directly (no gateway, no workers)
    order: int = 50
    extra: dict = field(default_factory=dict, compare=False, hash=False)

    # pre-catalog name, still used by older code paths
    @property
    def hs_base_url(self) -> str:
        return self.base_url

    @property
    def default_model(self) -> str:
        return self.agent_model

    @property
    def needs_key(self) -> bool:
        return self.signin == "key" and not self.local


def _load() -> dict[str, Provider]:
    with bundle_mod.data_file("providers.toml").open("rb") as f:
        raw = tomllib.load(f)
    out = {}
    for pid, d in raw.items():
        out[pid] = Provider(
            id=pid, label=d["label"], group=d["group"], hermes_provider=d["hermes"],
            signin=d.get("signin", "key"), blurb=d.get("blurb", ""), key_env=d.get("key_env", ""),
            key_url=d.get("key_url", ""), key_check=d.get("key_check", "openai"), base_url=d.get("base_url", ""),
            hs_provider=d.get("hindsight", ""), hs_signin=d.get("hs_signin", ""),
            memory_note=d.get("memory_note", ""),
            agent_model=d.get("agent_model", ""), memory_model=d.get("memory_model", ""),
            agent_prefer=tuple(d.get("agent_prefer", ())), memory_prefer=tuple(d.get("memory_prefer", ())),
            opencode=d.get("opencode", ""), opencode_signin=d.get("opencode_signin", ""),
            litellm=d.get("litellm", ""), local=d.get("local", False),
            agents_only=d.get("agents_only", False), order=d.get("order", 50))
    return out


PROVIDERS: dict[str, Provider] = _load()
# ids used before the catalog existed
ALIASES = {"openai-api": "openai", "google": "gemini", "openai-codex": "chatgpt"}


def from_hermes_registry(hid: str, label: str, key_env: str, base_url: str) -> Provider:
    """A provider Hermes knows but the beginner list doesn't (technical users: `--provider hermes:<id>`)."""
    anthropic_style = base_url.rstrip("/").endswith("/anthropic")
    return Provider(id=f"hermes:{hid}", label=label or hid, group="advanced", hermes_provider=hid, signin="key",
                    key_env=key_env, base_url=base_url, key_check="none" if anthropic_style else "openai",
                    hs_provider="anthropic" if anthropic_style else "openai", agent_prefer=(), memory_prefer=())


_EXTRA: dict[str, Provider] = {}


def register(p: Provider) -> None:
    _EXTRA[p.id] = p


def _from_saved(pid: str) -> Provider | None:
    """A `hermes:<id>` service chosen earlier: setup saved its registry entry, so a fresh process knows it too."""
    try:
        from . import state as state_mod
        from .paths import Paths
        f = Paths.default().state_file
        entry = (state_mod.load(f).get("providers_extra") or {}).get(pid) if f.exists() else None
    except Exception:  # noqa: BLE001
        return None
    if not entry:
        return None
    p = from_hermes_registry(pid.split(":", 1)[1], entry.get("label", ""), entry.get("key_env", ""),
                             entry.get("base_url", ""))
    register(p)
    return p


def get(provider_id: str) -> Provider:
    pid = ALIASES.get(provider_id, provider_id)
    if pid in PROVIDERS:
        return PROVIDERS[pid]
    if pid in _EXTRA:
        return _EXTRA[pid]
    if pid.startswith("hermes:") and _from_saved(pid) is not None:
        return _EXTRA[pid]
    raise KeyError(f"unknown provider {provider_id!r}; choose one of {', '.join(PROVIDERS)} or hermes:<id>")


ROUTES = {"chat": "chat with the assistant", "memory": "memory fact extraction",
          "gateway": "the local model gateway", "worker": "background workers (skill self-improvement)"}


def route_problem(p: Provider, route: str) -> str:
    """Why this service may not be used for this route ('' = allowed). One rule for every route."""
    if route == "memory":
        if p.id.startswith("hermes:") and not p.base_url:  # its key would go to the engine's own default address
            return f"rurbot doesn't know the address of {p.label}, so memory can't use it"
    if route in ("gateway", "worker"):
        if p.agents_only:
            return (f"{p.label} may only be called directly by the assistant itself (its terms), not through "
                    f"{ROUTES[route]}")
        if p.signin != "key" and not p.local:
            return f"{ROUTES[route]} can't share a {p.label} sign-in"
    return ""


def beginner_list() -> list[Provider]:
    return sorted((p for p in PROVIDERS.values()), key=lambda p: p.order)


# ------------------------------------------------------------------------------ models
def local_models(base_url: str, timeout: float = 5.0) -> list[str]:
    """The chat models a service on this computer (Ollama, LM Studio) has downloaded, from its OpenAI-style
    /models list; embedding models can't chat and are left out. Raises when the service doesn't answer."""
    url = base_url.rstrip("/") + "/models"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:  # noqa: S310 (a local address from the catalog)
            data = json.loads(r.read().decode() or "{}")
    except (OSError, ValueError) as exc:
        raise RurbotError(f"the service isn't answering at {base_url}: start it, then choose it again") from exc
    ids = [m.get("id") for m in (data.get("data") or []) if isinstance(m, dict)]
    return [i for i in ids if isinstance(i, str) and i and "embed" not in i.lower()]


def pick_model(preferred: str, prefer: tuple[str, ...], available: list[str], otherwise: str = "") -> str:
    """The catalog default when the provider still offers it, else the first preference match, else *otherwise*."""
    if not available:
        return preferred or otherwise
    if preferred and preferred in available:
        return preferred
    for word in prefer:
        for name in available:
            if word.lower() in name.lower():
                return name
    return otherwise or available[0]  # the service no longer offers the catalog default: take one it does offer


# ------------------------------------------------------------------------------ Hindsight
def hindsight_llm_env(p: Provider, model: str, base_url: str = "", api_key: str = "",
                      chatgpt_home: str = "") -> dict[str, str]:
    """HINDSIGHT_API_LLM_* for memory extraction on provider *p* ('none' = store without extraction)."""
    if p is None:
        return {"HINDSIGHT_API_LLM_PROVIDER": "none"}
    env = {"HINDSIGHT_API_LLM_PROVIDER": p.hs_provider or "openai", "HINDSIGHT_API_LLM_MODEL": model}
    own = p.hs_provider in ("openai", "") or p.local or p.id == "custom" or p.id.startswith("hermes:")
    url = base_url or (p.base_url if own else "")
    if url:
        env["HINDSIGHT_API_LLM_BASE_URL"] = url
    if p.hs_signin == "chatgpt" and chatgpt_home:
        env["HINDSIGHT_API_LLM_CHATGPT_HOME"] = chatgpt_home
    if api_key:
        env["HINDSIGHT_API_LLM_API_KEY"] = api_key
    elif p.local:
        env["HINDSIGHT_API_LLM_API_KEY"] = "not-needed"
    if p.local:
        # One model on this computer answers one request after the other. Hindsight would send up to 32 at once and give
        # each up after two minutes, even one that only waited, then send it again: the chat waits behind all of them.
        env["HINDSIGHT_API_LLM_MAX_CONCURRENT"] = "1"
        env["HINDSIGHT_API_LLM_TIMEOUT"] = "900"
        env["HINDSIGHT_API_REFLECT_WALL_TIMEOUT"] = "7200"  # a whole summary page; five minutes include the waiting
    if p.id == "ollama":
        # Hindsight's own way for Ollama always asks for batches of 512. Ollama had chosen larger ones for the chat, so
        # it loads the model again, and the chat's next message waits until the whole conversation is read again. Over
        # the address the chat uses too, neither asks for a size. Hindsight's own way doesn't let the model think either.
        env["HINDSIGHT_API_LLM_OPENAI_COMPATIBLE_ENFORCE_SCHEMA"] = "true"
        env["HINDSIGHT_API_LLM_REASONING_EFFORT"] = "none"
    return env


# ------------------------------------------------------------------------------ key check (no Hermes needed)
class KeyCheck:
    OK, BAD, UNKNOWN = "ok", "bad", "unknown"


def check_key(p: Provider, key: str, base_url: str = "", timeout: float = 15) -> tuple[str, str]:
    """Ask the service whether the key works (lists models). Returns (ok|bad|unknown, plain message)."""
    url = (base_url or p.base_url).rstrip("/")
    if p.key_check == "none" or not url:
        return KeyCheck.UNKNOWN, "can't check this key before setup; it will be tested with a real reply"
    headers = {"User-Agent": "rurbot-setup"}
    if p.key_check == "anthropic":
        req_url = "https://api.anthropic.com/v1/models"
        headers.update({"x-api-key": key, "anthropic-version": "2023-06-01"})
    elif p.key_check == "gemini":
        req_url = "https://generativelanguage.googleapis.com/v1beta/models"
        headers["x-goog-api-key"] = key
    else:
        req_url = f"{url}/models"
        headers["Authorization"] = f"Bearer {key}"
    try:
        with urllib.request.urlopen(urllib.request.Request(req_url, headers=headers), timeout=timeout) as r:
            json.loads(r.read() or b"{}")
        return KeyCheck.OK, "key accepted"
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            return KeyCheck.BAD, "the service says this key is not valid"
        if e.code == 402:
            return KeyCheck.BAD, "the key works but the account has no credit"
        return KeyCheck.UNKNOWN, f"the service answered {e.code}; the key will be tested with a real reply"
    except (urllib.error.URLError, TimeoutError, OSError):
        return KeyCheck.UNKNOWN, "couldn't reach the service to check the key; it will be tested with a real reply"
    except ValueError:
        return KeyCheck.UNKNOWN, "unexpected answer while checking the key; it will be tested with a real reply"
