# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""The pinned release bundle shipped inside the rurbot package."""

from __future__ import annotations

import os
import tomllib
from importlib import resources
from pathlib import Path
from typing import Any

from . import platform_info


def data_file(name: str) -> Path:
    return Path(str(resources.files("rurbot") / "data" / name))


def load(path: Path | None = None) -> dict[str, Any]:
    p = path or Path(os.environ.get("RURBOT_BUNDLE") or data_file("bundle.toml"))
    with p.open("rb") as f:
        return tomllib.load(f)


def tool_asset(bundle: dict[str, Any], tool: str, key: str | None = None) -> dict[str, Any]:
    key = key or platform_info.platform_key()
    try:
        asset = dict(bundle["tools"][tool]["assets"][key])
    except KeyError as exc:
        raise KeyError(f"bundle has no {tool} build for {key}") from exc
    asset.setdefault("member", tool)
    return asset


def hermes_url(bundle: dict[str, Any], which: str = "install_sh") -> str:
    h = bundle["hermes"]
    return h[which].format(commit=h["commit"], tag=h["tag"])
