# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

from rurbot import cli


def test_chat_passes_options_through(monkeypatch):
    seen = {}
    monkeypatch.setattr(cli, "cmd_chat", lambda a: seen.setdefault("args", a.args) and 0)
    assert cli.main(["chat", "-z", "hello", "--yolo-not-parsed-here"]) == 0
    assert seen["args"] == ["-z", "hello", "--yolo-not-parsed-here"]


def test_parser_knows_every_command():
    p = cli.build_parser()
    for cmd in ("install", "doctor", "conformance", "memory", "wiki", "nightly", "schedule", "backup", "pack",
                "metrics", "review", "skills", "evolve", "update", "sandbox", "uninstall"):
        assert cmd in p.format_help()


def test_install_packs_flag_parses():
    from rurbot.install import Options, choose_packs
    from rurbot import state
    from pathlib import Path
    st = state.load(Path("/nonexistent"))
    assert choose_packs(st, Options(non_interactive=True, packs=["search", "voice"])) == ["search", "voice"]
    assert choose_packs(st, Options(non_interactive=True, packs=["none"])) == []
    assert choose_packs(st, Options(non_interactive=True)) == []
