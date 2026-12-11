"""A live collection whose vector width disagrees with its model is refused (AF-270).

## The failure this exists to make impossible

`ensure_collection` was create-if-absent and nothing more, and there is no `recreate_collection`
anywhere in this repository — so a collection created at 384 dimensions stayed 384 whatever the
code later believed. Moving one collection to a model of another width (the 1024-dim
`multilingual-e5-large` is a real candidate) would then have produced the worst failure shape
this system can produce:

1. every `Upsert` rejected by Qdrant with a 400;
2. `analysis_worker.storage` catching it as best-effort and logging a warning;
3. the analysis **reporting success having written zero vectors**;
4. search continuing to answer from the previous model's vectors, at the previous model's
   cosines, forever.

Nothing in that sequence looks wrong from the outside. The collection has the right name, the
right point count and the right payloads. Only the numbers are meaningless.

## Why the gate drives `ensure_collection` and not a helper

The refusal has to happen on the path the product actually takes, which is
`Upsert → servicer._ensure → repository.ensure_collection`. A test of a private comparison
helper would pass while the comparison was never reached — and "the check exists but nothing
calls it" is the shape of the vacuous gate this project has already been bitten by
(AM-1.5.b).

The width the collection is compared against is read from
`ai_council_shared.embedding_model`, never written down here. A gate that repeated `384` would
have to be edited by the same person making the change it is supposed to catch.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from ai_council_shared import embedding_model
from ai_council_shared.embedding_model import EmbeddingModel, model_for
from ai_council_shared.vector_collections import CODE_ELEMENTS
from vector_service.repository import QdrantRepository, VectorDimensionMismatchError

WIDER = "__wider_model__"


@pytest.fixture
def a_collection_on_a_wider_model() -> Iterator[str]:
    """A collection whose registered model is wider than anything a stand would hold."""
    embedding_model._MODEL_BY_COLLECTION[WIDER] = EmbeddingModel(  # noqa: SLF001
        name="test/wide", dim=1024,
    )
    try:
        yield WIDER
    finally:
        embedding_model._MODEL_BY_COLLECTION.pop(WIDER, None)  # noqa: SLF001


def _client(*, existing: tuple[str, ...], live_width: int | None) -> AsyncMock:
    client = AsyncMock()
    collections = AsyncMock()
    collections.collections = [type("C", (), {"name": name})() for name in existing]
    client.get_collections = AsyncMock(return_value=collections)
    client.scroll = AsyncMock(return_value=([], None))

    info = AsyncMock()
    info.config.params.vectors.size = live_width
    client.get_collection = AsyncMock(return_value=info)
    return client


def _repo(client: AsyncMock) -> QdrantRepository:
    repo = QdrantRepository()
    repo._client = client  # type: ignore[assignment]  # noqa: SLF001 — the seam this file drives
    return repo


class TestAMismatchIsRefused:
    @pytest.mark.asyncio
    async def test_a_narrower_live_collection_stops_the_write(
        self, a_collection_on_a_wider_model: str,
    ) -> None:
        client = _client(existing=(a_collection_on_a_wider_model,), live_width=384)
        with pytest.raises(VectorDimensionMismatchError) as raised:
            await _repo(client).ensure_collection(a_collection_on_a_wider_model)

        message = str(raised.value)
        assert "384" in message and "1024" in message, (
            "the refusal must name BOTH widths: the operator's next action is deciding which "
            f"of the two is wrong, and this said only {message!r}"
        )
        client.create_collection.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_the_matching_case_is_silent(self) -> None:
        """The control. Without it a check that refused everything would pass the test above."""
        client = _client(existing=(CODE_ELEMENTS,), live_width=model_for(CODE_ELEMENTS).dim)
        await _repo(client).ensure_collection(CODE_ELEMENTS)
        client.create_collection.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_an_explicit_width_is_what_gets_compared(self) -> None:
        """A caller that names a width is asking for that width, not for the model's.

        `ensure_collection(name, vector_size=N)` exists for callers that store something other
        than an embedding of this model — the token-fusion harness seeds 1-dimensional dummies
        because `text_search` is a payload filter that never reads the vector. Comparing those
        against the model would refuse a legitimate collection.
        """
        client = _client(existing=(CODE_ELEMENTS,), live_width=1)
        await _repo(client).ensure_collection(CODE_ELEMENTS, vector_size=1)
        client.create_collection.assert_not_awaited()


class TestAnUnreadableWidthIsNotAMismatch:
    @pytest.mark.asyncio
    async def test_a_width_that_cannot_be_read_lets_the_call_through(
        self, a_collection_on_a_wider_model: str,
    ) -> None:
        """An unreadable config is a Qdrant problem, and calling it a model mismatch would send
        the reader after the wrong thing. The upsert then reports the real fault."""
        client = _client(existing=(a_collection_on_a_wider_model,), live_width=None)
        client.get_collection = AsyncMock(side_effect=RuntimeError("qdrant said no"))
        await _repo(client).ensure_collection(a_collection_on_a_wider_model)

    @pytest.mark.asyncio
    async def test_a_collection_being_created_is_not_checked(self) -> None:
        """Nothing to disagree with yet — and `get_collection` on an absent name would raise."""
        client = _client(existing=(), live_width=None)
        await _repo(client).ensure_collection("fresh")
        client.create_collection.assert_awaited_once()


class TestTheRefusalNamesAMeansThatEXISTS:
    """The `Next step:` has now been wrong in BOTH directions, which is why this is a gate.

    ```
    until 2026-08-27   "an operator action with a runbook"    the runbook did not exist
    on   2026-08-27    "no tool exists for either half yet"   true, measured, and correct
    since              the tool was built and the sentence still denied it
    ```

    The second wrong version was CAUSED by fixing the first: a message about the reader's
    options is a claim, and it ages hardest right after somebody removes the limit it names.
    Neither version could be caught by reading the message — both were fluent, specific and
    plausible. What separates them is whether the thing named is on disk, so that is what is
    asserted, against the filesystem rather than against a remembered path.

    This is deliberately NOT a check that the message contains some expected sentence. Such a
    check is written by the same person who wrote the sentence, so it cannot disagree with it
    — the failure `a-fixture-standing-in-for-another-component-s-output` names. The filesystem
    is the other side of the seam.
    """

    @pytest.mark.asyncio
    async def test_every_script_the_refusal_names_is_on_disk(
        self, a_collection_on_a_wider_model: str,
    ) -> None:
        client = _client(existing=(a_collection_on_a_wider_model,), live_width=384)
        with pytest.raises(VectorDimensionMismatchError) as raised:
            await _repo(client).ensure_collection(a_collection_on_a_wider_model)
        message = str(raised.value)

        named = set(re.findall(r"scripts/[\w./-]+\.py", message))
        assert named, (
            "the refusal names no tool at all. An operator who trips this has to re-dimension "
            "a collection and needs the one command that starts it; a refusal that names "
            "nothing sends them to read source. Message was: " + message
        )

        root = Path(__file__).resolve().parents[3]
        missing = sorted(path for path in named if not (root / path).exists())
        assert not missing, (
            f"the refusal points at {missing}, which does not exist under {root}. A pointer to "
            "a missing file is worse than naming nothing: it reads as a pointer and sends the "
            "reader looking. This exact defect shipped twice before this gate existed."
        )
