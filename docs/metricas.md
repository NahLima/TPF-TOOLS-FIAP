# Métricas do agente — 2026-12-10 19:19

2 rodada(s) × 10 cenários, API do grupo + LLM reais (modelo `gemini-3-flash-preview`). Ações de escrita rejeitadas no HITL.

### Latência por nó (ms)

| node | n | mean_ms | p50_ms | p95_ms | max_ms |
|---|---|---|---|---|---|
| classify | 20 | 7743 | 5203 | 24270 | 24307 |
| call_order_api | 12 | 439 | 450 | 686 | 686 |
| retrieve_policy | 20 | 534 | 481 | 1238 | 1257 |
| respond | 20 | 3043 | 0 | 26121 | 26834 |
| call_shipment_api | 2 | 480 | 480 | 523 | 523 |
| call_refund_api | 2 | 502 | 502 | 546 | 546 |
| check_return | 8 | 248 | 241 | 365 | 365 |
| plan_action | 2 | 9023 | 9023 | 11497 | 11497 |
| approval | 2 | 0 | 0 | 0 | 0 |

### Chamadas LLM: tokens e latência

| call | n | models | in_tokens_mean | out_tokens_mean | total_tokens_sum | mean_ms | p50_ms | p95_ms |
|---|---|---|---|---|---|---|---|---|
| classify | 20 | gemini-3-flash-preview, gemini-3.5-flash | 499 | 26 | 15377 | 7743 | 5202 | 24269 |
| respond | 8 | gemini-3-flash-preview, gemini-3.5-flash | 558 | 66 | 9165 | 7607 | 3796 | 26833 |
| plan | 2 | gemini-3.5-flash | 651 | 79 | 2387 | 9022 | 9022 | 11496 |

### Cenários

| Cenário | Trace | Resposta (início) |
|---|---|---|
| pedido | classify → call_order_api → retrieve_policy → respond | Olá! O status do seu pedido ORD-2026-10012 consta como entregue (delivered). [POL-OPS-TRAC |
| rastreio | classify → call_shipment_api → retrieve_policy → respond | Olá! O pedido ORD-2026-10001 está em trânsito pela transportadora Quantum Logistics. O cód |
| politica | classify → retrieve_policy → respond | Olá! De acordo com nossas políticas, o item deve estar sem uso e em sua embalagem original |
| status_reembolso | classify → call_refund_api → retrieve_policy → respond | Olá! O reembolso REF-10007, referente ao pedido ORD-2026-10012 no valor de R$ 399,90, está |
| devolucao_nao_entregue | classify → call_order_api → check_return → retrieve_policy → respond | O pedido ORD-2026-10001 ainda não foi entregue, então a devolução não pode ser aberta. Dep |
| devolucao_ja_aberta | classify → call_order_api → check_return → retrieve_policy → respond | Já existe a devolução RET-90018 (protocolo QRET-2026-90018, status: requested) para o item |
| devolucao_fora_do_prazo | classify → call_order_api → check_return → retrieve_policy → respond | O item QTM-BED-01089 do pedido ORD-2026-10007 está fora do prazo de devolução: a entrega f |
| devolucao_cadeira | classify → call_order_api → check_return → retrieve_policy → respond | Já existe a devolução RET-90019 (protocolo QRET-2026-90019, status: requested) para o item |
| reembolso | classify → call_order_api → retrieve_policy → plan_action → approval → respond | A solicitação (create_refund) não foi aprovada pelo revisor e nenhuma operação foi executa |
| sem_evidencia | classify → retrieve_policy → respond | Não encontrei essa informação nas políticas da Quantum Commerce. Vou encaminhar sua pergun |
