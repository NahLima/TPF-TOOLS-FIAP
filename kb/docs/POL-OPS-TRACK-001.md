---
source: POL-OPS-TRACK-001
version: 2026-12-10
title: Rastreio de entrega de pedidos no atendimento
category: shipping
country: BR
origin: Swagger Quantum Commerce API 2.0.0 — GET /api/v1/orders/{order_id}/shipment
related: POL-SHIP-001, POL-SHIP-002
---
A situação da entrega de um pedido é consultada na API de logística da Quantum Commerce pelo número do pedido (formato ORD-2026-NNNNN). A consulta informa a transportadora, o status do envio, o código de rastreio, a previsão de entrega e a data da última atualização.

Os eventos de rastreio seguem esta sequência: order_placed (pedido recebido e confirmado), picked_up (coletado pela transportadora), in_transit (em trânsito para a unidade de destino) e delivered (pacote entregue ao cliente).

O atendimento informa apenas os dados devolvidos pela consulta de rastreio. A previsão de entrega é a do próprio envio; os prazos gerais de entrega estão na política de entrega padrão (POL-SHIP-001) e na de entrega expressa (POL-SHIP-002). Se o pedido não for encontrado, o cliente deve conferir o número informado.
