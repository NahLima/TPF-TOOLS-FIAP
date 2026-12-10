---
source: POL-OPS-REFUND-001
version: 2026-12-10
title: Solicitação e acompanhamento de reembolso no atendimento
category: refund
country: BR
origin: Swagger Quantum Commerce API 2.0.0 — POST /api/v1/refunds, GET /api/v1/refunds/{refund_id}, POST /api/v1/approvals
related: POL-REFUND-001
---
Todo reembolso solicitado pelo atendimento automatizado passa por aprovação humana antes de ser registrado. Reembolsos acima de R$ 500,00 exigem ainda uma aprovação registrada na plataforma (approval_id). O valor do reembolso nunca ultrapassa o total do pedido.

Cada reembolso registrado recebe um número no formato REF-NNNNN. Com esse número, o cliente pode consultar o andamento: o pedido de origem, o valor, o motivo, a data de criação e o status (por exemplo, processing, em processamento).

O prazo de processamento segue a política de reembolso padrão (POL-REFUND-001). Se o número do reembolso não for encontrado, o cliente deve conferir o número informado.
