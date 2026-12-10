---
source: POL-OPS-RETURN-001
version: 2026-12-10
title: Abertura de devolução pelo atendimento
category: returns
country: BR
origin: Swagger Quantum Commerce API 2.0.0 — POST /api/v1/returns/check-eligibility, GET /api/v1/customers/{customer_id}/returns, POST /api/v1/returns
related: POL-RETURN-001
---
Antes de abrir uma devolução, o atendimento verifica a elegibilidade de cada item do pedido, informando o número do pedido e o SKU do produto. As respostas possíveis são: within_return_window (dentro do prazo, elegível), outside_return_window (fora do prazo de devolução), order_not_delivered (pedido ainda não entregue), product_not_in_order (o produto não faz parte do pedido) e order_not_found (pedido não encontrado).

Só itens elegíveis seguem para a abertura da devolução, e a abertura passa por aprovação humana. Pedidos com mais de um item exigem que o cliente indique qual item deseja devolver.

Antes de abrir, o atendimento consulta as devoluções do cliente: se o item já tiver uma devolução que não foi rejeitada (status requested, awaiting_item, received ou refunded), o cliente recebe o número, o protocolo e o status dessa devolução, e nenhuma nova é aberta. Aberta a devolução, o cliente recebe um número de devolução (RET-NNNNN) e um protocolo (QRET-2026-NNNNN). O prazo e as condições da devolução seguem a política de devolução padrão (POL-RETURN-001).
