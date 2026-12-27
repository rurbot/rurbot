# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

import io
import json
import sqlite3
import zipfile

from rurbot import datarepo, state
from rurbot.memory import ops
from rurbot.paths import Paths

FAKE_KEY = "ghp_" + "b" * 36


def _paths(tmp_path):
    p = Paths(tmp_path / "home")
    p.ensure()
    return p


def test_sync_log_redacts_and_is_incremental(tmp_path):
    p = _paths(tmp_path)
    sess = p.hermes_home / "sessions"
    sess.mkdir(parents=True)
    f = sess / "20261220_101500_abcd1234.jsonl"
    lines = [
        {"role": "session_meta", "platform": "cli", "model": "m", "tools": []},
        {"role": "user", "content": f"my token is {FAKE_KEY} please remember", "timestamp": "t1"},
        {"role": "assistant", "content": "I won't store it.", "tool_calls": [
            {"function": {"name": "terminal", "arguments": '{"cmd": "ls"}'}}], "timestamp": "t2"},
        {"role": "tool", "content": "x" * 10000, "timestamp": "t3"},
    ]
    f.write_text("\n".join(json.dumps(x) for x in lines))
    assert ops.sync_log(p) == 1
    out = p.log / "2026" / "12" / "20" / "20261220_101500_abcd1234.jsonl"
    body = out.read_text()
    assert FAKE_KEY not in body and "[REDACTED" in body
    rows = [json.loads(x) for x in body.splitlines()]
    assert rows[0]["session"] == "20261220_101500_abcd1234" and rows[0]["platform"] == "cli"
    assert rows[2]["tool_calls"] == ['terminal({"cmd": "ls"})']
    assert len(rows[3]["content"]) == 4000
    assert ops.sync_log(p) == 0  # unchanged file is skipped


def test_render_user_md(tmp_path):
    p = _paths(tmp_path)
    st = state.load(p.state_file)
    st["user"].update(name="Alex", aliases=["AJ"])
    models = {"user-profile": {"name": "User profile", "content": "Prefers short answers."},
              "active-projects": {"name": "Active projects", "content": ""}}
    out = ops.render_user_md(p, st, models).read_text()
    assert "Name: Alex (also: AJ)" in out and "Prefers short answers." in out
    assert "Active projects" not in out


def test_scrub_archive_replaces_everywhere():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("manifest.json", json.dumps({"fact_count": 1}))
        z.writestr("documents/000000.json", json.dumps({
            "original_text": "the vault code is Zebra-42 ok", "facts": [{"text": "Code zebra-42 exists"}]}))
        z.writestr("banks.json", json.dumps({"row": json.dumps({"note": "ZEBRA-42"})}))
    clean = ops.scrub_archive(buf.getvalue(), ["zebra-42"])
    z = zipfile.ZipFile(io.BytesIO(clean))
    blob = b"".join(z.read(n) for n in z.namelist()).decode().lower()
    assert "zebra-42" not in blob
    assert "[forgotten]" in blob
    assert json.loads(z.read("manifest.json")) == {"fact_count": 1}


def test_scrub_sqlite(tmp_path):
    db = tmp_path / "state.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE messages (id INTEGER, content TEXT, meta JSON)")
    con.execute("CREATE VIRTUAL TABLE notes USING fts5(body)")
    con.execute("INSERT INTO messages VALUES (1, 'my pin is Zebra-42', '{}'), (2, 'nothing', '{\"to\": \"ИВАН\"}')")
    con.execute("INSERT INTO notes VALUES ('call Иван about zebra-42')")
    con.commit()
    con.close()
    assert ops._sqlite(db, ["zebra-42", "иван"], fix=False)
    assert ops._sqlite(db, ["zebra-42", "иван"], fix=True)
    con = sqlite3.connect(db)
    assert [r[0] for r in con.execute("SELECT content FROM messages ORDER BY id")] == ["my pin is [FORGOTTEN]", "nothing"]
    assert "ИВАН" not in con.execute("SELECT meta FROM messages WHERE id = 2").fetchone()[0]
    assert con.execute("SELECT count(*) FROM notes WHERE notes MATCH 'zebra'").fetchone()[0] == 0
    assert con.execute("SELECT body FROM notes").fetchone()[0] == "call [FORGOTTEN] about [FORGOTTEN]"
    con.close()
    assert ops._sqlite(db, ["zebra-42", "иван"], fix=False) == []
    assert b"Zebra-42" not in db.read_bytes() and "Иван".encode() not in db.read_bytes()


def test_scan_files_cleans_logs_caches_and_reports_settings(tmp_path):
    p = _paths(tmp_path)
    (p.hermes_home / "logs").mkdir(parents=True)
    (p.hermes_home / "logs" / "agent.log").write_text("user said: my code is Zebra-42\n")
    (p.hermes_home / "spawn-ledger.json").write_text('{"prompt": "ZEBRA-42"}')
    (p.hermes_home / "config.yaml").write_text("note: zebra-42\n")
    (p.hermes_home / "audio_cache").mkdir()
    (p.hermes_home / "audio_cache" / "x.mp3").write_bytes(b"\x00zebra-42\x00")
    store = p.home / "desktop-data" / "Local Storage"
    store.mkdir(parents=True)
    (store / "000003.log").write_bytes(b"\x01Zebra-42\x02")
    p.logs.mkdir(parents=True, exist_ok=True)
    (p.logs / "nightly.log").write_text("$ git log -SZebra-42\n")
    changed, left = ops.scan_files(p, ["zebra-42"], fix=True)
    assert "Zebra-42" not in (p.hermes_home / "logs" / "agent.log").read_text()
    assert "ZEBRA-42" not in (p.hermes_home / "spawn-ledger.json").read_text()
    assert not (p.hermes_home / "audio_cache" / "x.mp3").exists() and not store.exists()
    assert "zebra-42" not in (p.logs / "nightly.log").read_text().lower()
    assert any("config.yaml" in x for x in left) and "zebra-42" in (p.hermes_home / "config.yaml").read_text()
    _c, left = ops.scan_files(p, ["zebra-42"], fix=False)
    assert len(left) == 1 and "config.yaml" in left[0]


def test_datarepo_init_commit_and_scrub_history(tmp_path):
    p = _paths(tmp_path)
    datarepo.init(p, name="Alex", aliases=["AJ"])
    assert (p.wiki / "me" / "identity.md").read_text().count("AJ") == 1
    assert (p.data / "README.md").exists() and (p.data / ".git" / "hooks" / "pre-commit").exists()
    assert "autocrlf = false" in (p.data / ".git" / "config").read_text()  # Git for Windows would change line ends
    assert datarepo.is_clean(p)
    note = p.wiki / "concepts" / "note.md"
    note.write_text("the vault code is Zebra-42\n")
    assert datarepo.commit_all(p, "add note")
    assert datarepo.history_contains(p, "Zebra-42")
    note.write_text("the vault code is [FORGOTTEN]\n")
    datarepo.commit_all(p, "scrub")
    datarepo.scrub_history(p, ["Zebra-42"])
    assert not datarepo.history_contains(p, "Zebra-42")
    assert datarepo.is_clean(p)


def test_scrub_history_any_case_messages_and_names(tmp_path):
    p = _paths(tmp_path)
    datarepo.init(p, name="Alex", aliases=[])
    (p.wiki / "concepts" / "ivan.md").write_text("Met Ivan. IVAN said hi. Обади се на ИВАН.\n")
    datarepo.commit_all(p, "add the rule 'never mention Ivan'")
    for term in ("ivan", "иван"):
        assert datarepo.history_contains(p, term)
        datarepo.scrub_history(p, [term])
        assert not datarepo.history_contains(p, term)
