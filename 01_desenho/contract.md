# Contrato das tools · Quantum Commerce

Contrato fixo de entrada, saída e erro das duas custom tools (slide 17). Frentes 02 (n8n),
03 (Dify) e 04 (Python) seguem este arquivo. **Ninguém muda o contrato sem avisar as outras
frentes.** As regras de decisão estão em [policy_matrix.md](policy_matrix.md).

Convenções comuns:

- Base: `https://br-soft-heart-bc9e9sim-quantumapi.compute.c-16.us-east-1.aws.neon.tech/api/v1`
- Headers em toda chamada: `X-Lab-Group: grupo-NN` e `X-Request-ID: <uuid>`. Sem chave de API.
- Timeout de 5 s e 2 retries com backoff só em 429, 5xx e timeout. Erro 4xx não tem retry.
- A API devolve erros como `{"detail": "…"}`. A tool sempre traduz para o formato abaixo e
  nunca deixa exceção sair:

```json
{"ok": false, "error_code": "<código>", "message": "<texto para log>", "retryable": true}
```

---

## `get_delivery_status()`

Consulta a situação real da entrega. Só leitura, risco baixo.

| Parâmetro | Tipo | Validação |
|---|---|---|
| `shipment_id` | `str \| None` | padrão `SHP-\d+` |
| `order_id` | `str \| None` | padrão `ORD-\d{4}-\d+` |
| (regra) | | pelo menos um dos dois; se vierem os dois, vale `shipment_id` |

Endpoints: `GET /shipments/{shipment_id}` ou `GET /orders/{order_id}/shipment`.

**Retorno (ok = true)**

```json
{"ok": true, "shipment_id": "SHP-90045", "order_id": "ORD-2026-10023",
 "status": "delayed", "localizacao_atual": "Hub de São Paulo",
 "previsao_entrega": "2026-09-09", "atraso_dias": 4, "atraso_confirmado": true}
```

- `shipment_id` e `order_id` foram acrescentados ao contrato do slide. O agente precisa do
  `order_id` para pedir o cupom quando o cliente só informou o `SHP-…`.
- `localizacao_atual` = `location` do último evento (`null` se não houver eventos).
- `atraso_dias` e `atraso_confirmado` são calculados com `HOJE = 2026-09-13` (policy_matrix.md).

**Erros**

| `error_code` | Quando | `retryable` | O agente faz |
|---|---|---|---|
| `invalid_input` | nenhum id, ou padrão inválido (a API não é chamada) | false | pede o número |
| `not_found` | 404 (`SHP-00000`, pedido sem envio `ORD-2026-10031`) | false | pede o número |
| `upstream_unavailable` | 5xx, 429 ou falha de rede após os retries (`/lab/error`) | true | avisa e oferece fila humana |
| `timeout` | sem resposta em 5 s após os retries (`/lab/slow?seconds=10`) | true | avisa e oferece fila humana |

---

## `create_discount_coupon()`

Emite cupom para compensar o cliente. Escrita irreversível, com a policy embutida. A tool **não
confia em quem chama**: ela mesma consulta o pedido e a entrega antes de decidir.

| Parâmetro | Tipo | Validação |
|---|---|---|
| `order_id` | `str` | padrão `ORD-\d{4}-\d+` **e** o pedido existe na API (`GET /orders/{order_id}`) |
| `percentual` | `float` | `0 < p ≤ 100` (bool, texto, NaN são recusados) |
| `motivo` | `str` | 3 a 300 caracteres. É montado pelo agente com fatos da API, não copiado do texto do cliente |

**Retorno: cupom emitido**

```json
{"ok": true, "coupon_code": "QC-7K2P9", "percentual_aplicado": 8,
 "valor_desconto": 603.19, "requer_aprovacao": false, "approval_id": null,
 "risco": "baixo", "notificado": false, "ja_emitido": false,
 "idempotency_key": "a82ed160-36d7-57aa-8439-501455fe4f9d"}
```

**Retorno: foi para aprovação humana (acima de 25%)**

```json
{"ok": true, "coupon_code": null, "percentual_aplicado": null, "valor_desconto": null,
 "requer_aprovacao": true, "approval_id": "APR-1031", "risco": "alto",
 "approval_status": "pending", "expira_em_minutos": 240,
 "idempotency_key": "912a37d3-8097-5352-971b-c78df7bae9bc"}
```

Campos acrescentados ao slide: `valor_desconto` (R$, sobre o `total` do pedido), `notificado`
(faixa 10–25%), `ja_emitido` (replay idempotente), `idempotency_key`, `approval_status` e
`expira_em_minutos`. `risco` ∈ `baixo | medio | alto | critico`.

Fluxo da aprovação: a 1ª chamada acima de 25% abre `POST /approvals` e devolve
`requer_aprovacao = true`. O humano decide por `POST /approvals/{id}/decision`, pelo webhook do
n8n ou por `python agent.py aprovar`. A **mesma chamada repetida** (mesmo pedido e percentual,
logo a mesma `Idempotency-Key`) consulta `GET /approvals/{id}` e emite só se estiver `approved`
dentro do prazo.

**Erros** (todos com `coupon_code = null`: nada é emitido)

| `error_code` | Quando | `retryable` |
|---|---|---|
| `invalid_input` | parâmetro fora da validação, ou pedido não existe (404) | false |
| `delay_not_confirmed` | entrega sem atraso no sistema, ou pedido sem envio | false |
| `approval_pending` | aprovação aberta, ainda sem decisão, dentro do prazo | true |
| `approval_expired` | pendente além de 4 h, ou aprovada depois do prazo | false |
| `approval_rejected` | aprovador recusou (**acrescentado** ao slide; o fluxo tem o ramo "rejeitado") | false |
| `upstream_unavailable` | API do pedido, da entrega ou de approvals indisponível (inclui timeout) | true |

Nos erros de aprovação a resposta também traz `approval_id`, `risco` e `requer_aprovacao = true`.

---

## Auditoria (fora das tools, no fim do atendimento)

`POST /interactions`:

```json
{"customer_id": "CUS-1007", "channel": "chat", "message": "<texto do cliente>",
 "response": "<resposta dada>", "source": "ai-agent"}
```

`customer_id` vem de `GET /orders/{order_id}` (`"desconhecido"` se não houver pedido).
Se a auditoria falhar, o atendimento continua e a falha é registrada no log.
