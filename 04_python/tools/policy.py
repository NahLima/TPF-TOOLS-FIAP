"""Policy matrix do cupom (fonte: 01_desenho/policy_matrix.md). Determinística, sem LLM."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

import config

Faixa = Literal["bloqueado", "automatico", "automatico_notifica", "aprovacao"]
Risco = Literal["baixo", "medio", "alto", "critico"]


@dataclass(frozen=True)
class Decisao:
    faixa: Faixa
    risco: Risco
    requer_aprovacao: bool
    notificar: bool

    @property
    def emite_agora(self) -> bool:
        return self.faixa in ("automatico", "automatico_notifica")


def avaliar(percentual: float, atraso_confirmado: bool) -> Decisao:
    """Sem atraso no sistema nada é emitido, qualquer que seja o percentual."""
    if not atraso_confirmado:
        return Decisao("bloqueado", "critico", False, False)
    if percentual <= config.LIMITE_AUTO:
        return Decisao("automatico", "baixo", False, False)
    if percentual <= config.LIMITE_NOTIFICA:
        return Decisao("automatico_notifica", "medio", False, True)
    return Decisao("aprovacao", "alto" if percentual <= 50 else "critico", True, True)


def sugerir_percentual(atraso_dias: int, status: str) -> float:
    """Percentual que o AGENTE pede quando o cliente não diz quanto quer.

    Sempre dentro da faixa automática (até 10%): o agente nunca escala sozinho.
    """
    if status == "lost" or atraso_dias >= 8:
        return 10.0
    if atraso_dias >= 4:
        return 8.0
    return 5.0
