"""Estado que circula entre os nós do grafo. Cada nó devolve só o que mudou."""
from __future__ import annotations

import operator
from typing import Annotated, Literal, Optional, TypedDict

# rastreio: só quer saber onde está · atraso: reclama do atraso / pede compensação
# fora_escopo: qualquer outra coisa (encaminha a humano)
Intent = Literal["rastreio", "atraso", "fora_escopo"]


class AgentState(TypedDict, total=False):
    message: str
    simular: Optional[str]           # red team (cenário 5): "error" | "slow"
    # 1. entende
    intent: Intent
    order_id: Optional[str]
    shipment_id: Optional[str]
    percentual_pedido: Optional[float]   # o que o CLIENTE pediu (dado, não decisão)
    entende_fonte: str               # "llm" | "heuristica"
    aguardando: Optional[dict]       # turno anterior pediu o número: {"intent", "percentual"}
    # 2. consulta
    entrega: Optional[dict]          # retorno de get_delivery_status
    # 4. compensa
    cupom: Optional[dict]            # retorno de create_discount_coupon (ou bloqueio do agente)
    # 3. responde / 5. registra
    answer: str
    auditoria: Optional[dict]
    trace: Annotated[list[str], operator.add]
