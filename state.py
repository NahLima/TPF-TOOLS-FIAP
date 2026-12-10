"""AgentState: o que circula entre os nós. Cada nó devolve só as chaves que mudou."""
from __future__ import annotations

import operator
from typing import Annotated, Any, Literal, Optional, TypedDict

# order: dados do pedido · shipment: rastreio · refund: pedir reembolso
# refund_status: andamento de um reembolso · return: abrir devolução · policy: regras/outros
Intent = Literal["order", "shipment", "refund", "refund_status", "return", "policy"]
Risk = Literal["low", "high"]


class AgentState(TypedDict, total=False):
    # entrada
    message: str
    scenario: Optional[str]          # só para testes de falha da API (server_error/timeout)
    # classify
    intent: Intent
    entities: dict[str, Any]         # {"order_id", "refund_id", "sku", "amount", "reason"}
    # call_order_api
    order: Optional[dict]
    error: Optional[dict]            # erro estruturado da API (error_code, status, attempts...)
    # call_shipment_api / call_refund_api (consultas de leitura via registry)
    lookup: Optional[dict]           # {"tool", "ok", ...dados devolvidos pela API}
    # check_return
    eligibility: Optional[dict]      # {"eligible", "reason", "sku", "return_window_days", ...}
    # retrieve_policy
    context: list[dict]              # [{"text","source","version","score"}]
    # plan_action
    action: Optional[dict]           # {"tool", "args", "rationale"}
    risk: Risk
    # approval
    approved: Optional[bool]
    # execute_tool
    tool_result: Optional[dict]
    # respond
    answer: str
    trace: Annotated[list[str], operator.add]   # nós visitados (acumula)
