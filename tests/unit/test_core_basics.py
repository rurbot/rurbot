# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

import bz2
import hashlib
import io
import os
import tarfile
import zipfile

import pytest

from rurbot import bundle, download, state
from rurbot.paths import Paths
from rurbot.proc import RurbotError


def test_paths_layout(tmp_path):
    p = Paths(tmp_path / "rb")
    p.ensure()
    assert p.hermes_home == tmp_path / "rb" / "hermes"
    assert p.skills == tmp_path / "rb" / "data" / "skills"
    assert p.secrets.is_dir() and (os.name == "nt" or oct(p.secrets.stat().st_mode)[-3:] == "700")


def test_state_roundtrip_merges_defaults(tmp_path):
    f = tmp_path / "rurbot.toml"
    s = state.load(f)
    s["user"]["name"] = "Alex"
    s["memory"]["port"] = 18888
    state.save(f, s)
    again = state.load(f)
    assert again["user"]["name"] == "Alex"
    assert again["memory"]["bank"] == "rurbot"
    assert state.bank_generation_id(again) == "rurbot-g1"


def test_bundle_has_every_platform():
    b = bundle.load()
    for tool in ("gitleaks", "restic"):
        for key in ("linux-x86_64", "linux-arm64", "darwin-arm64", "windows-x86_64"):
            a = bundle.tool_asset(b, tool, key)
            assert a["url"].startswith("https://") and len(a["sha256"]) == 64
    assert len(b["hermes"]["commit"]) == 40
    assert b["hermes"]["commit"] in bundle.hermes_url(b)


def test_extract_members(tmp_path):
    payload = b"#!/bin/sh\necho hi\n"
    tgz = tmp_path / "t.tar.gz"
    with tarfile.open(tgz, "w:gz") as tf:
        info = tarfile.TarInfo("dir/tool")
        info.size = len(payload)
        tf.addfile(info, io.BytesIO(payload))
    z = tmp_path / "t.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("x/tool.exe", payload)
    b = tmp_path / "tool.bz2"
    b.write_bytes(bz2.compress(payload))
    for arch, member in ((tgz, "tool"), (z, "tool.exe"), (b, "tool")):
        out = download.extract_member(arch, member, tmp_path / "out" / arch.name)
        assert out.read_bytes() == payload
    with pytest.raises(RurbotError):
        download.extract_member(tgz, "missing", tmp_path / "nope")


def test_sha256_file(tmp_path):
    f = tmp_path / "a"
    f.write_bytes(b"abc")
    assert download.sha256_file(f) == hashlib.sha256(b"abc").hexdigest()


def test_reinstall_puts_a_kept_memory_database_back(tmp_path):
    from rurbot import restore
    from rurbot.paths import Paths
    p = Paths(tmp_path)
    p.hs_pgdata.mkdir(parents=True)  # the empty folder `rurbot install` has just made
    assert not restore.reattach_database(p)
    for stamp, text in (("20261201T000000Z", "older"), ("20261202T000000Z", "newest")):
        kept = tmp_path / f"memory-database-kept-{stamp}"
        kept.mkdir()
        (kept / "PG_VERSION").write_text(text)
    assert restore.reattach_database(p)
    assert (p.hs_pgdata / "PG_VERSION").read_text() == "newest"
    assert not restore.reattach_database(p)  # a database that is there is never replaced
    assert (tmp_path / "memory-database-kept-20261201T000000Z").exists()


def test_nothing_rurbot_starts_reports_usage(tmp_path):
    """onnxruntime, which runs the memory models, sends usage data to Microsoft unless this is set."""
    from rurbot import hermes, state as state_mod
    from rurbot.memory import server
    from rurbot.paths import Paths
    p = Paths(tmp_path / ".rurbot")
    for env in (hermes.env(p), server.build_env(p, state_mod.load(p.state_file), "", "t")):
        assert env["ORT_DISABLE_TELEMETRY"] == "1"


def test_hermes_own_updates_are_switched_off(tmp_path):
    import json
    from rurbot import hermes
    from rurbot.paths import Paths
    p = Paths(tmp_path / ".rurbot")
    f = p.hermes_agent / "install-stamp.json"
    f.parent.mkdir(parents=True)
    f.write_text(json.dumps({"schemaVersion": 2, "commit": "a6a7", "source": "git", "updateMechanism": "self"}))
    hermes.own_updates(p, False)
    hermes.own_updates(p, False)
    got = json.loads(f.read_text())
    assert got == {"schemaVersion": 2, "commit": "a6a7", "source": "commit-build", "updateMechanism": "external"}
    hermes.own_updates(p, True)  # before its installer runs again
    assert json.loads(f.read_text())["updateMechanism"] == "self"
    f.write_text("broken")
    hermes.own_updates(p, False)  # says so, doesn't stop the install
    assert f.read_text() == "broken"


def test_a_file_is_replaced_although_someone_is_reading_it(tmp_path):
    import threading
    from rurbot.files import replace_file
    f, new = tmp_path / "state.json", tmp_path / "state.tmp"
    f.write_text("old")
    new.write_text("new")
    reader = f.open()
    threading.Timer(0.5, reader.close).start()
    replace_file(new, f)
    assert f.read_text() == "new" and not new.exists()
