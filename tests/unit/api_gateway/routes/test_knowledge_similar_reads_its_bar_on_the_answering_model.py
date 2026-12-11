"""`/knowledge-similar` takes what "similar" MEANS and reads it on the model that answered (ADR-199).

The route used to take a cosine (`min_score`) from its caller. A cosine is a number on one model's
scale, and the caller cannot know which model will answer: during a move between models the registry
and the generation serving the index disagree. So the caller names the bar (`duplicate` / `relevance`),
the route resolves its number by the answer's `model`, and the answer carries both back — a caller
comparing a score with a bar of its own (`store_knowledge`'s likely-duplicate line) needs the scale.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from ai_council_proto.ai_council.common.v1 import Fqn
from ai_council_proto.ai_council.vector.v1 import SearchResponse, SearchResult
from ai_council_shared import embedding_model
from ai_council_shared.embedding_model import BGE_SMALL_EN, MULTILINGUAL_E5_LARGE, EmbeddingModel
from ai_council_shared.retrieval_floors import (
    duplicate_warning_floor_for_model,
    relevance_floor_for_model,
)
from ai_council_shared.vector_collections import KNOWLEDGE_COLLECTION

#: 0.75 clears bge-small's "similar entries" bar (0.70) and not e5-large's (0.84); 0.66 clears
#: bge-small's relevance floor (0.62) and not its duplicate bar.
_ROWS = [("p::knowledge/note/close", 0.75), ("p::knowledge/note/related", 0.66)]


async def _ask(model: str, *, query: dict[str, str] | None = None, bar: str = "duplicate") -> dict[str, Any]:
    from api_gateway.routes.knowledge import find_similar_knowledge

    async def search(request: Any) -> SearchResponse:  # noqa: ANN401 — the stub's signature
        return SearchResponse(
            results=[SearchResult(fqn=Fqn(value=f), score=s) for f, s in _ROWS], model=model,
        )

    request: Any = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(grpc_pool=SimpleNamespace(
            vector=SimpleNamespace(search=search),
        ))),
        state=SimpleNamespace(user_id="u"),
        query_params=query or {"q": "x"},
    )
    return await find_similar_knowledge(request, "p", q="x", limit=5, bar=bar, must_mention="")  # type: ignore[arg-type]


@pytest.fixture(autouse=True)
def _everyone_may_see(monkeypatch: pytest.MonkeyPatch) -> None:
    """Visibility is ADR-126's and has its own gates; this file is about the bar."""
    async def keep_all(  # noqa: ANN401
        _request: Any, _project_id: str, rows: list[Any], _point_of: Any,  # noqa: ANN401
        *, line: Any,  # noqa: ANN401, ARG001
    ) -> list[Any]:
        return rows

    monkeypatch.setattr("api_gateway.routes.knowledge.keep_visible_knowledge", keep_all)


@pytest.mark.asyncio
async def test_the_duplicate_bar_is_the_answering_models() -> None:
    on_bge = await _ask(BGE_SMALL_EN.name)
    on_e5 = await _ask(MULTILINGUAL_E5_LARGE.name)

    assert [r["fqn"] for r in on_bge["results"]] == ["p::knowledge/note/close"]
    assert on_e5["results"] == [], "an e5 answer was read on bge-small's scale"
    assert (on_bge["model"], on_bge["floor"]) == (
        BGE_SMALL_EN.name, duplicate_warning_floor_for_model(BGE_SMALL_EN.name),
    )
    assert (on_e5["model"], on_e5["floor"]) == (
        MULTILINGUAL_E5_LARGE.name, duplicate_warning_floor_for_model(MULTILINGUAL_E5_LARGE.name),
    )


@pytest.mark.asyncio
async def test_the_relevance_bar_is_a_different_question() -> None:
    answer = await _ask(BGE_SMALL_EN.name, bar="relevance")

    assert [r["fqn"] for r in answer["results"]] == ["p::knowledge/note/close", "p::knowledge/note/related"]
    assert answer["floor"] == relevance_floor_for_model(BGE_SMALL_EN.name)


@pytest.mark.asyncio
@pytest.mark.parametrize(("registered", "expected"), [
    (BGE_SMALL_EN, ["p::knowledge/note/close"]),
    (MULTILINGUAL_E5_LARGE, []),
])
async def test_an_answer_that_names_no_model_is_read_on_the_registrys(
    monkeypatch: pytest.MonkeyPatch, registered: EmbeddingModel, expected: list[str],
) -> None:
    """A server older than generations names nothing; the registry was then the only model —
    whichever model it names, pinned here on both sides rather than read from today's value."""
    monkeypatch.setitem(embedding_model._MODEL_BY_COLLECTION, KNOWLEDGE_COLLECTION, registered)  # noqa: SLF001

    answer = await _ask("")

    assert (answer["model"], answer["floor"]) == (registered.name, duplicate_warning_floor_for_model(registered.name))
    assert [r["fqn"] for r in answer["results"]] == expected


def test_a_caller_still_sending_a_cosine_is_refused_by_the_gateway() -> None:
    """Not quietly given the duplicate bar: a hook asking at 0.62 was asking about relevance.

    The refusal is the gateway's one mechanism for an undeclared parameter (`strict_query`, its
    own gate in `test_an_unknown_query_parameter_is_refused.py`), so what this pins is the half
    that is the route's: it declares `bar` and no longer declares `min_score`.
    """
    from api_gateway.main import create_app
    from api_gateway.response_fidelity import _api_routes
    from api_gateway.strict_query import _declared

    [route] = [
        r for r in _api_routes(create_app()) if r.path.endswith("/{project_id}/knowledge-similar")
    ]
    declared = _declared(route.dependant)
    assert "bar" in declared
    assert "min_score" not in declared, "a cosine from the caller would be read on no model's scale"
