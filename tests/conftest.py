import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")

# Valores dummy só para os testes offline (o .env real, se existir, tem prioridade)
for k, v in {
    "GROUP_API_URL": "https://api.test", "GROUP_API_KEY": "test-key",
    "LLM_BASE_URL": "https://llm.test/v1/", "LLM_API_KEY": "test-key",
    "LLM_MODEL": "fake", "EMBEDDING_MODEL": "fake-emb",
}.items():
    os.environ.setdefault(k, v)


# ----------------------------------------------------------------- fakes do grafo (offline)
ORDERS = {
    "ORD-2026-10012": {"id": "ORD-2026-10012", "customer_id": "CUS-1002", "status": "delivered",
                       "created_at": "2026-09-01T14:30:00", "total": 399.9, "currency": "BRL",
                       "items": [{"sku": "QTM-ACC-00017", "name": "Mouse Quantum Air",
                                  "quantity": 1, "unit_price": 399.9}]},
    "ORD-2026-10005": {"id": "ORD-2026-10005", "customer_id": "CUS-1001", "status": "delivered",
                       "created_at": "2026-08-20T10:05:00", "total": 3315.77, "currency": "BRL",
                       "items": [{"sku": "QTM-AUD-01023", "name": "Quantum Buds Pro",
                                  "quantity": 1, "unit_price": 498.68},
                                 {"sku": "QTM-CHR-01042", "name": "Cadeira Quantum Ergo",
                                  "quantity": 1, "unit_price": 2817.09}]},
    "ORD-2026-10007": {"id": "ORD-2026-10007", "customer_id": "CUS-1001", "status": "delivered",
                       "created_at": "2026-07-02T16:20:00", "total": 3213.41, "currency": "BRL",
                       "items": [{"sku": "QTM-BED-01089", "name": "Cama Quantum Box",
                                  "quantity": 1, "unit_price": 3213.41}]},
    "ORD-2026-10001": {"id": "ORD-2026-10001", "customer_id": "CUS-1001", "status": "in_transit",
                       "created_at": "2026-09-02T13:42:00", "total": 7899.8, "currency": "BRL",
                       "items": [{"sku": "QTM-NBK-00123", "name": "Notebook QuantumBook Pro 14",
                                  "quantity": 1, "unit_price": 7499.9}]},
}
SHIPMENT = {"order_id": "ORD-2026-10001", "shipment_id": "SHP-87421", "carrier": "Quantum Logistics",
            "status": "in_transit", "tracking_code": "QTM982734BR",
            "estimated_delivery": "2026-09-14", "last_update": "2026-09-12T22:15:00", "events": []}
REFUNDS = {"REF-77": {"refund_id": "REF-77", "order_id": "ORD-2026-10012", "amount": 399.9,
                      "status": "processing", "reason": "defeito", "approval_id": None,
                      "created_at": "2026-12-01T20:09:45"}}
POLICY = {"text": "Política de devolução padrão\nProdutos podem ser devolvidos em até 30 dias... "
                  "O item deve estar sem uso.", "source": "POL-RETURN-001", "version": "2026-01-01",
          "score": 0.82}


class Spy:
    def __init__(self):
        self.calls = []
        self.return_conflict = False
        self.existing_returns = []
        self.returns_error = None          # Exception levantada por list_customer_returns


@pytest.fixture
def fakes(monkeypatch):
    """LLM, KB e API substituídos por fakes determinísticos."""
    import nodes
    from nodes import Classification, PlannedAction
    from tools import api

    spy = Spy()

    def classify(msg: str) -> Classification:
        low = msg.lower()
        if "status do reembolso" in low:
            return Classification(intent="refund_status")
        if "reembolso" in low:
            return Classification(intent="refund", order_id=None, reason="defeito")
        if "entrega" in low:
            return Classification(intent="shipment")
        if "devolver" in low and "pedido" in low:
            return Classification(intent="return", reason="não serviu")
        if "pedido" in low:
            return Classification(intent="order")
        return Classification(intent="policy")

    def get_order(order_id, scenario=None):
        spy.calls.append(("get_order", order_id))
        if order_id not in ORDERS:
            raise api.APIError("not_found", "Order not found", 404, 1, f"/api/v1/orders/{order_id}")
        return ORDERS[order_id]

    def search(query, k=3):
        spy.calls.append(("search_policy", query))
        return [POLICY] if "devolver" in query.lower() else []

    def plan(message, order, context):
        # o "LLM" propõe risco baixo de propósito: a guarda deve subir para high
        return PlannedAction(tool="create_refund", amount=None, reason="defeito", risk="low",
                             rationale="POL-REFUND-001")

    def respond(message, order, context, tool_result, lookup=None):
        spy.calls.append(("llm_respond", message))
        srcs = " ".join(f"[{c['source']}]" for c in context)
        return (f"pedido={order['id'] if order else None} status={order['status'] if order else None} "
                f"lookup={lookup.get('status') if lookup else None} {srcs}")

    def run_tool(tool, args):
        spy.calls.append(("run_tool", tool, args))
        if tool == "create_refund":
            return {"refund_id": "REF-77", "status": "requested", "amount": args["amount"],
                    "order_id": args["order_id"], "idempotency_key": args["idempotency_key"]}
        if tool == "get_order_shipment":
            if args["order_id"] != SHIPMENT["order_id"]:
                raise api.APIError("not_found", "Order not found", 404, 1, "/shipment")
            return SHIPMENT
        if tool == "get_refund":
            if args["refund_id"] not in REFUNDS:
                raise api.APIError("not_found", "Refund not found", 404, 1, "/refunds")
            return REFUNDS[args["refund_id"]]
        if tool == "check_return_eligibility":
            order = ORDERS[args["order_id"]]
            if args["sku"] not in {i["sku"] for i in order["items"]}:
                reason, ok = "product_not_in_order", False
            elif order["status"] != "delivered":
                reason, ok = "order_not_delivered", False
            elif order["id"] == "ORD-2026-10007":
                reason, ok = "outside_return_window", False
            else:
                reason, ok = "within_return_window", True
            return {"eligible": ok, "reason": reason, "return_window_days": 30,
                    "days_since_delivery": 12 if ok else None,
                    "policy_id": "POL-RETURN-001" if ok else None, "sku": args["sku"]}
        if tool == "list_customer_returns":
            if spy.returns_error is not None:
                raise spy.returns_error
            return {"customer_id": args["customer_id"], "returns": spy.existing_returns}
        if tool == "create_return":
            if spy.return_conflict:
                raise api.APIError("conflict", "Return already exists", 409, 1, "/returns")
            return {"return_id": "RET-5", "status": "requested", "protocol": "PRT-123",
                    "order_id": args["order_id"], "sku": args["sku"],
                    "idempotency_key": args["idempotency_key"]}
        raise AssertionError(f"tool inesperada: {tool}")

    monkeypatch.setattr(nodes, "llm_classify", classify)
    monkeypatch.setattr(nodes, "get_order", get_order)
    monkeypatch.setattr(nodes, "search_policy", search)
    monkeypatch.setattr(nodes, "llm_plan", plan)
    monkeypatch.setattr(nodes, "llm_respond", respond)
    monkeypatch.setattr(nodes, "run_tool", run_tool)
    return spy


WRITE_TOOLS = {"create_refund", "create_return"}


def tools_called(spy, writes_only=True):
    calls = [c for c in spy.calls if c[0] == "run_tool"]
    return [c for c in calls if c[1] in WRITE_TOOLS] if writes_only else calls


def cfg(tid):
    return {"configurable": {"thread_id": tid}, "recursion_limit": 15}
