"""Two hops of the navigation and quality reads that nothing else holds.

`ResolveLocation` reads a line with the project's repository roots, so a caller's spelling of a path
meets the one the project stores (ADR-148): handed no roots, the resolver still answers, only for
fewer spellings. `GetFindings` answers from the project's read cache while its graph stands
unwritten (ADR-228): read past the cache, the feed is recomputed on every visit and stays correct.
Both failures are quiet, so each is pinned here at the servicer.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from ai_council_proto.ai_council.graph.v1 import FindingsRequest, ResolveLocationRequest
from graph_service.domain import quality, search
from graph_service.domain import repo_roots as repository_roots
from graph_service.domain.project_read_cache import ProjectReadCache
from graph_service.servicer import GraphServiceImpl

pytestmark = pytest.mark.asyncio

PID = "4f1c2b8e-0000-4000-8000-000000000001"
ROOTS = ("ai-council", "ee")


class _Repo:
    def __init__(self) -> None:
        self.read_cache = ProjectReadCache()


async def test_a_located_line_is_read_with_the_project_s_roots(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    async def roots(host: str, project_id: str) -> tuple[str, ...]:
        assert project_id == PID
        return ROOTS

    async def resolve(*args: Any, **kwargs: Any) -> dict[str, str]:  # noqa: ANN401
        asked.append((args[1:], kwargs))
        return {"fqn": "x"}

    monkeypatch.setattr(repository_roots, "repo_roots", roots)
    monkeypatch.setattr(search, "resolve_location", resolve)

    await GraphServiceImpl(repository=_Repo()).resolve_location(  # type: ignore[arg-type]
        ResolveLocationRequest(project_id=PID, file_path="ee/a.py", line=7),
    )

    assert asked == [((PID, "ee/a.py", 7), {"repo_roots": ROOTS})]


async def test_the_findings_feed_is_kept_until_the_project_is_written(monkeypatch: pytest.MonkeyPatch) -> None:
    computed: list[str] = []

    async def findings(repo: object, project_id: str, **kwargs: Any) -> dict[str, int]:  # noqa: ANN401
        computed.append(project_id)
        return {"computed": len(computed)}

    monkeypatch.setattr(quality, "get_findings", findings)
    repo = _Repo()
    servicer = GraphServiceImpl(repository=repo)  # type: ignore[arg-type]

    async def read() -> int:
        response = await servicer.get_findings(FindingsRequest(project_id=PID))
        return json.loads(response.json_payload)["computed"]

    assert await read() == 1
    assert await read() == 1, "the second visit recomputed the feed"
    repo.read_cache.note_write(frozenset({PID}))
    assert await read() == 2, "a write to the project left the old feed in place"
