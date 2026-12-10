"""agent.py: interface mínima para executar, aprovar e inspecionar o agente.

CLI:
  python agent.py chat "Onde está o pedido ORD-2026-10012?" --thread t1
  python agent.py chat "Onde está a entrega do pedido 10001?"           (rastreio)
  python agent.py chat "Qual o status do reembolso REF-10007?"          (status de reembolso)
  python agent.py chat "Quero devolver o mouse do pedido 10012"         (devolução, pergunta se aprova)
  python agent.py chat "Quero reembolso do pedido ORD-2026-10012" --approve later --thread t9
  python agent.py approve t9 yes        (retoma em OUTRO processo: checkpointer persistente)
  python agent.py status t9             (estado salvo da thread)
  python agent.py cleanup [--days 30]   (apaga threads sem atividade há mais de N dias)
  python agent.py demo                  (pedido, rastreio, política, reembolso, status, devolução)
  python agent.py graph                 (Mermaid do grafo)
  python agent.py tools                 (especificação das tools em Markdown)
  python agent.py bench                 (latência por nó e tokens por chamada LLM -> docs/metricas.md)
  python agent.py serve                 (FastAPI: POST /chat, POST /approve/{thread_id}, GET /threads/{id};
                                         header X-API-Key = AGENT_API_KEY)
"""
from __future__ import annotations

import argparse
import hmac
import json
import logging
import sys
import uuid
from datetime import datetime, timedelta, timezone

from langgraph.types import Command
from pydantic import BaseModel

import config


# ----------------------------------------------------------------- logs estruturados (JSON)
class JsonFormatter(logging.Formatter):
    SKIP = set(vars(logging.makeLogRecord({})).keys()) | {"message", "asctime"}

    def format(self, record: logging.LogRecord) -> str:
        data = {"ts": self.formatTime(record, "%H:%M:%S"), "level": record.levelname,
                "logger": record.name, "event": record.getMessage()}
        data.update({k: v for k, v in vars(record).items() if k not in self.SKIP})
        return json.dumps(data, ensure_ascii=False, default=str)


def setup_logging(level: str = "INFO") -> None:
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level)
    for noisy in ("httpx", "httpcore", "openai", "chromadb", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


# ----------------------------------------------------------------- run / resume
_APP = None


def _app():
    """Grafo com o checkpointer de CHECKPOINT_URL (padrão: SQLite persistente)."""
    global _APP
    if _APP is None:
        from checkpoint import get_checkpointer
        from graph import build_graph
        _APP = build_graph(checkpointer=get_checkpointer())
    return _APP


def _cfg(thread_id: str) -> dict:
    return {"configurable": {"thread_id": thread_id}, "recursion_limit": config.RECURSION_LIMIT}


def run(message: str, thread_id: str, scenario: str | None = None, app=None) -> dict:
    return (app or _app()).invoke({"message": message, "scenario": scenario},
                                  config=_cfg(thread_id))


def resume(thread_id: str, approved: bool, app=None) -> dict:
    return (app or _app()).invoke(Command(resume={"approved": approved}), config=_cfg(thread_id))


def pending_interrupt(thread_id: str, app=None):
    """Payload do interrupt pendente da thread (None se não há aprovação esperando)."""
    snap = (app or _app()).get_state(_cfg(thread_id))
    for task in snap.tasks:
        for itr in getattr(task, "interrupts", ()) or ():
            return itr.value
    return None


def pending_since(thread_id: str, app=None) -> datetime | None:
    """Quando a aprovação pendente foi pedida (created_at do checkpoint parado no interrupt)."""
    snap = (app or _app()).get_state(_cfg(thread_id))
    if not snap.created_at or not any(getattr(t, "interrupts", ()) for t in snap.tasks):
        return None
    ts = datetime.fromisoformat(snap.created_at)
    return ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)


def approval_expired(thread_id: str, app=None, now: datetime | None = None) -> bool:
    since = pending_since(thread_id, app)
    now = now or datetime.now(timezone.utc)
    return since is not None and now - since > timedelta(minutes=config.APPROVAL_TTL_MINUTES)


class ApprovalError(Exception):
    def __init__(self, status: int, message: str, result: dict | None = None):
        super().__init__(message)
        self.status, self.message, self.result = status, message, result


def decide(thread_id: str, approved: bool, app=None) -> dict:
    """Única porta de decisão do HITL (CLI e API).

    Sem pendência -> 409. Pendência expirada -> é encerrada como REJEITADA e responde 410:
    uma aprovação velha não pode executar ação de escrita.
    """
    if pending_interrupt(thread_id, app) is None:
        raise ApprovalError(409, f"Thread {thread_id} não tem aprovação pendente.")
    if approved and approval_expired(thread_id, app):
        logging.getLogger("agent").warning("approval_expired", extra={"thread_id": thread_id})
        result = resume(thread_id, False, app=app)
        raise ApprovalError(410, f"A aprovação da thread {thread_id} expirou (mais de "
                                 f"{config.APPROVAL_TTL_MINUTES} min); a ação foi rejeitada e "
                                 "nada foi executado. Abra uma nova solicitação.", result)
    return resume(thread_id, approved, app=app)


def cleanup(days: int | None = None, checkpointer=None, now: datetime | None = None) -> list[str]:
    """Apaga do checkpointer as threads cuja última atividade é mais antiga que `days`."""
    days = config.CHECKPOINT_RETENTION_DAYS if days is None else days
    if checkpointer is None:
        from checkpoint import get_checkpointer
        checkpointer = get_checkpointer()
    cutoff = (now or datetime.now(timezone.utc)) - timedelta(days=days)
    last: dict[str, datetime] = {}
    for tup in checkpointer.list(None):
        tid = tup.config["configurable"]["thread_id"]
        ts = datetime.fromisoformat(tup.checkpoint["ts"])
        ts = ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)
        last[tid] = max(ts, last.get(tid, ts))
    old = sorted(tid for tid, ts in last.items() if ts < cutoff)
    for tid in old:
        checkpointer.delete_thread(tid)
    logging.getLogger("agent").info("checkpoint_cleanup", extra={"deleted": len(old), "days": days})
    return old


def inspect(thread_id: str, result: dict, app=None) -> dict:
    """answer, próximo node e payload do interrupt (se houver)."""
    snap = (app or _app()).get_state(_cfg(thread_id))
    interrupts = result.get("__interrupt__") or []
    return {
        "thread_id": thread_id,
        "answer": result.get("answer"),
        "next": list(snap.next),
        "interrupt": interrupts[0].value if interrupts else None,
        "intent": result.get("intent"),
        "entities": result.get("entities"),
        "trace": result.get("trace"),
        "sources": [c["source"] for c in result.get("context") or []],
        "lookup": result.get("lookup"),
        "eligibility": result.get("eligibility"),
        "tool_result": result.get("tool_result"),
        "error": result.get("error"),
    }


def status(thread_id: str, app=None) -> dict:
    snap = (app or _app()).get_state(_cfg(thread_id))
    values = snap.values or {}
    since = pending_since(thread_id, app)
    return {"thread_id": thread_id, "exists": bool(values), "next": list(snap.next),
            "interrupt": pending_interrupt(thread_id, app),
            "pending_since": since.isoformat() if since else None,
            "approval_expired": approval_expired(thread_id, app),
            "intent": values.get("intent"),
            "answer": values.get("answer"), "trace": values.get("trace"),
            "tool_result": values.get("tool_result")}


def _print(obj: dict) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2, default=str))


def demo() -> None:
    t = uuid.uuid4().hex[:6]

    def show(tid, message):
        out = inspect(tid, run(message, tid))
        _print(out)
        return out

    show(f"demo-order-{t}", "Onde está o pedido ORD-2026-10012?")
    show(f"demo-ship-{t}", "Onde está a entrega do pedido 10001? Qual a transportadora?")
    show(f"demo-policy-{t}", "Posso devolver item usado?")
    tid = f"demo-refund-{t}"
    show(tid, "Quero o reembolso do pedido ORD-2026-10012, veio com defeito.")
    refund = inspect(tid, resume(tid, True))
    _print(refund)
    ref_id = (refund.get("tool_result") or {}).get("refund_id")
    if ref_id:  # A1: o reembolso criado é encontrado na API pela tool get_refund
        show(f"demo-refstatus-{t}", f"Qual o status do reembolso {ref_id}?")
    tid = f"demo-return-{t}"
    show(tid, "Quero devolver a cadeira do pedido 10005, não serviu.")  # 1ª vez: abre; depois: já aberta
    if pending_interrupt(tid):
        _print(inspect(tid, resume(tid, True)))


# ----------------------------------------------------------------- bench (opção C)
BENCH = [
    ("pedido", "Onde está o pedido ORD-2026-10012?", None),
    ("rastreio", "Onde está a entrega do pedido 10001?", None),
    ("politica", "Posso devolver item usado?", None),
    ("status_reembolso", "Qual o status do reembolso REF-10007?", None),
    ("devolucao_nao_entregue", "Quero devolver o notebook do pedido 10001", None),
    ("devolucao_ja_aberta", "Quero devolver o Quantum Buds Pro do pedido 10005", False),
    ("devolucao_fora_do_prazo", "Quero devolver a cama do pedido 10007", None),
    ("devolucao_cadeira", "Quero devolver a cadeira do pedido 10005", False),
    ("reembolso", "Quero reembolso do pedido ORD-2026-10012, veio com defeito", False),
    ("sem_evidencia", "Vocês vendem ingressos para shows?", None),
]


def bench(rounds: int = 2, out_path: str = "docs/metricas.md") -> str:
    """Roda cenários reais (API + LLM). Ações de escrita são REJEITADAS no HITL: nada é gravado."""
    import metrics
    from graph import build_graph
    metrics.reset()
    app, rows = build_graph(), []          # memória: o bench não precisa persistir
    for r in range(rounds):
        for name, message, approve in BENCH:
            tid = f"bench-{name}-{r}-{uuid.uuid4().hex[:4]}"
            try:
                out = run(message, tid, app=app)
                if approve is not None and out.get("__interrupt__"):
                    out = resume(tid, approve, app=app)
            except Exception as exc:  # noqa: BLE001
                out = {"trace": ["ERRO"], "answer": f"{type(exc).__name__}: {exc}"}
            if (out.get("error") or {}).get("error_code") == "llm_unavailable":
                out["answer"] = f"[llm_unavailable em {out['error']['path']}] {out['answer']}"
            rows.append((name, " → ".join(out.get("trace") or []), (out.get("answer") or "")[:90]))
    md = [f"# Métricas do agente — {datetime.now():%Y-%m-%d %H:%M}", "",
          f"{rounds} rodada(s) × {len(BENCH)} cenários, API do grupo + LLM reais "
          f"(modelo `{config.optional('LLM_MODEL', '-')}`). Ações de escrita rejeitadas no HITL.",
          "", metrics.summary_markdown(), "### Cenários", "",
          "| Cenário | Trace | Resposta (início) |", "|---|---|---|"]
    md += [f"| {n} | {t} | {a.replace('|', '/')} |" for n, t, a in rows[:len(BENCH)]]
    text = "\n".join(md) + "\n"
    path = config.BASE_DIR / out_path
    path.parent.mkdir(exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return text


# ----------------------------------------------------------------- FastAPI
class ChatIn(BaseModel):
    message: str
    thread_id: str | None = None


class ApproveIn(BaseModel):
    approved: bool


LOOPBACK = {"127.0.0.1", "localhost", "::1"}


def create_api(app=None, api_key: str | None = None):
    """api_key (padrão: AGENT_API_KEY) é exigida no header X-API-Key, exceto em /health.

    Sem chave a API fica aberta: `serve` só permite isso em bind local (ver serve()).
    """
    from fastapi import Depends, FastAPI, Header, HTTPException

    key = config.AGENT_API_KEY if api_key is None else api_key

    def require_key(x_api_key: str | None = Header(default=None)):
        if key and not hmac.compare_digest((x_api_key or "").encode(), key.encode()):
            raise HTTPException(401, "X-API-Key ausente ou inválida.")

    api = FastAPI(title="Quantum Agent")
    auth = [Depends(require_key)]

    @api.post("/chat", dependencies=auth)
    def chat(body: ChatIn):
        tid = body.thread_id or uuid.uuid4().hex
        return inspect(tid, run(body.message, tid, app=app), app=app)

    @api.post("/approve/{thread_id}", dependencies=auth)
    def approve(thread_id: str, body: ApproveIn):
        try:
            return inspect(thread_id, decide(thread_id, body.approved, app=app), app=app)
        except ApprovalError as exc:
            raise HTTPException(exc.status, exc.message) from None

    @api.get("/threads/{thread_id}", dependencies=auth)
    def thread(thread_id: str):
        st = status(thread_id, app)
        if not st["exists"]:
            raise HTTPException(404, f"Thread {thread_id} não encontrada.")
        return st

    @api.get("/health")
    def health():
        return {"ok": True, "checkpoint": config.CHECKPOINT_URL.split(":")[0]}

    return api


def serve(host: str = "127.0.0.1", port: int = 8000) -> None:
    if not config.AGENT_API_KEY and host not in LOOPBACK:
        raise config.ConfigError(f"serve em {host} exige AGENT_API_KEY no .env: sem ela qualquer "
                                 "pessoa na rede poderia aprovar reembolsos em /approve.")
    if not config.AGENT_API_KEY:
        logging.getLogger("agent").warning("api_sem_autenticacao", extra={"host": host})
    import uvicorn
    uvicorn.run(create_api(), host=host, port=port)


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="Quantum Commerce agent (LangGraph)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("chat"); c.add_argument("message"); c.add_argument("--thread", default=None)
    c.add_argument("--scenario", choices=["server_error", "timeout", "not_found"])
    c.add_argument("--approve", choices=["yes", "no", "later"],
                   help="resposta ao HITL; 'later' deixa pendente para `approve` em outro processo")
    a = sub.add_parser("approve"); a.add_argument("thread"); a.add_argument("decision", choices=["yes", "no"])
    s = sub.add_parser("status"); s.add_argument("thread")
    b = sub.add_parser("bench"); b.add_argument("--rounds", type=int, default=2)
    cl = sub.add_parser("cleanup"); cl.add_argument("--days", type=int, default=None,
                                                     help="padrão: CHECKPOINT_RETENTION_DAYS")
    sv = sub.add_parser("serve"); sv.add_argument("--host", default="127.0.0.1")
    sv.add_argument("--port", type=int, default=8000)
    for name in ("demo", "graph", "tools"):
        sub.add_parser(name)
    args = ap.parse_args(argv)

    setup_logging()
    if args.cmd == "tools":
        from tools.registry import spec_markdown
        print(spec_markdown())
        return
    if args.cmd == "graph":
        from graph import build_graph
        print(build_graph().get_graph().draw_mermaid())
        return
    config.check_all()
    if args.cmd == "chat":
        tid = args.thread or uuid.uuid4().hex[:8]
        out = inspect(tid, run(args.message, tid, args.scenario))
        _print(out)
        if out["interrupt"] and args.approve != "later":
            ans = args.approve or input("\nAprovar a ação acima? [s/N] ").strip().lower()
            _print(inspect(tid, resume(tid, ans in ("s", "sim", "y", "yes"))))
        elif out["interrupt"]:
            print(f"\nPendente. Retome depois com: python agent.py approve {tid} yes|no",
                  file=sys.stderr)
    elif args.cmd == "approve":
        try:
            _print(inspect(args.thread, decide(args.thread, args.decision == "yes")))
        except ApprovalError as exc:
            sys.exit(f"{exc.message} (checkpoint: {config.CHECKPOINT_URL})")
    elif args.cmd == "cleanup":
        old = cleanup(args.days)
        print(f"{len(old)} thread(s) removida(s)" + (": " + ", ".join(old) if old else ""))
    elif args.cmd == "status":
        _print(status(args.thread))
    elif args.cmd == "demo":
        demo()
    elif args.cmd == "bench":
        print(bench(args.rounds))
    elif args.cmd == "serve":
        serve(args.host, args.port)


if __name__ == "__main__":
    main()
