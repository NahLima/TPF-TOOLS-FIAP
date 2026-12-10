"""Métricas de produção (opção C): latência por nó e tokens/latência por chamada LLM.

graph._logged registra cada nó; nodes registra cada chamada LLM (classify, plan, respond).
`python agent.py bench` roda cenários reais e grava as tabelas em docs/metricas.md.
"""
from __future__ import annotations

import logging
import statistics
import threading
from typing import Any

log = logging.getLogger("agent.metrics")

_lock = threading.Lock()
NODE_EVENTS: list[dict] = []
LLM_EVENTS: list[dict] = []


def reset() -> None:
    with _lock:
        NODE_EVENTS.clear()
        LLM_EVENTS.clear()


def record_node(thread_id: str, node: str, ms: int) -> None:
    with _lock:
        NODE_EVENTS.append({"thread_id": thread_id, "node": node, "ms": ms})


def usage_of(message: Any) -> dict:
    """Tokens de um AIMessage (usage_metadata do LangChain; zeros se o provedor não informar)."""
    usage = getattr(message, "usage_metadata", None) or {}
    return {"input_tokens": int(usage.get("input_tokens") or 0),
            "output_tokens": int(usage.get("output_tokens") or 0),
            "total_tokens": int(usage.get("total_tokens") or 0)}


def record_llm(thread_id: str, call: str, message: Any, ms: int) -> dict:
    meta = getattr(message, "response_metadata", None) or {}
    event = {"thread_id": thread_id, "call": call, "ms": ms,
             "model": meta.get("model_name") or meta.get("model") or "-", **usage_of(message)}
    with _lock:
        LLM_EVENTS.append(event)
    log.info("llm_call", extra=event)
    return event


def _stats(values: list[float]) -> tuple[float, float, float]:
    """média, p50, p95 (p95 = máximo quando há poucas amostras)."""
    if not values:
        return 0.0, 0.0, 0.0
    p95 = statistics.quantiles(values, n=20)[-1] if len(values) >= 20 else max(values)
    return statistics.mean(values), statistics.median(values), p95


def node_table() -> list[dict]:
    with _lock:
        events = list(NODE_EVENTS)
    rows = []
    for node in dict.fromkeys(e["node"] for e in events):
        ms = [e["ms"] for e in events if e["node"] == node]
        mean, p50, p95 = _stats(ms)
        rows.append({"node": node, "n": len(ms), "mean_ms": round(mean), "p50_ms": round(p50),
                     "p95_ms": round(p95), "max_ms": max(ms)})
    return rows


def llm_table() -> list[dict]:
    with _lock:
        events = list(LLM_EVENTS)
    rows = []
    for call in dict.fromkeys(e["call"] for e in events):
        ev = [e for e in events if e["call"] == call]
        mean, p50, p95 = _stats([e["ms"] for e in ev])
        rows.append({"call": call, "n": len(ev),
                     "models": ", ".join(sorted({e["model"] for e in ev})),
                     "in_tokens_mean": round(statistics.mean(e["input_tokens"] for e in ev)),
                     "out_tokens_mean": round(statistics.mean(e["output_tokens"] for e in ev)),
                     "total_tokens_sum": sum(e["total_tokens"] for e in ev),
                     "mean_ms": round(mean), "p50_ms": round(p50), "p95_ms": round(p95)})
    return rows


def _md(rows: list[dict]) -> str:
    if not rows:
        return "(sem dados)\n"
    head = list(rows[0])
    out = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    out += ["| " + " | ".join(str(r[h]) for h in head) + " |" for r in rows]
    return "\n".join(out) + "\n"


def summary_markdown() -> str:
    return ("### Latência por nó (ms)\n\n" + _md(node_table())
            + "\n### Chamadas LLM: tokens e latência\n\n" + _md(llm_table()))
