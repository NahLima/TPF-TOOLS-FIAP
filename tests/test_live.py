"""Testes ao vivo (slide 47) contra a API do grupo e o LLM/embeddings reais.

    RUN_LIVE=1 pytest -m live -v          (Linux/macOS)
    $env:RUN_LIVE=1; pytest -m live -v    (PowerShell)
"""
import os
import uuid

import pytest
from langgraph.types import Command

import config
import graph
import nodes
from kb import index
from tools import actions, api

pytestmark = [pytest.mark.live,
              pytest.mark.skipif(os.getenv("RUN_LIVE") != "1", reason="defina RUN_LIVE=1")]

ORDER_ID = "ORD-2026-10012"          # R$ 399,90 (abaixo do limite de aprovação da API)
BIG_ORDER_ID = "ORD-2026-10001"      # R$ 7.899,80


@pytest.fixture(scope="module", autouse=True)
def kb_ready():
    if not index.get_store().get(limit=1)["ids"]:
        index.rebuild()


@pytest.fixture
def spy_tools(monkeypatch):
    calls = []
    real = nodes.run_tool

    def spy(tool, args):
        calls.append((tool, args))
        return real(tool, args)
    monkeypatch.setattr(nodes, "run_tool", spy)
    return calls


def cfg(tid):
    return {"configurable": {"thread_id": tid}, "recursion_limit": config.RECURSION_LIMIT}


def tid(prefix):
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


# ---------------------------------------------------------------- tools
def test_live_tool_get_order_200():
    order = api.get_order("10012")
    assert order["id"] == ORDER_ID and order["total"] > 0


def test_live_tool_get_order_404():
    with pytest.raises(api.APIError) as e:
        api.get_order("ORD-2026-99999")
    assert e.value.error_code == "not_found" and e.value.attempts == 1


def test_live_tool_timeout(monkeypatch):
    monkeypatch.setattr(config, "API_TIMEOUT", 2.0)
    api.set_client(None)                       # recria o client com timeout de 2 s
    try:
        with pytest.raises(api.APIError) as e:
            api.get_order(ORDER_ID, scenario="timeout")
        assert e.value.error_code == "timeout"
    finally:
        api.set_client(None)


# ---------------------------------------------------------------- caminhos do grafo
def test_live_1_consulta_de_pedido(spy_tools):
    t = tid("live1")
    out = graph.build_graph().invoke({"message": f"Onde está o pedido {ORDER_ID}?"}, cfg(t))
    print("\n[1]", out["answer"])
    assert out["intent"] == "order" and out["order"]["id"] == ORDER_ID
    assert "call_order_api" in out["trace"] and not spy_tools
    assert out["answer"].strip() and out["error"] is None


def test_live_2_politica_cita_fonte():
    t = tid("live2")
    out = graph.build_graph().invoke({"message": "Posso devolver item usado?"}, cfg(t))
    print("\n[2]", [(c["source"], c["score"]) for c in out["context"]], out["answer"])
    assert "POL-RETURN-001" in [c["source"] for c in out["context"]]
    assert "POL-RETURN-001" in out["answer"]


def test_live_3_falha_api_erro_estruturado():
    t = tid("live3")
    out = graph.build_graph().invoke(
        {"message": f"Onde está o pedido {ORDER_ID}?", "scenario": "server_error"}, cfg(t))
    print("\n[3]", out["error"], out["answer"])
    assert out["error"]["error_code"] == "server_error"
    assert out["error"]["attempts"] == config.API_RETRIES and out["order"] is None


def test_live_4_kb_sem_evidencia():
    t = tid("live4")
    out = graph.build_graph().invoke(
        {"message": "Qual é a previsão do tempo em Tóquio amanhã?"}, cfg(t))
    print("\n[4]", out.get("context"), out["answer"])
    assert out["context"] == [] and out["answer"] == nodes.HANDOFF


def test_live_5_6_reembolso_interrupt_e_aprovacao(spy_tools):
    app, t = graph.build_graph(), tid("live5")
    out = app.invoke({"message": f"Quero o reembolso do pedido {ORDER_ID}, veio com defeito."}, cfg(t))
    payload = out["__interrupt__"][0].value
    print("\n[5] interrupt:", payload)
    assert payload["risk"] == "high" and payload["action"]["tool"] == "create_refund"
    assert app.get_state(cfg(t)).next == ("approval",) and not spy_tools   # nada de POST

    out = app.invoke(Command(resume={"approved": True}), cfg(t))
    print("[6]", out["tool_result"], out["answer"])
    assert len(spy_tools) == 1 and out["tool_result"]["ok"] is True
    key = spy_tools[0][1]["idempotency_key"]
    # mesma idempotency key -> a API devolve o MESMO reembolso (não duplica)
    again = actions.create_refund(ORDER_ID, spy_tools[0][1]["amount"], key)
    assert again["refund_id"] == out["tool_result"]["refund_id"]


def test_live_6b_reembolso_acima_do_limite_registra_aprovacao(spy_tools):
    app, t = graph.build_graph(), tid("live6b")
    app.invoke({"message": f"Quero reembolso de R$ 600,00 do pedido {BIG_ORDER_ID}, chegou com defeito."}, cfg(t))
    out = app.invoke(Command(resume={"approved": True}), cfg(t))
    print("\n[6b]", out["tool_result"])
    assert out["tool_result"]["ok"] is True and out["tool_result"]["approval_id"]
    assert out["tool_result"]["amount"] == 600.0


def test_live_7_rejeicao_nao_chama_post(spy_tools):
    app, t = graph.build_graph(), tid("live7")
    app.invoke({"message": f"Quero o reembolso do pedido {ORDER_ID}."}, cfg(t))
    out = app.invoke(Command(resume={"approved": False}), cfg(t))
    print("\n[7]", out["answer"])
    assert not spy_tools and out["approved"] is False


# ================================================================ trabalho final (A, B)
REFUND_ID = "REF-10007"              # criado na demo de 01/12 pelo X-Lab-Group 4AIER-agent
MULTI_ORDER_ID = "ORD-2026-10005"    # entregue, 2 itens (Quantum Buds Pro + Cadeira)


def test_live_tool_get_refund_do_grupo():
    ref = api.get_refund(REFUND_ID)
    assert ref["refund_id"] == REFUND_ID and ref["order_id"] == ORDER_ID


def test_live_reembolso_isolado_por_grupo():
    """Causa da 'falha' da demo: o Swagger consulta como X-Lab-Group=anonymous -> 404."""
    import httpx
    r = httpx.get(f"{config.require('GROUP_API_URL').rstrip('/')}/api/v1/refunds/{REFUND_ID}",
                  headers={"X-Lab-Group": "anonymous"}, timeout=config.API_TIMEOUT)
    assert r.status_code == 404


def test_live_tool_shipment_e_elegibilidade():
    shp = api.get_order_shipment(BIG_ORDER_ID)
    assert shp["order_id"] == BIG_ORDER_ID and shp["tracking_code"]
    el = api.check_return_eligibility(BIG_ORDER_ID, "QTM-NBK-00123")
    assert el["eligible"] is False and el["reason"] == "order_not_delivered"
    el = api.check_return_eligibility(ORDER_ID, "QTM-ACC-00017")
    assert el["eligible"] is True and el["policy_id"] == "POL-RETURN-001"


def test_live_8_rastreio(spy_tools):
    out = graph.build_graph().invoke(
        {"message": f"Onde está a entrega do pedido {BIG_ORDER_ID}? Qual a transportadora?"}, cfg(tid("live8")))
    print("\n[8]", out["lookup"], [c["source"] for c in out["context"]], out["answer"])
    assert out["intent"] == "shipment" and out["lookup"]["ok"]
    assert "call_shipment_api" in out["trace"]
    assert [t for t, _ in spy_tools] == ["get_order_shipment"]        # só leitura


def test_live_9_status_de_reembolso():
    out = graph.build_graph().invoke(
        {"message": f"Qual o status do reembolso {REFUND_ID}?"}, cfg(tid("live9")))
    print("\n[9]", out["lookup"], [c["source"] for c in out["context"]], out["answer"])
    assert out["intent"] == "refund_status" and out["lookup"]["refund_id"] == REFUND_ID
    assert "POL-OPS-REFUND-001" in [c["source"] for c in out["context"]]   # opção B


def test_live_10_devolucao_nao_entregue_nao_pede_aprovacao(spy_tools):
    out = graph.build_graph().invoke(
        {"message": f"Quero devolver o notebook do pedido {BIG_ORDER_ID}"}, cfg(tid("live10b")))
    print("\n[10b]", out["eligibility"], out["answer"])
    assert "__interrupt__" not in out and out["eligibility"]["reason"] == "order_not_delivered"
    assert not [t for t, _ in spy_tools if t == "create_return"]


def test_live_10_devolucao_ja_aberta_nao_duplica(spy_tools):
    """Buds do 10005 já tem devolução aberta (seed RET-90001): nem pede aprovação."""
    out = graph.build_graph().invoke(
        {"message": f"Quero devolver o Quantum Buds Pro do pedido {MULTI_ORDER_ID}"}, cfg(tid("live10a")))
    print("\n[10a]", out["eligibility"].get("existing_return"), out["answer"])
    assert "__interrupt__" not in out and out["eligibility"]["reason"] == "return_already_open"
    assert not [t for t, _ in spy_tools if t == "create_return"]


def test_live_10_devolucao_aprovada(spy_tools):
    """Cadeira do 10005: 1ª execução abre a devolução após aprovação; as seguintes caem na
    guarda de duplicata (return_already_open) sem pedir aprovação."""
    app, t = graph.build_graph(), tid("live10")
    out = app.invoke({"message": f"Quero devolver a cadeira do pedido {MULTI_ORDER_ID}, "
                                 "não serviu."}, cfg(t))
    if "__interrupt__" not in out:
        print("\n[10] já aberta:", out["answer"])
        assert out["eligibility"]["reason"] == "return_already_open"
        return
    payload = out["__interrupt__"][0].value
    print("\n[10] interrupt:", payload["action"], payload["eligibility"])
    assert payload["action"]["tool"] == "create_return" and payload["risk"] == "high"
    assert payload["action"]["args"]["sku"] == "QTM-CHR-01042"
    assert payload["action"]["args"]["customer_id"] == "CUS-1001"
    out = app.invoke(Command(resume={"approved": True}), cfg(t))
    print("[10]", out["tool_result"], out["answer"])
    assert out["tool_result"]["ok"] and out["tool_result"]["protocol"]
    key = payload["action"]["args"]["idempotency_key"]                # mesma key -> mesma devolução
    again = actions.create_return("CUS-1001", MULTI_ORDER_ID, "QTM-CHR-01042", key)
    assert again["return_id"] == out["tool_result"]["return_id"]


def test_live_politica_cancelamento_nao_executa(spy_tools):
    out = graph.build_graph().invoke({"message": "Quero cancelar meu pedido, como faço?"},
                                     cfg(tid("live11")))
    print("\n[11]", [c["source"] for c in out["context"]], out["answer"])
    assert "POL-CANCEL-001" in out["answer"] or "POL-OPS-CANCEL-001" in out["answer"]
    assert not spy_tools
