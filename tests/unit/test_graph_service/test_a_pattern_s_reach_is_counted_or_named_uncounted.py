"""How far a pattern reaches into a project's code — the target's own evidence for an import.

An imported bundle carries values naming code (patterns, cited paths, path globs) whose repository
segment it can rename, but for some it holds no evidence of which reading its author meant. The
import asks the TARGET instead: `count_pattern_reach` counts, per reading, the code entities it
matches there (ADR-215, amendment 2026-10-23). On the keycloak bundle the unasked translation kept
18 patterns and 555 cited paths in a reading that names nothing.

The answer is three-valued per pattern, because the reader draws opposite conclusions from them:
a count (0 included) settles a reading; a pattern NOT counted — its query failed, it ran out of its
own bound, or the request's allowance was spent — settles nothing and is named as such, never
answered 0. And a project with no analysed code reaches nothing with any reading, which is no
evidence against one, so the answer says whether code is there at all.
"""
from __future__ import annotations

import asyncio
from typing import Any

import pytest
from ai_council_proto.ai_council.graph.v1 import CountPatternReachRequest
from ai_council_shared.export import TARGET_REACH_SLICE
from graph_service.domain import pattern_matching
from graph_service.domain.knowledge import counting as knowledge_counting
from graph_service.pattern_reach_rpcs import PatternReachRpcs
from grpclib import GRPCError
from grpclib.const import Status

PID = "proj"


class _Graph:
    """Answers the count and the holds-code queries in the producer's row shapes; records what was asked."""

    def __init__(
        self,
        *,
        counts: dict[str, int] | None = None,
        hang: frozenset[str] = frozenset(),
        fail: frozenset[str] = frozenset(),
        files: int = 1,
    ) -> None:
        self.counts = counts or {}
        self.hang = hang
        self.fail = fail
        self.files = files
        self.asked: list[str] = []

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        if "regexes" not in params:
            return [{"files": self.files}]
        regex = params["regexes"][0]
        self.asked.append(regex)
        if regex in self.hang:
            await asyncio.sleep(30)
        if regex in self.fail:
            raise RuntimeError("Neo4j refused the query")
        return [{"idx": 0, "cnt": self.counts.get(regex, 0)}]


def _rx(pattern: str) -> str:
    regex = pattern_matching.normalize_pattern_for_match(pattern)  # noqa: SLF001 — the producer's own normaliser
    assert regex is not None, pattern
    return regex


async def test_every_pattern_is_counted_once_and_zero_is_a_count() -> None:
    graph = _Graph(counts={_rx("keycloak-bench/services/A.java"): 2})
    reach = await knowledge_counting.count_pattern_reach(
        graph,  # type: ignore[arg-type]
        PID,
        ["keycloak/services/A.java", "keycloak-bench/services/A.java", "keycloak/services/A.java"],
        budget_s=10,
    )
    assert reach.counted == {"keycloak/services/A.java": 0, "keycloak-bench/services/A.java": 2}
    assert reach.uncounted == []
    assert reach.holds_code is True
    assert len(graph.asked) == 2


async def test_a_count_that_fails_is_named_uncounted_not_zero() -> None:
    graph = _Graph(fail=frozenset({_rx("keycloak/x")}))
    reach = await knowledge_counting.count_pattern_reach(graph, PID, ["keycloak/x", "y"], budget_s=10)  # type: ignore[arg-type]
    assert reach.uncounted == ["keycloak/x"]
    assert reach.counted == {"y": 0}


async def test_a_count_past_the_request_s_allowance_is_uncounted_and_the_rest_are_not_asked() -> None:
    graph = _Graph(hang=frozenset({_rx("slow")}))
    reach = await knowledge_counting.count_pattern_reach(
        graph, PID, ["first", "slow", "after"], budget_s=0.3,  # type: ignore[arg-type]
    )
    assert reach.counted == {"first": 0}
    assert reach.uncounted == ["slow", "after"]
    assert _rx("after") not in graph.asked


async def test_a_project_without_analysed_code_says_so() -> None:
    reach = await knowledge_counting.count_pattern_reach(_Graph(files=0), PID, ["keycloak/x"], budget_s=10)  # type: ignore[arg-type]
    assert reach.holds_code is False


@pytest.mark.parametrize("budget", [0.0, -1.0])
async def test_no_allowance_counts_nothing(budget: float) -> None:
    graph = _Graph()
    reach = await knowledge_counting.count_pattern_reach(graph, PID, ["a", "b"], budget_s=budget)  # type: ignore[arg-type]
    assert (reach.counted, reach.uncounted, graph.asked) == ({}, ["a", "b"], [])


# --- the RPC: refusals that name what to fix, and the answer carried whole -------------------


class _Rpcs(PatternReachRpcs):
    def __init__(self, graph: _Graph) -> None:
        self._repo = graph  # type: ignore[assignment]


@pytest.mark.parametrize(("request_", "says"), [
    (CountPatternReachRequest(patterns=["a"], timeout_seconds=5), "project_id"),
    (CountPatternReachRequest(project_id=PID, patterns=["a"] * (TARGET_REACH_SLICE + 1), timeout_seconds=5),
     f"at most {TARGET_REACH_SLICE}"),
    (CountPatternReachRequest(project_id=PID, patterns=["a"], timeout_seconds=0), "must be positive"),
])
async def test_a_request_the_server_cannot_answer_is_refused_with_its_reason(
    request_: CountPatternReachRequest, says: str,
) -> None:
    with pytest.raises(GRPCError) as refused:
        await _Rpcs(_Graph()).count_pattern_reach(request_)
    assert refused.value.status == Status.INVALID_ARGUMENT
    assert says in str(refused.value.message)


async def test_the_answer_carries_counts_uncounted_and_whether_code_is_there() -> None:
    graph = _Graph(counts={_rx("b"): 4}, fail=frozenset({_rx("c")}), files=0)
    answer = await _Rpcs(graph).count_pattern_reach(
        CountPatternReachRequest(project_id=PID, patterns=["a", "b", "c"], timeout_seconds=5),
    )
    assert {c.pattern: c.entities for c in answer.counted} == {"a": 0, "b": 4}
    assert answer.uncounted == ["c"]
    assert answer.holds_code is False
