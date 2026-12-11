"""The token-search read surface (AM-13.2.b wiring).

The path between literal `grep_code` and semantic search: whole-token matching over the
identifier tokens AM-13.1 puts in the Qdrant payload. Measured value, on the corpus written for
it: `find_by_user_id` against code that says `findByUserId` scores 0.000 lexically and 1.000
here.

Thin proxy — the route forwards to vector-service and returns what came back. The BACKOFF policy
(consult this only when the lexical path is empty) lives in the MCP tool beside the other
retrieval policies (`OVERFETCH_FACTOR`, `_diversified`), not here.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_shared.vector_collections import SEARCHABLE_COLLECTIONS
from api_gateway.routes.search import router
from fastapi import FastAPI
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus
from httpx import ASGITransport, AsyncClient


@dataclass
class _Fqn:
    value: str = "p::ts_function/infrastructure.in-memory-order-repo.findByUserId"


@dataclass
class _Result:
    fqn: _Fqn = field(default_factory=_Fqn)
    text: str = "async findByUserId(userId: string) { … }"
    score: float = 0.0
    metadata: dict[str, str] = field(
        default_factory=lambda: {"name": "findByUserId", "search_tokens": "by find id user"},
    )


@dataclass
class _Resp:
    results: list[_Result] = field(default_factory=lambda: [_Result()])


def _make_app(resp: object | None = None) -> tuple[FastAPI, MagicMock]:
    app = FastAPI()
    pool = MagicMock()
    pool.vector = AsyncMock()
    pool.vector.text_search = AsyncMock(return_value=resp if resp is not None else _Resp())
    app.state.grpc_pool = pool
    app.include_router(router)
    return app, pool


async def _get(app: FastAPI, url: str) -> object:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        return await client.get(url)


class TestTheRoute:
    @pytest.mark.asyncio
    async def test_the_query_and_project_are_forwarded(self) -> None:
        app, pool = _make_app()
        response = await _get(app, "/api/v1/projects/p-1/token-search?q=find_by_user_id")

        assert response.status_code == 200  # type: ignore[attr-defined]
        asked = [call.args[0] for call in pool.vector.text_search.await_args_list]
        assert {req.query for req in asked} == {"find_by_user_id"}
        assert {req.project_id for req in asked} == {"p-1"}
        # Derived from the registry, not named here: the route used to pin itself to
        # `code_elements` while `stamp_search_tokens` had been tokenising every collection
        # since the index existed — a built capability half unreachable, and the reason the
        # empty answer could not say "this term names nothing here" about knowledge (AF-226).
        assert {req.collection_name for req in asked} == set(SEARCHABLE_COLLECTIONS)

    @pytest.mark.asyncio
    async def test_a_caller_can_still_narrow_to_one_collection(self) -> None:
        """The control: reaching everything by default is not the same as ignoring the filter."""
        app, pool = _make_app()
        response = await _get(
            app, "/api/v1/projects/p-1/token-search?q=user&collection=code_elements",
        )

        assert response.status_code == 200  # type: ignore[attr-defined]
        asked = [call.args[0] for call in pool.vector.text_search.await_args_list]
        assert {req.collection_name for req in asked} == {"code_elements"}

    @pytest.mark.asyncio
    async def test_the_results_carry_the_name_a_caller_renders(self) -> None:
        app, _ = _make_app()
        body = (await _get(app, "/api/v1/projects/p-1/token-search?q=user+id")).json()  # type: ignore[attr-defined]

        assert body["results"][0]["fqn"].endswith("findByUserId")
        assert body["results"][0]["metadata"]["name"] == "findByUserId"

    @pytest.mark.asyncio
    async def test_no_score_is_invented(self) -> None:
        """A payload filter has no ranking to report; a fabricated score would invite the
        caller to sort by it."""
        app, _ = _make_app()
        body = (await _get(app, "/api/v1/projects/p-1/token-search?q=user")).json()  # type: ignore[attr-defined]
        assert body["results"][0]["score"] == 0.0

    @pytest.mark.asyncio
    async def test_an_empty_query_is_refused_rather_than_matching_everything(self) -> None:
        """`q` is what the whole request is about; without it there is nothing to match, and
        vector-service would answer an empty token set with an empty page anyway."""
        app, pool = _make_app()
        response = await _get(app, "/api/v1/projects/p-1/token-search?q=")
        assert response.status_code == 422  # type: ignore[attr-defined]
        pool.vector.text_search.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_an_empty_result_is_a_page_not_an_error(self) -> None:
        """The backoff calls this precisely when nothing else matched, so "no rows" is the
        normal case and must not look like a failure."""
        app, _ = _make_app(resp=_Resp(results=[]))
        response = await _get(app, "/api/v1/projects/p-1/token-search?q=zzqqxx")
        assert response.status_code == 200  # type: ignore[attr-defined]
        assert response.json()["results"] == []  # type: ignore[attr-defined]

    @pytest.mark.asyncio
    async def test_an_unavailable_vector_service_surfaces_as_503(self) -> None:
        app, pool = _make_app()
        pool.vector.text_search = AsyncMock(
            side_effect=GRPCError(GRPCStatus.UNAVAILABLE, "vector-service down"),
        )
        response = await _get(app, "/api/v1/projects/p-1/token-search?q=user")
        assert response.status_code == 503  # type: ignore[attr-defined]
        assert "vector-service" in response.json()["detail"]["message"]  # type: ignore[attr-defined]
