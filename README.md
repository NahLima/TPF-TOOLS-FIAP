# Quantum Commerce Agent — Trabalho final de Tools (4AIER)

Agente em Python com **LangGraph**, estendido a partir do lab da Aula 06: State tipado, nós com LLM
(classify · plan · respond), Knowledge Base local (Chroma), Quantum Commerce API como tools,
checkpoint persistente e aprovação humana.

```
agent.py   graph.py   state.py   nodes.py   config.py   checkpoint.py   metrics.py
tools/api.py (consulta) · tools/actions.py (ação) · tools/registry.py (registro + especificação)
kb/index.py · kb/docs/POL-*.md (20 políticas do lab + 4 POL-OPS-* do trabalho final)
tests/test_tools.py · test_kb.py · test_graph.py · test_production.py · test_config.py (offline) · test_live.py (API + LLM reais)
docs/tools.md (especificação das tools) · docs/grafo.mmd (Mermaid) · docs/metricas.md (gerado pelo bench)
```

## O que mudou em relação ao lab

| Opção | Entrega | Onde |
|---|---|---|
| **A1** | `get_refund` vira tool registrada + intenção `refund_status` ("qual o status do reembolso REF-10007?") | `call_refund_api` |
| **A2** | Rastreio vira caminho próprio: intenção `shipment` + `get_order_shipment` com contrato Pydantic | `call_shipment_api` |
| **A3** | Não há endpoint de cancelamento no Swagger → **limitação registrada** (política + encaminhamento a humano). No lugar dele: **devolução** com `check_return_eligibility`, `list_customer_returns` (guarda contra duplicata) e `create_return` (write/high, com aprovação humana) | `check_return` → `plan_action` → `approval` |
| **B** | 4 políticas novas `POL-OPS-*` (rastreio, reembolso, devolução, cancelamento), com `origin:` apontando o endpoint do Swagger de onde cada fato saiu e `related:` para as políticas oficiais | `kb/docs/` |
| **C** | Checkpointer persistente (SQLite padrão, Postgres opcional): o resume sobrevive a reinício de processo · `serve` FastAPI testado de ponta a ponta · latência por nó e tokens por chamada LLM (`bench`) · LLM fora do ar (429/503) vira resposta controlada, não exceção · 2ª mensagem na mesma thread não herda o estado da 1ª | `checkpoint.py`, `metrics.py`, `agent.py` |

Grafo (10 nós; `python agent.py graph`):

```
classify ─┬─ order/refund/return ─→ call_order_api ─┬─ (return) → check_return ─┐
          ├─ shipment ────────────→ call_shipment_api ──────────────────────────┤
          ├─ refund_status ───────→ call_refund_api ────────────────────────────┤
          ├─ policy ─────────────────────────────────────────────────────────────┴→ retrieve_policy
          └─ ask (falta id / LLM fora) → respond
retrieve_policy ─┬─ answer → respond
                 └─ action (refund, ou return elegível) → plan_action ─┬─ high → approval ─┬─ execute → execute_tool → respond
                                                                       └─ low → execute_tool └─ reject → respond
```

## Setup

Na raiz do projeto (a pasta deste README), com Python 3.12:

```bash
python3 -m venv .venv
source .venv/bin/activate             # Windows: .\.venv\Scripts\Activate.ps1
pip install -r requirements-lock.txt  # versões exatas testadas (ou requirements.txt: faixas testadas)
cp .env.example .env                  # preencha GROUP_API_URL, GROUP_API_KEY e LLM_API_KEY
python -m kb.index --rebuild          # 24 políticas -> 28 chunks
```

No Windows, `run_tests.bat` faz o mesmo setup (em `.venv`) e roda as suítes offline e ao vivo.

Sem chave nem dado de cliente no repositório: `.env`, `.chroma/`, `.checkpoints.sqlite*` e
`__pycache__/` estão no `.gitignore`. Se faltar uma variável obrigatória, ou se um número do `.env`
for inválido ou estiver fora da faixa (`API_TIMEOUT` > 0, `API_RETRIES` 1–10, `KB_MIN_SCORE` 0–1,
`RECURSION_LIMIT` 8–100...), o agente para com `ConfigError` dizendo qual variável e a faixa aceita.

**Importante sobre `X-Lab-Group`:** a API isola reembolsos/devoluções por esse header (`GROUP_ID`,
hoje `4AIER-agent`). O Swagger consulta como `anonymous` por padrão, então um reembolso criado pelo
agente **não aparece no Swagger** se o header não for preenchido. Era essa a "falha em aberto" da demo
de 01/12: REF-10007 e REF-10009 existem, conferidos em 10/12 com `X-Lab-Group: 4AIER-agent`
(`test_live_reembolso_isolado_por_grupo`).

## Execução

```bash
python agent.py chat "Onde está o pedido ORD-2026-10012?"
python agent.py chat "Onde está a entrega do pedido 10001? Qual a transportadora?"     # A2
python agent.py chat "Qual o status do reembolso REF-10007?"                          # A1
python agent.py chat "Quero devolver a cadeira do pedido 10005, não serviu."         # A3 (pede aprovação)
python agent.py chat "Quero cancelar meu pedido, como faço?"                         # limitação: política + humano
python agent.py chat "Posso devolver item usado?"
python agent.py chat "Quero o reembolso do pedido ORD-2026-10012, veio com defeito."
python agent.py chat "Onde está o pedido 10012?" --scenario server_error             # falha simulada
python agent.py demo        # pedido, rastreio, política, reembolso aprovado, status do reembolso, devolução
python agent.py graph       # Mermaid do grafo
python agent.py tools       # especificação das tools (Markdown) -> docs/tools.md
python agent.py bench       # latência por nó + tokens por chamada LLM -> docs/metricas.md
python agent.py serve       # FastAPI: POST /chat · POST /approve/{thread_id} · GET /threads/{thread_id}
```

A saída mostra `answer`, `next` (próximo nó), `interrupt` (payload da revisão), `trace`, fontes,
`lookup` (consulta), `eligibility` (devolução) e `tool_result`. Logs em JSON no stderr, com
`thread_id` e `ms` por nó e `llm_call` com tokens por chamada.

## Resume (HITL) entre processos

```bash
python agent.py chat "Quero reembolso do pedido ORD-2026-10012" --thread g-01 --approve later
python agent.py status g-01          # outro processo: next=['approval'], payload pendente
python agent.py approve g-01 yes     # outro processo: executa uma vez
python agent.py approve g-01 yes     # recusado: nada pendente
```

`CHECKPOINT_URL` escolhe o checkpointer: `sqlite:///.checkpoints.sqlite` (padrão), `memory` (como no
lab) ou `postgresql://...` (instale `langgraph-checkpoint-postgres "psycopg[binary]"`). Em Python:
`run(msg, thread_id)` / `decide(thread_id, approved=True)` de `agent.py` (`decide` aplica a expiração;
`resume` é o acesso direto ao grafo).

### Uso real: acesso, expiração e limpeza

O checkpoint guarda a conversa inteira (pedido, cliente, ação pendente), então:

- **Autenticação:** com `AGENT_API_KEY` no `.env`, `/chat`, `/approve/{id}` e `/threads/{id}` exigem o
  header `X-API-Key` (401 sem ela); `/health` fica aberto. Sem chave, `serve` só sobe em bind local
  (`127.0.0.1`); `python agent.py serve --host 0.0.0.0` recusa iniciar.
- **Expiração:** aprovação pendente há mais de `APPROVAL_TTL_MINUTES` (padrão 24 h) não executa: o
  "sim" encerra a thread como rejeitada e responde 410 (CLI: mensagem de erro). Rejeitar continua
  permitido. `GET /threads/{id}` mostra `pending_since` e `approval_expired`.
- **Limpeza:** `python agent.py cleanup [--days N]` apaga as threads sem atividade há mais de
  `CHECKPOINT_RETENTION_DAYS` (padrão 30); agende no cron/Agendador de Tarefas.

## Decisões de projeto

- **Rotas determinísticas** (`route_intent`, `route_after_order`, `route_after_context`, `route_risk`):
  o LLM só produz saída estruturada (Pydantic); quem escolhe o caminho são as edges.
- **Guardas no classify:** `REF-`, SKU e valores em R$ são retirados do texto antes de procurar o
  número do pedido (senão `REF-10007` virava o pedido 10007); REF sem pedido → `refund_status`.
- **Risco:** tools de escrita têm risco mínimo `high` no registry; o LLM pode subir, nunca baixar.
- **Devolução sem LLM no plano:** só chega ao `plan_action` se a API disse `eligible=true` e não
  existe devolução não rejeitada do mesmo item; `customer_id` e `sku` vêm do pedido, nunca do LLM.
- **Guarda de duplicata fail-closed:** `list_customer_returns` é consultada no `check_return` **e de
  novo no `execute_tool`**, logo antes do `create_return` (a aprovação pode chegar horas depois, e
  outra thread usa outra idempotency key). Se a consulta falhar ou vier malformada, nada é criado.
  Pedido com vários itens: SKU citado → item único → nome do item na mensagem → senão pergunta qual.
- **Idempotência:** reembolso `sha256(thread|pedido|valor)`, devolução `sha256(thread|pedido|sku)`,
  enviadas em `Idempotency-Key` (mesma chave → mesmo registro, conferido ao vivo nos dois).
- **Reembolso > R$ 500:** a API exige `approval_id`; após o "sim" humano, `create_refund` registra a
  aprovação na API (`/approvals` + `/decision`) e envia o reembolso.
- **Falhas da API:** `request()` faz timeout, retry com backoff exponencial + jitter em 429/5xx/timeout
  e devolve `APIError` com `error_code`; respostas de erro são determinísticas (sem LLM).
- **Falhas do LLM:** 429/503 em classify/plan/respond viram `error_code=llm_unavailable` e uma resposta
  fixa; sem plano, nenhuma ação é executada.
- **KB sem evidência** (score < `KB_MIN_SCORE`): lista vazia e encaminhamento a um humano, sem LLM.
  `python -m kb.index "pergunta"` mostra o top-3 marcando `USADO`/`DESCARTADO` pelo mesmo corte.

## Testes

```bash
pytest -q                                  # offline: 86 testes (tools, KB, grafo, produção, config)
RUN_LIVE=1 pytest -m live -v -s            # ao vivo: API do grupo + Gemini (19 testes)
```

| # | Teste | Como provocar | Deve acontecer | pytest |
|---|---|---|---|---|
| 1 | Consulta de pedido | "Onde está o pedido 10012?" | API chamada; resposta usa só o resultado | `test_1`, `test_live_1` |
| 2 | Consulta à política | "Posso devolver item usado?" | KB recupera fonte e a resposta cita | `test_2`, `test_live_2` |
| 3 | Falha da API | `scenario=server_error` | retry termina em erro estruturado | `test_3`, `test_live_3` |
| 4 | KB sem evidência | pergunta fora da coleção | sem contexto; encaminha | `test_4`, `test_live_4` |
| 5 | Ação de alto risco | pedido de reembolso | interrupt antes do POST | `test_5`, `test_live_5_6` |
| 6 | Retomada aprovada | `Command(resume=True)` | executa uma vez, mesma idempotency key | `test_6`, `test_live_5_6`, `test_live_6b` |
| 7 | Retomada rejeitada | `Command(resume=False)` | responde sem executar | `test_7`, `test_live_7` |
| 8 | Rastreio (A2) | "Onde está a entrega do pedido 10001?" | só leitura, sem aprovação | `test_8*`, `test_live_8` |
| 9 | Status de reembolso (A1) | "Qual o status do reembolso REF-10007?" | `get_refund` + cita POL-OPS-REFUND-001 | `test_9*`, `test_live_9` |
| 10 | Devolução (A3) | elegível / não entregue / fora do prazo / já aberta / vários itens | só elegível pede aprovação; não duplica | `test_10*`, `test_live_10*` |
| 11 | Falta o id | "Onde está a entrega?" | pergunta o número sem chamar API nem KB | `test_11` |
| C | Produção | reinício de processo, FastAPI, LLM 429, 2º turno | resume persiste; `/approve` 2× → 409; resposta controlada | `test_production.py` |
| 10i–k | Guarda de duplicata | consulta falha / devolução aberta enquanto esperava aprovação | nenhum `create_return`; resposta explica | `test_10i`, `test_10j`, `test_10k` |
| C2 | Acesso e retenção | sem `X-API-Key`; aprovação expirada; thread antiga | 401; 410 sem executar; `cleanup` apaga | `test_production.py` |
| — | Config inválida | `API_RETRIES=0`, `KB_MIN_SCORE=1.5`, `API_TIMEOUT=8s` | `ConfigError` com nome e faixa | `test_config.py` |

## Limitações conhecidas

- **Cancelamento:** sem endpoint na API; o agente explica a política e encaminha a um humano.
- **Duplicata de devolução:** o Swagger prevê 409, mas a API aceitou o mesmo item duas vezes vindo de
  threads diferentes (RET-90017/RET-90018 em 10/12); a guarda é do agente (`list_customer_returns`,
  antes de propor e de novo antes de gravar), que vê também registros de outros grupos e do seed
  (`lab_group=system`). Ainda resta uma janela de segundos entre a consulta e o POST: só a API
  rejeitando duplicata (409) fecha esse caso por completo.
- **Cota do Gemini (free tier):** 20 requisições/dia por modelo. A suíte ao vivo + demo + bench
  passam disso — rode-os em dias diferentes ou use uma chave paga.
- **Políticas `POL-OPS-*`:** descrevem o comportamento da API e do agente, não regras comerciais novas;
  prazos e condições continuam nas políticas oficiais (`related:`).
