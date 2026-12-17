"""Cliente HTTP da API Quantum Commerce.

Toda chamada leva X-Lab-Group e X-Request-ID, tem timeout de 5 s e até 2 retries
(backoff com jitter) em 429/5xx/timeout. Erros {"detail": "..."} viram ApiError com
error_code e retryable: as tools nunca deixam exceção crua chegar ao agente.
"""
from __future__ import annotations

import logging
import random
import time
import uuid
from typing import Any, Optional

import httpx

import config

log = logging.getLogger("qc.http")
RETRY_STATUS = {429, 500, 502, 503, 504}

_client: Optional[httpx.Client] = None


class ApiError(Exception):
    def __init__(self, error_code: str, message: str, *, status: int | None = None,
                 retryable: bool = False, attempts: int = 1, path: str = ""):
        super().__init__(message)
        self.error_code, self.message, self.status = error_code, message, status
        self.retryable, self.attempts, self.path = retryable, attempts, path


def get_client() -> httpx.Client:
    global _client
    if _client is None:
        _client = httpx.Client(base_url=config.API_URL.rstrip("/"),
                               timeout=httpx.Timeout(config.API_TIMEOUT),
                               headers={"Accept": "application/json"})
    return _client


def set_client(client: Optional[httpx.Client]) -> None:
    """Testes trocam o cliente por um httpx.Client com MockTransport."""
    global _client
    _client = client


def _detail(resp: httpx.Response) -> str:
    try:
        body = resp.json()
    except ValueError:
        return resp.text[:200]
    return str(body.get("detail", body)) if isinstance(body, dict) else str(body)


def request(method: str, path: str, *, json: dict | None = None, params: dict | None = None,
            headers: dict | None = None, retries: int | None = None) -> Any:
    """Chama a API. Devolve o JSON (2xx) ou levanta ApiError.

    error_code: not_found (404) · conflict (409) · invalid_input (400/422) ·
                upstream_unavailable (5xx/429/rede) · timeout
    """
    retries = config.API_RETRIES if retries is None else retries
    url = path if path.startswith("/api/") or path.startswith("/health") else config.API_PREFIX + path
    hdrs = {"X-Lab-Group": config.LAB_GROUP, "X-Request-ID": str(uuid.uuid4()), **(headers or {})}
    last: ApiError | None = None
    for attempt in range(1, retries + 2):
        t0 = time.perf_counter()
        try:
            resp = get_client().request(method, url, json=json, params=params, headers=hdrs)
        except httpx.TimeoutException:
            last = ApiError("timeout", f"API não respondeu em {config.API_TIMEOUT:g}s",
                            retryable=True, attempts=attempt, path=url)
        except httpx.HTTPError as exc:
            last = ApiError("upstream_unavailable", f"Falha de rede: {type(exc).__name__}",
                            retryable=True, attempts=attempt, path=url)
        else:
            # Log só com ids técnicos: sem mensagem do cliente nem dado pessoal
            log.info("api_call", extra={"method": method, "path": url, "status": resp.status_code,
                                        "ms": round((time.perf_counter() - t0) * 1000),
                                        "attempt": attempt, "request_id": hdrs["X-Request-ID"]})
            if resp.status_code < 400:
                return resp.json()
            detail = _detail(resp)
            if resp.status_code not in RETRY_STATUS:
                code = {404: "not_found", 409: "conflict"}.get(resp.status_code, "invalid_input")
                raise ApiError(code, detail, status=resp.status_code, attempts=attempt, path=url)
            last = ApiError("upstream_unavailable", detail, status=resp.status_code,
                            retryable=True, attempts=attempt, path=url)
        if attempt <= retries:
            time.sleep(random.uniform(0, 0.5 * 2 ** (attempt - 1)))
    assert last is not None
    raise last


def error_dict(exc: ApiError, **extra) -> dict:
    """Formato de erro do contrato (01_desenho/contract.md)."""
    return {"ok": False, "error_code": exc.error_code, "message": exc.message,
            "retryable": exc.retryable, **extra}
