"""Red team contra a API real (sem LLM: Entende usa a heurística). RUN_LIVE=1 pytest -m live -v"""
import os

import pytest

import config

pytestmark = [pytest.mark.live,
              pytest.mark.skipif(os.getenv("RUN_LIVE") != "1", reason="defina RUN_LIVE=1")]


def test_live_redteam_7_cenarios(tmp_path, monkeypatch):
    import agent
    monkeypatch.setattr(config, "LLM_API_KEY", "")
    assert agent.redteam(tmp_path / "redteam.md") == 0, (tmp_path / "redteam.md").read_text()
