"""Parte 3: ingestão com source/version, chunks com overlap e corte por relevância."""
from types import SimpleNamespace

import config
from kb import index


LAB_VERSION, FINAL_VERSION = "2026-01-01", "2026-12-10"


def test_chunks_tem_source_e_version():
    chunks = index.load_chunks()
    sources = {c.metadata["source"] for c in chunks}
    assert len(sources) == 24 and "POL-RETURN-001" in sources       # 20 do lab + 4 novas
    assert all(c.metadata["source"].startswith("POL-") for c in chunks)
    for c in chunks:
        new = c.metadata["source"].startswith("POL-OPS-")
        assert c.metadata["version"] == (FINAL_VERSION if new else LAB_VERSION)


def test_politicas_novas_tem_origem_e_referencias_validas():
    """Opção B: nenhuma política sem fonte; as relacionadas existem na KB."""
    docs = {p.stem: index.parse_doc(p)[0] for p in config.KB_DOCS_DIR.glob("*.md")}
    novas = {k: v for k, v in docs.items() if k.startswith("POL-OPS-")}
    assert set(novas) == {"POL-OPS-TRACK-001", "POL-OPS-REFUND-001", "POL-OPS-RETURN-001",
                          "POL-OPS-CANCEL-001"}
    for name, meta in novas.items():
        assert meta["source"] == name and meta["origin"].startswith("Swagger Quantum Commerce API")
        for rel in meta["related"].split(","):
            assert rel.strip() in docs, (name, rel)


def test_search_policy_corta_abaixo_do_minimo(monkeypatch):
    docs = [(SimpleNamespace(page_content="a", metadata={"source": "POL-A", "version": "1"}), 0.81),
            (SimpleNamespace(page_content="b", metadata={"source": "POL-B", "version": "1"}), 0.40)]
    store = SimpleNamespace(similarity_search_with_relevance_scores=lambda q, k: docs)
    monkeypatch.setattr(index, "get_store", lambda: store)
    assert [d["source"] for d in index.search_policy("x", min_score=0.6)] == ["POL-A"]
    assert index.search_policy("x", min_score=0.9) == []          # sem evidência -> vazio


def test_diagnostico_marca_o_que_o_agente_descartaria(monkeypatch):
    docs = [(SimpleNamespace(page_content="a", metadata={"source": "POL-A", "version": "1"}), 0.81),
            (SimpleNamespace(page_content="b", metadata={"source": "POL-B", "version": "1"}), 0.40)]
    store = SimpleNamespace(similarity_search_with_relevance_scores=lambda q, k: docs)
    monkeypatch.setattr(index, "get_store", lambda: store)
    scored = index.search_scored("x", min_score=0.6)
    assert [(h["source"], kept) for h, kept in scored] == [("POL-A", True), ("POL-B", False)]
