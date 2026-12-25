# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Thin Hindsight HTTP client: only the endpoints rurbot's memory substrate needs.

Verified against Hindsight 1.3.3 on 2026-12-20."""

from __future__ import annotations

import time
from typing import Any, Iterator
from urllib.parse import quote

import httpx

from .proc import RurbotError


class Hindsight:
    def __init__(self, base_url: str, api_key: str | None = None, timeout: float = 300,
                 transport: httpx.BaseTransport | None = None):
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self.base = base_url.rstrip("/")
        self.c = httpx.Client(base_url=self.base, timeout=timeout, headers=headers, transport=transport)

    # ---- helpers -------------------------------------------------------------------------
    @staticmethod
    def _b(bank: str) -> str:
        return f"/v1/default/banks/{quote(bank, safe='')}"

    def _req(self, method: str, path: str, ok: tuple[int, ...] = (200,), **kw) -> httpx.Response:
        try:
            r = self.c.request(method, path, **kw)
        except httpx.HTTPError as exc:
            raise RurbotError(f"memory server unreachable at {self.base}: {exc}") from exc
        if r.status_code not in ok:
            raise RurbotError(f"memory server {method} {path} -> {r.status_code}: {r.text[:400]}")
        return r

    # ---- server / banks -----------------------------------------------------------------
    def health(self) -> bool:
        try:
            r = self.c.get("/health", timeout=5)
            return r.status_code == 200 and r.json().get("status") == "healthy"
        except (httpx.HTTPError, ValueError):
            return False

    def wait_healthy(self, timeout: float = 300, interval: float = 2) -> bool:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if self.health():
                return True
            time.sleep(interval)
        return False

    def list_banks(self) -> list[dict[str, Any]]:
        data = self._req("GET", "/v1/default/banks").json()
        return data.get("banks", data.get("items", data if isinstance(data, list) else []))

    def bank_exists(self, bank: str) -> bool:
        r = self.c.get(f"{self._b(bank)}/config")
        return r.status_code == 200

    def delete_bank(self, bank: str) -> None:
        self._req("DELETE", self._b(bank))

    def import_template(self, bank: str, template: dict[str, Any], dry_run: bool = False) -> dict[str, Any]:
        return self._req("POST", f"{self._b(bank)}/import", params={"dry_run": dry_run}, json=template).json()

    def bank_config(self, bank: str) -> dict[str, Any]:
        return self._req("GET", f"{self._b(bank)}/config").json()

    def llm_health(self, bank: str) -> str:
        """Whether the AI this memory uses answers: connected, auth_failed, unreachable, timeout or not_configured."""
        ops = self._req("POST", f"{self._b(bank)}/health/llm", timeout=60).json().get("operations", [])
        return next((o["status"] for o in ops if not o.get("ok")), "connected")

    # ---- aliases ----------------------------------------------------------------------
    def aliases(self, bank: str) -> list[str]:
        return [a["alias"] for a in self._req("GET", f"{self._b(bank)}/aliases").json().get("aliases", [])]

    def add_alias(self, bank: str, alias: str, primary: bool = False) -> None:
        self._req("POST", f"{self._b(bank)}/aliases", ok=(200, 201, 204), json={"alias": alias, "primary": primary})

    def remove_alias(self, bank: str, alias: str) -> None:
        self._req("DELETE", f"{self._b(bank)}/aliases/{quote(alias, safe='')}", ok=(200, 204, 404))

    # ---- memories -----------------------------------------------------------------------
    def retain(self, bank: str, items: list[dict[str, Any]], async_: bool = False) -> dict[str, Any]:
        return self._req("POST", f"{self._b(bank)}/memories", json={"items": items, "async": async_}).json()

    def recall(self, bank: str, query: str, budget: str = "low", max_tokens: int = 2048,
               types: list[str] | None = None) -> list[dict[str, Any]]:
        body: dict[str, Any] = {"query": query, "budget": budget, "max_tokens": max_tokens}
        if types:
            body["types"] = types
        return self._req("POST", f"{self._b(bank)}/memories/recall", json=body).json().get("results", [])

    def iter_memories(self, bank: str, page: int = 500, **filters: Any) -> Iterator[dict[str, Any]]:
        offset = 0
        while True:
            params = {"limit": page, "offset": offset, **{k: v for k, v in filters.items() if v is not None}}
            data = self._req("GET", f"{self._b(bank)}/memories/list", params=params).json()
            items = data.get("items", [])
            yield from items
            offset += len(items)
            if not items or offset >= data.get("total", 0):
                return

    def count_memories(self, bank: str) -> int:
        return int(self._req("GET", f"{self._b(bank)}/memories/list", params={"limit": 1}).json().get("total", 0))

    def invalidate(self, bank: str, memory_ids: list[str], reason: str) -> None:
        for i in range(0, len(memory_ids), 1000):
            self._req("POST", f"{self._b(bank)}/memories/invalidate",
                      json={"memory_ids": memory_ids[i:i + 1000], "reason": reason})

    def delete_observations_of(self, bank: str, memory_id: str) -> None:
        self._req("DELETE", f"{self._b(bank)}/memories/{quote(memory_id, safe='')}/observations", ok=(200, 204, 404))

    def delete_documents(self, bank: str, document_ids: list[str], dry_run: bool = False) -> dict[str, Any]:
        if not document_ids:
            return {}
        return self._req("POST", f"{self._b(bank)}/documents/delete",
                         json={"document_ids": document_ids, "dry_run": dry_run}).json()

    def iter_documents(self, bank: str, page: int = 200, q: str | None = None) -> Iterator[dict[str, Any]]:
        offset = 0
        while True:
            params: dict[str, Any] = {"limit": page, "offset": offset}
            if q:
                params["q"] = q
            data = self._req("GET", f"{self._b(bank)}/documents", params=params).json()
            items = data.get("items", [])
            yield from items
            offset += len(items)
            if not items or offset >= data.get("total", 0):
                return

    # ---- mental models / pages --------------------------------------------------------
    def reprocess_document(self, bank: str, document_id: str) -> str:
        """Re-run fact extraction on a stored document with the current memory model; returns the operation id."""
        from urllib.parse import quote
        return self._req("POST", self._b(bank) + "/documents/" + quote(document_id, safe="") + "/reprocess"
                         ).json()["operation_id"]

    def mental_models(self, bank: str) -> list[dict[str, Any]]:
        data = self._req("GET", f"{self._b(bank)}/mental-models").json()
        return data.get("items", data if isinstance(data, list) else [])

    def mental_model(self, bank: str, mm_id: str) -> dict[str, Any]:
        return self._req("GET", f"{self._b(bank)}/mental-models/{quote(mm_id, safe='')}").json()

    def refresh_mental_model(self, bank: str, mm_id: str) -> str | None:
        return self._req("POST", f"{self._b(bank)}/mental-models/{quote(mm_id, safe='')}/refresh",
                         ok=(200, 202)).json().get("operation_id")

    def pages_export(self, bank: str) -> list[dict[str, str]]:
        return self._req("GET", f"{self._b(bank)}/pages/export").json().get("files", [])

    # ---- operations / transfer -------------------------------------------------------
    def operation(self, bank: str, op_id: str) -> dict[str, Any]:
        return self._req("GET", f"{self._b(bank)}/operations/{op_id}").json()

    def wait_operation(self, bank: str, op_id: str, timeout: float = 900, interval: float = 1.5) -> dict[str, Any]:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            op = self.operation(bank, op_id)
            if op.get("status") == "completed":
                return op
            if op.get("status") == "failed":
                raise RurbotError(f"memory operation {op.get('operation_type')} failed: {op.get('error_message')}")
            time.sleep(interval)
        raise RurbotError(f"memory operation {op_id} did not finish in {timeout}s")

    def wait_idle(self, bank: str, timeout: float = 120, interval: float = 1) -> bool:
        """Until the server has stored and summarised what it was given. Quiet twice in a row: one task starts the next."""
        end, quiet = time.monotonic() + timeout, 0
        while True:
            busy = any(self._req("GET", f"{self._b(bank)}/operations", params={"status": s, "limit": 1}).json().get("total")
                       for s in ("pending", "processing"))
            quiet = 0 if busy else quiet + 1
            if quiet == 2:
                return True
            if time.monotonic() >= end:
                return False
            time.sleep(interval)

    def transfer_export(self, bank: str, include_history: bool = False) -> bytes:
        op = self._req("POST", f"{self._b(bank)}/transfer/export", ok=(200, 202),
                       params={"include_data": True, "include_bank_config": True,
                               "include_history": include_history}).json()
        done = self.wait_operation(bank, op["operation_id"])
        url = (done.get("result_metadata") or {}).get("download_url")
        if not url:
            raise RurbotError("export finished without a download_url")
        r = self._req("GET", url if url.startswith("/") else "/" + url.split("/", 3)[-1])
        return r.content

    def transfer_restore(self, via_bank: str, archive: bytes, target_bank: str) -> dict[str, Any]:
        """Restore an archive into a NEW bank. Hindsight routes the call through an existing bank path."""
        op = self._req("POST", f"{self._b(via_bank)}/transfer/import", ok=(200, 202),
                       params={"mode": "restore", "target_bank_id": target_bank},
                       files={"file": ("transfer.zip", archive, "application/zip")}).json()
        try:
            return self.wait_operation(via_bank, op["operation_id"])
        except RurbotError as exc:
            if "404" not in str(exc):
                raise
            return self.wait_operation(target_bank, op["operation_id"])
