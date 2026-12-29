# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""sha256-verified downloads and single-binary extraction (tar.gz, zip, bz2)."""

from __future__ import annotations

import bz2
import hashlib
import io
import os
import shutil
import stat
import tarfile
import tempfile
import zipfile
from pathlib import Path

import httpx

from .proc import RurbotError


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


RETRY_STATUS = {408, 425, 429, 500, 502, 503, 504}


def fetch(url: str, dest: Path, sha256: str | None = None, timeout: float = 600, attempts: int = 4) -> Path:
    """Download url to dest atomically; verify sha256 when given. Dropped connections and "try again
    later" answers (429, 5xx) are retried with growing pauses (honouring Retry-After, up to a minute).
    A file that is already there with the right checksum is used as it is."""
    import time
    if sha256 and dest.is_file() and sha256_file(dest) == sha256.lower():
        return dest
    last: Exception | None = None
    for attempt in range(attempts):
        try:
            return _fetch_once(url, dest, sha256, timeout)
        except _Retry as exc:
            last = exc
            wait = min(60.0, exc.after if exc.after is not None else 5.0 * (2 ** attempt))
        except (httpx.TransportError, OSError) as exc:
            last = exc
            wait = 5.0 * (2 ** attempt)
        if attempt + 1 < attempts:
            time.sleep(wait)
    raise RurbotError(f"download failed after {attempts} tries: {url} ({last})")


class _Retry(Exception):
    def __init__(self, msg: str, after: float | None):
        super().__init__(msg)
        self.after = after


def _fetch_once(url: str, dest: Path, sha256: str | None, timeout: float) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=dest.parent, prefix=".dl-")
    tmp = Path(tmp_name)
    h = hashlib.sha256()
    try:
        with os.fdopen(fd, "wb") as out, httpx.stream("GET", url, follow_redirects=True, timeout=timeout) as r:
            if r.status_code in RETRY_STATUS:
                ra = r.headers.get("Retry-After", "")
                raise _Retry(f"HTTP {r.status_code}", float(ra) if ra.isdigit() else None)
            if r.status_code != 200:
                raise RurbotError(f"download failed ({r.status_code}): {url}")
            for chunk in r.iter_bytes(1 << 20):
                h.update(chunk)
                out.write(chunk)
        if sha256 and h.hexdigest() != sha256.lower():
            raise RurbotError(f"checksum mismatch for {url}: expected {sha256}, got {h.hexdigest()}")
        os.replace(tmp, dest)
    finally:
        if tmp.exists():
            tmp.unlink()
    return dest


def extract_member(archive: Path, member: str, dest: Path) -> Path:
    """Extract one file (by basename) from a tar.gz/zip, or decompress a .bz2, to dest."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    name = archive.name.lower()
    if name.endswith(".bz2"):
        data = bz2.decompress(archive.read_bytes())
    elif name.endswith((".tar.gz", ".tgz")):
        with tarfile.open(archive, "r:gz") as tf:
            found = [m for m in tf.getmembers() if m.isfile() and Path(m.name).name == member]
            if not found:
                raise RurbotError(f"{member} not found in {archive.name}")
            f = tf.extractfile(found[0])
            assert f is not None
            data = f.read()
    elif name.endswith(".zip"):
        with zipfile.ZipFile(archive) as zf:
            found = [n for n in zf.namelist() if Path(n).name == member]
            if not found:
                raise RurbotError(f"{member} not found in {archive.name}")
            data = zf.read(found[0])
    else:
        data = archive.read_bytes()
    tmp = dest.with_suffix(dest.suffix + ".tmp")
    tmp.write_bytes(data)
    tmp.chmod(tmp.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    os.replace(tmp, dest)
    return dest


def install_tool(asset: dict, dest: Path, cache: Path) -> Path:
    """Fetch an asset described by the bundle and place its binary at dest."""
    url = asset["url"]
    archive = cache / url.rsplit("/", 1)[-1]
    if not (archive.exists() and sha256_file(archive) == asset["sha256"]):
        fetch(url, archive, asset["sha256"])
    return extract_member(archive, asset.get("member", dest.name), dest)


def copy_executable(src: Path, dest: Path) -> None:
    shutil.copy2(src, dest)
    dest.chmod(dest.stat().st_mode | stat.S_IXUSR)


__all__ = ["fetch", "extract_member", "install_tool", "sha256_file", "copy_executable", "io"]
