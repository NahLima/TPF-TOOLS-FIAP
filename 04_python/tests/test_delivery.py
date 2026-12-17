"""get_delivery_status: contrato de entrada, cálculo do atraso e erros estruturados."""
from datetime import date

import pytest

from tools.delivery import calcular_atraso, get_delivery_status

HOJE = date(2026, 9, 13)


@pytest.mark.parametrize("status,prev,events,dias,confirmado", [
    ("in_transit", "2026-09-14", [], 0, False),                 # SHP-87421: ainda no prazo
    ("in_transit", "2026-09-13", [], 0, False),                 # vence hoje: sem atraso
    ("in_transit", "2026-09-10", [], 3, True),                  # passou da previsão
    ("delayed", "2026-09-09", [], 4, True),                     # SHP-90045
    ("delayed", "2026-09-20", [], 0, True),                     # status delayed basta
    ("lost", "2026-09-08", [], 5, True),                        # SHP-90051
    ("delivered", "2026-09-05",
     [{"status": "delivered", "timestamp": "2026-09-08T10:00:00Z"}], 3, True),   # entregue atrasado
    ("delivered", "2026-09-05",
     [{"status": "delivered", "timestamp": "2026-09-04T10:00:00Z"}], 0, False),  # entregue antes
])
def test_calculo_do_atraso_usa_data_do_dataset(status, prev, events, dias, confirmado):
    s = {"status": status, "estimated_delivery": prev, "events": events, "last_update": None}
    assert calcular_atraso(s, HOJE) == (dias, confirmado)


def test_entregue_mede_ate_a_entrega_e_nao_ate_hoje():
    s = {"status": "delivered", "estimated_delivery": "2026-09-01",
         "events": [{"status": "delivered", "timestamp": "2026-09-02T09:00:00Z"}]}
    assert calcular_atraso(s, date(2026, 12, 31)) == (1, True)


def test_contrato_de_retorno_ok(api):
    out = get_delivery_status(shipment_id="SHP-90045")
    assert out == {"ok": True, "shipment_id": "SHP-90045", "order_id": "ORD-2026-10023",
                   "status": "delayed", "localizacao_atual": "Hub de São Paulo",
                   "previsao_entrega": "2026-09-09", "atraso_dias": 4, "atraso_confirmado": True}


def test_por_order_id_usa_endpoint_do_pedido(api):
    out = get_delivery_status(order_id="ORD-2026-10001")
    assert out["shipment_id"] == "SHP-87421" and out["atraso_confirmado"] is False
    assert api.count("GET", r"/api/v1/orders/ORD-2026-10001/shipment") == 1


def test_todo_request_leva_x_lab_group_e_request_id(api):
    get_delivery_status(shipment_id="SHP-90045")
    headers = api.calls[0][2]["headers"]
    assert headers["x-lab-group"] == "grupo-teste" and headers["x-request-id"]


@pytest.mark.parametrize("kwargs", [
    {}, {"shipment_id": "90045"}, {"shipment_id": "SHP-"}, {"order_id": "10023"},
    {"order_id": "ORD-26-1"}, {"shipment_id": "SHP-1; DROP TABLE"},
])
def test_entrada_invalida_nao_chama_api(api, kwargs):
    out = get_delivery_status(**kwargs)
    assert out["ok"] is False and out["error_code"] == "invalid_input"
    assert out["retryable"] is False and api.calls == []


def test_not_found(api):
    out = get_delivery_status(shipment_id="SHP-00000")
    assert out["error_code"] == "not_found" and out["retryable"] is False
    assert api.count("GET", r".*/SHP-00000") == 1                 # 4xx não tem retry


def test_pedido_sem_envio(api):
    assert get_delivery_status(order_id="ORD-2026-10031")["error_code"] == "not_found"


def test_500_vira_upstream_unavailable_com_2_retries(api):
    out = get_delivery_status(shipment_id="SHP-90045", _simular="error")
    assert out["error_code"] == "upstream_unavailable" and out["retryable"] is True
    assert api.count("GET", r"/api/v1/lab/error") == 3            # 1 + 2 retries


def test_lento_vira_timeout_retryable(api):
    out = get_delivery_status(shipment_id="SHP-90045", _simular="slow")
    assert out["error_code"] == "timeout" and out["retryable"] is True
    assert api.count("GET", r"/api/v1/lab/slow") == 3
