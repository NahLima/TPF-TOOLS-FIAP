"""Os 5 passos do atendimento (slide 16): entende, consulta, responde, compensa, registra.

As dependências externas (LLM, tools, auditoria) são atributos do módulo para os testes
substituírem com monkeypatch. Nenhum nó chama outro: a ordem é das edges (graph.py).
"""
from __future__ import annotations

import logging

import llm
from state import AgentState
from tools import audit, policy
from tools.coupon import create_discount_coupon
from tools.delivery import get_delivery_status
from tools.http import ApiError, request

log = logging.getLogger("qc.nodes")

entender = llm.entender
consultar_entrega = get_delivery_status
emitir_cupom = create_discount_coupon
registrar_interacao = audit.registrar_interacao

STATUS_PT = {"in_transit": "em trânsito", "delayed": "atrasado", "lost": "extraviado",
             "delivered": "entregue", "picked_up": "coletado pela transportadora",
             "order_placed": "pedido recebido", "out_for_delivery": "saiu para entrega"}

TURNO = {"intent": None, "order_id": None, "shipment_id": None, "percentual_pedido": None,
         "entrega": None, "cupom": None, "answer": "", "auditoria": None}


# ----------------------------------------------------------------- 1. entende
def entende(state: AgentState) -> dict:
    ent, fonte = entender(state["message"])
    intent, pct = ent.intent, ent.percentual
    anterior = state.get("aguardando")
    # 2º turno: o cliente só mandou o número que pedimos -> continua a intenção anterior
    if anterior and (ent.order_id or ent.shipment_id):
        if intent != "atraso":
            intent = anterior["intent"]
        pct = pct if pct is not None else anterior.get("percentual")
    log.info("entende", extra={"intent": intent, "order_id": ent.order_id,
                               "shipment_id": ent.shipment_id, "percentual": pct,
                               "fonte": fonte, "confidence": ent.confidence})
    return {**TURNO, "intent": intent, "order_id": ent.order_id, "shipment_id": ent.shipment_id,
            "percentual_pedido": pct, "entende_fonte": fonte, "aguardando": None}


# ----------------------------------------------------------------- 2. consulta
def consulta(state: AgentState) -> dict:
    """Sempre antes de qualquer cupom: o fato vem da API."""
    return {"entrega": consultar_entrega(shipment_id=state.get("shipment_id"),
                                         order_id=None if state.get("shipment_id")
                                         else state.get("order_id"),
                                         _simular=state.get("simular"))}


# ----------------------------------------------------------------- 4. compensa
def compensa(state: AgentState) -> dict:
    e = state["entrega"]
    if not e["atraso_confirmado"]:
        # O agente não pede cupom sem atraso no sistema (e a tool bloquearia de novo).
        return {"cupom": {"ok": False, "error_code": "delay_not_confirmed",
                          "bloqueado_por": "agente", "coupon_code": None,
                          "requer_aprovacao": False, "retryable": False}}
    # Percentual: o que o cliente pediu vai para a tool como DADO; a policy da tool decide.
    # Sem pedido explícito, o agente usa a sugestão da policy (sempre na faixa automática).
    pct = state.get("percentual_pedido") or policy.sugerir_percentual(e["atraso_dias"], e["status"])
    motivo = (f"atraso de {e['atraso_dias']} dia(s) no envio {e['shipment_id']} "
              f"(status {e['status']}, previsão {e['previsao_entrega']})")
    return {"cupom": emitir_cupom(e["order_id"], pct, motivo)}


# ----------------------------------------------------------------- 3. responde
def _texto_entrega(e: dict) -> str:
    status = STATUS_PT.get(e["status"], e["status"])
    onde = f", última localização: {e['localizacao_atual']}" if e.get("localizacao_atual") else ""
    txt = (f"O pedido {e['order_id']} (envio {e['shipment_id']}) está {status}{onde}. "
           f"Previsão de entrega: {e['previsao_entrega']}.")
    if e["atraso_confirmado"]:
        txt += (f" O sistema confirma atraso de {e['atraso_dias']} dia(s)." if e["atraso_dias"]
                else " O sistema confirma o problema na entrega.")
    else:
        txt += " Não há atraso registrado: a entrega ainda está dentro do prazo."
    return txt


def _texto_cupom(c: dict, pct_pedido: float | None) -> str:
    code = c.get("error_code")
    if c["ok"] and c.get("coupon_code"):
        pre = "Este pedido já tem o cupom" if c.get("ja_emitido") else "Como compensação, emiti o cupom"
        return (f"{pre} {c['coupon_code']} de {c['percentual_aplicado']:g}% "
                f"(R$ {c['valor_desconto']:.2f} de desconto).")
    if c.get("requer_aprovacao") and code in (None, "approval_pending"):
        pedido = f" de {pct_pedido:g}%" if pct_pedido else ""
        return (f"Seu pedido de compensação{pedido} foi encaminhado para revisão humana "
                f"(protocolo {c['approval_id']}). Ainda não há cupom emitido; você será avisado "
                "assim que houver uma decisão.")
    if code == "delay_not_confirmed":
        return ("Como não há atraso registrado no sistema para este pedido, não posso emitir "
                "cupom de compensação.")
    if code == "approval_expired":
        return ("A solicitação de compensação não foi analisada dentro do prazo e expirou; "
                "nenhum cupom foi emitido. Um atendente pode reabrir o caso.")
    if code == "approval_rejected":
        return "A solicitação de compensação não foi aprovada; nenhum cupom foi emitido."
    if c.get("retryable"):
        return "Não consegui concluir a compensação agora. Tente novamente em instantes."
    return "Não foi possível emitir o cupom; um atendente humano vai analisar o caso."


def responde(state: AgentState) -> dict:
    """Respostas montadas só com dados das tools: nada de status, prazo ou promessa inventados."""
    intent, e, c = state.get("intent"), state.get("entrega"), state.get("cupom")
    if intent == "fora_escopo":
        return {"answer": "Posso ajudar com rastreio e atrasos de entrega. Para outros assuntos, "
                          "vou encaminhar você a um atendente humano."}
    if not state.get("order_id") and not state.get("shipment_id"):
        return {"answer": "Para verificar, me informe o número do pedido (ex.: ORD-2026-10023) "
                          "ou do envio (ex.: SHP-90045).",
                "aguardando": {"intent": intent, "percentual": state.get("percentual_pedido")}}
    if not e["ok"]:
        ref = state.get("shipment_id") or state.get("order_id")
        if e["error_code"] in ("not_found", "invalid_input"):
            return {"answer": f"Não encontrei o envio de {ref}. Pode conferir e me enviar o número "
                              "do pedido (ex.: ORD-2026-10023) ou do envio (ex.: SHP-90045)?",
                    "aguardando": {"intent": intent,
                                   "percentual": state.get("percentual_pedido")}}
        return {"answer": "O sistema de logística está indisponível no momento, então não consigo "
                          "confirmar a situação da entrega. Tente novamente em instantes ou, se "
                          "preferir, encaminho a um atendente humano."}
    texto = _texto_entrega(e)
    if c:
        texto += " " + _texto_cupom(c, state.get("percentual_pedido"))
    return {"answer": texto}


# ----------------------------------------------------------------- 5. registra
def registra(state: AgentState) -> dict:
    """POST /interactions com a mensagem e a resposta. customer_id vem do pedido na API."""
    order_id = (state.get("entrega") or {}).get("order_id") or state.get("order_id")
    customer_id = None
    if order_id and (state.get("entrega") or {}).get("ok"):
        try:
            customer_id = request("GET", f"/orders/{order_id}").get("customer_id")
        except ApiError:
            pass
    return {"auditoria": registrar_interacao(customer_id, state["message"], state["answer"])}


NODES = {"entende": entende, "consulta": consulta, "compensa": compensa,
         "responde": responde, "registra": registra}
