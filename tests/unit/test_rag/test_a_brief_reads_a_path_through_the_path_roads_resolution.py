"""`brief_me_on` resolves a path the way the hook does — through graph-service's ResolveFilePaths.

The brief kept a resolver of its own: one Cypher over the base graph matching the target against
every entity's FQN (``ENDS WITH``, ``CONTAINS``, ``LIMIT 1``). It read no branch layer and no
repository root, so a file only the reader's branch has, or an absolute path from a checkout not
named after its repository, "could not be resolved" while the hook and
``check_conventions_before_editing`` found it (ADR-186, amended 2026-09-30); and a path two
repositories share resolved to whichever FQN was shorter.

A path is now asked of `ResolveFilePaths` first. What it names is the brief's target; a path that
names two files is answered with both, not with a guess; a target no file answers — a directory,
a package, an entity name — is looked up as before, by an entity query that can no longer return a
file. The double is graph-service's transport; the answers it gives are built by
`_resolution` in the shape the servicer emits (`tests/unit/test_graph_service/
test_a_path_is_resolved_to_its_file_for_any_caller.py` pins that shape on the servicer itself).

One file is one brief however it was spelled: the similar-implementations search asks with the
path the resolution settled on. It asked with the caller's words, so the same file named by an
absolute path — a home directory and a checkout name in the query — found other neighbours than
when named from its repository root (measured on the stand 2026-09-30: every other section of the
two briefs matched, `similar` shared none of its three).
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from ai_council_proto.ai_council.graph.v1 import DomainJsonResponse
from ai_council_proto.ai_council.vector.v1 import SearchResponse
from graph_service.domain.claim_delivery import briefing_payload
from rag_service.enforcement import _RESOLVE_TARGET_CYPHER, BriefingHandler
from rag_service.reader_line import ReaderLine

from tests.graph_query_doubles import query_reply

PID = "11111111-1111-1111-1111-111111111111"
FROM_THE_ROOT = "services/auth/src/main/java/org/acme/Gzip.java"
STORED = "ai-council/services/auth/src/main/java/org/acme/Gzip.java"
FILE_FQN = f"{PID}::file/{STORED}"


def _resolution(target: str, *, file: dict[str, str] | None = None,
                candidates: list[str] | None = None) -> DomainJsonResponse:
    """ResolveFilePaths' answer for one path, in the servicer's shape."""
    return DomainJsonResponse(json_payload=json.dumps({
        "files": {target: file},
        "ambiguous": {target: candidates} if candidates else {},
    }))


def _graph(resolution: DomainJsonResponse | Exception) -> MagicMock:
    graph = MagicMock()
    if isinstance(resolution, Exception):
        graph.resolve_file_paths = AsyncMock(side_effect=resolution)
    else:
        graph.resolve_file_paths = AsyncMock(return_value=resolution)
    graph.query = AsyncMock(return_value=query_reply())
    empty = DomainJsonResponse(json_payload="[]")
    for method in ("get_entity_conventions", "get_conventions_for_path"):
        setattr(graph, method, AsyncMock(return_value=empty))
    graph.get_knowledge_for_briefing = AsyncMock(
        return_value=DomainJsonResponse(json_payload=json.dumps(briefing_payload([], []))),
    )
    return graph


def _vector() -> MagicMock:
    vector = MagicMock()
    vector.search = AsyncMock(return_value=SearchResponse(results=[]))
    return vector


async def _brief(
    graph: MagicMock, target: str, *, vector: MagicMock | None = None, **kwargs: Any,  # noqa: ANN401
) -> dict[str, Any]:
    stubs = iter([(graph, MagicMock()), (vector or MagicMock(), MagicMock())])

    def _create_stub(*_a: Any, **_k: Any) -> tuple[Any, Any]:  # noqa: ANN401
        return next(stubs)

    with (
        patch("rag_service.enforcement.create_stub", _create_stub),
        patch("rag_service.enforcement.close_channel_safely", AsyncMock()),
    ):
        return await BriefingHandler().brief(PID, target, **kwargs)


def _resolver_queries(graph: MagicMock) -> list[str]:
    return [c.args[0].cypher for c in graph.query.await_args_list if c.args[0].cypher == _RESOLVE_TARGET_CYPHER]


@pytest.mark.asyncio
async def test_a_path_is_resolved_by_the_path_roads_and_its_file_is_the_target() -> None:
    graph = _graph(_resolution(FROM_THE_ROOT, file={"fqn": FILE_FQN, "path": STORED, "layer": PID}))

    result = await _brief(graph, FROM_THE_ROOT, line=ReaderLine(branch="feat/x", repo_id="r1"))

    sent = graph.resolve_file_paths.await_args.args[0]
    assert (sent.project_id, list(sent.paths), sent.branch, sent.repo_id) == (
        PID, [FROM_THE_ROOT], "feat/x", "r1",
    ), "the reader's branch travels, so a file only the branch has is found"
    assert result["target_fqn"] == FILE_FQN
    assert result["target_type"] == "File"
    assert _resolver_queries(graph) == [], "a file found by path needs no entity lookup"
    asked_for = graph.get_entity_conventions.await_args.args[0]
    assert asked_for.fqn == FILE_FQN


@pytest.mark.asyncio
async def test_a_path_two_repositories_share_is_answered_with_both() -> None:
    candidates = ["ai-council/services/x.py", "billing/services/x.py"]
    graph = _graph(_resolution("services/x.py", candidates=candidates))

    result = await _brief(graph, "services/x.py")

    assert all(candidate in result["summary"] for candidate in candidates), result["summary"]
    assert result["target_type"] == "Unknown"
    assert _resolver_queries(graph) == [], "a guess by FQN length is what this replaced"
    graph.get_entity_conventions.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_target_no_file_answers_is_looked_up_as_an_entity() -> None:
    """A directory, a package or an entity name — the entity lookup stays for those."""
    graph = _graph(_resolution("services/api-gateway", file=None))

    await _brief(graph, "services/api-gateway")

    assert _resolver_queries(graph) == [_RESOLVE_TARGET_CYPHER]


@pytest.mark.asyncio
async def test_a_resolution_that_failed_is_declared_not_read_as_not_found() -> None:
    graph = _graph(RuntimeError("graph-service down"))

    result = await _brief(graph, FROM_THE_ROOT)

    assert result["degraded"], "a failed read must not look like an unknown path"
    assert "failure to read" in result["summary"]
    assert _resolver_queries(graph) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("spelling", [
    pytest.param(FROM_THE_ROOT, id="from-the-repository-root"),
    pytest.param(STORED, id="as-stored"),
])
async def test_a_file_is_searched_for_by_the_path_its_resolution_settled_on(spelling: str) -> None:
    graph = _graph(_resolution(spelling, file={"fqn": FILE_FQN, "path": STORED, "layer": PID}))
    vector = _vector()

    result = await _brief(graph, spelling, vector=vector, scope="explore")

    assert result["target_fqn"] == FILE_FQN
    assert vector.search.await_args.args[0].query_text == STORED, (
        "the caller's spelling reached the search, so one file answered differently by its spelling"
    )


@pytest.mark.asyncio
async def test_a_target_resolved_as_an_entity_is_searched_for_by_its_own_words() -> None:
    """Control: an entity's name is the better query — its file path would find its file's
    neighbours, not implementations like it."""
    for column in ("AS fqn", "AS labels", "AS file_path"):
        assert column in _RESOLVE_TARGET_CYPHER, f"the record below carries what the query projects: {column}"
    graph = _graph(_resolution("GzipEncoder", file=None))
    graph.query = AsyncMock(return_value=query_reply({
        "fqn": f"{PID}::java_class/org.acme.GzipEncoder", "labels": ["Class"], "file_path": STORED,
    }))
    vector = _vector()

    result = await _brief(graph, "GzipEncoder", vector=vector, scope="explore")

    assert result["target_fqn"] == f"{PID}::java_class/org.acme.GzipEncoder"
    assert vector.search.await_args.args[0].query_text == "GzipEncoder"
