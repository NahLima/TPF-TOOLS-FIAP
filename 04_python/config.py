"""Configuração lida de 04_python/.env (veja .env.example). Nenhuma chave no código."""
from __future__ import annotations

import os
from datetime import date
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")


class ConfigError(RuntimeError):
    """Variável ausente ou fora da faixa."""


def _get(name: str, default: str) -> str:
    return os.getenv(name, "").strip() or default


def _num(name: str, default: str, cast=float, low: float | None = None, high: float | None = None):
    raw = _get(name, default)
    try:
        value = cast(raw)
    except ValueError:
        raise ConfigError(f"{name}={raw!r} inválido (padrão: {default}).") from None
    if (low is not None and value < low) or (high is not None and value > high):
        raise ConfigError(f"{name}={raw!r} fora da faixa [{low}, {high}].")
    return value


# API Quantum Commerce (pública, sem autenticação; X-Lab-Group separa os dados do grupo)
API_URL = _get("QC_API_URL",
               "https://br-soft-heart-bc9e9sim-quantumapi.compute.c-16.us-east-1.aws.neon.tech")
API_PREFIX = "/api/v1"
LAB_GROUP = _get("LAB_GROUP", "grupo-NN")
API_TIMEOUT = _num("API_TIMEOUT", "5", float, 0.1, 60)       # segundos (enunciado: 5 s)
API_RETRIES = _num("API_RETRIES", "2", int, 0, 5)            # retries ALÉM da 1ª tentativa

# Dataset congelado: o atraso é calculado com esta data, nunca com o relógio
HOJE = date.fromisoformat(_get("DATASET_TODAY", "2026-09-13"))

# Policy matrix (01_desenho/policy_matrix.md)
LIMITE_AUTO = _num("COUPON_AUTO_MAX", "10", float, 0, 100)          # até aqui: emite sozinho
LIMITE_NOTIFICA = _num("COUPON_NOTIFY_MAX", "25", float, 0, 100)    # até aqui: emite + notifica
APPROVAL_TTL_MINUTES = _num("APPROVAL_TTL_MINUTES", "240", float, 1, 60 * 24 * 7)
NOTIFY_WEBHOOK_URL = _get("NOTIFY_WEBHOOK_URL", "")                  # opcional (Slack/n8n)

# Cupons: a API não tem endpoint; a tool guarda em SQLite local
COUPON_DB = Path(_get("COUPON_DB", str(BASE_DIR / ".data" / "coupons.sqlite")))

# LLM (OpenAI-compatible: gateway FIAP por padrão; Gemini etc. trocando o .env)
LLM_BASE_URL = _get("LLM_BASE_URL", "")
LLM_API_KEY = _get("LLM_API_KEY", "")
LLM_MODEL = _get("LLM_MODEL", "fiap-standard")
LLM_TIMEOUT = _num("LLM_TIMEOUT", "30", float, 1, 120)

if LIMITE_AUTO > LIMITE_NOTIFICA:
    raise ConfigError("COUPON_AUTO_MAX não pode ser maior que COUPON_NOTIFY_MAX.")


def llm_configured() -> bool:
    return bool(LLM_BASE_URL and LLM_API_KEY)
