"""The gateway's semantic search reads four collections, and each cosine is its own model's (KC-2.26).

The route used to sort the union of the four by raw score. While every collection is embedded by
bge-small-en-v1.5 that is a fair comparison; once `architecture_insights` moves to
multilingual-e5-large its cosines run about 0.18 higher on the same base, and a score sort hands it
the whole page. The order now comes from `ai_council_shared.ranking.order_across_scales`, the one
`ask_question` uses — this drives the ROUTE, because the order is composed there.

Knowledge FQNs here carry no `::knowledge/` segment on purpose: the visibility check asks the graph
only about those, and this test is about order, not about who may see a row.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from ai_council_proto.ai_council.common.v1 import Fqn
from ai_council_proto.ai_council.vector.v1 import SearchResponse, SearchResult
from ai_council_shared import embedding_model
from ai_council_shared.embedding_model import BGE_SMALL_EN, MULTILINGUAL_E5_LARGE, model_for
from ai_council_shared.vector_collections import CODE_ELEMENTS, KNOWLEDGE_COLLECTION

#: Every knowledge cosine above every code cosine, as e5 reads against bge on this base.
_SCORES = {
    KNOWLEDGE_COLLECTION: [("k0", 0.84), ("k1", 0.83), ("k2", 0.82), ("k3", 0.81)],
    CODE_ELEMENTS: [("the-answer", 0.71), ("c2", 0.66)],
}


def _result(fqn: str, score: float) -> SearchResult:
    return SearchResult(fqn=Fqn(value=fqn), text=fqn, score=score)


class _Pool:
    def __init__(self, models: dict[str, str] | None = None) -> None:
        async def search(request: Any) -> Any:
            rows = _SCORES.get(request.collection_name, [])
            return SearchResponse(
                results=[_result(fqn, score) for fqn, score in rows],
                # What a real vector-service names: the serving generation's model (ADR-199).
                model=(models or {}).get(request.collection_name, model_for(request.collection_name).name),
            )

        self.vector = SimpleNamespace(search=search)
        self.graph = SimpleNamespace(
            resolve_entity_files=AsyncMock(return_value=SimpleNamespace(json_payload="{}")),
        )


async def _page(limit: int, models: dict[str, str] | None = None) -> list[str]:
    from api_gateway.routes.search import CollectionFilter, semantic_search

    request: Any = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(grpc_pool=_Pool(models))), state=SimpleNamespace(),
    )
    # Every defaulted parameter explicitly: the handler is called without FastAPI's resolution.
    answer = await semantic_search(
        request, "p-1", q="where is the answer", collection=CollectionFilter.ALL, limit=limit, label="",
    )
    return [row["fqn"] for row in answer["results"]]


@pytest.fixture
def knowledge_registered_on_bge(monkeypatch: pytest.MonkeyPatch) -> None:
    """The registry before KC-2.26: every collection on bge-small. Pinned, not assumed — the
    registry moved knowledge to e5, and a control that read today's registry would stop being one."""
    monkeypatch.delitem(embedding_model._MODEL_BY_COLLECTION, KNOWLEDGE_COLLECTION, raising=False)  # noqa: SLF001


@pytest.mark.asyncio
@pytest.mark.usefixtures("knowledge_registered_on_bge")
async def test_one_model_everywhere_keeps_the_score_order() -> None:
    """CONTROL: one model everywhere, where a score sort is a fair comparison and nothing may move."""
    assert embedding_model.model_for(KNOWLEDGE_COLLECTION) == embedding_model.model_for(CODE_ELEMENTS)

    assert await _page(limit=6) == ["k0", "k1", "k2", "k3", "the-answer", "c2"]


@pytest.mark.asyncio
async def test_a_collection_on_another_model_shares_the_page(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(
        embedding_model._MODEL_BY_COLLECTION,  # noqa: SLF001 — the registry a move edits
        KNOWLEDGE_COLLECTION, MULTILINGUAL_E5_LARGE,
    )

    page = await _page(limit=2)

    assert set(page) == {"k0", "the-answer"}, "the code answer lost the page to a scale"


@pytest.mark.asyncio
@pytest.mark.usefixtures("knowledge_registered_on_bge")
async def test_the_scale_is_the_answering_generations_while_the_registry_still_names_the_old_model() -> None:
    """ADR-199: the registry says bge-small for knowledge while the generation serving it is e5.
    The answer names e5 — and the page is ordered by the answer, not the code."""
    assert embedding_model.model_for(KNOWLEDGE_COLLECTION) == embedding_model.model_for(CODE_ELEMENTS)

    page = await _page(limit=2, models={KNOWLEDGE_COLLECTION: MULTILINGUAL_E5_LARGE.name})

    assert set(page) == {"k0", "the-answer"}, "the registry, not the answer, decided the scale"


@pytest.mark.asyncio
async def test_mid_move_the_old_generation_still_answers_on_its_own_scale() -> None:
    """The real direction of KC-2.26: the registry already names e5 for knowledge, the move is
    still building, and bge-small answers. One scale on the page — the score order stands."""
    assert model_for(KNOWLEDGE_COLLECTION) == MULTILINGUAL_E5_LARGE

    page = await _page(limit=2, models={KNOWLEDGE_COLLECTION: BGE_SMALL_EN.name})

    assert page == ["k0", "k1"], "the registry, not the answer, decided the scale"
