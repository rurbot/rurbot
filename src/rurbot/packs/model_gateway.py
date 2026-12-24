# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Model-gateway pack: one local door for every model call (LiteLLM proxy on 127.0.0.1).

Adds provider fallbacks, spend logs and a single place for future guard models (e.g. prompt-injection
filters). Hermes and OpenCode talk to the gateway; the real provider key lives only in the gateway's env."""

from __future__ import annotations

import secrets
import time
from pathlib import Path

import httpx

from .. import hermes, platform_info, providers, runner
from .. import state as state_mod
from ..proc import RurbotError, ok
from ..service import ServiceManager, ServiceSpec
from ._common import pip_install, venv, venv_bin

NAME = "model-gateway"
SUMMARY = "one local door for all model calls (LiteLLM): fallbacks, spend log, guard hook"
SIZE = "~400MB"
PLATFORMS = {"linux", "darwin", "windows"}
REQUIRES: list[str] = []
LITELLM_VERSION = "1.114.2"
# LiteLLM is MIT, but its [proxy] extra also pulls in litellm-enterprise, whose license allows production
# use only with a paid BerriAI subscription. The proxy runs without it (its enterprise imports are
# optional), so rurbot never installs it: everything in the gateway stays free software.
EXCLUDE = ("litellm-enterprise",)
PORT = 18892

# rurbot provider id -> LiteLLM model prefix
PREFIX = {"anthropic": "anthropic", "openai": "openai", "openrouter": "openrouter", "deepseek": "deepseek"}


def root(paths) -> Path:
    return paths.packs / NAME


def env_file(paths) -> Path:
    return paths.secrets / "model-gateway.env"


def _config(st: dict) -> str:
    m = st["model"]
    p = providers.get(m["provider"])
    if p.id in PREFIX:
        params = f'      model: "{PREFIX[p.id]}/{m["model"]}"\n'
    else:
        params = (f'      model: "openai/{m["model"]}"\n'
                  f'      api_base: "{m.get("base_url") or p.hs_base_url}"\n')
    key_env = p.key_env or "RURBOT_LOCAL_KEY"
    params += f'      api_key: "os.environ/{key_env}"\n'
    return ("model_list:\n"
            "  - model_name: rurbot-main\n"
            "    litellm_params:\n" + params +
            "litellm_settings:\n"
            "  drop_params: true\n"
            "  telemetry: false\n"
            "  num_retries: 2\n"
            "  request_timeout: 600\n"
            "  # guard hook: add pre-call checks here (callbacks) when a guard model is chosen\n"
            "general_settings:\n"
            "  master_key: os.environ/LITELLM_MASTER_KEY\n")


def base_url(st) -> str:
    return f"http://127.0.0.1:{st['model_gateway']['port']}/v1"


def _wait(st, key: str, timeout: float = 240) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            r = httpx.get(base_url(st) + "/models", headers={"Authorization": f"Bearer {key}"}, timeout=5)
            if r.status_code == 200:
                return True
        except httpx.HTTPError:
            pass
        time.sleep(3)
    return False


def install(paths, st) -> None:
    if not st["model"].get("provider"):
        raise RurbotError("choose an AI service first (`rurbot setup`)")
    why = providers.route_problem(providers.get(st["model"]["provider"]), "gateway")
    if why:
        raise RurbotError(why + ". Use the gateway with another service (OpenRouter, Anthropic, OpenAI, DeepSeek, "
                          "a local server).")
    py = venv(paths, NAME)
    pip_install(paths, py, f"litellm[proxy]=={LITELLM_VERSION}", exclude=EXCLUDE)
    cfg = root(paths) / "config.yaml"
    cfg.write_text(_config(st))
    p = providers.get(st["model"]["provider"])
    henv = runner.read_env_file(paths.hermes_home / ".env")
    cur = runner.read_env_file(env_file(paths))
    master = cur.get("LITELLM_MASTER_KEY") or "sk-rurbot-" + secrets.token_urlsafe(32)
    key_env = p.key_env or "RURBOT_LOCAL_KEY"
    values = {"LITELLM_MASTER_KEY": master, key_env: henv.get(key_env, "no-key-required"),
              "LITELLM_TELEMETRY": "False", "LITELLM_LOG": "ERROR", "DISABLE_ADMIN_UI": "True"}
    runner.write_env_file(env_file(paths), values)
    gw = st.setdefault("model_gateway", {})
    gw["port"] = gw.get("port") or platform_info.pick_port(PORT)
    spec = ServiceSpec(name=NAME, command=[str(venv_bin(py, "litellm")), "--config", str(cfg), "--host", "127.0.0.1",
                                           "--port", str(gw["port"])],
                       env_file=env_file(paths), log_file=root(paths) / "gateway.log", workdir=root(paths),
                       description="local model gateway")
    ServiceManager(paths).install(spec, start=True)
    if not _wait(st, master):
        log = root(paths) / "gateway.log"
        raise RurbotError("model gateway did not start:\n" + (log.read_text()[-1500:] if log.exists() else ""))
    gw.update({"enabled": True, "base_url": base_url(st)})
    hermes.write_env_values(paths, {"RURBOT_GATEWAY_KEY": master})
    for k, v in hermes.desired_settings(st).items():
        if k.startswith(("model.", "providers.")) and v is not None:
            hermes.config_set(paths, k, v)
    state_mod.save(paths.state_file, st)
    from . import coding
    coding.refresh(paths, st)
    ok(f"model calls now go through 127.0.0.1:{gw['port']}")


def verify(paths, st):
    gw = st.get("model_gateway") or {}
    key = runner.read_env_file(env_file(paths)).get("LITELLM_MASTER_KEY", "")
    if not gw.get("enabled") or not key:
        return False, "gateway not enabled"
    try:
        r = httpx.post(base_url(st) + "/chat/completions", headers={"Authorization": f"Bearer {key}"}, timeout=120,
                       json={"model": "rurbot-main", "max_tokens": 20,
                             "messages": [{"role": "user", "content": "Reply with exactly: GATEWAY-OK"}]})
        text = r.json()["choices"][0]["message"]["content"] if r.status_code == 200 else r.text[:200]
    except (httpx.HTTPError, KeyError, ValueError) as exc:
        return False, f"gateway call failed: {exc}"
    cfg = hermes.read_config(paths)
    routed = hermes.get_key(cfg, "model.provider") == "rurbot"
    return ("GATEWAY-OK" in text) and routed, f"gateway answered {text.strip()[:40]!r}; Hermes routed: {routed}"


def remove(paths, st) -> None:
    st.pop("model_gateway", None)
    for k, v in hermes.desired_settings(st).items():
        if k.startswith(("model.", "providers.")) and v is not None:
            hermes.config_set(paths, k, v)
    ServiceManager(paths).uninstall(NAME)
    env_file(paths).unlink(missing_ok=True)
    import shutil
    shutil.rmtree(root(paths), ignore_errors=True)
    state_mod.save(paths.state_file, st)
    from . import coding
    coding.refresh(paths, st)
