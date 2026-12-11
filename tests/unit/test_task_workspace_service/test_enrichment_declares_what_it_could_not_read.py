"""The enrichment says when it is incomplete, instead of answering short (AF-75).

`check_diff_conventions` is documented as the call to make BEFORE committing, and the
workspace diff panel renders the same payload. Two things could make that answer
incomplete without changing its shape:

* the v2 reads (`smells_delta`, `impact_summary`) are deliberately non-fatal, so a dead
  graph-service produced "nothing is wrong with the code you touched";
* the DIFF underneath can be truncated — untracked files omitted — and then the
  convention list covers fewer files than the caller changed, silently.

The v1 surface (`file_to_fqn` + `applicable_conventions`) is NOT in scope here and is
not meant to be: it fails CLOSED, raising UNAVAILABLE, which is a stronger guarantee
than a marker. This file covers what stayed open on purpose.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock

import pytest
from ai_council_proto.ai_council.agent.v1 import DiffFileEntry, GetDiffResponse
from ai_council_proto.ai_council.graph.v1 import (
    DomainJsonResponse,
    MapPathsToFqnResponse,
    PathFqnEntry,
)
from ai_council_proto.ai_council.state.v1 import GetTaskResponse
from ai_council_proto.ai_council.task_workspace.v1 import EnrichTaskDiffRequest

# The doubles live beside the v1 cases, so one definition of "what an enrichment's
# environment looks like" serves both files. `cache_mock` / `repo_mock` come from the
# package conftest instead — importing a fixture makes every signature shadow it.
from tests.unit.test_task_workspace_service.test_enrich_task_diff import (
    _agent_response,
    _graph_factory,
    _make_servicer,
    _state_factory,
    _task,
)

_KNOWN = MapPathsToFqnResponse(
    entries=[PathFqnEntry(path="src/foo.py", fqns=["proj::python_module/src.foo"])],
)


async def _enrich(
    cache: Any, repo: Any, monkeypatch: pytest.MonkeyPatch, graph: Any,
    *, agent_response: GetDiffResponse | None = None,
) -> Any:
    servicer = _make_servicer(
        cache=cache,
        repo=repo,
        state_factory=_state_factory(GetTaskResponse(task=_task())),
        graph_factory=graph,
        monkeypatch=monkeypatch,
        agent_response=agent_response or _agent_response(),
    )
    return await servicer.enrich_task_diff(EnrichTaskDiffRequest(task_id="task-uuid"))


@pytest.mark.asyncio
async def test_an_unread_smell_list_is_not_reported_as_a_clean_diff(
    cache_mock: Any, repo_mock: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    graph = _graph_factory(map_resp=_KNOWN)
    stub = graph()
    stub.get_smells = AsyncMock(side_effect=ConnectionRefusedError("connection refused"))

    resp = await _enrich(cache_mock, repo_mock, monkeypatch, graph)

    assert resp.smells_delta == []
    kinds = {d.kind for d in resp.degraded}
    assert "smells_delta" in kinds, (
        "an outage was answered as 'the code you touched has no problems'"
    )
    assert all("Traceback" not in d.detail for d in resp.degraded)


@pytest.mark.asyncio
async def test_a_dead_peer_no_longer_takes_the_whole_enrichment_down(
    cache_mock: Any, repo_mock: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The narrow `except GRPCError` let a transport error escape a fail-open path."""
    graph = _graph_factory(map_resp=_KNOWN)
    stub = graph()
    stub.get_smells = AsyncMock(side_effect=ConnectionRefusedError("connection refused"))

    resp = await _enrich(cache_mock, repo_mock, monkeypatch, graph)

    assert resp.applicable_conventions == [] or resp.applicable_conventions is not None
    assert resp.file_to_fqn, "the load-bearing v1 surface must still be answered"


@pytest.mark.asyncio
async def test_an_unread_impact_still_answers_and_declares(
    cache_mock: Any, repo_mock: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A partial blast radius understates the change, which is the misleading direction."""
    graph = _graph_factory(map_resp=_KNOWN)
    stub = graph()
    stub.get_impact = AsyncMock(side_effect=ConnectionRefusedError("connection refused"))

    resp = await _enrich(cache_mock, repo_mock, monkeypatch, graph)

    assert "impact_summary" in {d.kind for d in resp.degraded}


@pytest.mark.asyncio
async def test_a_truncated_diff_is_declared(
    cache_mock: Any, repo_mock: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Conventions checked against fewer files than the caller changed must say so."""
    truncated = _agent_response(
        files=[DiffFileEntry(path="src/foo.py", lines_added=1, lines_removed=0)],
    )
    truncated.untracked_omitted = 7

    resp = await _enrich(
        cache_mock, repo_mock, monkeypatch, _graph_factory(map_resp=_KNOWN),
        agent_response=truncated,
    )

    markers = [d for d in resp.degraded if d.kind == "diff_truncated"]
    assert markers, "a truncated diff answered as if every changed file was checked"
    assert "7" in markers[0].detail


@pytest.mark.asyncio
async def test_a_complete_enrichment_declares_nothing(
    cache_mock: Any, repo_mock: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The control case — without it the assertions above prove nothing."""
    graph = _graph_factory(map_resp=_KNOWN)
    stub = graph()
    stub.get_smells = AsyncMock(
        return_value=DomainJsonResponse(json_payload=json.dumps([])),
    )
    stub.get_impact = AsyncMock(
        return_value=DomainJsonResponse(json_payload=json.dumps({"dependents": []})),
    )

    resp = await _enrich(cache_mock, repo_mock, monkeypatch, graph)

    assert list(resp.degraded) == [], (
        "an enrichment that read everything it needed declared a failure anyway"
    )
