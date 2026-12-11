"""The rule-set fan-out gives up on a dependency that is not answering.

**What this does NOT do.** It is not a circuit breaker: nothing here is shared
between calls to `rules_for`, so a later run starts fresh. That is deliberate —
the loss this exists against happens INSIDE one fan-out, and a process-global
breaker would also refuse for callers that were never failing.

## Why a stop condition rather than degrade-and-continue

Measured 2026-09-09 (`knowledge/note/7dade4de0ea3459593d70e007cbe434d`): ten
seconds of graph-service downtime cost a running review **1665 paths**, because
`rules_for` degraded and carried on. The arithmetic that makes this
counter-intuitive:

    while the dependency ANSWERS   ~119 s per path   -> 10 s costs 0.08 paths
    while the dependency is DOWN   ~165 paths / s    -> 10 s costs 1665 paths

`ConnectionRefusedError` returns instantly, so the loop that crawls against a
healthy peer SPRINTS against a dead one. Fast failure is normally a virtue and
here it is the multiplier.

Every one of those paths was recorded `unknown` — honest, and unrecoverable
without re-running. Stopping after a handful loses the same information about
far fewer units and leaves the rest to a re-run that can succeed.

Since ADR-169 a call carries up to `RULES_READ_CHUNK` paths, so the stop counts
consecutive failed CALLS, and one failed call already costs a whole chunk. The
sprint is the same: a refused connection returns instantly whatever the batch.
"""
from __future__ import annotations

import json
from typing import Any

import pytest
from ai_council_proto.ai_council.graph.v1 import (
    ConventionsForPathsRequest,
    DomainJsonResponse,
)
from graph_service.domain.conventions import pack_rules_by_path
from review_service.rules_reader import (
    CONSECUTIVE_FAILURE_LIMIT,
    RULES_READ_CHUNK,
    ReviewRuleSetReader,
)

_LINE = {"project_id": "pid", "repo_id": "repo", "branch": "feat/x"}
#: Fifty CALLS' worth of paths — the population the stop is measured against.
_CALLS = 50
_PATHS = [f"src/f{i}.py" for i in range(RULES_READ_CHUNK * _CALLS)]


class _DeadGraph:
    """Refuses every connection, the way a restarting peer does."""

    def __init__(self) -> None:
        self.calls = 0

    async def get_conventions_for_paths(
        self, request: ConventionsForPathsRequest,
    ) -> DomainJsonResponse:
        self.calls += 1
        raise ConnectionRefusedError("Connect call failed ('172.30.1.4', 50052)")


class _FlakyGraph:
    """Fails every other call — the control against a stop that is too eager."""

    def __init__(self) -> None:
        self.calls = 0

    async def get_conventions_for_paths(
        self, request: ConventionsForPathsRequest,
    ) -> DomainJsonResponse:
        self.calls += 1
        if self.calls % 2 == 1:
            raise ConnectionRefusedError("flaky")
        packed = pack_rules_by_path({p: [] for p in request.file_paths})
        return DomainJsonResponse(json_payload=json.dumps(packed))


async def _read(graph: Any, paths: list[str]) -> dict[str, Any]:
    reader = ReviewRuleSetReader(graph)
    return await reader.rules_for(**_LINE, paths=paths)


@pytest.mark.asyncio
async def test_a_dead_dependency_is_asked_a_bounded_number_of_times() -> None:
    graph = _DeadGraph()

    await _read(graph, _PATHS)

    assert graph.calls <= CONSECUTIVE_FAILURE_LIMIT, (
        f"asked a dead peer {graph.calls} times for {_CALLS} calls' worth of paths; "
        "the loop runs at the speed of FAILURE, so this is the number that decides "
        "how much work one restart destroys"
    )


@pytest.mark.asyncio
async def test_every_path_still_gets_an_answer_and_the_skipped_ones_say_why() -> None:
    """Stopping must not SHRINK the population: a path nobody asked about is
    still a path whose rules could not be read, and the run's denominator counts
    it. Dropping it would make coverage look better for having failed harder."""
    graph = _DeadGraph()

    answer = await _read(graph, _PATHS)

    assert set(answer) == set(_PATHS)
    assert all(not rs.readable for rs in answer.values())
    skipped = [rs for rs in answer.values() if "gave up" in rs.reason]
    assert skipped, "a path skipped by the stop must say so, not answer silently"
    assert all(str(CONSECUTIVE_FAILURE_LIMIT) in rs.reason for rs in skipped), (
        "the reason must carry the number that caused it — a reader who cannot "
        "see the threshold cannot tell a stop from a coincidence"
    )


@pytest.mark.asyncio
async def test_an_intermittent_failure_does_not_trip_the_stop() -> None:
    """The discriminating input, and the reason the counter is CONSECUTIVE.

    A peer that fails every other call is alive. A stop counting total failures
    would give up on it, and the fan-out would then lose paths to a dependency
    that was answering — the opposite defect, in the same place.
    """
    graph = _FlakyGraph()

    answer = await _read(graph, _PATHS)

    assert graph.calls == _CALLS, (
        f"gave up after {graph.calls} calls on a peer that was answering"
    )
    assert sum(rs.readable for rs in answer.values()) == len(_PATHS) // 2


class _AnsweringWithAnUnsignableRule:
    """Answers every call — with a rule no path can be signed with (it carries no hash)."""

    def __init__(self) -> None:
        self.calls = 0

    async def get_conventions_for_paths(
        self, request: ConventionsForPathsRequest,
    ) -> DomainJsonResponse:
        self.calls += 1
        rule = {
            "fqn": "p::convention/no-hash", "name": "no-hash", "description": "body",
            "severity": "must", "category": "code", "author_ids": [], "content_hash": "",
            "scope": "project",
        }
        packed = pack_rules_by_path({p: [rule] for p in request.file_paths})
        return DomainJsonResponse(json_payload=json.dumps(packed))


@pytest.mark.asyncio
async def test_the_stop_counts_failed_calls_not_unreadable_paths() -> None:
    """A peer that ANSWERS is not dead, even when every path it answered is refused.

    An unsignable project rule makes every path of every call unreadable while the
    dependency is healthy. Counting those as failures would stop asking and write
    "gave up" on the rest — a reason that names a dead peer that was never dead.
    """
    graph = _AnsweringWithAnUnsignableRule()

    answer = await _read(graph, _PATHS)

    assert graph.calls == _CALLS
    assert all("cannot be signed" in rs.reason for rs in answer.values())
