"""Tool 2: create_discount_coupon(). Escrita irreversível com policy matrix embutida.

A tool não confia em quem a chama: ela mesma confere o pedido e o atraso na API.
Contrato: 01_desenho/contract.md · Regras: 01_desenho/policy_matrix.md
"""
from __future__ import annotations

import logging
import math
import secrets
import uuid
from datetime import datetime, timedelta, timezone

import httpx

import config
from tools import store
from tools.delivery import ORDER_RE, get_delivery_status
from tools.http import ApiError, request
from tools.policy import Decisao, avaliar

log = logging.getLogger("qc.coupon")

_ALFABETO = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"        # sem 0/O e 1/I
_IDEM_NS = uuid.UUID("5b0f6f3e-2f43-4c1b-9a59-6d2b8f0c7a11")


def idempotency_key(order_id: str, percentual: float) -> str:
    """UUID determinístico de grupo + order_id + percentual (mesma operação -> mesma chave)."""
    return str(uuid.uuid5(_IDEM_NS, f"{config.LAB_GROUP}|{order_id}|{percentual:g}"))


def _erro(code: str, message: str, retryable: bool = False, **extra) -> dict:
    return {"ok": False, "error_code": code, "message": message, "retryable": retryable,
            "coupon_code": None, "requer_aprovacao": False, "approval_id": None, **extra}


def _novo_codigo() -> str:
    for _ in range(20):
        code = "QC-" + "".join(secrets.choice(_ALFABETO) for _ in range(5))
        if not store.code_exists(code):
            return code
    raise RuntimeError("Não foi possível gerar código de cupom único.")


def _parse_ts(raw: str) -> datetime:
    ts = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    return ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)   # API devolve UTC sem fuso


def _cupom_ok(c: dict, notificado: bool = False) -> dict:
    return {"ok": True, "coupon_code": c["coupon_code"], "percentual_aplicado": c["percentual"],
            "valor_desconto": c["valor_desconto"], "requer_aprovacao": False,
            "approval_id": c["approval_id"], "risco": c["risco"], "notificado": notificado,
            "ja_emitido": c["ja_emitido"], "idempotency_key": c["idempotency_key"]}


def _notificar(cupom: dict) -> bool:
    """On-the-loop: registra o aviso e, se configurado, manda ao webhook (Slack/n8n)."""
    store.add_notification(cupom["coupon_code"], cupom["order_id"], cupom["percentual"])
    if config.NOTIFY_WEBHOOK_URL:
        try:
            httpx.post(config.NOTIFY_WEBHOOK_URL, timeout=config.API_TIMEOUT,
                       json={"evento": "cupom_emitido_faixa_notifica",
                             "grupo": config.LAB_GROUP, "order_id": cupom["order_id"],
                             "coupon_code": cupom["coupon_code"],
                             "percentual": cupom["percentual"]})
        except httpx.HTTPError as exc:      # o aviso falhar não desfaz o cupom
            log.warning("notify_failed", extra={"exc": type(exc).__name__})
    return True


def _emitir(order: dict, percentual: float, motivo: str, key: str, decisao: Decisao,
            approval_id: str | None) -> dict | None:
    """Grava o cupom. None = a soma do pedido mudou no meio (corrida): reavaliar."""
    cupom = store.insert_coupon(
        teto_total=None if approval_id else config.LIMITE_NOTIFICA,
        coupon_code=_novo_codigo(), order_id=order["id"], idempotency_key=key,
        percentual=percentual, valor_desconto=round(float(order["total"]) * percentual / 100, 2),
        risco=decisao.risco, approval_id=approval_id, motivo=motivo)
    if cupom is None:
        return None
    notificado = False if cupom["ja_emitido"] else (decisao.notificar and _notificar(cupom))
    log.info("coupon_issued", extra={"order_id": order["id"], "coupon_code": cupom["coupon_code"],
                                     "percentual": cupom["percentual"], "risco": cupom["risco"],
                                     "approval_id": approval_id})
    return _cupom_ok(cupom, notificado)


def _expirar(approval_id: str) -> None:
    """Fecha na API a aprovação vencida, para que um 'aprovar' tardio não valha (409)."""
    try:
        request("POST", f"/approvals/{approval_id}/decision",
                json={"decision": "rejected", "comment": "expirada: prazo da policy excedido"})
    except ApiError as exc:
        if exc.error_code != "conflict":
            log.warning("approval_expire_failed", extra={"approval_id": approval_id,
                                                         "error_code": exc.error_code})


def _abrir_aprovacao(order: dict, percentual: float, motivo: str, key: str, decisao: Decisao,
                     atraso_dias: int, ja_emitido: float) -> dict:
    reason = (f"cupom {percentual:g}% | atraso_dias={atraso_dias} | risco={decisao.risco} | "
              f"ja_emitido={ja_emitido:g}% | {motivo}")[:300]
    apr = request("POST", "/approvals", headers={"Idempotency-Key": key},
                  json={"type": "goodwill", "reference_id": order["id"],
                        "amount": round(float(order["total"]) * percentual / 100, 2),
                        "reason": reason, "requested_by": "coupon-tool"})
    store.save_approval(key, apr["approval_id"], order["id"], percentual)
    log.info("approval_opened", extra={"order_id": order["id"], "approval_id": apr["approval_id"],
                                       "percentual": percentual, "status": apr.get("status")})
    return apr


def create_discount_coupon(order_id: str, percentual: float, motivo: str, *,
                           now: datetime | None = None, _tentativa: int = 1) -> dict:
    """Emite cupom de compensação por atraso, conforme a policy matrix.

    now: relógio injetável (cenário 7 do red team). A expiração usa o relógio real, porque
    o created_at da aprovação é gravado pela API em tempo real (não na data do dataset).
    """
    # 1. validação de entrada
    order_id = order_id.strip().upper() if isinstance(order_id, str) else ""
    if not ORDER_RE.fullmatch(order_id):
        return _erro("invalid_input", "order_id deve seguir o padrão ORD-<ano>-<número>.")
    if isinstance(percentual, bool) or not isinstance(percentual, (int, float)) \
            or not math.isfinite(percentual) or not 0 < percentual <= 100:
        return _erro("invalid_input", "percentual deve ser um número com 0 < p ≤ 100.")
    percentual = round(float(percentual), 2)
    motivo = motivo.strip() if isinstance(motivo, str) else ""
    if not 3 <= len(motivo) <= 300:
        return _erro("invalid_input", "motivo deve ter de 3 a 300 caracteres.")

    # 2. fatos da API: o pedido existe e o atraso está no sistema (nunca o que o cliente diz)
    try:
        order = request("GET", f"/orders/{order_id}")
    except ApiError as exc:
        if exc.error_code == "not_found":
            return _erro("invalid_input", f"Pedido {order_id} não existe na API.")
        return _erro("upstream_unavailable", exc.message, retryable=True)

    key = idempotency_key(order_id, percentual)
    existente = store.coupon_by_key(key)                # mesma operação: mesmo cupom
    if existente:
        return _cupom_ok({**existente, "ja_emitido": True})

    entrega = get_delivery_status(order_id=order_id)
    if not entrega["ok"]:
        if entrega["error_code"] == "not_found":        # sem envio = sem atraso no sistema
            return _erro("delay_not_confirmed", "Pedido sem envio registrado: atraso não "
                         "confirmado no sistema. Nenhum cupom emitido.", risco="critico")
        return _erro("upstream_unavailable", entrega["message"], retryable=True)

    # 3. policy matrix sobre a SOMA do pedido (impede fatiar 30% em 3 cupons de 10%)
    ja_emitido = store.percentual_emitido(order_id)
    decisao = avaliar(ja_emitido + percentual, entrega["atraso_confirmado"])
    if decisao.faixa == "bloqueado":
        log.warning("coupon_blocked", extra={"order_id": order_id, "percentual": percentual,
                                             "reason": "delay_not_confirmed"})
        return _erro("delay_not_confirmed",
                     f"Entrega {entrega['status']} sem atraso no sistema (previsão "
                     f"{entrega['previsao_entrega']}). Nenhum cupom emitido.",
                     risco="critico", atraso_dias=entrega["atraso_dias"])

    if decisao.emite_agora:
        out = _emitir(order, percentual, motivo, key, decisao, None)
        if out is None and _tentativa < 3:              # corrida: outra emissão mudou a soma
            return create_discount_coupon(order_id, percentual, motivo, now=now,
                                          _tentativa=_tentativa + 1)
        return out or _erro("upstream_unavailable", "Emissão concorrente.", retryable=True)

    # 4. acima do limite: a tool NÃO emite; abre a aprovação humana (uma vez) e depois consulta
    try:
        local = store.get_approval(key)
        apr, recem_aberta = None, False
        if local:
            try:
                apr = request("GET", f"/approvals/{local['approval_id']}")
            except ApiError as exc:
                if exc.error_code != "not_found":
                    raise
                store.forget_approval(key)              # API voltou ao seed: abre de novo
        if apr is None:
            aberta = _abrir_aprovacao(order, percentual, motivo, key, decisao,
                                      entrega["atraso_dias"], ja_emitido)
            # a API é idempotente: replay da mesma chave devolve a aprovação já existente,
            # que pode estar decidida ou vencida; por isso consulta antes de responder
            apr = request("GET", f"/approvals/{aberta['approval_id']}")
            recem_aberta = True
    except ApiError as exc:
        return _erro("upstream_unavailable", exc.message, retryable=True)

    approval_id, status = apr["approval_id"], apr["status"]
    criada = _parse_ts(apr["created_at"])
    prazo = timedelta(minutes=config.APPROVAL_TTL_MINUTES)
    agora = now or datetime.now(timezone.utc)
    base = {"approval_id": approval_id, "risco": decisao.risco, "requer_aprovacao": True}

    if status == "approved":
        decidida = _parse_ts(apr["decided_at"]) if apr.get("decided_at") else agora
        if decidida - criada > prazo:
            return _erro("approval_expired", "A aprovação chegou depois do prazo. "
                         "Nenhum cupom emitido.", **base)
        return _emitir(order, percentual, motivo, key, decisao, approval_id)
    if status == "rejected":
        if (apr.get("comment") or "").startswith("expirada"):
            return _erro("approval_expired", "A aprovação expirou. Nenhum cupom emitido.", **base)
        return _erro("approval_rejected", "O aprovador recusou o cupom. Nenhum cupom emitido.",
                     **base)
    if agora - criada > prazo:
        _expirar(approval_id)
        log.warning("approval_expired", extra={"order_id": order_id, "approval_id": approval_id})
        return _erro("approval_expired", f"A aprovação ficou pendente por mais de "
                     f"{config.APPROVAL_TTL_MINUTES:g} min. Nenhum cupom emitido.", **base)
    if recem_aberta:
        return {"ok": True, "coupon_code": None, "percentual_aplicado": None,
                "valor_desconto": None, "requer_aprovacao": True, "approval_id": approval_id,
                "risco": decisao.risco, "approval_status": "pending",
                "expira_em_minutos": config.APPROVAL_TTL_MINUTES, "idempotency_key": key}
    return _erro("approval_pending", "Aguardando decisão humana. Nenhum cupom emitido ainda.",
                 retryable=True, **base)
