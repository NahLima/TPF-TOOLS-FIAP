"""Registro das tools: nome -> função, tipo (read/write), risco mínimo e especificação.

O risco mínimo é uma guarda determinística: o LLM pode SUBIR o risco, nunca baixar.
Tools de escrita são sempre 'high' e só rodam após o nó approval.
A especificação (endpoint, entrada, saída, quem usa) é a fonte de `python agent.py tools`.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from tools import actions, api


@dataclass(frozen=True)
class ToolSpec:
    name: str
    fn: Callable[..., dict]
    kind: str           # "read" | "write"
    min_risk: str       # "low" | "high"
    description: str
    endpoint: str = ""
    inputs: str = ""
    output: str = ""
    used_by: str = ""   # quem chama a tool no grafo
    added_in: str = "lab"  # "lab" (Aula 06) | "final" (trabalho final)


TOOLS: dict[str, ToolSpec] = {
    "get_order": ToolSpec(
        "get_order", api.get_order, "read", "low",
        "Consulta um pedido pelo id.",
        endpoint="GET /api/v1/orders/{order_id}",
        inputs="order_id (ORD-2026-NNNNN, '10012' ou 'pedido 10012' — normalizado)",
        output="Order: id, customer_id, status, created_at, total, currency, items[sku,name,quantity,unit_price]",
        used_by="nó call_order_api (intenções order, refund, return)"),
    "get_order_shipment": ToolSpec(
        "get_order_shipment", api.get_order_shipment, "read", "low",
        "Consulta o envio/rastreio de um pedido.",
        endpoint="GET /api/v1/orders/{order_id}/shipment",
        inputs="order_id",
        output="Shipment: shipment_id, carrier, status, tracking_code, estimated_delivery, "
               "last_update, events[timestamp,location,status,description]",
        used_by="nó call_shipment_api (intenção shipment); o planner também pode propor",
        added_in="lab; rota própria no final"),
    "get_refund": ToolSpec(
        "get_refund", api.get_refund, "read", "low",
        "Consulta um reembolso pelo id (só os do próprio grupo: a API isola por X-Lab-Group).",
        endpoint="GET /api/v1/refunds/{refund_id}",
        inputs="refund_id (REF-NNNNN ou só o número — normalizado)",
        output="Refund: refund_id, order_id, amount, status, reason, approval_id, created_at",
        used_by="nó call_refund_api (intenção refund_status)",
        added_in="final"),
    "check_return_eligibility": ToolSpec(
        "check_return_eligibility", api.check_return_eligibility, "read", "low",
        "Verifica se um item do pedido pode ser devolvido (POST que não grava dados).",
        endpoint="POST /api/v1/returns/check-eligibility",
        inputs="order_id, sku (escolhido pelo grafo a partir dos itens do pedido)",
        output="eligible, reason (within_return_window | outside_return_window | order_not_delivered | "
               "product_not_in_order | order_not_found), return_window_days, "
               "days_since_delivery, policy_id, sku",
        used_by="nó check_return (intenção return)",
        added_in="final"),
    "list_customer_returns": ToolSpec(
        "list_customer_returns", api.list_customer_returns, "read", "low",
        "Lista as devoluções de um cliente (guarda contra devolução duplicada do mesmo item).",
        endpoint="GET /api/v1/customers/{customer_id}/returns",
        inputs="customer_id (do pedido devolvido pela API)",
        output="returns[return_id, protocol, order_id, sku, status, reason, lab_group, created_at]",
        used_by="nó check_return (intenção return), só quando o item é elegível",
        added_in="final"),
    "create_refund": ToolSpec(
        "create_refund", actions.create_refund, "write", "high",
        "Cria um reembolso (exige aprovação humana).",
        endpoint="POST /api/v1/refunds (+ POST /api/v1/approvals e /decision acima de R$ 500)",
        inputs="order_id, amount (≤ total do pedido), reason, idempotency_key",
        output="refund_id, status, amount, order_id, idempotency_key, approval_id",
        used_by="planner (plan_action) → approval → execute_tool (intenção refund)"),
    "create_return": ToolSpec(
        "create_return", actions.create_return, "write", "high",
        "Abre uma devolução de um item (exige aprovação humana).",
        endpoint="POST /api/v1/returns",
        inputs="customer_id (do pedido, nunca do LLM), order_id, sku, reason, idempotency_key",
        output="return_id, status, protocol, order_id, sku, idempotency_key "
               "(409 previsto no Swagger → error_code conflict)",
        used_by="plan_action (determinístico, só se elegível) → approval → execute_tool "
                "(intenção return)",
        added_in="final"),
}

# Tools que o planner LLM pode propor no fluxo de reembolso
PLANNABLE = ["create_refund", "get_order_shipment"]


def effective_risk(tool: str, llm_risk: str) -> str:
    spec = TOOLS[tool]
    return "high" if "high" in (spec.min_risk, llm_risk) else "low"


def run(tool: str, args: dict) -> dict:
    """Executa a tool pelo nome. Lookup em runtime para permitir monkeypatch nos testes."""
    spec = TOOLS[tool]
    module = actions if spec.kind == "write" else api
    return getattr(module, tool)(**args)


def spec_markdown() -> str:
    """Especificação de todas as tools em Markdown (entregável do trabalho)."""
    lines = ["# Especificação das tools", "",
             "Gerado por `python agent.py tools` a partir de `tools/registry.py`.", "",
             "| Tool | Origem | Tipo | Risco mín. | Endpoint |", "|---|---|---|---|---|"]
    for s in TOOLS.values():
        lines.append(f"| `{s.name}` | {s.added_in} | {s.kind} | {s.min_risk} | `{s.endpoint}` |")
    for s in TOOLS.values():
        lines += ["", f"## `{s.name}`", "", s.description, "",
                  f"- **Endpoint:** `{s.endpoint}`",
                  f"- **Tipo / risco mínimo:** {s.kind} / {s.min_risk}"
                  + (" — só executa depois do nó `approval` (aprovação humana)"
                     if s.min_risk == "high" else ""),
                  f"- **Entrada:** {s.inputs}",
                  f"- **Saída:** {s.output}",
                  f"- **Quem chama:** {s.used_by}",
                  "- **Erros:** `APIError` estruturado (`error_code`, `status`, `attempts`, `path`); "
                  "retry com backoff em 429/5xx/timeout, sem retry em 4xx."]
    return "\n".join(lines) + "\n"
