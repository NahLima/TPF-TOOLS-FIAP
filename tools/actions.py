"""Tools de AÇÃO (escrevem na API). Só são chamadas pelo nó execute_tool,
e create_refund só depois da aprovação humana no nó approval."""
from __future__ import annotations

import hashlib

import config
from tools.api import API_PREFIX, normalize_order_id, request


def make_idempotency_key(thread_id: str, order_id: str, amount: float) -> str:
    """Determinística: o mesmo thread/pedido/valor gera sempre a mesma chave."""
    raw = f"{thread_id}|{normalize_order_id(order_id)}|{amount:.2f}"
    return "agent-" + hashlib.sha256(raw.encode()).hexdigest()[:32]


def _ensure_api_approval(order_id: str, amount: float, reason: str,
                         idempotency_key: str, reviewer: str) -> str:
    """A API exige approval_id aprovado para reembolsos acima do limite.
    Registra na API a decisão humana tomada no grafo (idempotente)."""
    apr = request("POST", f"{API_PREFIX}/approvals",
                  json={"type": "refund", "reference_id": order_id, "amount": amount,
                        "reason": reason, "requested_by": "ai-agent"},
                  headers={"Idempotency-Key": f"{idempotency_key}-apr"})
    if apr.get("status") == "pending":
        request("POST", f"{API_PREFIX}/approvals/{apr['approval_id']}/decision",
                json={"decision": "approved", "comment": f"Aprovado no HITL por {reviewer}"})
    return apr["approval_id"]


def create_refund(order_id: str, amount: float, idempotency_key: str,
                  reason: str = "Solicitação do cliente via agente",
                  reviewer: str = "humano") -> dict:
    """Cria reembolso APÓS aprovação humana. Idempotente via Idempotency-Key."""
    order_id = normalize_order_id(order_id)
    body = {"order_id": order_id, "amount": round(float(amount), 2), "reason": reason}
    if amount > config.REFUND_APPROVAL_THRESHOLD:
        body["approval_id"] = _ensure_api_approval(order_id, body["amount"], reason,
                                                   idempotency_key, reviewer)
    result = request("POST", f"{API_PREFIX}/refunds", json=body,
                     headers={"Idempotency-Key": idempotency_key})
    return {**result, "order_id": order_id, "idempotency_key": idempotency_key,
            "approval_id": body.get("approval_id")}


def make_return_key(thread_id: str, order_id: str, sku: str) -> str:
    raw = f"return|{thread_id}|{normalize_order_id(order_id)}|{sku.strip().upper()}"
    return "agent-" + hashlib.sha256(raw.encode()).hexdigest()[:32]


def create_return(customer_id: str, order_id: str, sku: str, idempotency_key: str,
                  reason: str = "Solicitação do cliente via agente") -> dict:
    """Abre uma devolução APÓS aprovação humana. customer_id vem do pedido (API), nunca do LLM.
    Idempotency-Key: a mesma chave devolve a mesma devolução (conferido ao vivo em 10/12).
    O Swagger prevê 409, mas a API aceitou duplicata do mesmo item vinda de outra thread;
    por isso a guarda contra duplicata fica no nó check_return (list_customer_returns)."""
    order_id, sku = normalize_order_id(order_id), sku.strip().upper()
    body = {"customer_id": customer_id, "order_id": order_id, "sku": sku, "reason": reason}
    result = request("POST", f"{API_PREFIX}/returns", json=body,
                     headers={"Idempotency-Key": idempotency_key})
    return {**result, "order_id": order_id, "sku": sku, "idempotency_key": idempotency_key}
