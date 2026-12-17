"""Fixtures: API Quantum Commerce falsa (httpx.MockTransport) com os IDs do seed.

Os testes offline não usam rede nem LLM. O relógio das aprovações é controlável.
"""
from __future__ import annotations

import itertools
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import config  # noqa: E402

SHIPMENTS = {
    "SHP-90045": {"order_id": "ORD-2026-10023", "shipment_id": "SHP-90045", "status": "delayed",
                  "carrier": "Quantum Logistics", "estimated_delivery": "2026-09-09",
                  "last_update": "2026-09-13T08:30:00",
                  "events": [{"timestamp": "2026-09-02T08:45:00Z", "location": "Hub de São Paulo",
                              "status": "in_transit", "description": "Em trânsito"},
                             {"timestamp": "2026-09-13T04:30:00Z", "location": "Hub de São Paulo",
                              "status": "delayed", "description": "Atraso climático"}]},
    "SHP-90051": {"order_id": "ORD-2026-10024", "shipment_id": "SHP-90051", "status": "lost",
                  "carrier": "Quantum Logistics", "estimated_delivery": "2026-09-08",
                  "last_update": "2026-09-12T18:05:00",
                  "events": [{"timestamp": "2026-09-12T12:05:00Z", "location": "Centro de triagem",
                              "status": "lost", "description": "Pacote não localizado"}]},
    "SHP-87421": {"order_id": "ORD-2026-10001", "shipment_id": "SHP-87421", "status": "in_transit",
                  "carrier": "Quantum Logistics", "estimated_delivery": "2026-09-14",
                  "last_update": "2026-09-12T22:15:00",
                  "events": [{"timestamp": "2026-09-05T13:42:00Z", "location": "Hub de São Paulo",
                              "status": "in_transit", "description": "Em trânsito"}]},
    "SHP-70001": {"order_id": "ORD-2026-10040", "shipment_id": "SHP-70001", "status": "delivered",
                  "carrier": "Quantum Logistics", "estimated_delivery": "2026-09-05",
                  "last_update": "2026-09-08T10:00:00",
                  "events": [{"timestamp": "2026-09-08T10:00:00Z", "location": "Cliente",
                              "status": "delivered", "description": "Entregue"}]},
}
ORDERS = {
    "ORD-2026-10023": {"id": "ORD-2026-10023", "customer_id": "CUS-1007", "total": 7539.82},
    "ORD-2026-10024": {"id": "ORD-2026-10024", "customer_id": "CUS-1008", "total": 1000.00},
    "ORD-2026-10001": {"id": "ORD-2026-10001", "customer_id": "CUS-1001", "total": 7899.80},
    "ORD-2026-10031": {"id": "ORD-2026-10031", "customer_id": "CUS-1003", "total": 500.00},
    "ORD-2026-10040": {"id": "ORD-2026-10040", "customer_id": "CUS-1009", "total": 200.00},
}


class FakeAPI:
    def __init__(self):
        self.calls: list[tuple[str, str, dict]] = []
        self.approvals: dict[str, dict] = {}
        self.by_key: dict[str, str] = {}
        self.interactions: list[dict] = []
        self.ids = itertools.count(1001)
        self.clock = datetime.now(timezone.utc)
        self.down = False              # todas as rotas devolvem 500
        self.fail: set[str] = set()    # rotas específicas que devolvem 503

    def tick(self, **delta) -> None:
        self.clock += timedelta(**delta)

    def _ts(self) -> str:
        return self.clock.replace(tzinfo=None).isoformat()

    def handler(self, req: httpx.Request) -> httpx.Response:
        path, method = req.url.path, req.method
        body = json.loads(req.content) if req.content else {}
        self.calls.append((method, path, {"headers": dict(req.headers), "body": body,
                                          "params": dict(req.url.params)}))
        if path in self.fail:
            return httpx.Response(503, json={"detail": "Service unavailable"})
        if self.down or path.endswith("/lab/error"):
            return httpx.Response(500, json={"detail": "Simulated internal server error"})
        if path.endswith("/lab/slow"):
            raise httpx.ReadTimeout("slow", request=req)
        if m := re.fullmatch(r"/api/v1/shipments/(.+)", path):
            s = SHIPMENTS.get(m.group(1))
            return httpx.Response(200, json=s) if s else httpx.Response(
                404, json={"detail": "Shipment not found"})
        if m := re.fullmatch(r"/api/v1/orders/(.+)/shipment", path):
            s = next((x for x in SHIPMENTS.values() if x["order_id"] == m.group(1)), None)
            return httpx.Response(200, json=s) if s else httpx.Response(
                404, json={"detail": "Shipment not found"})
        if m := re.fullmatch(r"/api/v1/orders/([^/]+)", path):
            o = ORDERS.get(m.group(1))
            return httpx.Response(200, json=o) if o else httpx.Response(
                404, json={"detail": "Order not found"})
        if path == "/api/v1/approvals" and method == "POST":
            key = req.headers.get("Idempotency-Key")
            if key in self.by_key:
                a = self.approvals[self.by_key[key]]
                return httpx.Response(200, json={"approval_id": a["approval_id"],
                                                 "status": a["status"]})
            aid = f"APR-{next(self.ids)}"
            self.approvals[aid] = {"approval_id": aid, **body, "status": "pending",
                                   "decision": None, "comment": None,
                                   "lab_group": req.headers.get("X-Lab-Group"),
                                   "created_at": self._ts(), "decided_at": None}
            if key:
                self.by_key[key] = aid
            return httpx.Response(201, json={"approval_id": aid, "status": "pending"})
        if m := re.fullmatch(r"/api/v1/approvals/([^/]+)/decision", path):
            a = self.approvals.get(m.group(1))
            if not a:
                return httpx.Response(404, json={"detail": "Approval not found"})
            if a["status"] != "pending":
                return httpx.Response(409, json={"detail": "Approval already decided"})
            a.update(status=body["decision"], decision=body["decision"],
                     comment=body.get("comment"), decided_at=self._ts())
            return httpx.Response(200, json=a)
        if m := re.fullmatch(r"/api/v1/approvals/([^/]+)", path):
            a = self.approvals.get(m.group(1))
            return httpx.Response(200, json=a) if a else httpx.Response(
                404, json={"detail": "Approval not found"})
        if path == "/api/v1/interactions" and method == "POST":
            self.interactions.append(body)
            return httpx.Response(201, json={"interaction_id": f"INT-{len(self.interactions)}",
                                             "created_at": self._ts()})
        return httpx.Response(404, json={"detail": "Not Found"})

    # helpers para asserts
    def count(self, method: str, path_re: str) -> int:
        return sum(1 for m, p, _ in self.calls if m == method and re.fullmatch(path_re, p))

    def decide(self, approval_id: str, decision: str, comment: str = "ok") -> None:
        a = self.approvals[approval_id]
        a.update(status=decision, decision=decision, comment=comment, decided_at=self._ts())


@pytest.fixture
def api(monkeypatch, tmp_path):
    """API falsa + store de cupons temporário + sem sleep nos retries + sem LLM."""
    from tools import http, store
    fake = FakeAPI()
    http.set_client(httpx.Client(base_url="https://api.test",
                                 transport=httpx.MockTransport(fake.handler)))
    store.set_db(tmp_path / "coupons.sqlite")
    monkeypatch.setattr(http.time, "sleep", lambda s: None)
    monkeypatch.setattr(config, "LLM_API_KEY", "")
    monkeypatch.setattr(config, "LAB_GROUP", "grupo-teste")
    monkeypatch.setattr(config, "API_RETRIES", 2)
    monkeypatch.setattr(config, "APPROVAL_TTL_MINUTES", 240)
    monkeypatch.setattr(config, "LIMITE_AUTO", 10)
    monkeypatch.setattr(config, "LIMITE_NOTIFICA", 25)
    monkeypatch.setattr(config, "NOTIFY_WEBHOOK_URL", "")
    yield fake
    http.set_client(None)
    store.set_db(None)


@pytest.fixture
def now(api):
    """Relógio da API falsa como 'agora' da tool (expiração da aprovação)."""
    return lambda: api.clock
