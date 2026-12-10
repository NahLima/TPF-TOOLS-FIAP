"""Parte 2: cada tool passa no pytest antes do grafo (200, 404, 500, timeout, idempotência)."""
import json

import httpx
import pytest

import config
from tools import actions, api, registry

ORDER = {"id": "ORD-2026-10012", "customer_id": "CUS-1002", "status": "delivered",
         "created_at": "2026-09-01T14:30:00", "total": 399.9, "currency": "BRL",
         "items": [{"sku": "QTM-ACC-00017", "name": "Mouse Quantum Air", "quantity": 1,
                    "unit_price": 399.9}]}


@pytest.fixture
def mock_api(monkeypatch):
    """Instala um httpx.Client com MockTransport; devolve a lista de requests recebidos."""
    calls: list[httpx.Request] = []
    handlers = {}

    def transport(request: httpx.Request):
        calls.append(request)
        return handlers["fn"](request)

    def install(fn):
        handlers["fn"] = fn
        api.set_client(httpx.Client(base_url="https://api.test",
                                    transport=httpx.MockTransport(transport),
                                    headers={"X-Lab-Group": config.GROUP_ID}))
        return calls

    monkeypatch.setattr(api, "_backoff", lambda attempt: 0)
    yield install
    api.set_client(None)


def test_get_order_200(mock_api):
    calls = mock_api(lambda r: httpx.Response(200, json=ORDER))
    order = api.get_order("10012")                     # normaliza o id
    assert order["id"] == "ORD-2026-10012" and order["total"] == 399.9
    assert calls[0].url.path == "/api/v1/orders/ORD-2026-10012"
    assert calls[0].method == "GET"


def test_get_order_404_sem_retry(mock_api):
    calls = mock_api(lambda r: httpx.Response(404, json={"detail": "Order not found"}))
    with pytest.raises(api.APIError) as e:
        api.get_order("ORD-2026-99999")
    assert e.value.error_code == "not_found" and e.value.status == 404
    assert len(calls) == 1                              # 4xx não faz retry


def test_get_order_500_retry_e_erro_estruturado(mock_api):
    calls = mock_api(lambda r: httpx.Response(500, json={"detail": "boom"}))
    with pytest.raises(api.APIError) as e:
        api.get_order("ORD-2026-10012")
    assert len(calls) == config.API_RETRIES
    assert e.value.to_dict() == {"error_code": "server_error", "message": "boom", "status": 500,
                                 "attempts": config.API_RETRIES,
                                 "path": "/api/v1/orders/ORD-2026-10012"}


def test_get_order_500_depois_200(mock_api):
    seq = iter([httpx.Response(503), httpx.Response(200, json=ORDER)])
    calls = mock_api(lambda r: next(seq))
    assert api.get_order("ORD-2026-10012")["id"] == "ORD-2026-10012"
    assert len(calls) == 2


def test_get_order_timeout(mock_api):
    def boom(request):
        raise httpx.ReadTimeout("slow", request=request)
    calls = mock_api(boom)
    with pytest.raises(api.APIError) as e:
        api.get_order("ORD-2026-10012")
    assert e.value.error_code == "timeout" and len(calls) == config.API_RETRIES


def test_contrato_invalido(mock_api):
    mock_api(lambda r: httpx.Response(200, json={"id": "x"}))
    with pytest.raises(api.APIError) as e:
        api.get_order("ORD-2026-10012")
    assert e.value.error_code == "contract_error"


def test_create_refund_envia_idempotency_key(mock_api):
    calls = mock_api(lambda r: httpx.Response(201, json={"refund_id": "REF-1", "status": "requested",
                                                         "amount": 100.0}))
    key = actions.make_idempotency_key("t1", "ORD-2026-10012", 100)
    out = actions.create_refund("ORD-2026-10012", 100, key)
    assert out["refund_id"] == "REF-1" and out["idempotency_key"] == key
    assert len(calls) == 1 and calls[0].url.path == "/api/v1/refunds"
    assert calls[0].headers["Idempotency-Key"] == key
    assert json.loads(calls[0].content)["order_id"] == "ORD-2026-10012"


def test_create_refund_acima_do_limite_registra_aprovacao(mock_api):
    def handler(r: httpx.Request):
        if r.url.path == "/api/v1/approvals":
            return httpx.Response(201, json={"approval_id": "APR-9", "status": "pending"})
        if r.url.path.endswith("/decision"):
            return httpx.Response(200, json={"approval_id": "APR-9", "status": "approved"})
        return httpx.Response(201, json={"refund_id": "REF-2", "status": "requested", "amount": 900.0})
    calls = mock_api(handler)
    out = actions.create_refund("ORD-2026-10001", 900, "k-900")
    assert [c.url.path for c in calls] == ["/api/v1/approvals", "/api/v1/approvals/APR-9/decision",
                                           "/api/v1/refunds"]
    assert json.loads(calls[-1].content)["approval_id"] == "APR-9" and out["approval_id"] == "APR-9"


def test_idempotency_key_deterministica():
    k1 = actions.make_idempotency_key("t1", "10012", 399.9)
    assert k1 == actions.make_idempotency_key("t1", "ORD-2026-10012", 399.90)
    assert k1 != actions.make_idempotency_key("t2", "ORD-2026-10012", 399.9)


def test_registry_risco_minimo():
    assert registry.effective_risk("create_refund", "low") == "high"   # LLM não baixa o risco
    assert registry.effective_risk("create_return", "low") == "high"
    assert registry.effective_risk("get_order_shipment", "low") == "low"
    assert registry.TOOLS["create_refund"].kind == "write"
    for name, spec in registry.TOOLS.items():                         # escrita => risco high
        assert spec.min_risk == ("high" if spec.kind == "write" else "low"), name
        assert spec.endpoint and spec.inputs and spec.output and spec.used_by, name


def test_registry_run_despacha_pelo_nome(mock_api):
    calls = mock_api(lambda r: httpx.Response(200, json=SHIPMENT))
    assert registry.run("get_order_shipment", {"order_id": "10001"})["carrier"] == "Quantum Logistics"
    assert calls[0].url.path == "/api/v1/orders/ORD-2026-10001/shipment"


def test_spec_markdown_tem_todas_as_tools():
    md = registry.spec_markdown()
    for name in registry.TOOLS:
        assert f"## `{name}`" in md


# ----------------------------------------------------------------- tools novas (trabalho final)
SHIPMENT = {"order_id": "ORD-2026-10001", "shipment_id": "SHP-87421", "carrier": "Quantum Logistics",
            "status": "in_transit", "tracking_code": "QTM982734BR", "estimated_delivery": "2026-09-14",
            "last_update": "2026-09-12T22:15:00",
            "events": [{"timestamp": "2026-09-02T13:42:00Z", "location": "Centro de distribuição",
                        "status": "order_placed", "description": "Pedido recebido e confirmado"}]}
REFUND = {"refund_id": "REF-10007", "order_id": "ORD-2026-10012", "amount": 399.9,
          "reason": "Produto entregue com defeito", "approval_id": None, "status": "processing",
          "lab_group": "4AIER-agent", "created_at": "2026-12-01T20:09:45.423000"}


def test_get_order_shipment_200_contrato(mock_api):
    calls = mock_api(lambda r: httpx.Response(200, json=SHIPMENT))
    out = api.get_order_shipment("pedido 10001")
    assert out["tracking_code"] == "QTM982734BR" and out["events"][0]["status"] == "order_placed"
    assert calls[0].method == "GET"


def test_get_order_shipment_contrato_invalido(mock_api):
    mock_api(lambda r: httpx.Response(200, json={"order_id": "x"}))
    with pytest.raises(api.APIError) as e:
        api.get_order_shipment("10001")
    assert e.value.error_code == "contract_error"


def test_get_refund_200_normaliza_id(mock_api):
    calls = mock_api(lambda r: httpx.Response(200, json=REFUND))
    out = api.get_refund("ref 10007")
    assert calls[0].url.path == "/api/v1/refunds/REF-10007"
    assert out["status"] == "processing" and out["order_id"] == "ORD-2026-10012"


def test_get_refund_404_sem_retry(mock_api):
    calls = mock_api(lambda r: httpx.Response(404, json={"detail": "Refund not found"}))
    with pytest.raises(api.APIError) as e:
        api.get_refund("REF-1")
    assert e.value.error_code == "not_found" and len(calls) == 1


def test_check_return_eligibility(mock_api):
    calls = mock_api(lambda r: httpx.Response(200, json={
        "eligible": True, "reason": "within_return_window", "days_since_delivery": 8,
        "return_window_days": 30, "policy_id": "POL-RETURN-001"}))
    out = api.check_return_eligibility("10012", "qtm-acc-00017")
    assert out["eligible"] is True and out["sku"] == "QTM-ACC-00017"
    assert calls[0].method == "POST" and calls[0].url.path == "/api/v1/returns/check-eligibility"
    assert json.loads(calls[0].content) == {"order_id": "ORD-2026-10012", "sku": "QTM-ACC-00017"}
    assert "Idempotency-Key" not in calls[0].headers                  # consulta: não grava


def test_create_return_envia_customer_e_idempotency_key(mock_api):
    calls = mock_api(lambda r: httpx.Response(201, json={"return_id": "RET-1", "status": "requested",
                                                         "protocol": "PRT-1"}))
    key = actions.make_return_key("t1", "10012", "QTM-ACC-00017")
    out = actions.create_return("CUS-1002", "10012", "qtm-acc-00017", key, reason="não serviu")
    assert out["return_id"] == "RET-1" and out["protocol"] == "PRT-1"
    assert calls[0].url.path == "/api/v1/returns" and calls[0].headers["Idempotency-Key"] == key
    assert json.loads(calls[0].content) == {"customer_id": "CUS-1002", "order_id": "ORD-2026-10012",
                                            "sku": "QTM-ACC-00017", "reason": "não serviu"}


def test_create_return_409_conflito_sem_retry(mock_api):
    calls = mock_api(lambda r: httpx.Response(409, json={"detail": "Return already exists"}))
    with pytest.raises(api.APIError) as e:
        actions.create_return("CUS-1002", "10012", "QTM-ACC-00017", "k")
    assert e.value.error_code == "conflict" and len(calls) == 1


def test_return_key_deterministica():
    k = actions.make_return_key("t1", "10012", "qtm-acc-00017")
    assert k == actions.make_return_key("t1", "ORD-2026-10012", "QTM-ACC-00017")
    assert k != actions.make_return_key("t1", "ORD-2026-10012", "QTM-AUD-01023")


def test_config_falha_com_mensagem_clara(monkeypatch):
    monkeypatch.delenv("GROUP_API_KEY", raising=False)
    with pytest.raises(config.ConfigError, match="GROUP_API_KEY"):
        config.require("GROUP_API_KEY")
    with pytest.raises(config.ConfigError, match="GROUP_API_KEY"):
        config.check_all()


def test_list_customer_returns(mock_api):
    calls = mock_api(lambda r: httpx.Response(200, json=[
        {"return_id": "RET-90009", "protocol": "QRET-2026-90009", "customer_id": "CUS-1002",
         "order_id": "ORD-2026-10012", "sku": "QTM-ACC-00017", "reason": "x", "status": "refunded",
         "lab_group": "system", "created_at": "2026-09-03T14:00:00"}]))
    out = api.list_customer_returns("CUS-1002")
    assert calls[0].url.path == "/api/v1/customers/CUS-1002/returns"
    assert out["returns"][0]["status"] == "refunded"
