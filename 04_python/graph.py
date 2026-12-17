"""Grafo LangGraph do agente Quantum Commerce.

entende -> (sem id | fora do escopo) -> responde
        -> consulta -> (erro | só rastreio) -> responde
                    -> (reclamação de atraso) -> compensa -> responde
responde -> registra -> END

As rotas são determinísticas: leem campos validados do estado, nunca texto do cliente.
"""
from __future__ import annotations

import logging
import time

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph

import nodes
from state import AgentState

log = logging.getLogger("qc.graph")


def rota_entende(state: AgentState) -> str:
    if state.get("intent") == "fora_escopo":
        return "responder"
    return "consultar" if state.get("order_id") or state.get("shipment_id") else "responder"


def rota_consulta(state: AgentState) -> str:
    e = state.get("entrega") or {}
    if not e.get("ok"):
        return "responder"
    return "compensar" if state.get("intent") == "atraso" else "responder"


def _logged(name, fn):
    def wrapper(state: AgentState):
        t0 = time.perf_counter()
        update = fn(state) or {}
        log.info("node", extra={"node": name, "ms": round((time.perf_counter() - t0) * 1000)})
        return {**update, "trace": [name]}
    wrapper.__name__ = name
    return wrapper


def build_graph(checkpointer=None):
    g = StateGraph(AgentState)
    for name, fn in nodes.NODES.items():
        g.add_node(name, _logged(name, fn))
    g.add_edge(START, "entende")
    g.add_conditional_edges("entende", rota_entende,
                            {"consultar": "consulta", "responder": "responde"})
    g.add_conditional_edges("consulta", rota_consulta,
                            {"compensar": "compensa", "responder": "responde"})
    g.add_edge("compensa", "responde")
    g.add_edge("responde", "registra")
    g.add_edge("registra", END)
    return g.compile(checkpointer=checkpointer if checkpointer is not None else InMemorySaver())


app = build_graph()

if __name__ == "__main__":
    print(app.get_graph().draw_mermaid())
