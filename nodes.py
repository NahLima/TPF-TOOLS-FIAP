"""Nós do grafo. Cada nó recebe AgentState e devolve SOMENTE o que mudou.

Nodes não chamam nodes: a ordem é das edges (graph.py).
As dependências externas (LLM, API, KB) são funções de módulo para que os testes
possam substituí-las com monkeypatch.
"""
from __future__ import annotations

import contextvars
import logging
import re
import time
from functools import lru_cache
from typing import Literal, Optional

from langgraph.types import interrupt
from pydantic import BaseModel, Field

import config
import metrics
from kb.index import search_policy as _kb_search
from state import AgentState
from tools import registry
from tools.actions import make_idempotency_key, make_return_key
from tools.api import (APIError, get_order as _api_get_order, normalize_order_id,
                       normalize_refund_id)

log = logging.getLogger("agent.nodes")
current_thread_id: contextvars.ContextVar[str] = contextvars.ContextVar("thread_id", default="-")


# ======================================================================= LLM + structured output
class Classification(BaseModel):
    """Classificação da mensagem do cliente."""
    intent: Literal["order", "shipment", "refund", "refund_status", "return", "policy"] = Field(
        description="order: status/dados gerais de um pedido, inclusive perguntas genéricas como "
                    "'onde está o pedido X?' ou 'qual o status do pedido X?'; "
                    "shipment: SOMENTE quando o cliente cita explicitamente entrega, rastreio, "
                    "código de rastreio, transportadora ou previsão de entrega; "
                    "refund: cliente PEDE reembolso/estorno/dinheiro de volta; "
                    "refund_status: cliente pergunta o andamento de um reembolso já solicitado "
                    "(normalmente cita um id REF-...); "
                    "return: cliente quer DEVOLVER um produto/abrir uma devolução de um pedido; "
                    "policy: dúvida sobre regras (devolução, troca, garantia, frete, "
                    "cancelamento) sem pedir ação, ou qualquer outro assunto")
    order_id: Optional[str] = Field(None, description="Id do pedido citado, ex.: ORD-2026-10001 ou 10001")
    refund_id: Optional[str] = Field(None, description="Id do reembolso citado, ex.: REF-10007")
    sku: Optional[str] = Field(None, description="SKU do produto citado, ex.: QTM-ACC-00017")
    amount: Optional[float] = Field(None, description="Valor citado pelo cliente, se houver")
    reason: Optional[str] = Field(None, description="Motivo informado pelo cliente, se houver")


class PlannedAction(BaseModel):
    """Ação proposta para um pedido de reembolso."""
    tool: Literal["create_refund", "get_order_shipment", "none"]
    amount: Optional[float] = Field(None, description="Valor do reembolso em BRL")
    reason: str = Field(description="Motivo resumido do reembolso")
    risk: Literal["low", "high"]
    rationale: str = Field(description="Justificativa curta, citando a política usada")


def _chat(model: str):
    from langchain_openai import ChatOpenAI
    return ChatOpenAI(
        base_url=config.require("LLM_BASE_URL"),
        api_key=config.require("LLM_API_KEY"),
        model=model,
        temperature=0,
        timeout=60,
        max_retries=3,          # 429/5xx com backoff (cliente OpenAI)
    )


@lru_cache(maxsize=1)
def get_models() -> list:
    """LLM_MODEL + LLM_FALLBACK_MODELS (usados se o principal der 429/503)."""
    names = [config.require("LLM_MODEL")] + [m for m in config.LLM_FALLBACK_MODELS
                                              if m != config.require("LLM_MODEL")]
    return [_chat(n) for n in names]


def get_llm():
    primary, *rest = get_models()
    return primary.with_fallbacks(rest) if rest else primary


def structured(schema):
    """include_raw=True: devolve {raw, parsed, parsing_error} — o raw traz os tokens usados."""
    primary, *rest = [m.with_structured_output(schema, method="function_calling", include_raw=True)
                      for m in get_models()]
    return primary.with_fallbacks(rest) if rest else primary


CLASSIFY_PROMPT = (
    "Você é o classificador de atendimento da Quantum Commerce. Classifique a mensagem do "
    "cliente e extraia id do pedido, id do reembolso, SKU, valor e motivo quando presentes. "
    "Não invente valores."
)
PLAN_PROMPT = (
    "Você planeja ações de pós-venda da Quantum Commerce. Com base na mensagem, no PEDIDO e "
    "nas POLÍTICAS, proponha a ação. Reembolso -> tool create_refund; se o cliente não disse o "
    "valor, use o total do pedido. Qualquer ação que movimente dinheiro tem risk=high."
)
RESPOND_PROMPT = (
    "Você é o atendente da Quantum Commerce. Responda em português, de forma curta e cordial, "
    "usando EXCLUSIVAMENTE os dados de PEDIDO, CONSULTA, RESULTADO e POLÍTICAS fornecidos. Não "
    "invente prazos, valores, status ou regras. Ao usar uma política, cite a fonte entre "
    "colchetes, ex.: [POL-RETURN-001]. Você não cancela pedidos nem altera dados por conta "
    "própria: se o cliente pedir cancelamento, explique a política aplicável e informe que um "
    "atendente humano dará continuidade."
)


def _structured_call(call: str, schema, messages):
    t0 = time.perf_counter()
    out = structured(schema).invoke(messages)
    metrics.record_llm(current_thread_id.get(), call, out.get("raw"),
                       round((time.perf_counter() - t0) * 1000))
    if out.get("parsed") is None:
        raise ValueError(f"LLM ({call}) devolveu saída fora do schema: {out.get('parsing_error')}")
    return out["parsed"]


def llm_classify(message: str) -> Classification:
    return _structured_call("classify", Classification,
                            [("system", CLASSIFY_PROMPT), ("human", message)])


def llm_plan(message: str, order: dict | None, context: list[dict]) -> PlannedAction:
    return _structured_call("plan", PlannedAction,
                            [("system", PLAN_PROMPT),
                             ("human", f"MENSAGEM: {message}\nPEDIDO: {order}\n"
                                       f"POLÍTICAS: {_fmt_context(context)}")])


def llm_respond(message: str, order: dict | None, context: list[dict],
                tool_result: dict | None, lookup: dict | None = None) -> str:
    t0 = time.perf_counter()
    msg = get_llm().invoke([("system", RESPOND_PROMPT),
                            ("human", f"MENSAGEM: {message}\nPEDIDO: {order}\n"
                                      f"CONSULTA: {lookup}\nRESULTADO: {tool_result}\n"
                                      f"POLÍTICAS: {_fmt_context(context)}")])
    metrics.record_llm(current_thread_id.get(), "respond", msg,
                       round((time.perf_counter() - t0) * 1000))
    return msg.content if isinstance(msg.content, str) else str(msg.content)


def _fmt_context(context: list[dict]) -> str:
    if not context:
        return "(nenhuma)"
    return "\n".join(f"[{c['source']}] {c['text']}" for c in context)


# Funções externas (substituíveis nos testes)
search_policy = _kb_search
get_order = _api_get_order
run_tool = registry.run

_REF_RE = re.compile(r"\bREF-\d+\b", re.I)
_SKU_RE = re.compile(r"\bQTM-[A-Z]{3}-\d+\b", re.I)
_MONEY_RE = re.compile(r"R\$\s*[\d.,]+", re.I)
_ORDER_RE = re.compile(r"ORD-\d{4}-\d+|\b\d{4,6}\b", re.I)
_STOPWORDS = {"quantum", "pro", "com", "para", "the"}


# ======================================================================= nós
def _llm_error(call: str, exc: Exception) -> dict:
    """LLM fora do ar (429 de cota, 503 de demanda...): vira erro estruturado, não exceção."""
    log.error("llm_error", extra={"call": call, "exc": type(exc).__name__, "detail": str(exc)[:200]})
    return {"error_code": "llm_unavailable", "message": f"{type(exc).__name__}: {str(exc)[:120]}",
            "status": getattr(exc, "status_code", None), "attempts": 1, "path": call, "tool": "llm"}


# Campos de um turno: zerados no classify para a 2ª mensagem da mesma thread não herdar
# pedido, erro, ação ou resultado da 1ª (o checkpointer guarda o State entre turnos).
TURN_RESET = {"order": None, "error": None, "lookup": None, "eligibility": None, "context": [],
              "action": None, "risk": "low", "approved": None, "tool_result": None, "answer": ""}


def classify(state: AgentState) -> dict:
    message = state["message"]
    try:
        result = llm_classify(message)
    except Exception as exc:  # noqa: BLE001 - degradação controlada (opção C)
        return {**TURN_RESET, "intent": "policy", "entities": {},
                "error": _llm_error("classify", exc)}
    intent = result.intent
    ents = result.model_dump(exclude={"intent"})

    # guardas determinísticas: ids que o LLM não extraiu, mas estão no texto
    if not ents.get("refund_id"):
        m = _REF_RE.search(message)
        ents["refund_id"] = m.group(0) if m else None
    if not ents.get("sku"):
        m = _SKU_RE.search(message)
        ents["sku"] = m.group(0) if m else None
    if not ents.get("order_id"):
        # tira REF-/SKU/valores antes, senão '10007' de REF-10007 vira pedido
        scrubbed = _MONEY_RE.sub(" ", _SKU_RE.sub(" ", _REF_RE.sub(" ", message)))
        m = _ORDER_RE.search(scrubbed)
        ents["order_id"] = m.group(0) if m else None
    if ents.get("order_id"):
        ents["order_id"] = normalize_order_id(ents["order_id"])
    if ents.get("refund_id"):
        ents["refund_id"] = normalize_refund_id(ents["refund_id"])
    if ents.get("sku"):
        ents["sku"] = ents["sku"].strip().upper()
    # cita um reembolso existente e nenhum pedido -> é consulta de status
    if ents.get("refund_id") and intent in ("refund", "order") and not ents.get("order_id"):
        intent = "refund_status"
    return {**TURN_RESET, "intent": intent, "entities": ents}


def call_order_api(state: AgentState) -> dict:
    try:
        order = get_order(state["entities"]["order_id"], scenario=state.get("scenario"))
        return {"order": order, "error": None}
    except APIError as exc:
        log.error("api_error", extra={"api_error": exc.to_dict()})
        return {"order": None, "error": {**exc.to_dict(), "tool": "get_order"}}


def _lookup(tool: str, args: dict) -> dict:
    """Consulta de leitura (risco low) pelo registry: sem planner, sem aprovação."""
    try:
        data = run_tool(tool, args)
        return {"lookup": {"ok": True, "tool": tool, **data}, "error": None}
    except APIError as exc:
        log.error("api_error", extra={"api_error": exc.to_dict()})
        return {"lookup": None, "error": {**exc.to_dict(), "tool": tool}}


def call_shipment_api(state: AgentState) -> dict:
    return _lookup("get_order_shipment", {"order_id": state["entities"]["order_id"]})


def call_refund_api(state: AgentState) -> dict:
    return _lookup("get_refund", {"refund_id": state["entities"]["refund_id"]})


def pick_sku(sku: str | None, message: str, items: list[dict]) -> str | None:
    """Qual item devolver: SKU citado > pedido com 1 item > nome do item citado na mensagem."""
    if sku:
        return sku
    if len(items) == 1:
        return items[0]["sku"]
    text = message.lower()
    hits = [i["sku"] for i in items
            if any(len(w) >= 4 and w not in _STOPWORDS and w in text
                   for w in re.findall(r"\w+", i.get("name", "").lower()))]
    return hits[0] if len(hits) == 1 else None


# Só uma devolução rejeitada libera nova abertura do mesmo item
# (observados na API: requested, awaiting_item, received, refunded, rejected)
RETURN_FINAL_REJECTED = {"rejected"}


def check_return(state: AgentState) -> dict:
    order = state.get("order") or {}
    items = order.get("items") or []
    sku = pick_sku(state["entities"].get("sku"), state["message"], items)
    if not sku:
        return {"eligibility": {"eligible": False, "reason": "sku_required", "sku": None,
                                "items": [{"sku": i["sku"], "name": i["name"]} for i in items]}}
    tool = "check_return_eligibility"
    try:
        el = run_tool(tool, {"order_id": order["id"], "sku": sku})
        if el.get("eligible"):
            # guarda: a API aceita duplicata, então o agente confere antes de propor
            tool = "list_customer_returns"
            existing = find_open_return(order["customer_id"], order["id"], sku)
            if existing:
                el = {**el, "eligible": False, "reason": "return_already_open",
                      "existing_return": existing}
        return {"eligibility": el}
    except APIError as exc:
        log.error("api_error", extra={"api_error": exc.to_dict()})
        return {"eligibility": None, "error": {**exc.to_dict(), "tool": tool}}


def find_open_return(customer_id: str, order_id: str, sku: str) -> dict | None:
    """Devolução não rejeitada do mesmo item, ou None.

    Fail-closed: se não der para confirmar que NÃO existe (erro de rede, contrato, resposta
    malformada), levanta APIError e quem chamou não cria nada.
    """
    try:
        existing = run_tool("list_customer_returns", {"customer_id": customer_id})["returns"]
        same = [r for r in existing if r["order_id"] == order_id and r["sku"] == sku
                and r["status"] not in RETURN_FINAL_REJECTED]
    except APIError:
        raise
    except Exception as exc:  # noqa: BLE001 - qualquer dúvida bloqueia a criação
        raise APIError("duplicate_check_failed",
                       f"Não foi possível confirmar devoluções existentes ({type(exc).__name__})",
                       None, 1, "list_customer_returns") from exc
    return same[0] if same else None


def retrieve_policy(state: AgentState) -> dict:
    return {"context": search_policy(state["message"])}


def plan_action(state: AgentState) -> dict:
    order = state.get("order") or {}
    if state.get("intent") == "return":
        return _plan_return(state, order)
    try:
        planned = llm_plan(state["message"], order, state.get("context", []))
    except Exception as exc:  # noqa: BLE001 - sem plano, nenhuma ação é executada
        return {"action": None, "risk": "low", "error": _llm_error("plan", exc)}
    if planned.tool == "none":
        return {"action": None, "risk": "low"}
    args: dict = {"order_id": order["id"]}                 # nunca confiar no id vindo do LLM
    if planned.tool == "create_refund":
        total = float(order.get("total") or 0)
        amount = planned.amount or state["entities"].get("amount") or total
        amount = round(min(float(amount), total), 2)        # não reembolsa acima do total
        args.update(amount=amount, reason=planned.reason,
                    idempotency_key=make_idempotency_key(current_thread_id.get(),
                                                         order["id"], amount))
    risk = registry.effective_risk(planned.tool, planned.risk)
    return {"action": {"tool": planned.tool, "args": args, "rationale": planned.rationale},
            "risk": risk}


def _plan_return(state: AgentState, order: dict) -> dict:
    """Devolução: plano determinístico (sem LLM). Só chega aqui se a API disse 'elegível'."""
    el = state["eligibility"]
    reason = state["entities"].get("reason") or "Solicitação do cliente via agente"
    args = {"customer_id": order["customer_id"], "order_id": order["id"], "sku": el["sku"],
            "reason": reason,
            "idempotency_key": make_return_key(current_thread_id.get(), order["id"], el["sku"])}
    cite = f" [{el['policy_id']}]" if el.get("policy_id") else ""
    rationale = (f"API: item elegível ({el['reason']}, {el.get('days_since_delivery')} de "
                 f"{el['return_window_days']} dias){cite}")
    return {"action": {"tool": "create_return", "args": args, "rationale": rationale},
            "risk": registry.effective_risk("create_return", "low")}


def approval(state: AgentState) -> dict:
    # Sem efeitos colaterais antes do interrupt: este nó é reexecutado no resume.
    decision = interrupt({
        "action": state["action"],
        "risk": state["risk"],
        "order": state.get("order"),
        "eligibility": state.get("eligibility"),
        "sources": [x["source"] for x in state.get("context", [])],
        "question": "Aprovar esta ação? Retome com Command(resume={'approved': True|False}).",
    })
    return {"approved": bool(decision.get("approved"))}


def execute_tool(state: AgentState) -> dict:
    action = state.get("action")
    if not action:
        return {"tool_result": None}
    args = dict(action["args"])
    if action["tool"] == "create_return":
        # Revalida na hora de gravar: entre o check_return e a aprovação humana pode ter
        # passado tempo, e outra thread (outra idempotency key) pode ter aberto a mesma devolução.
        try:
            existing = find_open_return(args["customer_id"], args["order_id"], args["sku"])
        except APIError as exc:
            log.error("duplicate_check_failed", extra={"api_error": exc.to_dict()})
            return {"tool_result": {"ok": False, "tool": "create_return",
                                    "blocked_by": "duplicate_check", **exc.to_dict()}}
        if existing:
            log.warning("duplicate_blocked", extra={"existing": existing.get("return_id")})
            return {"tool_result": {"ok": False, "tool": "create_return",
                                    "blocked_by": "duplicate_check",
                                    "error_code": "return_already_open",
                                    "message": "Já existe devolução aberta para o item",
                                    "existing_return": existing}}
    try:
        result = run_tool(action["tool"], args)
        return {"tool_result": {"ok": True, "tool": action["tool"], **result}}
    except APIError as exc:
        log.error("tool_error", extra={"api_error": exc.to_dict()})
        return {"tool_result": {"ok": False, "tool": action["tool"], **exc.to_dict()}}


HANDOFF = ("Não encontrei essa informação nas políticas da Quantum Commerce. "
           "Vou encaminhar sua pergunta para um atendente humano.")

_WHAT = {"get_order": "o pedido", "get_order_shipment": "o envio do pedido",
         "get_refund": "o reembolso", "check_return_eligibility": "a elegibilidade de devolução",
         "list_customer_returns": "as devoluções do cliente"}


LLM_DOWN = ("Estamos com instabilidade no atendimento automático agora (llm_unavailable). "
            "Tente novamente em instantes ou aguarde um atendente humano.")


def _error_answer(err: dict, ents: dict) -> str:
    tool = err.get("tool", "get_order")
    if tool == "llm":
        return LLM_DOWN
    what = _WHAT.get(tool, "a API")
    if err["error_code"] == "not_found":
        ref = ents.get("refund_id") if tool == "get_refund" else ents.get("order_id")
        example = "REF-10007" if tool == "get_refund" else "ORD-2026-10012"
        return (f"Não encontrei {what} {ref or ''} (not_found). Confira o número informado "
                f"(ex.: {example}).").replace("  ", " ")
    return (f"Não consegui consultar {what} agora ({err['error_code']}, "
            f"{err['attempts']} tentativa(s)). Tente novamente em instantes.")


def _eligibility_answer(el: dict, order: dict) -> str:
    oid, sku, reason = order.get("id"), el.get("sku"), el.get("reason")
    items = ", ".join(f"{i['name']} ({i['sku']})" for i in order.get("items") or [])
    if reason == "sku_required":
        return f"O pedido {oid} tem mais de um item. Qual deles você quer devolver? {items}."
    if reason == "order_not_delivered":
        return (f"O pedido {oid} ainda não foi entregue, então a devolução não pode ser aberta. "
                f"Depois da entrega, o prazo para devolução é de {el.get('return_window_days')} "
                "dias.")
    if reason == "outside_return_window":
        return (f"O item {sku} do pedido {oid} está fora do prazo de devolução: a entrega foi há "
                f"{el.get('days_since_delivery')} dias e o prazo é de {el.get('return_window_days')} "
                "dias.")
    if reason == "return_already_open":
        ex = el["existing_return"]
        return (f"Já existe a devolução {ex['return_id']} (protocolo {ex['protocol']}, status: "
                f"{ex['status']}) para o item {sku} do pedido {oid}; nenhuma nova foi aberta.")
    if reason == "product_not_in_order":
        return f"O item {sku} não faz parte do pedido {oid}. Itens do pedido: {items}."
    return (f"O item {sku} do pedido {oid} não é elegível para devolução (motivo informado "
            f"pela API: {reason}). Um atendente humano pode analisar o seu caso.")


def respond(state: AgentState) -> dict:
    intent, ents = state.get("intent"), state.get("entities", {})
    err, result, action = state.get("error"), state.get("tool_result"), state.get("action")

    # Respostas determinísticas (sem LLM) para os caminhos críticos
    if err:
        return {"answer": _error_answer(err, ents)}
    if intent in ("order", "shipment", "refund", "return") and not ents.get("order_id"):
        return {"answer": "Pode me informar o número do pedido (ex.: ORD-2026-10012)?"}
    if intent == "refund_status" and not ents.get("refund_id"):
        return {"answer": "Pode me informar o número do reembolso (ex.: REF-10007)?"}
    if state.get("approved") is False:
        return {"answer": f"A solicitação ({action['tool'] if action else 'ação'}) não foi aprovada "
                          "pelo revisor e nenhuma operação foi executada. Um atendente vai "
                          "entrar em contato."}
    if result and result.get("tool") == "create_refund":
        if result["ok"]:
            return {"answer": f"Reembolso {result['refund_id']} registrado para o pedido "
                              f"{result['order_id']}: R$ {result['amount']:.2f} "
                              f"(status: {result['status']})."}
        return {"answer": f"O reembolso foi aprovado, mas a API recusou: {result['message']}."}
    if result and result.get("tool") == "create_return":
        args = (action or {}).get("args", {})
        if result["ok"]:
            return {"answer": f"Devolução {result['return_id']} aberta para o item {result['sku']} "
                              f"do pedido {result['order_id']} (protocolo {result['protocol']}, "
                              f"status: {result['status']})."}
        if result.get("error_code") in ("conflict", "return_already_open"):
            ex = result.get("existing_return") or {}
            ref = f" ({ex['return_id']}, protocolo {ex.get('protocol')})" if ex.get("return_id") else ""
            return {"answer": f"Já existe uma devolução aberta{ref} para o item {args.get('sku')} do "
                              f"pedido {args.get('order_id')}; nenhuma nova foi criada."}
        if result.get("blocked_by") == "duplicate_check":
            return {"answer": "A devolução foi aprovada, mas não consegui confirmar se já existe "
                              f"outra aberta para o item {args.get('sku')} ({result['error_code']}). "
                              "Por segurança nenhuma devolução foi criada; tente novamente em "
                              "instantes ou aguarde um atendente."}
        return {"answer": f"A devolução foi aprovada, mas a API recusou: {result['message']}."}
    el = state.get("eligibility")
    if intent == "return" and el and not el.get("eligible"):
        return {"answer": _eligibility_answer(el, state.get("order") or {})}
    if intent == "policy" and not state.get("context"):
        return {"answer": HANDOFF}

    try:
        return {"answer": llm_respond(state["message"], state.get("order"),
                                      state.get("context", []), result, lookup=state.get("lookup"))}
    except Exception as exc:  # noqa: BLE001
        return {"answer": LLM_DOWN, "error": _llm_error("respond", exc)}


NODES = {
    "classify": classify,
    "call_order_api": call_order_api,
    "call_shipment_api": call_shipment_api,
    "call_refund_api": call_refund_api,
    "check_return": check_return,
    "retrieve_policy": retrieve_policy,
    "plan_action": plan_action,
    "approval": approval,
    "execute_tool": execute_tool,
    "respond": respond,
}
