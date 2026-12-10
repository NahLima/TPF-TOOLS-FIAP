"""graph.py: conecta os nós e decide o próximo passo.

Edges decidem o caminho; nodes fazem o trabalho. As funções de rota são
determinísticas e leem apenas campos validados do State.
"""
from __future__ import annotations

import logging
import time

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph

import metrics
import nodes
from state import AgentState

log = logging.getLogger("agent.graph")


# ----------------------------------------------------------------- rotas determinísticas
def route_intent(state: AgentState) -> str:
    if state.get("error"):                     # classify sem LLM: responde, não adivinha
        return "ask"
    intent = state.get("intent")
    ents = state.get("entities", {})
    if intent in ("order", "refund", "return", "shipment"):
        return intent if ents.get("order_id") else "ask"
    if intent == "refund_status":
        return intent if ents.get("refund_id") else "ask"
    return "policy"


def route_after_order(state: AgentState) -> str:
    ok = state.get("order") and not state.get("error")
    return "check" if ok and state.get("intent") == "return" else "context"


def route_after_context(state: AgentState) -> str:
    if state.get("error"):
        return "answer"
    intent = state.get("intent")
    if intent == "refund" and state.get("order"):
        return "action"
    if intent == "return" and (state.get("eligibility") or {}).get("eligible"):
        return "action"
    return "answer"


def route_risk(state: AgentState) -> str:
    return "high" if state.get("risk") == "high" else "low"


def route_approval(state: AgentState) -> str:
    return "execute" if state.get("approved") else "reject"


# ----------------------------------------------------------------- log estruturado por nó
def _logged(name, fn):
    def wrapper(state: AgentState, config: RunnableConfig):
        thread_id = (config or {}).get("configurable", {}).get("thread_id", "-")
        token = nodes.current_thread_id.set(thread_id)
        t0 = time.perf_counter()
        try:
            update = fn(state) or {}
        finally:
            nodes.current_thread_id.reset(token)
        ms = round((time.perf_counter() - t0) * 1000)
        metrics.record_node(thread_id, name, ms)
        log.info("node", extra={"thread_id": thread_id, "node": name, "ms": ms,
                                "keys": sorted(update)})
        return {**update, "trace": [name]}
    wrapper.__name__ = name
    return wrapper


def build_graph(checkpointer=None, with_hitl: bool = True):
    builder = StateGraph(AgentState)
    for name, fn in nodes.NODES.items():
        builder.add_node(name, _logged(name, fn))

    builder.add_edge(START, "classify")
    builder.add_conditional_edges("classify", route_intent, {
        "order": "call_order_api",
        "refund": "call_order_api",
        "return": "call_order_api",
        "shipment": "call_shipment_api",
        "refund_status": "call_refund_api",
        "policy": "retrieve_policy",
        "ask": "respond",                      # falta o id: pergunta, sem API nem KB
    })
    builder.add_conditional_edges("call_order_api", route_after_order, {
        "check": "check_return",
        "context": "retrieve_policy",
    })
    builder.add_edge("check_return", "retrieve_policy")
    builder.add_edge("call_shipment_api", "retrieve_policy")
    builder.add_edge("call_refund_api", "retrieve_policy")
    builder.add_conditional_edges("retrieve_policy", route_after_context, {
        "answer": "respond",
        "action": "plan_action",
    })
    builder.add_conditional_edges("plan_action", route_risk, {
        "low": "execute_tool",
        # sem HITL (validação inicial dos caminhos de consulta): ação de risco alto é recusada
        "high": "approval" if with_hitl else "respond",
    })
    builder.add_conditional_edges("approval", route_approval, {
        "execute": "execute_tool",
        "reject": "respond",
    })
    builder.add_edge("execute_tool", "respond")
    builder.add_edge("respond", END)
    return builder.compile(checkpointer=checkpointer if checkpointer is not None else InMemorySaver())


app = build_graph()

if __name__ == "__main__":
    print(app.get_graph().draw_mermaid())
