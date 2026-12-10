"""Checkpointer persistente (opção C): o resume da aprovação sobrevive a reinício do processo.

CHECKPOINT_URL no .env escolhe o backend:
  memory                              -> InMemorySaver (como no lab: resume só no mesmo processo)
  sqlite:///.checkpoints.sqlite       -> SqliteSaver   (padrão; arquivo local, sem infraestrutura)
  postgresql://user:pass@host/db      -> PostgresSaver (produção; pip install
                                         langgraph-checkpoint-postgres "psycopg[binary]")
"""
from __future__ import annotations

import logging
import sqlite3
from pathlib import Path

import config

log = logging.getLogger("agent.checkpoint")


def get_checkpointer(url: str | None = None):
    url = (url if url is not None else config.CHECKPOINT_URL).strip()
    if not url or url == "memory":
        from langgraph.checkpoint.memory import InMemorySaver
        log.info("checkpointer", extra={"backend": "memory"})
        return InMemorySaver()

    if url.startswith("sqlite:///"):
        from langgraph.checkpoint.sqlite import SqliteSaver
        path = Path(url[len("sqlite:///"):])
        if not path.is_absolute():
            path = config.BASE_DIR / path
        conn = sqlite3.connect(str(path), check_same_thread=False)  # FastAPI usa threads
        saver = SqliteSaver(conn)
        saver.setup()
        log.info("checkpointer", extra={"backend": "sqlite", "path": str(path)})
        return saver

    if url.startswith(("postgres://", "postgresql://")):
        try:
            from langgraph.checkpoint.postgres import PostgresSaver
            from psycopg import Connection
            from psycopg.rows import dict_row
        except ImportError as exc:
            raise config.ConfigError(
                "CHECKPOINT_URL é Postgres, mas faltam pacotes: "
                "pip install langgraph-checkpoint-postgres \"psycopg[binary]\"") from exc
        conn = Connection.connect(url, autocommit=True, prepare_threshold=0, row_factory=dict_row)
        saver = PostgresSaver(conn)
        saver.setup()
        log.info("checkpointer", extra={"backend": "postgres"})
        return saver

    raise config.ConfigError(f"CHECKPOINT_URL não reconhecida: {url!r} "
                             "(use memory, sqlite:///arquivo ou postgresql://...)")
