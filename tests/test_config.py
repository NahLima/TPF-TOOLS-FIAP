"""Configuração: valor inválido no .env falha com ConfigError claro, não com ValueError cru."""
import pytest

import config


@pytest.mark.parametrize("name,raw,kwargs,msg", [
    ("API_TIMEOUT", "8s", {}, "esperado um número"),
    ("API_TIMEOUT", "0", {"min_value": 0, "min_exclusive": True}, "> 0"),
    ("API_TIMEOUT", "-1", {"min_value": 0, "min_exclusive": True}, "fora da faixa"),
    ("API_TIMEOUT", "nan", {"min_value": 0, "min_exclusive": True}, "finito"),
    ("API_RETRIES", "0", {"cast": int, "min_value": 1}, ">= 1"),
    ("API_RETRIES", "2.5", {"cast": int, "min_value": 1}, "esperado um inteiro"),
    ("KB_MIN_SCORE", "1.5", {"min_value": 0, "max_value": 1}, "<= 1"),
    ("KB_MIN_SCORE", "-0.1", {"min_value": 0, "max_value": 1}, ">= 0"),
])
def test_numero_invalido_da_config_error_claro(monkeypatch, name, raw, kwargs, msg):
    monkeypatch.setenv(name, raw)
    with pytest.raises(config.ConfigError, match=name) as exc:
        config.number(name, "1", **kwargs)
    assert msg in str(exc.value)


def test_numero_valido_e_padrao(monkeypatch):
    monkeypatch.setenv("KB_MIN_SCORE", " 0.75 ")
    assert config.number("KB_MIN_SCORE", "0.6", min_value=0, max_value=1) == 0.75
    monkeypatch.setenv("KB_MIN_SCORE", "")                       # vazio -> padrão
    assert config.number("KB_MIN_SCORE", "0.6", min_value=0, max_value=1) == 0.6
    monkeypatch.setenv("API_RETRIES", "1")
    assert config.number("API_RETRIES", "3", int, min_value=1) == 1


def test_padroes_carregados_estao_nas_faixas():
    assert config.API_TIMEOUT > 0 and config.API_RETRIES >= 1
    assert 0 <= config.KB_MIN_SCORE <= 1 and config.RECURSION_LIMIT >= 8
    assert config.APPROVAL_TTL_MINUTES >= 1 and config.CHECKPOINT_RETENTION_DAYS >= 1
