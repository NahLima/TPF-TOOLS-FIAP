"""Opção C (produção): checkpointer persistente, API FastAPI de ponta a ponta e métricas.

Offline: usa os fakes de conftest.py (sem API nem LLM reais).
"""
from types import SimpleNamespace

from langgraph.types import Command

import pytest
from fastapi.testclient import TestClient

import agent
import checkpoint
import config
import graph
import metrics
import nodes
from nodes import Classification
from tests.conftest import cfg, tools_called


# ----------------------------------------------------------------- checkpointer persistente
def test_resume_sobrevive_a_reinicio_do_processo(fakes, tmp_path):
    """Processo 1 para no interrupt; processo 2 (grafo e conexão novos) retoma do SQLite."""
    url = f"sqlite:///{tmp_path / 'cp.sqlite'}"
    app1 = graph.build_graph(checkpointer=checkpoint.get_checkpointer(url))
    out = app1.invoke({"message": "Quero reembolso do pedido 10012"}, cfg("persist"))
    assert out["__interrupt__"] and not tools_called(fakes)
    del app1                                                          # "reinicia" o processo

    app2 = graph.build_graph(checkpointer=checkpoint.get_checkpointer(url))
    assert agent.pending_interrupt("persist", app2)["action"]["tool"] == "create_refund"
    out = agent.resume("persist", True, app=app2)
    assert len(tools_called(fakes)) == 1 and "REF-77" in out["answer"]
    assert agent.pending_interrupt("persist", app2) is None


def test_inmemory_nao_sobrevive_a_reinicio(fakes):
    app1 = graph.build_graph(checkpointer=checkpoint.get_checkpointer("memory"))
    app1.invoke({"message": "Quero reembolso do pedido 10012"}, cfg("mem"))
    app2 = graph.build_graph(checkpointer=checkpoint.get_checkpointer("memory"))
    assert agent.pending_interrupt("mem", app2) is None               # o motivo da opção C


def test_checkpoint_url_invalida():
    with pytest.raises(config.ConfigError, match="CHECKPOINT_URL"):
        checkpoint.get_checkpointer("redis://x")


# ----------------------------------------------------------------- FastAPI (serve)
@pytest.fixture
def client(fakes, tmp_path):
    app = graph.build_graph(checkpointer=checkpoint.get_checkpointer(f"sqlite:///{tmp_path / 'api.sqlite'}"))
    return TestClient(agent.create_api(app))


def test_api_chat_consulta(client):
    r = client.post("/chat", json={"message": "Onde está a entrega do pedido 10001?", "thread_id": "a1"})
    assert r.status_code == 200
    body = r.json()
    assert body["intent"] == "shipment" and body["lookup"]["tracking_code"] == "QTM982734BR"
    assert body["interrupt"] is None and body["next"] == []


def test_api_fluxo_de_aprovacao_ponta_a_ponta(client, fakes):
    r = client.post("/chat", json={"message": "Quero devolver o mouse do pedido 10012", "thread_id": "a2"})
    body = r.json()
    assert body["interrupt"]["action"]["tool"] == "create_return" and body["next"] == ["approval"]
    assert client.get("/threads/a2").json()["interrupt"]["risk"] == "high"

    r = client.post("/approve/a2", json={"approved": True})
    assert r.status_code == 200 and "PRT-123" in r.json()["answer"]
    assert len(tools_called(fakes)) == 1

    r = client.post("/approve/a2", json={"approved": True})          # 2ª aprovação: nada pendente
    assert r.status_code == 409 and len(tools_called(fakes)) == 1


def test_api_rejeicao_e_thread_inexistente(client, fakes):
    client.post("/chat", json={"message": "Quero reembolso do pedido 10012", "thread_id": "a3"})
    r = client.post("/approve/a3", json={"approved": False})
    assert "não foi aprovada" in r.json()["answer"] and not tools_called(fakes)
    assert client.get("/threads/nao-existe").status_code == 404
    assert client.post("/approve/nao-existe", json={"approved": True}).status_code == 409


# ----------------------------------------------------------------- métricas
def test_metricas_por_no(fakes):
    metrics.reset()
    graph.build_graph().invoke({"message": "Onde está a entrega do pedido 10001?"}, cfg("m1"))
    rows = {r["node"]: r for r in metrics.node_table()}
    assert set(rows) == {"classify", "call_shipment_api", "retrieve_policy", "respond"}
    assert all(r["n"] == 1 and r["mean_ms"] >= 0 for r in rows.values())


def test_metricas_de_tokens_do_llm(monkeypatch):
    """_structured_call registra tokens do raw (include_raw=True) e devolve o parsed."""
    metrics.reset()
    raw = SimpleNamespace(usage_metadata={"input_tokens": 120, "output_tokens": 30, "total_tokens": 150},
                          response_metadata={"model_name": "gemini-x"})
    parsed = Classification(intent="policy")
    fake_chain = SimpleNamespace(invoke=lambda msgs: {"raw": raw, "parsed": parsed, "parsing_error": None})
    monkeypatch.setattr(nodes, "structured", lambda schema: fake_chain)
    assert nodes.llm_classify("oi") is parsed
    row = metrics.llm_table()[0]
    assert row["call"] == "classify" and row["models"] == "gemini-x"
    assert row["in_tokens_mean"] == 120 and row["total_tokens_sum"] == 150
    assert "### Latência por nó" in metrics.summary_markdown()


def test_saida_fora_do_schema_falha_alto(monkeypatch):
    fake_chain = SimpleNamespace(invoke=lambda m: {"raw": None, "parsed": None, "parsing_error": "x"})
    monkeypatch.setattr(nodes, "structured", lambda schema: fake_chain)
    with pytest.raises(ValueError, match="fora do schema"):
        nodes.llm_classify("oi")


# ----------------------------------------------------------------- LLM fora do ar (429/503)
def _boom(*a, **k):
    raise RuntimeError("Error code: 429 - quota")


def test_llm_fora_do_ar_no_classify_nao_derruba(fakes, monkeypatch):
    monkeypatch.setattr(nodes, "llm_classify", _boom)
    out = graph.build_graph().invoke({"message": "Quero reembolso do pedido 10012"}, cfg("llm1"))
    assert out["trace"] == ["classify", "respond"] and out["answer"] == nodes.LLM_DOWN
    assert out["error"]["error_code"] == "llm_unavailable" and not tools_called(fakes, writes_only=False)


def test_llm_fora_do_ar_no_plan_nao_executa_nada(fakes, monkeypatch):
    monkeypatch.setattr(nodes, "llm_plan", _boom)
    out = graph.build_graph().invoke({"message": "Quero reembolso do pedido 10012"}, cfg("llm2"))
    assert "__interrupt__" not in out and out["answer"] == nodes.LLM_DOWN
    assert not tools_called(fakes)


def test_llm_fora_do_ar_no_respond(fakes, monkeypatch):
    monkeypatch.setattr(nodes, "llm_respond", _boom)
    out = graph.build_graph().invoke({"message": "Onde está o pedido 10012?"}, cfg("llm3"))
    assert out["answer"] == nodes.LLM_DOWN and out["error"]["path"] == "respond"


def test_segundo_turno_na_mesma_thread_nao_herda_estado(fakes):
    app = graph.build_graph()
    app.invoke({"message": "Quero reembolso do pedido 10012"}, cfg("turnos"))
    first = app.invoke(Command(resume={"approved": True}), cfg("turnos"))
    assert "REF-77" in first["answer"]
    out = app.invoke({"message": "Onde está o pedido 10012?"}, cfg("turnos"))   # mesma thread
    assert out["tool_result"] is None and out["approved"] is None
    assert "REF-77" not in out["answer"] and "pedido=ORD-2026-10012" in out["answer"]


# ----------------------------------------------------------------- acesso, expiração e limpeza
@pytest.fixture
def secured(fakes, tmp_path):
    app = graph.build_graph(checkpointer=checkpoint.get_checkpointer(f"sqlite:///{tmp_path / 's.sqlite'}"))
    return TestClient(agent.create_api(app, api_key="s3cret"))


def test_api_exige_chave(secured, fakes):
    assert secured.get("/health").status_code == 200                       # health é aberto
    msg = {"message": "Quero reembolso do pedido 10012", "thread_id": "k1"}
    assert secured.post("/chat", json=msg).status_code == 401
    assert secured.post("/chat", json=msg, headers={"X-API-Key": "errada"}).status_code == 401
    assert secured.post("/chat", json=msg, headers={"X-API-Key": "s3cret"}).status_code == 200
    assert secured.get("/threads/k1").status_code == 401
    assert secured.post("/approve/k1", json={"approved": True}).status_code == 401
    assert not tools_called(fakes)                                         # nada aprovado sem chave
    r = secured.post("/approve/k1", json={"approved": True}, headers={"X-API-Key": "s3cret"})
    assert r.status_code == 200 and len(tools_called(fakes)) == 1


def test_serve_sem_chave_so_em_bind_local(monkeypatch):
    monkeypatch.setattr(config, "AGENT_API_KEY", "")
    with pytest.raises(config.ConfigError, match="AGENT_API_KEY"):
        agent.serve(host="0.0.0.0")


def test_aprovacao_expirada_nao_executa(client, fakes, monkeypatch):
    client.post("/chat", json={"message": "Quero devolver o mouse do pedido 10012", "thread_id": "x1"})
    assert client.get("/threads/x1").json()["pending_since"]
    monkeypatch.setattr(config, "APPROVAL_TTL_MINUTES", 0)
    assert client.get("/threads/x1").json()["approval_expired"] is True
    r = client.post("/approve/x1", json={"approved": True})
    assert r.status_code == 410 and "expirou" in r.json()["detail"]
    assert not tools_called(fakes)
    assert client.post("/approve/x1", json={"approved": True}).status_code == 409   # encerrada


def test_rejeitar_aprovacao_expirada_continua_permitido(client, fakes, monkeypatch):
    client.post("/chat", json={"message": "Quero reembolso do pedido 10012", "thread_id": "x2"})
    monkeypatch.setattr(config, "APPROVAL_TTL_MINUTES", 0)
    r = client.post("/approve/x2", json={"approved": False})
    assert r.status_code == 200 and not tools_called(fakes)


def test_cleanup_apaga_threads_antigas(fakes, tmp_path):
    from datetime import datetime, timedelta, timezone
    cp = checkpoint.get_checkpointer(f"sqlite:///{tmp_path / 'c.sqlite'}")
    app = graph.build_graph(checkpointer=cp)
    app.invoke({"message": "Quero reembolso do pedido 10012"}, cfg("velha"))
    now = datetime.now(timezone.utc)
    assert agent.cleanup(days=30, checkpointer=cp, now=now) == []
    assert agent.cleanup(days=30, checkpointer=cp, now=now + timedelta(days=31)) == ["velha"]
    assert agent.pending_interrupt("velha", app) is None
    assert not app.get_state(cfg("velha")).values
