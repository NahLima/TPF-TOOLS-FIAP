"""Knowledge Base local (Chroma) com as políticas da Quantum Commerce.

Ingestão:   python -m kb.index --rebuild
Consulta:   python -m kb.index "posso devolver item usado?"
"""
from __future__ import annotations

import argparse
import json
import logging
import re
from functools import lru_cache
from pathlib import Path

import config

log = logging.getLogger("agent.kb")

COLLECTION = "quantum_policies"
CHUNK_SIZE = 500
CHUNK_OVERLAP = 80


@lru_cache(maxsize=1)
def get_embeddings():
    from langchain_openai import OpenAIEmbeddings
    return OpenAIEmbeddings(
        base_url=config.require("LLM_BASE_URL"),
        api_key=config.require("LLM_API_KEY"),
        model=config.require("EMBEDDING_MODEL"),
        check_embedding_ctx_length=False,  # gateway não-OpenAI: envia texto, não tokens
        chunk_size=100,                     # lote máximo por chamada
    )


@lru_cache(maxsize=1)
def get_store():
    from langchain_chroma import Chroma
    return Chroma(
        collection_name=COLLECTION,
        embedding_function=get_embeddings(),
        persist_directory=config.CHROMA_DIR,
        collection_metadata={"hnsw:space": "cosine"},  # relevance = 1 - distância cosseno
    )


# ----------------------------------------------------------------- leitura dos docs
def parse_doc(path: Path) -> tuple[dict, str]:
    """Front-matter simples (chave: valor entre ---) + corpo."""
    text = path.read_text(encoding="utf-8")
    meta: dict = {"source": path.stem, "version": "1"}
    m = re.match(r"^---\n(.*?)\n---\n(.*)$", text, re.S)
    if m:
        for line in m.group(1).splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                meta[k.strip()] = v.strip()
        text = m.group(2)
    return meta, text.strip()


def load_chunks(docs_dir: Path = config.KB_DOCS_DIR):
    from langchain_core.documents import Document
    from langchain_text_splitters import RecursiveCharacterTextSplitter

    splitter = RecursiveCharacterTextSplitter(chunk_size=CHUNK_SIZE, chunk_overlap=CHUNK_OVERLAP)
    chunks = []
    for path in sorted(docs_dir.glob("*.md")):
        meta, body = parse_doc(path)
        title = meta.get("title", "")
        for i, piece in enumerate(splitter.split_text(body)):
            content = f"{title}\n{piece}" if title else piece
            chunks.append(Document(page_content=content, metadata={**meta, "chunk": i}))
    return chunks


def rebuild() -> int:
    store = get_store()
    existing = store.get()["ids"]
    if existing:
        store.delete(ids=existing)
    chunks = load_chunks()
    ids = [f"{d.metadata['source']}::v{d.metadata['version']}::{d.metadata['chunk']}" for d in chunks]
    store.add_documents(chunks, ids=ids)
    log.info("kb_rebuilt", extra={"chunks": len(chunks)})
    return len(chunks)


# ----------------------------------------------------------------- tool de retrieval
def _hit(doc, score) -> dict:
    return {"text": doc.page_content, "source": doc.metadata["source"],
            "version": doc.metadata.get("version"), "title": doc.metadata.get("title"),
            "score": round(float(score), 4)}


def search_scored(query: str, k: int = 3, min_score: float | None = None) -> list[tuple[dict, bool]]:
    """Top-k com a decisão do corte: [(hit, usado?)]. É a mesma regra que o agente aplica."""
    min_score = config.KB_MIN_SCORE if min_score is None else min_score
    docs = get_store().similarity_search_with_relevance_scores(query, k=k)
    log.info("kb_search", extra={"query": query[:80],
                                 "hits": sum(score >= min_score for _, score in docs),
                                 "scores": [round(float(s), 3) for _, s in docs]})
    return [(_hit(d, score), score >= min_score) for d, score in docs]


def search_policy(query: str, k: int = 3, min_score: float | None = None) -> list[dict]:
    """Top-k políticas relevantes. Sem evidência suficiente -> lista vazia."""
    return [hit for hit, kept in search_scored(query, k, min_score) if kept]


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    ap = argparse.ArgumentParser()
    ap.add_argument("query", nargs="?")
    ap.add_argument("--rebuild", action="store_true")
    ap.add_argument("--min-score", type=float, default=None)
    a = ap.parse_args()
    if a.rebuild:
        print(f"{rebuild()} chunks indexados em {config.CHROMA_DIR}")
    if a.query:
        min_score = config.KB_MIN_SCORE if a.min_score is None else a.min_score
        scored = search_scored(a.query, min_score=min_score)
        print(f"top-{len(scored)} (corte KB_MIN_SCORE={min_score}; o agente só usa os marcados USADO):")
        for hit, kept in scored:
            tag = "USADO     " if kept else "DESCARTADO"
            print(f"  {tag} {hit['score']:.3f}  {hit['source']}  {hit['text'][:80]!r}")
        used = [hit for hit, kept in scored if kept]
        if not used:
            print("  -> sem evidência: o agente encaminharia para atendimento humano")
        print("\nContexto entregue ao agente:")
        print(json.dumps(used, ensure_ascii=False, indent=1))
