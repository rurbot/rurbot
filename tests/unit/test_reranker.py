# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later
"""Small machines skip Hindsight's slow re-ranking model; the user can choose either way."""
import pytest

from rurbot import selfmanage as sm
from rurbot.memory import server
from rurbot.proc import RurbotError


@pytest.mark.parametrize("cores,expected", [(1, "rrf"), (2, "rrf"), (2.5, "onnx"), (16, "onnx")])
def test_auto_follows_usable_cores(monkeypatch, cores, expected):
    monkeypatch.setattr(server, "usable_cores", lambda: cores)
    assert server.reranker({"memory": {"reranker": "auto"}}) == expected
    assert server.reranker({"memory": {}}) == expected  # installs from before the setting existed


@pytest.mark.parametrize("choice", ["onnx", "rrf"])
def test_user_choice_wins(monkeypatch, choice):
    monkeypatch.setattr(server, "usable_cores", lambda: 1 if choice == "onnx" else 64)
    assert server.reranker({"memory": {"reranker": choice}}) == choice


@pytest.mark.linux
def test_cpu_quota_counts(monkeypatch, tmp_path):
    real = server.Path

    def fake_path(p):
        return tmp_path / "cpu.max" if p == "/sys/fs/cgroup/cpu.max" else real(p)
    (tmp_path / "cpu.max").write_text("200000 100000\n")  # docker --cpus 2
    monkeypatch.setattr(server, "Path", fake_path)
    monkeypatch.setattr(server.os, "sched_getaffinity", lambda pid: set(range(16)))
    assert server.usable_cores() == 2.0
    (tmp_path / "cpu.max").write_text("max 100000\n")
    assert server.usable_cores() == 16.0


def test_setting_is_validated():
    st = {"memory": {}}
    sm._set_reranker(st, " RRF ")
    assert st["memory"]["reranker"] == "rrf"
    with pytest.raises(RurbotError, match="auto, onnx"):
        sm._set_reranker(st, "fast")
