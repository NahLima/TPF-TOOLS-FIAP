"""Configuração do agente: lê o .env e falha com mensagem clara se faltar algo obrigatório."""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

REQUIRED = [
    "GROUP_API_URL",
    "GROUP_API_KEY",
    "LLM_BASE_URL",
    "LLM_API_KEY",
    "LLM_MODEL",
    "EMBEDDING_MODEL",
]


class ConfigError(RuntimeError):
    """Variável de ambiente obrigatória ausente."""


def require(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise ConfigError(
            f"Variável obrigatória '{name}' não definida. "
            f"Crie o arquivo {BASE_DIR / '.env'} a partir de .env.example."
        )
    return value


def check_all() -> None:
    """Valida todas as variáveis de uma vez (usado no start do agente)."""
    missing = [n for n in REQUIRED if not os.getenv(n, "").strip()]
    if missing:
        raise ConfigError(
            "Variáveis obrigatórias ausentes: " + ", ".join(missing)
            + f". Configure {BASE_DIR / '.env'} (veja .env.example)."
        )


def optional(name: str, default: str) -> str:
    return os.getenv(name, default).strip() or default


def number(name: str, default: str, cast: type = float, *, min_value: float | None = None,
           max_value: float | None = None, min_exclusive: bool = False):
    """Lê um número opcional do .env e valida a faixa; erro claro em vez de ValueError cru."""
    raw = optional(name, default)
    try:
        value = cast(raw)
    except ValueError:
        kind = "inteiro" if cast is int else "número"
        raise ConfigError(f"{name}={raw!r} inválido: esperado um {kind} (padrão: {default}).") from None
    if value != value or value in (float("inf"), float("-inf")):   # nan / inf
        raise ConfigError(f"{name}={raw!r} inválido: precisa ser um número finito.")
    low_bad = min_value is not None and (value <= min_value if min_exclusive else value < min_value)
    if low_bad or (max_value is not None and value > max_value):
        low = "" if min_value is None else ("> " if min_exclusive else ">= ") + str(min_value)
        high = "" if max_value is None else f"<= {max_value}"
        faixa = " e ".join(p for p in (low, high) if p)
        raise ConfigError(f"{name}={raw!r} fora da faixa permitida ({faixa}).")
    return value


# Parâmetros opcionais (com padrão)
GROUP_ID = optional("GROUP_ID", "4AIER-agent")          # header X-Lab-Group: isola dados do grupo
API_TIMEOUT = number("API_TIMEOUT", "8", min_value=0, max_value=120, min_exclusive=True)  # segundos
API_RETRIES = number("API_RETRIES", "3", int, min_value=1, max_value=10)  # tentativas totais em 5xx/timeout
REFUND_APPROVAL_THRESHOLD = number("REFUND_APPROVAL_THRESHOLD", "500", min_value=0)
KB_MIN_SCORE = number("KB_MIN_SCORE", "0.6", min_value=0, max_value=1)  # abaixo disso: sem evidência
CHROMA_DIR = str(BASE_DIR / ".chroma")
KB_DOCS_DIR = BASE_DIR / "kb" / "docs"
LLM_FALLBACK_MODELS = [m.strip() for m in optional(
    "LLM_FALLBACK_MODELS", "gemini-3-flash-preview,gemini-3.5-flash").split(",") if m.strip()]
# o caminho mais longo do grafo (devolução aprovada) tem 8 passos
RECURSION_LIMIT = number("RECURSION_LIMIT", "15", int, min_value=8, max_value=100)
# Checkpointer do agent.py/serve: memory | sqlite:///arquivo | postgresql://... (ver checkpoint.py)
CHECKPOINT_URL = optional("CHECKPOINT_URL", "sqlite:///.checkpoints.sqlite")
# Aprovação pendente mais velha que isso não pode mais ser aprovada (o pedido pode ter mudado)
APPROVAL_TTL_MINUTES = number("APPROVAL_TTL_MINUTES", "1440", int, min_value=1)
# `agent.py cleanup` apaga threads sem atividade há mais que isso (dados de cliente no checkpoint)
CHECKPOINT_RETENTION_DAYS = number("CHECKPOINT_RETENTION_DAYS", "30", int, min_value=1)
# Chave exigida no header X-API-Key por /chat, /approve e /threads. Vazia: só aceita bind local.
AGENT_API_KEY = os.getenv("AGENT_API_KEY", "").strip()
