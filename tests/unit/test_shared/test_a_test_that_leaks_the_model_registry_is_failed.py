"""The registry gate (`tests/model_registry_gate.py`) fails a test that leaks, and repairs after it.

Run in a separate pytest over a file written here, so a leaking test is a real one and the gate is
the real plugin — not a call into its functions with a stand-in item.
"""

from __future__ import annotations

import subprocess
import sys
import textwrap
from pathlib import Path

_REPO = Path(__file__).resolve().parents[3]

_SUITE = textwrap.dedent('''
    import pytest
    from ai_council_shared import embedding_model
    from ai_council_shared.embedding_model import MULTILINGUAL_E5_LARGE, model_for
    from ai_council_shared.vector_collections import KNOWLEDGE_COLLECTION

    @pytest.fixture
    def popped_on_exit():
        embedding_model._MODEL_BY_COLLECTION[KNOWLEDGE_COLLECTION] = MULTILINGUAL_E5_LARGE
        yield
        embedding_model._MODEL_BY_COLLECTION.pop(KNOWLEDGE_COLLECTION, None)

    def test_a_leaks(popped_on_exit):
        pass

    def test_b_sees_the_registry_restored():
        assert model_for(KNOWLEDGE_COLLECTION) == MULTILINGUAL_E5_LARGE

    def test_c_through_monkeypatch(monkeypatch):
        monkeypatch.delitem(embedding_model._MODEL_BY_COLLECTION, KNOWLEDGE_COLLECTION)
''')


def test_the_leaking_test_is_failed_by_name_and_the_next_one_finds_the_registry_whole(tmp_path: Path) -> None:
    suite = tmp_path / "test_registry_suite.py"
    suite.write_text(_SUITE, encoding="utf-8")

    run = subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "tests.model_registry_gate", "-p", "no:cacheprovider",
         "-q", "-rE", str(suite)],
        cwd=_REPO, capture_output=True, text=True, timeout=120, check=False,
    )

    out = run.stdout + run.stderr
    assert "ERROR" in out and "test_a_leaks" in out and "left the embedding-model registry changed" in out, out
    assert "3 passed, 1 error" in out, (
        f"the leak must be the one failure: the test after it and the monkeypatch test pass\n{out}"
    )
