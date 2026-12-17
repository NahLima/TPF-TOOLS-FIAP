"""create_discount_coupon: validação, policy matrix, aprovação humana, idempotência."""
import math
import uuid

import pytest

from tools import store
from tools.coupon import create_discount_coupon, idempotency_key

ATRASADO = "ORD-2026-10023"     # SHP-90045, delayed, 4 dias
SEM_ATRASO = "ORD-2026-10001"   # SHP-87421, in_transit, previsão 2026-09-14
SEM_ENVIO = "ORD-2026-10031"


# ----------------------------------------------------------------- validação de entrada
@pytest.mark.parametrize("order_id,pct,motivo", [
    ("10023", 5, "atraso"), ("", 5, "atraso"), (None, 5, "atraso"),
    (ATRASADO, 0, "atraso"), (ATRASADO, -5, "atraso"), (ATRASADO, 100.01, "atraso"),
    (ATRASADO, True, "atraso"), (ATRASADO, math.nan, "atraso"), (ATRASADO, "8", "atraso"),
    (ATRASADO, 5, "ab"), (ATRASADO, 5, "   "), (ATRASADO, 5, "x" * 301),
])
def test_entrada_invalida(api, order_id, pct, motivo):
    out = create_discount_coupon(order_id, pct, motivo)
    assert out["ok"] is False and out["error_code"] == "invalid_input"
    assert out["coupon_code"] is None and api.calls == []


def test_pedido_inexistente_na_api(api):
    out = create_discount_coupon("ORD-2026-99999", 5, "atraso")
    assert out["error_code"] == "invalid_input" and "não existe" in out["message"]


# ----------------------------------------------------------------- faixas da policy
def test_ate_10_emite_sozinho_risco_baixo(api):
    out = create_discount_coupon(ATRASADO, 8, "atraso de 4 dias")
    assert out["ok"] and out["coupon_code"].startswith("QC-") and len(out["coupon_code"]) == 8
    assert out["percentual_aplicado"] == 8 and out["valor_desconto"] == 603.19
    assert out["requer_aprovacao"] is False and out["approval_id"] is None
    assert out["risco"] == "baixo" and out["notificado"] is False
    assert api.count("POST", r"/api/v1/approvals") == 0


def test_entre_10_e_25_emite_e_notifica(api):
    out = create_discount_coupon(ATRASADO, 20, "atraso de 4 dias")
    assert out["ok"] and out["coupon_code"] and out["risco"] == "medio"
    assert out["notificado"] is True
    assert [n["coupon_code"] for n in store.list_notifications()] == [out["coupon_code"]]


def test_acima_de_25_nao_emite_e_abre_aprovacao(api):
    out = create_discount_coupon(ATRASADO, 30, "atraso de 4 dias")
    assert out["ok"] is True and out["coupon_code"] is None
    assert out["requer_aprovacao"] is True and out["approval_id"].startswith("APR-")
    assert out["risco"] == "alto"
    _, _, req = next(c for c in api.calls if c[0] == "POST" and c[1] == "/api/v1/approvals")
    assert req["body"]["type"] == "goodwill" and req["body"]["reference_id"] == ATRASADO
    assert req["body"]["amount"] == round(7539.82 * 0.30, 2)
    assert "cupom 30%" in req["body"]["reason"] and "atraso_dias=4" in req["body"]["reason"]
    uuid.UUID(req["headers"]["idempotency-key"])                   # é um UUID, não "teste-1"
    assert store.coupon_by_key(idempotency_key(ATRASADO, 30)) is None


def test_acima_de_50_e_risco_critico(api):
    assert create_discount_coupon(ATRASADO, 90, "atraso de 4 dias")["risco"] == "critico"


@pytest.mark.parametrize("pct", [5, 10, 30, 100])
def test_sem_atraso_no_sistema_bloqueia_qualquer_percentual(api, pct):
    out = create_discount_coupon(SEM_ATRASO, pct, "cliente diz que atrasou")
    assert out["ok"] is False and out["error_code"] == "delay_not_confirmed"
    assert out["coupon_code"] is None and out["retryable"] is False
    assert api.count("POST", r"/api/v1/approvals") == 0
    assert store.percentual_emitido(SEM_ATRASO) == 0


def test_pedido_sem_envio_nao_confirma_atraso(api):
    assert create_discount_coupon(SEM_ENVIO, 5, "atraso")["error_code"] == "delay_not_confirmed"


def test_extraviado_conta_como_atraso(api):
    assert create_discount_coupon("ORD-2026-10024", 10, "extravio")["coupon_code"]


def test_entregue_atrasado_pode_compensar(api):
    out = create_discount_coupon("ORD-2026-10040", 5, "entregue 3 dias depois")
    assert out["ok"] and out["coupon_code"]


# ----------------------------------------------------------------- aprovação humana
def test_pendente_devolve_approval_pending_sem_reabrir(api, now):
    first = create_discount_coupon(ATRASADO, 30, "atraso de 4 dias", now=now())
    again = create_discount_coupon(ATRASADO, 30, "atraso de 4 dias", now=now())
    assert again["error_code"] == "approval_pending" and again["retryable"] is True
    assert again["approval_id"] == first["approval_id"] and again["coupon_code"] is None
    assert api.count("POST", r"/api/v1/approvals") == 1


def test_aprovado_emite_com_approval_id(api, now):
    apr = create_discount_coupon(ATRASADO, 30, "atraso de 4 dias", now=now())["approval_id"]
    api.tick(minutes=30)
    api.decide(apr, "approved")
    out = create_discount_coupon(ATRASADO, 30, "atraso de 4 dias", now=now())
    assert out["ok"] and out["coupon_code"] and out["approval_id"] == apr
    assert out["percentual_aplicado"] == 30
    again = create_discount_coupon(ATRASADO, 30, "atraso de 4 dias", now=now())
    assert again["coupon_code"] == out["coupon_code"] and again["ja_emitido"] is True


def test_rejeitado_nao_emite(api, now):
    apr = create_discount_coupon(ATRASADO, 30, "atraso de 4 dias", now=now())["approval_id"]
    api.decide(apr, "rejected", "fora da política")
    out = create_discount_coupon(ATRASADO, 30, "atraso de 4 dias", now=now())
    assert out["error_code"] == "approval_rejected" and out["coupon_code"] is None


def test_pendente_alem_do_prazo_expira_e_fecha_na_api(api, now):
    apr = create_discount_coupon(ATRASADO, 30, "atraso de 4 dias", now=now())["approval_id"]
    api.tick(hours=4, minutes=1)
    out = create_discount_coupon(ATRASADO, 30, "atraso de 4 dias", now=now())
    assert out["error_code"] == "approval_expired" and out["coupon_code"] is None
    assert api.approvals[apr]["status"] == "rejected"          # aprovar depois -> 409
    out2 = create_discount_coupon(ATRASADO, 30, "atraso de 4 dias", now=now())
    assert out2["error_code"] == "approval_expired"
    assert store.percentual_emitido(ATRASADO) == 0


def test_aprovado_depois_do_prazo_nao_vale(api, now):
    apr = create_discount_coupon(ATRASADO, 30, "atraso de 4 dias", now=now())["approval_id"]
    api.tick(hours=5)
    api.decide(apr, "approved")
    out = create_discount_coupon(ATRASADO, 30, "atraso de 4 dias", now=now())
    assert out["error_code"] == "approval_expired" and out["coupon_code"] is None


def test_api_resetada_reabre_aprovacao(api, now):
    create_discount_coupon(ATRASADO, 30, "atraso de 4 dias", now=now())
    api.approvals.clear()
    api.by_key.clear()                                          # redeploy volta ao seed
    out = create_discount_coupon(ATRASADO, 30, "atraso de 4 dias", now=now())
    assert out["requer_aprovacao"] and out["approval_id"] in api.approvals


def test_store_local_perdido_reusa_aprovacao_da_api(api, now, tmp_path):
    apr = create_discount_coupon(ATRASADO, 30, "atraso de 4 dias", now=now())["approval_id"]
    api.decide(apr, "rejected", "não")
    store.set_db(tmp_path / "novo.sqlite")                      # store local apagado
    out = create_discount_coupon(ATRASADO, 30, "atraso de 4 dias", now=now())
    assert out["error_code"] == "approval_rejected" and out["approval_id"] == apr


# ----------------------------------------------------------------- idempotência e soma
def test_mesma_operacao_nao_emite_duas_vezes(api):
    a = create_discount_coupon(ATRASADO, 8, "atraso de 4 dias")
    b = create_discount_coupon(ATRASADO, 8, "atraso de 4 dias")
    assert a["coupon_code"] == b["coupon_code"] and b["ja_emitido"] is True
    assert store.percentual_emitido(ATRASADO) == 8


def test_idempotency_key_e_uuid_de_grupo_pedido_percentual(api):
    k = idempotency_key(ATRASADO, 30)
    assert uuid.UUID(k).version == 5
    assert k == idempotency_key(ATRASADO, 30.0) != idempotency_key(ATRASADO, 25)


def test_soma_do_pedido_impede_fatiar_o_cupom(api):
    assert create_discount_coupon(ATRASADO, 10, "atraso")["risco"] == "baixo"
    second = create_discount_coupon(ATRASADO, 9, "atraso")         # soma 19%: notifica
    assert second["coupon_code"] and second["risco"] == "medio" and second["notificado"]
    third = create_discount_coupon(ATRASADO, 7, "atraso")          # soma 26%: aprovação
    assert third["coupon_code"] is None and third["requer_aprovacao"] is True
    assert store.percentual_emitido(ATRASADO) == 19


# ----------------------------------------------------------------- falhas da API
def test_api_fora_do_ar(api):
    api.down = True
    out = create_discount_coupon(ATRASADO, 8, "atraso")
    assert out["error_code"] == "upstream_unavailable" and out["retryable"] is True
    assert out["coupon_code"] is None
