"""Cliente HTTP da Quantum Commerce API + tools de CONSULTA (não alteram dados).

request() concentra auth, timeout, retry (backoff exponencial com jitter) e error_code.
"""
from __future__ import annotations

import logging
import random
import re
import time
from typing import Any, Optional

import httpx
from pydantic import BaseModel, ValidationError

import config

log = logging.getLogger("agent.api")

API_PREFIX = "/api/v1"
RETRY_STATUS = {429, 500, 502, 503, 504}

# Pode ser substituído nos testes por um httpx.Client com MockTransport
_client: Optional[httpx.Client] = None


class APIError(Exception):
    """Erro estruturado devolvido por todas as tools."""

    def __init__(self, error_code: str, message: str, status: int | None = None,
                 attempts: int = 1, path: str = ""):
        super().__init__(message)
        self.error_code = error_code
        self.message = message
        self.status = status
        self.attempts = attempts
        self.path = path

    def to_dict(self) -> dict:
        return {"error_code": self.error_code, "message": self.message,
                "status": self.status, "attempts": self.attempts, "path": self.path}


# ----------------------------------------------------------------- contratos (Pydantic)
class OrderItem(BaseModel):
    sku: str
    name: str
    quantity: int
    unit_price: float


class Order(BaseModel):
    id: str
    customer_id: str
    status: str
    created_at: str
    total: float
    currency: str
    items: list[OrderItem] = []


# ----------------------------------------------------------------- request()
def get_client() -> httpx.Client:
    global _client
    if _client is None:
        _client = httpx.Client(
            base_url=config.require("GROUP_API_URL").rstrip("/"),
            timeout=httpx.Timeout(config.API_TIMEOUT),
            headers={
                "X-API-Key": config.require("GROUP_API_KEY"),
                "X-Lab-Group": config.GROUP_ID,
                "Accept": "application/json",
            },
        )
    return _client


def set_client(client: Optional[httpx.Client]) -> None:
    global _client
    _client = client


def _backoff(attempt: int) -> float:
    base = 0.5 * (2 ** (attempt - 1))
    return random.uniform(0, base)  # full jitter


def request(method: str, path: str, *, json: dict | None = None,
            params: dict | None = None, headers: dict | None = None,
            retries: int | None = None) -> dict:
    retries = config.API_RETRIES if retries is None else retries
    client = get_client()
    last: APIError | None = None
    for attempt in range(1, retries + 1):
        t0 = time.perf_counter()
        try:
            resp = client.request(method, path, json=json, params=params, headers=headers)
        except httpx.TimeoutException:
            last = APIError("timeout", f"Timeout após {config.API_TIMEOUT}s", None, attempt, path)
        except httpx.HTTPError as exc:
            last = APIError("network_error", str(exc), None, attempt, path)
        else:
            ms = round((time.perf_counter() - t0) * 1000)
            log.info("api_call", extra={"method": method, "path": path,
                                        "status": resp.status_code, "ms": ms, "attempt": attempt})
            if resp.status_code < 400:
                return resp.json()
            detail = _detail(resp)
            if resp.status_code in RETRY_STATUS:
                last = APIError("server_error" if resp.status_code >= 500 else "rate_limited",
                                detail, resp.status_code, attempt, path)
            else:
                code = {400: "bad_request", 404: "not_found", 409: "conflict",
                        422: "validation_error"}.get(resp.status_code, "client_error")
                raise APIError(code, detail, resp.status_code, attempt, path)
        if attempt < retries:
            log.warning("api_retry", extra={"path": path, "attempt": attempt,
                                            "error_code": last.error_code})
            time.sleep(_backoff(attempt))
    assert last is not None
    raise last


def _detail(resp: httpx.Response) -> str:
    try:
        body = resp.json()
        return str(body.get("detail", body)) if isinstance(body, dict) else str(body)
    except ValueError:
        return resp.text[:300]


# ----------------------------------------------------------------- tools de consulta
def normalize_order_id(raw: str) -> str:
    """Aceita 'ORD-2026-10001', '10001' ou 'pedido 10001'."""
    raw = (raw or "").strip().upper()
    if re.fullmatch(r"ORD-\d{4}-\d+", raw):
        return raw
    digits = re.findall(r"\d+", raw)
    if digits:
        return f"ORD-2026-{digits[-1]}"
    return raw


# Cenários de falha do lab (a API só injeta falhas nos endpoints /api/v1/lab/*)
_SCENARIO_PATHS = {
    "server_error": f"{API_PREFIX}/lab/error",
    "timeout": f"{API_PREFIX}/lab/slow",
    "not_found": f"{API_PREFIX}/lab/not-found",
}


def get_order(order_id: str, scenario: str | None = None) -> dict:
    """Consulta UM pedido. Não altera dados."""
    if scenario and scenario != "success":
        path = _SCENARIO_PATHS[scenario]
        params = {"seconds": min(int(config.API_TIMEOUT) + 2, 15)} if scenario == "timeout" else None
        return request("GET", path, params=params)
    data = request("GET", f"{API_PREFIX}/orders/{normalize_order_id(order_id)}")
    try:
        return Order.model_validate(data).model_dump()
    except ValidationError as exc:
        raise APIError("contract_error", f"Resposta fora do contrato: {exc.errors()[:2]}",
                       200, 1, f"{API_PREFIX}/orders/{order_id}") from exc


class ShipmentEvent(BaseModel):
    timestamp: str
    location: str
    status: str
    description: str


class Shipment(BaseModel):
    order_id: str
    shipment_id: str
    carrier: str
    status: str
    tracking_code: str
    estimated_delivery: str
    last_update: str
    events: list[ShipmentEvent] = []


class Refund(BaseModel):
    refund_id: str
    order_id: str
    amount: float
    status: str
    reason: Optional[str] = None
    approval_id: Optional[str] = None
    created_at: Optional[str] = None


class ReturnEligibility(BaseModel):
    eligible: bool
    reason: str
    return_window_days: int
    days_since_delivery: Optional[int] = None
    policy_id: Optional[str] = None


def _validate(model: type[BaseModel], data: dict, path: str) -> dict:
    try:
        return model.model_validate(data).model_dump()
    except ValidationError as exc:
        raise APIError("contract_error", f"Resposta fora do contrato: {exc.errors()[:2]}",
                       200, 1, path) from exc


def normalize_refund_id(raw: str) -> str:
    """Aceita 'REF-10007', 'ref 10007' ou '10007'."""
    raw = (raw or "").strip().upper()
    if re.fullmatch(r"REF-\d+", raw):
        return raw
    digits = re.findall(r"\d+", raw)
    return f"REF-{digits[-1]}" if digits else raw


def get_order_shipment(order_id: str) -> dict:
    """Consulta o envio/rastreio de UM pedido. Não altera dados."""
    path = f"{API_PREFIX}/orders/{normalize_order_id(order_id)}/shipment"
    return _validate(Shipment, request("GET", path), path)


def get_refund(refund_id: str) -> dict:
    """Consulta UM reembolso do grupo (a API isola por X-Lab-Group). Não altera dados."""
    path = f"{API_PREFIX}/refunds/{normalize_refund_id(refund_id)}"
    return _validate(Refund, request("GET", path), path)


class ReturnRecord(BaseModel):
    return_id: str
    protocol: str
    order_id: str
    sku: str
    status: str
    reason: Optional[str] = None
    lab_group: Optional[str] = None
    created_at: Optional[str] = None


def list_customer_returns(customer_id: str) -> dict:
    """Lista as devoluções de um cliente (guarda contra devolução duplicada). Não altera dados."""
    path = f"{API_PREFIX}/customers/{customer_id}/returns"
    data = request("GET", path)
    rows = data if isinstance(data, list) else data.get("items", [])
    return {"customer_id": customer_id,
            "returns": [_validate(ReturnRecord, r, path) for r in rows]}


def check_return_eligibility(order_id: str, sku: str) -> dict:
    """Pergunta à API se o item do pedido pode ser devolvido. POST, mas NÃO grava nada."""
    path = f"{API_PREFIX}/returns/check-eligibility"
    data = request("POST", path, json={"order_id": normalize_order_id(order_id),
                                       "sku": sku.strip().upper()})
    return {**_validate(ReturnEligibility, data, path), "sku": sku.strip().upper()}


def health() -> dict:
    return request("GET", "/health", retries=1)
