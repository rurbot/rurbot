# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""The Hindsight memory server rurbot runs for itself (Hermes talks to it as `local_external`).

Slim ONNX build (no torch), embedded Postgres under RURBOT_HOME, bound to 127.0.0.1, API-key auth."""

from __future__ import annotations

import os
import secrets
import shutil
import sys
import time
from pathlib import Path
from typing import Any

from .. import providers, runner, windows
from ..hindsight import Hindsight
from ..paths import Paths
from ..proc import RurbotError, ok, run, step, warn
from ..service import ServiceManager, ServiceSpec
from . import dbpass

SERVICE = "memory"
DEFAULT_PORT = 18888


def uv_bin() -> str:
    for cand in (shutil.which("uv"), str(Path.home() / ".local" / "bin" / "uv"),
                 str(Path.home() / ".cargo" / "bin" / "uv")):
        if cand and Path(cand).exists():
            return cand
    raise RurbotError("uv not found; run the rurbot bootstrap installer first")


def venv_python(paths: Paths) -> Path:
    return paths.hs_venv / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")


def pg0_instance(paths: Paths) -> str:
    from ..service import instance_suffix
    return f"rurbot{instance_suffix(paths)}"


def installed_version(paths: Paths) -> str:
    py = venv_python(paths)
    if not py.exists():
        return ""
    cp = run([py, "-c", "import importlib.metadata as m; print(m.version('hindsight-api-slim'))"],
             check=False, capture=True)
    return cp.stdout.strip() if cp.returncode == 0 else ""


def install(paths: Paths, bundle: dict[str, Any]) -> str:
    hs = bundle["hindsight"]
    want = hs["version"]
    if venv_python(paths).exists():
        windows.python_finds_runtime(paths, venv_python(paths))
    if installed_version(paths) == want:
        ok(f"memory engine Hindsight {want} already installed")
        return want
    uv = uv_bin()
    step(f"installing memory engine Hindsight {want} (ONNX build, no GPU libraries); about 500 MB to download")
    if not venv_python(paths).exists():
        run([uv, "venv", "--python", hs["python"], str(paths.hs_venv)], quiet=True)
        windows.python_finds_runtime(paths, venv_python(paths))
    else:  # Windows can't replace a running program; elsewhere the old one would go on running over the new files
        stop(paths)
    from ..packs._common import retry
    retry(lambda: run([uv, "pip", "install", "--python", str(venv_python(paths)), f"{hs['package']}=={want}"],
                      quiet=True, timeout=1800))
    if installed_version(paths) != want:
        raise RurbotError("Hindsight install did not produce the expected version")
    ok(f"Hindsight {want} installed")
    return want


def memory_route(state: dict[str, Any]):
    """(provider, model, base_url) memory extraction uses; provider None = store without extraction.

    `memory.llm_provider` names the service the user chose for memory, or "none". Empty is an older install's
    "same service as the agent" (`selfmanage.migrate_legacy` turns it into an explicit choice)."""
    from .. import spending
    if spending.memory_paused(state):  # the monthly limit is reached
        return None, "", ""
    return chosen_route(state)


def chosen_route(state: dict[str, Any]):
    """The user's choice, also while the monthly limit pauses it."""
    m, mdl = state["memory"], state["model"]
    pid = m.get("llm_provider") or mdl.get("provider") or ""
    if not pid or pid == "none":
        return None, "", ""
    p = providers.get(pid)
    if providers.route_problem(p, "memory"):
        return None, "", ""
    same = pid == mdl.get("provider")
    model = m.get("llm_model") or (mdl.get("model", "") if same else "")
    base = m.get("llm_base_url") or (mdl.get("base_url", "") if same else "")
    return p, model, base


def chatgpt_home(paths: Paths) -> Path:
    return paths.hindsight / "chatgpt"


def usable_cores() -> float:
    """CPU cores this process may really use: its CPU set, capped by a cgroup quota (e.g. `docker --cpus 2`)."""
    n = float(len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else os.cpu_count() or 1)
    try:
        quota, period = Path("/sys/fs/cgroup/cpu.max").read_text().split()[:2]
        if quota != "max":
            n = min(n, int(quota) / int(period))
    except (OSError, ValueError):
        pass
    return n


def reranker(state: dict[str, Any]) -> str:
    """Hindsight's re-ranker. The ONNX model needs time and about 1 GB of RAM, so computers with 1-2 cores use plain
    rank fusion. `memory.reranker` overrides."""
    choice = state["memory"].get("reranker", "auto")
    if choice in ("onnx", "rrf"):
        return choice
    return "rrf" if usable_cores() <= 2 else "onnx"


def build_env(paths: Paths, state: dict[str, Any], llm_api_key: str, tenant_key: str) -> dict[str, str]:
    m = state["memory"]
    env = {
        "HINDSIGHT_API_HOST": "127.0.0.1",
        "HINDSIGHT_API_PORT": str(m["port"]),
        # one embedded-Postgres instance per rurbot home (sandboxes get their own); port is picked automatically
        "HINDSIGHT_API_DATABASE_URL": f"pg0://hindsight:{dbpass.current(paths)}@{pg0_instance(paths)}"
                                      # pg0 leaves fsync off: a power cut could then damage the whole memory
                                      f"?data_dir={windows.plain(paths.hs_pgdata).as_posix()}&fsync=on",
        "HINDSIGHT_API_EMBEDDINGS_PROVIDER": "onnx",
        "HINDSIGHT_API_RERANKER_PROVIDER": reranker(state),
        # The re-ranker takes nearly all of a lookup's time. Upstream's 300 candidates in groups of 32 are too many for
        # a normal PC once the memory has grown large.
        "HINDSIGHT_API_RERANKER_MAX_CANDIDATES_LOW": "30",
        "HINDSIGHT_API_RERANKER_MAX_CANDIDATES_MID": "60",
        "HINDSIGHT_API_RERANKER_MAX_CANDIDATES_HIGH": "150",
        "HINDSIGHT_API_RERANKER_ONNX_BATCH_SIZE": "4",
        # AIs that think first need more than upstream's 1,024 tokens per step, or summary pages fail or stay empty
        "HINDSIGHT_API_REFLECT_MAX_COMPLETION_TOKENS": "32768",
        "HINDSIGHT_API_TENANT_EXTENSION": "hindsight_api.extensions.builtin.tenant:ApiKeyTenantExtension",
        "HINDSIGHT_API_TENANT_API_KEY": tenant_key,
        "HINDSIGHT_API_ENABLE_BANK_LLM_HEALTH": "true",  # llm_problem() asks it
        "HF_HOME": (paths.hindsight / "models").as_posix(),
        "HF_HUB_DISABLE_XET": "1",  # it writes a model only at its end, so the installer couldn't show any progress
        **runner.NO_USAGE_REPORTS,
        **windows.postgres_env(),
    }
    if state["user"].get("timezone") and sys.platform != "win32":  # Windows programs would misread the name as UTC
        env["TZ"] = state["user"]["timezone"]
    p, model, base = memory_route(state)
    env.update(providers.hindsight_llm_env(p, model, base, llm_api_key, chatgpt_home(paths).as_posix()))
    return env


def read_env(paths: Paths) -> dict[str, str]:
    return runner.read_env_file(paths.hs_env)


def tenant_key(paths: Paths) -> str:
    return read_env(paths).get("HINDSIGHT_API_TENANT_API_KEY", "")


def _missing_key(paths: Paths, state: dict[str, Any]) -> str:
    """The memory server doesn't start without its service's key (0.1.0a2 deleted it for OpenCode Go). Use the chat's
    key for the same service at the same address; without one, memory goes on without an AI and says so."""
    p, m, chat = memory_route(state)[0], state["memory"], state["model"]
    if p is None or p.signin != "key" or p.local or p.id == "custom":
        return ""
    if p.id == chat.get("provider") and (m.get("llm_base_url") or "") in ("", chat.get("base_url") or ""):
        key = runner.read_env_file(paths.hermes_home / ".env").get(p.key_env, "")
        if key:
            return key
    warn(f"memory has no key for {p.label}, so it keeps conversations without pulling facts out of them. Choose its "
         f"service again with `rurbot setup --memory-provider {p.id}`")
    m.update(llm_provider="none", llm_model="", llm_base_url="")
    return ""


def configure(paths: Paths, state: dict[str, Any], llm_api_key: str | None = None) -> bool:
    """Write hindsight.env (0600). Keeps the tenant key, and the LLM key unless one is given ('' drops it).

    Returns True when the file changed, i.e. a running server must restart to use it."""
    old = read_env(paths)
    key = llm_api_key if llm_api_key is not None else old.get("HINDSIGHT_API_LLM_API_KEY", "")
    key = key or _missing_key(paths, state)
    if memory_route(state)[0] is None and not state["memory"].get("unextracted_since"):
        # from now on memories are stored as they are; `rurbot memory extract` processes them once a service is set
        from datetime import datetime, timezone
        state["memory"]["unextracted_since"] = datetime.now(timezone.utc).isoformat()
    tkey = old.get("HINDSIGHT_API_TENANT_API_KEY") or secrets.token_hex(24)
    new = build_env(paths, state, key, tkey)
    if key and memory_route(state)[0] is None and chosen_route(state)[0] is not None:
        # A budget pause is not a sign-out. The provider stays disabled until the pause ends.
        new["HINDSIGHT_API_LLM_API_KEY"] = key
    from .. import hermes
    if hermes.plugin_settings_file(paths).exists():
        hermes.write_plugin_config(paths, state)  # its lowest score depends on the re-ranker
    if new == old:
        return False
    runner.write_env_file(paths.hs_env, new)
    return True


def service_spec(paths: Paths) -> ServiceSpec:
    return ServiceSpec(name=SERVICE, command=[str(paths.hs_api_bin)], env_file=paths.hs_env,
                       log_file=paths.hindsight / "logs" / "api.log", workdir=paths.hindsight,
                       description="Hindsight memory server (127.0.0.1)")


def client(paths: Paths, state: dict[str, Any], timeout: float = 300) -> Hindsight:
    return Hindsight(f"http://127.0.0.1:{state['memory']['port']}", api_key=tenant_key(paths), timeout=timeout)


def install_service(paths: Paths) -> ServiceManager:
    mgr = ServiceManager(paths)
    mgr.install(service_spec(paths), start=False)
    return mgr


def ensure_running(paths: Paths, state: dict[str, Any], timeout: float = 900, restart: bool = False) -> Hindsight:
    """Start the memory server if needed; restart=True makes a running one reload hindsight.env."""
    hs = client(paths, state)
    if not dbpass.settled(paths):  # an older install, or a new database that was interrupted
        step("giving the memory database its own password")
        stop(paths)
        dbpass.settle(paths)
        configure(paths, state)
    if _saves_unsafely(paths):
        step("restarting the memory database, so that a power cut can't damage it")
        ServiceManager(paths).stop(SERVICE)
        stop_database(paths)
    if restart and ServiceManager(paths).is_running(SERVICE):
        step("restarting the memory server with its new settings")
        ServiceManager(paths).start(SERVICE)  # start = restart on every backend
        if not hs.wait_healthy(timeout=timeout):
            raise RurbotError(f"memory server did not come back within {timeout}s; see {paths.hindsight / 'logs' / 'api.log'}")
        return hs
    if hs.health():
        return hs
    mgr = ServiceManager(paths)
    if not (paths.run / f"{SERVICE}.spec").exists():
        mgr.install(service_spec(paths), start=False)
    if mgr.is_running(SERVICE) and hs.wait_healthy(timeout=min(timeout, 180)):
        return hs  # it was still starting up; don't restart it
    step("starting the memory server (the first start downloads about 650 MB of local models)")
    mgr.start(SERVICE)
    if not hs.wait_healthy(timeout=timeout):
        log = paths.hindsight / "logs" / "api.log"
        tail = log.read_text(errors="replace")[-2000:] if log.exists() else "(no log)"
        raise RurbotError(f"memory server did not become healthy in {timeout}s. Log tail:\n{tail}")
    dbpass.remember(paths)
    ok(f"memory server healthy on 127.0.0.1:{state['memory']['port']}")
    return hs


LLM_PROBLEMS = {"auth_failed": "it refused the key or sign-in", "timeout": "it didn't answer in time",
                "not_configured": "it isn't set up"}


def llm_problem(paths: Paths, state: dict[str, Any]) -> str:
    """Ask the running memory server for one short reply from the AI it uses. '' = it answered (or none is used)."""
    p = memory_route(state)[0]
    if p is None:
        return ""
    status = ""
    for attempt in range(3):
        if attempt:
            time.sleep(5)
        status = client(paths, state).llm_health(state["memory"]["bank"])
        if status not in ("timeout", "unreachable"):
            break
    if status == "connected" or (status == "timeout" and p.local):  # a slow computer still loading its model
        return ""
    return LLM_PROBLEMS.get(status) or f"it gave no usable answer; the reason is in {paths.hindsight / 'logs' / 'api.log'}"


def stop(paths: Paths) -> None:
    ServiceManager(paths).stop(SERVICE)
    if sys.platform == "win32" and _database_runs(paths):
        # there the database goes on without the server, and its folder couldn't be moved or deleted
        stop_database(paths)


def stop_database(paths: Paths) -> None:
    from .. import backup
    run([backup.pg_bin("pg_ctl"), "stop", "-D", windows.plain(paths.hs_pgdata), "-m", "fast", "-w", "-t", "60"], check=False, quiet=True)


def _database_runs(paths: Paths) -> bool:
    return (paths.hs_pgdata / "postmaster.pid").exists()


def _saves_unsafely(paths: Paths) -> bool:
    """The database was started without fsync (rurbot up to 0.1.0a10). It can outlive the memory server, and a new
    server goes on with a running one as it is. Postgres writes down the options it was started with."""
    opts = paths.hs_pgdata / "postmaster.opts"
    return ("fsync=on" in read_env(paths).get("HINDSIGHT_API_DATABASE_URL", "") and _database_runs(paths)
            and opts.exists() and "fsync=on" not in opts.read_text(errors="replace"))
