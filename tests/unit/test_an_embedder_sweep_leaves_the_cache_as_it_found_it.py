"""`resident_only_here` bounds what a model sweep loads, and evicts nothing it did not load.

The helper lives with the integration sweeps (`tests/integration/embedder_residency.py`), and its
failure showed up one class away from its cause: a sweep over candidate models evicted the
service's own model, pre-warmed by a module-scoped fixture, and the NEXT test in the module found
`Embedder.is_ready` false. Pinned here without loading a model: the contract is about the cache,
and a cache is a dict.
"""
from __future__ import annotations

from types import SimpleNamespace

from tests.integration.embedder_residency import resident_only_here


def _embedder(**resident: object) -> SimpleNamespace:
    return SimpleNamespace(_models=dict(resident))


def test_a_model_the_block_loaded_is_dropped_when_it_ends() -> None:
    """The bound the helper exists for: four candidates must not stay resident together."""
    embedder = _embedder()
    model = SimpleNamespace(name="candidate")

    with resident_only_here(embedder, model):
        embedder._models["candidate"] = object()

    assert "candidate" not in embedder._models


def test_a_model_resident_before_the_block_stays_resident() -> None:
    """The service model the fixture warmed is not the sweep's to evict."""
    session = object()
    embedder = _embedder(service=session)
    model = SimpleNamespace(name="service")

    with resident_only_here(embedder, model):
        pass

    assert embedder._models.get("service") is session


def test_other_resident_models_are_untouched() -> None:
    session = object()
    embedder = _embedder(service=session)

    with resident_only_here(embedder, SimpleNamespace(name="candidate")):
        embedder._models["candidate"] = object()

    assert embedder._models == {"service": session}
