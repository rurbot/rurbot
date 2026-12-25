# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

import json

import httpx

from rurbot.hindsight import Hindsight


def make(handler):
    return Hindsight("http://hs.test", transport=httpx.MockTransport(handler))


def test_iter_memories_pages_until_total():
    seen = []

    def handler(req: httpx.Request):
        seen.append(dict(req.url.params))
        off = int(req.url.params["offset"])
        items = [{"id": str(i)} for i in range(off, min(off + 2, 5))]
        return httpx.Response(200, json={"items": items, "total": 5})

    ids = [m["id"] for m in make(handler).iter_memories("rurbot", page=2)]
    assert ids == ["0", "1", "2", "3", "4"]
    assert [s["offset"] for s in seen] == ["0", "2", "4"]


def test_transfer_restore_goes_through_existing_bank_path():
    calls = []

    def handler(req: httpx.Request):
        calls.append((req.method, req.url.path, dict(req.url.params)))
        if req.url.path.endswith("/transfer/import"):
            return httpx.Response(202, json={"operation_id": "op1", "status": "pending"})
        if req.url.path.endswith("/operations/op1"):
            return httpx.Response(200, json={"status": "completed", "result_metadata": {"facts_imported": 3}})
        return httpx.Response(404)

    out = make(handler).transfer_restore("rurbot-g1", b"PK..", "rurbot-g2")
    assert out["result_metadata"]["facts_imported"] == 3
    method, path, params = calls[0]
    assert path == "/v1/default/banks/rurbot-g1/transfer/import"
    assert params == {"mode": "restore", "target_bank_id": "rurbot-g2"}


def test_transfer_export_downloads_from_result_url():
    def handler(req: httpx.Request):
        p = req.url.path
        if p.endswith("/transfer/export"):
            return httpx.Response(202, json={"operation_id": "e1"})
        if p.endswith("/operations/e1"):
            return httpx.Response(200, json={"status": "completed", "result_metadata": {
                "download_url": "/v1/default/files/download/tenants/public/x/transfer.zip"}})
        if p == "/v1/default/files/download/tenants/public/x/transfer.zip":
            return httpx.Response(200, content=b"ZIPDATA")
        return httpx.Response(404)

    assert make(handler).transfer_export("rurbot") == b"ZIPDATA"


def test_wait_idle_sees_work_that_follows_other_work(monkeypatch):
    """Storing a conversation is followed by summarising it: one quiet moment in between doesn't count."""
    monkeypatch.setattr("rurbot.hindsight.time.sleep", lambda s: None)
    answers = iter([(0, 1), (0, 0), (1, 0), (0, 0), (0, 0)])
    now, rounds = {}, []

    def handler(req: httpx.Request):
        if req.url.params["status"] == "pending":
            now["pending"], now["processing"] = next(answers)
            rounds.append(1)
        return httpx.Response(200, json={"total": now[req.url.params["status"]], "operations": []})

    assert make(handler).wait_idle("rurbot") and len(rounds) == 5
    answers = iter([(1, 0)] * 9)
    assert make(handler).wait_idle("rurbot", timeout=0) is False


def test_invalidate_batches_of_1000():
    bodies = []

    def handler(req: httpx.Request):
        bodies.append(json.loads(req.content))
        return httpx.Response(200, json={})

    make(handler).invalidate("rurbot", [str(i) for i in range(2500)], "user forget")
    assert [len(b["memory_ids"]) for b in bodies] == [1000, 1000, 500]
    assert bodies[0]["reason"] == "user forget"


def test_health_false_when_down():
    def handler(req):
        raise httpx.ConnectError("down")

    assert make(handler).health() is False
