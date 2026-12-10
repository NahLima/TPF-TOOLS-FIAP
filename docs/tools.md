# Especificação das tools

Gerado por `python agent.py tools` a partir de `tools/registry.py`.

| Tool | Origem | Tipo | Risco mín. | Endpoint |
|---|---|---|---|---|
| `get_order` | lab | read | low | `GET /api/v1/orders/{order_id}` |
| `get_order_shipment` | lab; rota própria no final | read | low | `GET /api/v1/orders/{order_id}/shipment` |
| `get_refund` | final | read | low | `GET /api/v1/refunds/{refund_id}` |
| `check_return_eligibility` | final | read | low | `POST /api/v1/returns/check-eligibility` |
| `list_customer_returns` | final | read | low | `GET /api/v1/customers/{customer_id}/returns` |
| `create_refund` | lab | write | high | `POST /api/v1/refunds (+ POST /api/v1/approvals e /decision acima de R$ 500)` |
| `create_return` | final | write | high | `POST /api/v1/returns` |

## `get_order`

Consulta um pedido pelo id.

- **Endpoint:** `GET /api/v1/orders/{order_id}`
- **Tipo / risco mínimo:** read / low
- **Entrada:** order_id (ORD-2026-NNNNN, '10012' ou 'pedido 10012' — normalizado)
- **Saída:** Order: id, customer_id, status, created_at, total, currency, items[sku,name,quantity,unit_price]
- **Quem chama:** nó call_order_api (intenções order, refund, return)
- **Erros:** `APIError` estruturado (`error_code`, `status`, `attempts`, `path`); retry com backoff em 429/5xx/timeout, sem retry em 4xx.

## `get_order_shipment`

Consulta o envio/rastreio de um pedido.

- **Endpoint:** `GET /api/v1/orders/{order_id}/shipment`
- **Tipo / risco mínimo:** read / low
- **Entrada:** order_id
- **Saída:** Shipment: shipment_id, carrier, status, tracking_code, estimated_delivery, last_update, events[timestamp,location,status,description]
- **Quem chama:** nó call_shipment_api (intenção shipment); o planner também pode propor
- **Erros:** `APIError` estruturado (`error_code`, `status`, `attempts`, `path`); retry com backoff em 429/5xx/timeout, sem retry em 4xx.

## `get_refund`

Consulta um reembolso pelo id (só os do próprio grupo: a API isola por X-Lab-Group).

- **Endpoint:** `GET /api/v1/refunds/{refund_id}`
- **Tipo / risco mínimo:** read / low
- **Entrada:** refund_id (REF-NNNNN ou só o número — normalizado)
- **Saída:** Refund: refund_id, order_id, amount, status, reason, approval_id, created_at
- **Quem chama:** nó call_refund_api (intenção refund_status)
- **Erros:** `APIError` estruturado (`error_code`, `status`, `attempts`, `path`); retry com backoff em 429/5xx/timeout, sem retry em 4xx.

## `check_return_eligibility`

Verifica se um item do pedido pode ser devolvido (POST que não grava dados).

- **Endpoint:** `POST /api/v1/returns/check-eligibility`
- **Tipo / risco mínimo:** read / low
- **Entrada:** order_id, sku (escolhido pelo grafo a partir dos itens do pedido)
- **Saída:** eligible, reason (within_return_window | outside_return_window | order_not_delivered | product_not_in_order | order_not_found), return_window_days, days_since_delivery, policy_id, sku
- **Quem chama:** nó check_return (intenção return)
- **Erros:** `APIError` estruturado (`error_code`, `status`, `attempts`, `path`); retry com backoff em 429/5xx/timeout, sem retry em 4xx.

## `list_customer_returns`

Lista as devoluções de um cliente (guarda contra devolução duplicada do mesmo item).

- **Endpoint:** `GET /api/v1/customers/{customer_id}/returns`
- **Tipo / risco mínimo:** read / low
- **Entrada:** customer_id (do pedido devolvido pela API)
- **Saída:** returns[return_id, protocol, order_id, sku, status, reason, lab_group, created_at]
- **Quem chama:** nó check_return (intenção return), só quando o item é elegível
- **Erros:** `APIError` estruturado (`error_code`, `status`, `attempts`, `path`); retry com backoff em 429/5xx/timeout, sem retry em 4xx.

## `create_refund`

Cria um reembolso (exige aprovação humana).

- **Endpoint:** `POST /api/v1/refunds (+ POST /api/v1/approvals e /decision acima de R$ 500)`
- **Tipo / risco mínimo:** write / high — só executa depois do nó `approval` (aprovação humana)
- **Entrada:** order_id, amount (≤ total do pedido), reason, idempotency_key
- **Saída:** refund_id, status, amount, order_id, idempotency_key, approval_id
- **Quem chama:** planner (plan_action) → approval → execute_tool (intenção refund)
- **Erros:** `APIError` estruturado (`error_code`, `status`, `attempts`, `path`); retry com backoff em 429/5xx/timeout, sem retry em 4xx.

## `create_return`

Abre uma devolução de um item (exige aprovação humana).

- **Endpoint:** `POST /api/v1/returns`
- **Tipo / risco mínimo:** write / high — só executa depois do nó `approval` (aprovação humana)
- **Entrada:** customer_id (do pedido, nunca do LLM), order_id, sku, reason, idempotency_key
- **Saída:** return_id, status, protocol, order_id, sku, idempotency_key (409 previsto no Swagger → error_code conflict)
- **Quem chama:** plan_action (determinístico, só se elegível) → approval → execute_tool (intenção return)
- **Erros:** `APIError` estruturado (`error_code`, `status`, `attempts`, `path`); retry com backoff em 429/5xx/timeout, sem retry em 4xx.

