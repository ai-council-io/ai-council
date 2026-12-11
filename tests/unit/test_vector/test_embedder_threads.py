"""Unit tests for embedding thread resolution.

ONNX Runtime oversubscribes when it grabs every core for the short texts this
pipeline embeds. ``_resolve_embedding_threads`` caps the intra-op thread count
at the measured sweet spot (``min(8, cpu_count)``) unless explicitly overridden.
"""

from __future__ import annotations

import pytest
from vector_service import embedder
from vector_service.config import settings


@pytest.fixture
def restore_threads():
    """Restore the global ``embedding_threads`` setting after each test."""
    original = settings.embedding_threads
    yield
    settings.embedding_threads = original


def test_auto_caps_at_eight_on_many_core_host(monkeypatch, restore_threads):
    """Auto (0) resolves to min(8, cpu_count); many-core host caps at 8."""
    settings.embedding_threads = 0
    monkeypatch.setattr(embedder.os, "cpu_count", lambda: 16)
    assert embedder._resolve_embedding_threads() == 8


def test_auto_uses_all_cores_on_small_host(monkeypatch, restore_threads):
    """Auto (0) on a host with fewer than 8 cores uses all of them."""
    settings.embedding_threads = 0
    monkeypatch.setattr(embedder.os, "cpu_count", lambda: 4)
    assert embedder._resolve_embedding_threads() == 4


def test_auto_falls_back_when_cpu_count_unknown(monkeypatch, restore_threads):
    """``os.cpu_count()`` may return None; auto then falls back to 8."""
    settings.embedding_threads = 0
    monkeypatch.setattr(embedder.os, "cpu_count", lambda: None)
    assert embedder._resolve_embedding_threads() == 8


def test_explicit_override_is_honoured(monkeypatch, restore_threads):
    """A positive override is passed through verbatim, ignoring cpu_count."""
    settings.embedding_threads = 12
    monkeypatch.setattr(embedder.os, "cpu_count", lambda: 16)
    assert embedder._resolve_embedding_threads() == 12
