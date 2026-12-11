"""Bounding how many embedding models one sweep keeps resident.

`vector_service.embedder.Embedder._models` caches a loaded `TextEmbedding` by name and NEVER
evicts. That is right for a service, which uses one or two models for its whole life and would
pay a multi-second load on every request otherwise. It is wrong for a sweep that walks four
candidates in one process: the run's cost becomes the SUM of every candidate's resident session
rather than the max.

Measured 2026-08-27 on the development stand — `test_the_language_boundary` over four candidates
was killed by the kernel:

    Out of memory: Killed process (pytest) total-vm:22270088kB, anon-rss:14075296kB

`intfloat/multilingual-e5-large` alone is 12.8 GB, on a 30 GB machine already hosting the compose
stack. **An OOM kill leaves no output at all**, so the symptom is a non-zero exit over an EMPTY
log — indistinguishable from a hang and from a swallowed exception. `journalctl -k | grep "Killed
process"` separates the three in one command; nothing in the test can report its own kill.

This lives in one module because both sweeps that walk models need it, and two copies of one idea
drift apart without either looking wrong.
"""

from __future__ import annotations

import gc
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

#: fastembed's notice that `paraphrase-multilingual-MiniLM-L12-v2` pools by MEAN rather than CLS.
#: It announces a change relative to fastembed 0.5.1; this repository has locked 0.7.4 and then
#: 0.8.0 (`git log -- uv.lock`), both after the change, so every number recorded for this
#: candidate — `knowledge/note/8075a89a09e54fa6bd73ca871958e761` — was measured under
#: mean pooling, which is also the model card's own. The notice is about someone else's upgrade,
#: and it fires on every sweep that loads the candidate. Filtered by its exact text, in the two
#: sweeps that load it, so any OTHER warning from the embedder still shows.
CANDIDATE_POOLING_NOTICE = (
    "ignore:The model sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2 now uses "
    "mean pooling instead of CLS embedding:UserWarning"
)


@contextmanager
def resident_only_here(embedder: Any, model: Any) -> Iterator[None]:
    """Drop ``model``'s session from ``embedder``'s cache when the block ends — if the block
    loaded it.

    The cache is left as the block found it. A model that was resident BEFORE — the service's
    own model, warmed by a module-scoped fixture that every other test in the file shares — is
    not the sweep's to evict: evicting it made `Embedder.is_ready` false for the rest of the
    module (`all` models in use must be loaded), and `test_the_model_is_the_one_the_services_use`
    went red in the full run while passing alone. Measured 2026-09-22 by running the two classes
    in file order. What the sweep bounds is what IT loads, which is where the OOM came from.

    Reaching into the private cache is deliberate and is the same idiom as the registry patching
    beside it: a sweep drives the production objects rather than copying them, so what it
    measures is what the product does.
    """
    models = embedder._models  # noqa: SLF001 — the cache this sweep must bound
    was_resident = model.name in models
    try:
        yield
    finally:
        if not was_resident:
            models.pop(model.name, None)
            gc.collect()
