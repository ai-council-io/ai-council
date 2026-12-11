"""The project summary reads, answered from `project_read_cache` until the project is written (ADR-228).

`GetStats`, `GetHealthScore`, `GetQualityScores`, `GetMeasures`, `GetSmells` and
`GetSmellsForPaths` here, and `GetFindings` through :func:`kept_answer` in `servicer`, where its
branch scopes are read. Each is a pure function of one project's graph, so an answer stands until
a write the store confirms names the project (`observed_session`). The answer is the same JSON,
byte for byte, either way.

A class of its own, mixed into `servicer.GraphServiceImpl`, which only assembles the areas. A repository that keeps no
cache — a test double — computes every answer, as before.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Protocol

from ai_council_proto.ai_council.graph.v1 import DomainJsonResponse, ProjectRequest, SmellsForPathsRequest

from graph_service.domain import health_score, quality, stats
from graph_service.domain.project_read_cache import ProjectReadCache
from graph_service.json_payload import json_payload

if TYPE_CHECKING:
    from graph_service.repository import Neo4jRepository


class _ProjectMessage(Protocol):
    project_id: str

    def __bytes__(self) -> bytes: ...


async def kept_answer(
    repo: object, rpc: str, request: _ProjectMessage, compute: Callable[[], Awaitable[object]],
) -> DomainJsonResponse:
    """``compute()``'s answer, from the repository's cache while the project stands unwritten.

    The request's own bytes are the key: two requests that differ in any field — a branch, a
    repository — are two answers.
    """
    cache = getattr(repo, "read_cache", None)
    if not isinstance(cache, ProjectReadCache):
        return DomainJsonResponse(json_payload=json_payload(await compute()))

    async def payload() -> str:
        return json_payload(await compute())

    return DomainJsonResponse(
        json_payload=await cache.read(rpc, request.project_id, bytes(request).hex(), payload),
    )


class ProjectSummaryRpcs:
    """The summary reads over the servicer's repository."""

    _repo: Neo4jRepository

    async def get_stats(self, request: ProjectRequest) -> DomainJsonResponse:
        return await kept_answer(
            self._repo, "stats", request, lambda: stats.get_stats(self._repo, request.project_id),
        )

    async def get_health_score(self, request: ProjectRequest) -> DomainJsonResponse:
        return await kept_answer(
            self._repo, "health_score", request,
            lambda: health_score.get_health_score(self._repo, request.project_id),
        )

    async def get_quality_scores(self, request: ProjectRequest) -> DomainJsonResponse:
        return await kept_answer(
            self._repo, "quality_scores", request,
            lambda: quality.get_quality_scores(self._repo, request.project_id),
        )

    async def get_measures(self, request: ProjectRequest) -> DomainJsonResponse:
        return await kept_answer(
            self._repo, "measures", request, lambda: quality.get_measures(self._repo, request.project_id),
        )

    async def get_smells(self, request: ProjectRequest) -> DomainJsonResponse:
        return await kept_answer(
            self._repo, "smells", request, lambda: quality.get_smells(self._repo, request.project_id),
        )

    async def get_smells_for_paths(self, request: SmellsForPathsRequest) -> DomainJsonResponse:
        """What the Quality and dashboard screens ask (`GET /projects/{id}/smells`)."""
        return await kept_answer(
            self._repo, "smells_for_paths", request,
            lambda: quality.get_smells_for_paths(
                self._repo, request.project_id, list(request.file_paths), request.limit,
            ),
        )
