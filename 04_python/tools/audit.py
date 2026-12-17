"""Auditoria: POST /interactions (mensagem + resposta) e GET /events (trilha do grupo)."""
from __future__ import annotations

import logging

from tools.http import ApiError, request

log = logging.getLogger("qc.audit")


def registrar_interacao(customer_id: str | None, mensagem: str, resposta: str) -> dict:
    """Falha na auditoria não derruba o atendimento: devolve ok=False e loga."""
    body = {"customer_id": customer_id or "desconhecido", "channel": "chat",
            "message": mensagem[:2000], "response": resposta[:2000], "source": "ai-agent"}
    try:
        out = request("POST", "/interactions", json=body)
        return {"ok": True, "interaction_id": out.get("interaction_id")}
    except ApiError as exc:
        log.warning("interaction_failed", extra={"error_code": exc.error_code})
        return {"ok": False, "error_code": exc.error_code, "retryable": exc.retryable}


def listar_eventos(order_id: str, limit: int = 50) -> list[dict]:
    return request("GET", "/events", params={"order_id": order_id, "limit": limit})
