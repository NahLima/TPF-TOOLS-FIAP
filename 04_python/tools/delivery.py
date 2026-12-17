"""Tool 1: get_delivery_status(). Só leitura, risco baixo. Contrato: 01_desenho/contract.md."""
from __future__ import annotations

import re
from datetime import date
from typing import Literal, Optional

import config
from tools.http import ApiError, error_dict, request

SHIPMENT_RE = re.compile(r"SHP-\d+")
ORDER_RE = re.compile(r"ORD-\d{4}-\d+")
STATUS_COM_ATRASO = {"delayed", "lost"}

# Só para o red team (cenário 5): força os endpoints de falha do lab. Não é exposto ao LLM.
Simulacao = Optional[Literal["error", "slow"]]


def calcular_atraso(shipment: dict, hoje: date | None = None) -> tuple[int, bool]:
    """Regra do slide 21: atraso vem da data do dataset (HOJE), nunca do texto do cliente.

    Limiar do grupo: atraso significativo = 1 dia ou mais (ou status delayed/lost).
    """
    hoje = hoje or config.HOJE
    prev = date.fromisoformat(shipment["estimated_delivery"][:10])
    if shipment["status"] == "delivered":
        entregue = [e for e in shipment.get("events") or [] if e.get("status") == "delivered"]
        ref = (entregue[-1]["timestamp"] if entregue else shipment.get("last_update")) or ""
        fim = date.fromisoformat(ref[:10]) if ref else prev
    else:
        fim = hoje
    dias = max(0, (fim - prev).days)
    return dias, dias >= 1 or shipment["status"] in STATUS_COM_ATRASO


def get_delivery_status(shipment_id: str | None = None, order_id: str | None = None,
                        *, _simular: Simulacao = None) -> dict:
    """Consulta a situação real da entrega por shipment_id (SHP-n) ou order_id (ORD-aaaa-n)."""
    shipment_id = (shipment_id or "").strip().upper() or None
    order_id = (order_id or "").strip().upper() or None
    if not shipment_id and not order_id:
        return {"ok": False, "error_code": "invalid_input", "retryable": False,
                "message": "Informe shipment_id ou order_id."}
    if shipment_id and not SHIPMENT_RE.fullmatch(shipment_id):
        return {"ok": False, "error_code": "invalid_input", "retryable": False,
                "message": "shipment_id deve seguir o padrão SHP-<número>."}
    if order_id and not ORDER_RE.fullmatch(order_id):
        return {"ok": False, "error_code": "invalid_input", "retryable": False,
                "message": "order_id deve seguir o padrão ORD-<ano>-<número>."}

    if _simular == "error":
        path, params = "/lab/error", None
    elif _simular == "slow":
        path, params = "/lab/slow", {"seconds": 10}
    elif shipment_id:
        path, params = f"/shipments/{shipment_id}", None
    else:
        path, params = f"/orders/{order_id}/shipment", None

    try:
        s = request("GET", path, params=params)
        dias, confirmado = calcular_atraso(s)
    except ApiError as exc:
        return error_dict(exc, shipment_id=shipment_id, order_id=order_id)
    except (KeyError, TypeError, ValueError):
        return {"ok": False, "error_code": "upstream_unavailable", "retryable": True,
                "message": "Resposta da logística fora do formato esperado."}

    events = s.get("events") or []
    return {"ok": True,
            "shipment_id": s.get("shipment_id"),
            "order_id": s.get("order_id"),
            "status": s["status"],
            "localizacao_atual": events[-1]["location"] if events else None,
            "previsao_entrega": s["estimated_delivery"][:10],
            "atraso_dias": dias,
            "atraso_confirmado": confirmado}
