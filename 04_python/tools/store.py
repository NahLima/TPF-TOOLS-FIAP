"""Armazenamento local dos cupons (a API não tem endpoint de cupom): SQLite.

- coupons: 1 cupom por Idempotency-Key (grupo + pedido + percentual); a policy olha a soma
  dos percentuais já emitidos no pedido.
- approvals: Idempotency-Key -> approval_id aberto na API, para retomar o pedido de aprovação.
- notifications: avisos on-the-loop (faixa 10% a 25%).
"""
from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

import config

_lock = threading.Lock()
_db_path: Path | None = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS coupons (
    coupon_code TEXT PRIMARY KEY,
    order_id TEXT NOT NULL,
    idempotency_key TEXT NOT NULL UNIQUE,
    percentual REAL NOT NULL,
    valor_desconto REAL NOT NULL,
    risco TEXT NOT NULL,
    approval_id TEXT,
    motivo TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS approvals (
    idempotency_key TEXT PRIMARY KEY,
    approval_id TEXT NOT NULL,
    order_id TEXT NOT NULL,
    percentual REAL NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    coupon_code TEXT NOT NULL,
    order_id TEXT NOT NULL,
    percentual REAL NOT NULL,
    created_at TEXT NOT NULL
);
"""


def set_db(path: Path | str | None) -> None:
    """Testes apontam para um arquivo temporário."""
    global _db_path
    _db_path = Path(path) if path else None


@contextmanager
def _conn():
    path = _db_path or config.COUPON_DB
    path.parent.mkdir(parents=True, exist_ok=True)
    with _lock:
        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row
        try:
            conn.executescript(SCHEMA)
            yield conn
            conn.commit()
        finally:
            conn.close()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def coupon_by_key(idempotency_key: str) -> dict | None:
    with _conn() as c:
        row = c.execute("SELECT * FROM coupons WHERE idempotency_key = ?",
                        (idempotency_key,)).fetchone()
    return dict(row) if row else None


def percentual_emitido(order_id: str) -> float:
    with _conn() as c:
        return _soma(c, order_id)


def _soma(c, order_id: str) -> float:
    return float(c.execute("SELECT COALESCE(SUM(percentual), 0) FROM coupons WHERE order_id = ?",
                           (order_id,)).fetchone()[0])


def insert_coupon(*, teto_total: float | None = None, **row) -> dict | None:
    """Grava o cupom na mesma transação que confere a soma do pedido.

    teto_total: soma máxima permitida sem aprovação. Se outra emissão concorrente já
    ocupou o espaço, devolve None (quem chamou reavalia a policy). Mesma Idempotency-Key:
    devolve o cupom existente com ja_emitido=True.
    """
    row = {"created_at": _now(), **row}
    with _conn() as c:
        existing = c.execute("SELECT * FROM coupons WHERE idempotency_key = ?",
                             (row["idempotency_key"],)).fetchone()
        if existing:
            return {**dict(existing), "ja_emitido": True}
        if teto_total is not None and _soma(c, row["order_id"]) + row["percentual"] > teto_total:
            return None
        c.execute("INSERT INTO coupons (coupon_code, order_id, idempotency_key, percentual, "
                  "valor_desconto, risco, approval_id, motivo, created_at) VALUES "
                  "(:coupon_code, :order_id, :idempotency_key, :percentual, :valor_desconto, "
                  ":risco, :approval_id, :motivo, :created_at)", row)
    return {**row, "ja_emitido": False}


def code_exists(code: str) -> bool:
    with _conn() as c:
        return c.execute("SELECT 1 FROM coupons WHERE coupon_code = ?", (code,)).fetchone() is not None


def get_approval(idempotency_key: str) -> dict | None:
    with _conn() as c:
        row = c.execute("SELECT * FROM approvals WHERE idempotency_key = ?",
                        (idempotency_key,)).fetchone()
    return dict(row) if row else None


def save_approval(idempotency_key: str, approval_id: str, order_id: str, percentual: float) -> None:
    with _conn() as c:
        c.execute("INSERT OR REPLACE INTO approvals VALUES (?, ?, ?, ?, ?)",
                  (idempotency_key, approval_id, order_id, percentual, _now()))


def forget_approval(idempotency_key: str) -> None:
    with _conn() as c:
        c.execute("DELETE FROM approvals WHERE idempotency_key = ?", (idempotency_key,))


def add_notification(coupon_code: str, order_id: str, percentual: float) -> None:
    with _conn() as c:
        c.execute("INSERT INTO notifications (coupon_code, order_id, percentual, created_at) "
                  "VALUES (?, ?, ?, ?)", (coupon_code, order_id, percentual, _now()))


def list_notifications() -> list[dict]:
    with _conn() as c:
        return [dict(r) for r in c.execute("SELECT * FROM notifications ORDER BY id")]
