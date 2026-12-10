"""Testes do grafo (slide 47) com LLM, KB e API substituídos por fakes determinísticos.

Rodam offline (fakes em conftest.py). A versão contra API/LLM reais está em test_live.py.
Testes 1–7: caminhos do lab. Testes 8+: caminhos novos do trabalho final (A1, A2, A3).
"""
import httpx
import pytest
from langgraph.types import Command

import graph
import nodes
from nodes import Classification
from tests.conftest import cfg, tools_called
from tools import api
from tools.actions import make_idempotency_key, make_return_key


# 1 ─ Consulta de pedido
def test_1_consulta_de_pedido(fakes):
    app = graph.build_graph()
    out = app.invoke({"message": "Onde está o pedido 10012?"}, cfg("t1"))
    assert ("get_order", "ORD-2026-10012") in fakes.calls
    assert out["trace"] == ["classify", "call_order_api", "retrieve_policy", "respond"]
    assert "pedido=ORD-2026-10012 status=delivered" in out["answer"]
    assert not tools_called(fakes, writes_only=False)


# 2 ─ Consulta à política
def test_2_consulta_politica_cita_fonte(fakes):
    out = graph.build_graph().invoke({"message": "Posso devolver item usado?"}, cfg("t2"))
    assert out["trace"] == ["classify", "retrieve_policy", "respond"]
    assert out["context"][0]["source"] == "POL-RETURN-001"
    assert "[POL-RETURN-001]" in out["answer"]


# 3 ─ Falha da API: retry termina em erro estruturado (usa a tool real + MockTransport)
def test_3_falha_api_erro_estruturado(fakes, monkeypatch):
    calls = []
    monkeypatch.setattr(nodes, "get_order", api.get_order)          # tool real
    monkeypatch.setattr(api, "_backoff", lambda a: 0)
    api.set_client(httpx.Client(base_url="https://api.test", transport=httpx.MockTransport(
        lambda r: calls.append(r) or httpx.Response(500, json={"detail": "Simulated internal server error"}))))
    try:
        out = graph.build_graph().invoke(
            {"message": "Onde está o pedido 10012?", "scenario": "server_error"}, cfg("t3"))
    finally:
        api.set_client(None)
    assert len(calls) == 3 and calls[0].url.path == "/api/v1/lab/error"
    assert out["error"]["error_code"] == "server_error" and out["error"]["attempts"] == 3
    assert out["order"] is None and "server_error" in out["answer"]
    assert ("llm_respond", "Onde está o pedido 10012?") not in fakes.calls   # não inventa


# 4 ─ KB sem evidência: encaminha, não inventa
def test_4_kb_sem_evidencia_encaminha(fakes):
    out = graph.build_graph().invoke({"message": "Vocês vendem ingressos para shows?"}, cfg("t4"))
    assert out["context"] == []
    assert out["answer"] == nodes.HANDOFF
    assert not any(c[0] == "llm_respond" for c in fakes.calls)


# 5 ─ Ação de alto risco: interrupt antes do POST
def test_5_reembolso_interrompe_antes_do_post(fakes):
    app = graph.build_graph()
    out = app.invoke({"message": "Quero reembolso do pedido 10012"}, cfg("t5"))
    payload = out["__interrupt__"][0].value
    assert payload["risk"] == "high"                                  # guarda subiu o risco
    assert payload["action"]["tool"] == "create_refund"
    assert payload["action"]["args"]["amount"] == 399.9
    assert payload["order"]["id"] == "ORD-2026-10012"
    assert app.get_state(cfg("t5")).next == ("approval",)
    assert not tools_called(fakes)                                    # nenhum POST ainda


# 6 ─ Retomada aprovada: executa uma vez com a mesma idempotency key
def test_6_retomada_aprovada_executa_uma_vez(fakes):
    app = graph.build_graph()
    app.invoke({"message": "Quero reembolso do pedido 10012"}, cfg("t6"))
    out = app.invoke(Command(resume={"approved": True}), cfg("t6"))
    calls = tools_called(fakes)
    assert len(calls) == 1
    expected = make_idempotency_key("t6", "ORD-2026-10012", 399.9)
    assert calls[0][2]["idempotency_key"] == expected
    assert out["tool_result"]["refund_id"] == "REF-77" and "REF-77" in out["answer"]
    assert app.get_state(cfg("t6")).next == ()


# 7 ─ Retomada rejeitada: responde sem executar
def test_7_retomada_rejeitada_nao_executa(fakes):
    app = graph.build_graph()
    app.invoke({"message": "Quero reembolso do pedido 10012"}, cfg("t7"))
    out = app.invoke(Command(resume={"approved": False}), cfg("t7"))
    assert not tools_called(fakes)
    assert out["approved"] is False and "não foi aprovada" in out["answer"]
    assert out["trace"][-2:] == ["approval", "respond"]


# ======================================================================= trabalho final
# 8 ─ A2: rastreio é caminho próprio (tool de leitura, sem aprovação)
def test_8_rastreio_consulta_envio(fakes):
    out = graph.build_graph().invoke({"message": "Onde está a entrega do pedido 10001?"}, cfg("t8"))
    assert out["intent"] == "shipment"
    assert out["trace"] == ["classify", "call_shipment_api", "retrieve_policy", "respond"]
    assert out["lookup"]["tool"] == "get_order_shipment" and out["lookup"]["carrier"]
    assert "lookup=in_transit" in out["answer"]                        # resposta usa a consulta
    assert not tools_called(fakes)                                    # nenhuma escrita


def test_8b_rastreio_pedido_inexistente(fakes):
    out = graph.build_graph().invoke({"message": "Onde está a entrega do pedido 99999?"}, cfg("t8b"))
    assert out["error"]["tool"] == "get_order_shipment"
    assert "Não encontrei o envio do pedido ORD-2026-99999" in out["answer"]
    assert not any(c[0] == "llm_respond" for c in fakes.calls)


# 9 ─ A1: status de reembolso pela tool get_refund
def test_9_status_de_reembolso(fakes):
    out = graph.build_graph().invoke({"message": "Qual o status do reembolso REF-77?"}, cfg("t9"))
    assert out["intent"] == "refund_status" and out["entities"]["refund_id"] == "REF-77"
    assert out["trace"] == ["classify", "call_refund_api", "retrieve_policy", "respond"]
    assert out["lookup"]["status"] == "processing" and "lookup=processing" in out["answer"]
    assert ("get_order", "ORD-2026-10077") not in fakes.calls         # REF não vira pedido


def test_9b_reembolso_inexistente(fakes):
    out = graph.build_graph().invoke({"message": "Qual o status do reembolso REF-999?"}, cfg("t9b"))
    assert "Não encontrei o reembolso REF-999" in out["answer"]


def test_9c_guarda_ref_sem_pedido_vira_status(fakes, monkeypatch):
    # o LLM classificou como 'refund', mas só há um REF- no texto: é consulta de status
    monkeypatch.setattr(nodes, "llm_classify", lambda m: Classification(intent="refund"))
    out = nodes.classify({"message": "E o meu reembolso REF-10007?"})
    assert out["intent"] == "refund_status"
    assert out["entities"]["refund_id"] == "REF-10007" and out["entities"]["order_id"] is None


# 10 ─ A3: devolução elegível -> interrupt -> aprovação -> abre uma vez
def test_10_devolucao_elegivel_pede_aprovacao_e_executa(fakes):
    app = graph.build_graph()
    out = app.invoke({"message": "Quero devolver o mouse do pedido 10012"}, cfg("t10"))
    payload = out["__interrupt__"][0].value
    assert out["trace"] == ["classify", "call_order_api", "check_return", "retrieve_policy",
                            "plan_action"]                          # parado no approval
    assert payload["risk"] == "high" and payload["action"]["tool"] == "create_return"
    args = payload["action"]["args"]
    assert args["customer_id"] == "CUS-1002" and args["sku"] == "QTM-ACC-00017"   # vem da API
    assert payload["eligibility"]["eligible"] is True
    assert not tools_called(fakes)

    out = app.invoke(Command(resume={"approved": True}), cfg("t10"))
    calls = tools_called(fakes)
    assert len(calls) == 1 and calls[0][1] == "create_return"
    assert calls[0][2]["idempotency_key"] == make_return_key("t10", "ORD-2026-10012", "QTM-ACC-00017")
    assert "RET-5" in out["answer"] and "PRT-123" in out["answer"]


def test_10b_devolucao_pedido_nao_entregue_nao_pede_aprovacao(fakes):
    out = graph.build_graph().invoke({"message": "Quero devolver o notebook do pedido 10001"},
                                     cfg("t10b"))
    assert "__interrupt__" not in out and out["eligibility"]["reason"] == "order_not_delivered"
    assert "ainda não foi entregue" in out["answer"] and "30 dias" in out["answer"]
    assert not tools_called(fakes)


def test_10c_devolucao_varios_itens_pergunta_qual(fakes):
    out = graph.build_graph().invoke({"message": "Quero devolver um item do pedido 10005"},
                                     cfg("t10c"))
    assert out["eligibility"]["reason"] == "sku_required"
    assert "Quantum Buds Pro (QTM-AUD-01023)" in out["answer"]
    assert not tools_called(fakes, writes_only=False)                 # nem checou na API


def test_10d_devolucao_item_pelo_nome(fakes):
    app = graph.build_graph()
    out = app.invoke({"message": "Quero devolver a cadeira do pedido 10005"}, cfg("t10d"))
    assert out["__interrupt__"][0].value["action"]["args"]["sku"] == "QTM-CHR-01042"


def test_10e_devolucao_duplicada_conflito(fakes):
    fakes.return_conflict = True
    app = graph.build_graph()
    app.invoke({"message": "Quero devolver o mouse do pedido 10012"}, cfg("t10e"))
    out = app.invoke(Command(resume={"approved": True}), cfg("t10e"))
    assert out["tool_result"]["error_code"] == "conflict"
    assert "Já existe uma devolução" in out["answer"]


# 11 ─ falta o id: pergunta direto, sem API nem KB
def test_11_sem_id_pergunta_sem_chamar_nada(fakes):
    out = graph.build_graph().invoke({"message": "Onde está a entrega?"}, cfg("t11"))
    assert out["trace"] == ["classify", "respond"]
    assert "número do pedido" in out["answer"]
    out = graph.build_graph().invoke({"message": "Qual o status do reembolso?"}, cfg("t11b"))
    assert "número do reembolso" in out["answer"]
    assert not [c for c in fakes.calls if c[0] in ("get_order", "search_policy", "run_tool")]


# Extras: thread diferente = outra execução; rotas; desenho do grafo
def test_thread_diferente_nao_retoma(fakes):
    app = graph.build_graph()
    app.invoke({"message": "Quero reembolso do pedido 10012"}, cfg("ta"))
    assert app.get_state(cfg("tb")).next == ()
    assert app.get_state(cfg("ta")).next == ("approval",)


def test_pedido_inexistente(fakes):
    out = graph.build_graph().invoke({"message": "Onde está o pedido 99999?"}, cfg("t8"))
    assert out["error"]["error_code"] == "not_found" and "not_found" in out["answer"]


def test_reembolso_sem_numero_pede_pedido(fakes):
    out = graph.build_graph().invoke({"message": "Quero reembolso"}, cfg("t9"))
    assert "número do pedido" in out["answer"] and not tools_called(fakes)


def test_rotas_deterministicas():
    assert graph.route_intent({"intent": "refund", "entities": {"order_id": "X"}}) == "refund"
    assert graph.route_intent({"intent": "order", "entities": {}}) == "ask"
    assert graph.route_intent({"intent": "shipment", "entities": {"order_id": "X"}}) == "shipment"
    assert graph.route_intent({"intent": "refund_status", "entities": {"refund_id": "R"}}) == "refund_status"
    assert graph.route_intent({"intent": "policy", "entities": {}}) == "policy"
    assert graph.route_after_order({"intent": "return", "order": {"id": "X"}}) == "check"
    assert graph.route_after_order({"intent": "refund", "order": {"id": "X"}}) == "context"
    assert graph.route_after_context({"intent": "refund", "order": {"id": "X"}}) == "action"
    assert graph.route_after_context({"intent": "refund", "error": {"x": 1}}) == "answer"
    assert graph.route_after_context({"intent": "return", "eligibility": {"eligible": True}}) == "action"
    assert graph.route_after_context({"intent": "return", "eligibility": {"eligible": False}}) == "answer"
    assert graph.route_risk({"risk": "high"}) == "high" and graph.route_risk({}) == "low"


def test_pick_sku():
    items = [{"sku": "A-1", "name": "Quantum Buds Pro"}, {"sku": "B-2", "name": "Cadeira Quantum Ergo"}]
    assert nodes.pick_sku("X-9", "qualquer", items) == "X-9"           # SKU citado vence
    assert nodes.pick_sku(None, "x", items[:1]) == "A-1"               # 1 item só
    assert nodes.pick_sku(None, "quero devolver os buds", items) == "A-1"
    assert nodes.pick_sku(None, "quero devolver um item quantum", items) is None  # ambíguo


def test_sem_hitl_nao_executa_acao_de_risco(fakes):
    app = graph.build_graph(with_hitl=False)
    out = app.invoke({"message": "Quero reembolso do pedido 10012"}, cfg("t10"))
    assert "__interrupt__" not in out and not tools_called(fakes)


def test_mermaid():
    mermaid = graph.build_graph().get_graph().draw_mermaid()
    for n in nodes.NODES:
        assert n in mermaid


def test_10f_devolucao_ja_aberta_nao_duplica(fakes):
    fakes.existing_returns = [{"return_id": "RET-1", "protocol": "QRET-1", "order_id": "ORD-2026-10012",
                               "sku": "QTM-ACC-00017", "status": "refunded"}]
    out = graph.build_graph().invoke({"message": "Quero devolver o mouse do pedido 10012"}, cfg("t10f"))
    assert "__interrupt__" not in out and out["eligibility"]["reason"] == "return_already_open"
    assert "RET-1" in out["answer"] and "QRET-1" in out["answer"]
    assert not tools_called(fakes)


def test_10g_devolucao_rejeitada_libera_nova(fakes):
    fakes.existing_returns = [{"return_id": "RET-2", "protocol": "QRET-2", "order_id": "ORD-2026-10012",
                               "sku": "QTM-ACC-00017", "status": "rejected"}]
    out = graph.build_graph().invoke({"message": "Quero devolver o mouse do pedido 10012"}, cfg("t10g"))
    assert out["__interrupt__"][0].value["action"]["tool"] == "create_return"


def test_10h_devolucao_fora_do_prazo(fakes):
    out = graph.build_graph().invoke({"message": "Quero devolver a cama do pedido 10007"}, cfg("t10h"))
    assert "__interrupt__" not in out and "fora do prazo" in out["answer"]
    assert not tools_called(fakes)


# Guarda de duplicidade é fail-closed: sem confirmar que não existe devolução, não cria
OPEN_RETURN = {"return_id": "RET-9", "protocol": "QRET-9", "order_id": "ORD-2026-10012",
               "sku": "QTM-ACC-00017", "status": "requested"}


def test_10i_falha_na_guarda_antes_da_aprovacao_nao_propoe(fakes):
    fakes.returns_error = api.APIError("server_error", "boom", 503, 3, "/customers/CUS-1002/returns")
    out = graph.build_graph().invoke({"message": "Quero devolver o mouse do pedido 10012"}, cfg("t10i"))
    assert "__interrupt__" not in out and out["error"]["tool"] == "list_customer_returns"
    assert "devoluções do cliente" in out["answer"] and not tools_called(fakes)


def test_10j_devolucao_aberta_durante_a_espera_da_aprovacao(fakes):
    """Outra thread abriu a mesma devolução enquanto esta esperava o revisor."""
    app = graph.build_graph()
    app.invoke({"message": "Quero devolver o mouse do pedido 10012"}, cfg("t10j"))
    fakes.existing_returns = [OPEN_RETURN]
    out = app.invoke(Command(resume={"approved": True}), cfg("t10j"))
    assert not tools_called(fakes)
    assert out["tool_result"]["error_code"] == "return_already_open"
    assert "RET-9" in out["answer"] and "nenhuma nova foi criada" in out["answer"]


@pytest.mark.parametrize("error", [
    api.APIError("timeout", "Timeout", None, 3, "/customers/CUS-1002/returns"),
    KeyError("returns"),                                   # resposta malformada
])
def test_10k_falha_na_guarda_na_execucao_bloqueia_criacao(fakes, error):
    app = graph.build_graph()
    app.invoke({"message": "Quero devolver o mouse do pedido 10012"}, cfg("t10k"))
    fakes.returns_error = error
    out = app.invoke(Command(resume={"approved": True}), cfg("t10k"))
    assert not tools_called(fakes)
    assert out["tool_result"]["blocked_by"] == "duplicate_check" and not out["tool_result"]["ok"]
    assert "nenhuma devolução foi criada" in out["answer"]
