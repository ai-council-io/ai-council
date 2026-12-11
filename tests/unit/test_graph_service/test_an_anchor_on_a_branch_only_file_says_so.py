"""An anchor that matches nothing in the base but does match on a branch is told so — not "check your path".

Production, 2026-09-22 (an agent's report on System Health): `dead_anchors` said three of nineteen
anchors "match nothing", while `search_code` found every one of those files. They lived only in the
overlay of branch `PROJ-10454`. The verdict was right about the BASE graph — knowledge binds to base
entities only — and its advice was wrong about everything else: it sent the author to check a
correct path, grep for a token that is there, and suspect the analysed snapshot.

So when a pattern matches nothing in the base, the linker looks in the overlays of the project's
live branches — WHEN it links (a write, a rebind), never on a read, where a scan once took Neo4j to
89 % of its heap — and records which branches carry a match beside the verdict.

The overlay ids are COMPOSED from `:Branch` nodes with the shared builder, never parsed out of a
node: parsing an overlay id has already read one part for another in this project, a task overlay
is somebody's uncommitted work and must never be named, and an overlay can outlive its branch
(12 of 170 measured), so only active branches with a computed overlay are asked.
"""

from __future__ import annotations

import re
from typing import Any

import pytest
from ai_council_shared.branch_vocabulary import BRANCH_STATUS_ACTIVE
from ai_council_shared.overlays import branch_overlay_key, overlay_project_id
from graph_service.domain.knowledge import counting as knowledge_counting
from graph_service.domain.knowledge.linking import _link_to_entities, resolve_pattern_bindings
from graph_service.domain.pattern_bindings import (
    NO_MATCH,
    PatternBinding,
    parse_bindings,
    serialise_bindings,
)
from graph_service.domain.pattern_matching import normalize_pattern_for_match

PID = "11111111-1111-1111-1111-111111111111"
BRANCH_SCOPE = overlay_project_id(PID, branch_overlay_key("r-1", "PROJ-10454"))


class _Graph:
    """Base counts per pattern, live branches, and the entities each branch overlay holds."""

    def __init__(
        self,
        *,
        base_counts: dict[str, int],
        branches: list[dict[str, str]],
        overlay: dict[str, list[str]],
    ) -> None:
        self.base_counts = base_counts
        self.branches = branches
        self.overlay = overlay
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:
        self.calls.append((cypher, params))
        if "AS cnt" in cypher:
            return [
                {"idx": i, "cnt": self.base_counts.get(rx, 0)}
                for i, rx in enumerate(params["regexes"])
            ]
        if cypher == knowledge_counting._BRANCH_OVERLAYS_CYPHER:  # noqa: SLF001
            return self.branches
        if cypher == knowledge_counting._OVERLAY_MATCHES_CYPHER:  # noqa: SLF001
            return [
                {
                    "idx": i,
                    "hit": [
                        scope for scope in params["scopes"]
                        if any(re.fullmatch(rx, fqn) for fqn in self.overlay.get(scope, []))
                    ],
                }
                for i, rx in enumerate(params["regexes"])
            ]
        if "per_pattern" in cypher:
            return [{"per_pattern": [], "linked": 0}]
        return []

    def asked(self, cypher: str) -> list[dict[str, Any]]:
        return [params for text, params in self.calls if text == cypher]


def _graph(**overrides: Any) -> _Graph:
    defaults: dict[str, Any] = {
        "base_counts": {},
        "branches": [{"repo_id": "r-1", "name": "PROJ-10454"}],
        "overlay": {BRANCH_SCOPE: [f"{BRANCH_SCOPE}::file/app/crm_report_builder.py"]},
    }
    return _Graph(**{**defaults, **overrides})


@pytest.mark.asyncio
async def test_a_pattern_found_only_on_a_branch_carries_that_branch() -> None:
    graph = _graph()

    outcome = await _link_to_entities(
        graph, PID, f"{PID}::knowledge/note/n", ["crm_report_builder.py", "no_such_thing.py"],  # type: ignore[arg-type]
    )

    by_pattern = {b.pattern: b for b in outcome.bindings}
    assert by_pattern["crm_report_builder.py"].verdict == NO_MATCH, (
        "control: the base graph has no such entity, and the verdict about the base stays true"
    )
    assert by_pattern["crm_report_builder.py"].on_branches == ("PROJ-10454",)
    assert by_pattern["no_such_thing.py"].on_branches == (), "a real miss stays a real miss"


@pytest.mark.asyncio
async def test_only_live_branches_with_a_computed_overlay_are_asked() -> None:
    graph = _graph()

    await _link_to_entities(graph, PID, f"{PID}::knowledge/note/n", ["crm_report_builder.py"])  # type: ignore[arg-type]

    [branch_query] = graph.asked(knowledge_counting._BRANCH_OVERLAYS_CYPHER)  # noqa: SLF001
    assert branch_query["active"] == BRANCH_STATUS_ACTIVE
    assert "b.status = $active" in knowledge_counting._BRANCH_OVERLAYS_CYPHER  # noqa: SLF001
    assert "overlay_sha" in knowledge_counting._BRANCH_OVERLAYS_CYPHER  # noqa: SLF001
    [overlay_query] = graph.asked(knowledge_counting._OVERLAY_MATCHES_CYPHER)  # noqa: SLF001
    assert overlay_query["scopes"] == [BRANCH_SCOPE], (
        "the scopes are composed by the shared builder from the branches asked for — a task "
        "overlay, somebody's uncommitted work, is never among them"
    )


@pytest.mark.asyncio
async def test_a_pattern_that_binds_does_not_cost_an_overlay_lookup() -> None:
    # The key is the regex the linker will ask about, taken from the normaliser itself: a regex
    # typed here by hand is a belief about the normaliser, and the first one was wrong.
    graph = _graph(base_counts={str(normalize_pattern_for_match("crm_report_builder.py")): 1})

    await _link_to_entities(graph, PID, f"{PID}::knowledge/note/n", ["crm_report_builder.py"])  # type: ignore[arg-type]

    assert not graph.asked(knowledge_counting._BRANCH_OVERLAYS_CYPHER), "nothing matched nothing, so nothing is asked"  # noqa: SLF001
    assert not graph.asked(knowledge_counting._OVERLAY_MATCHES_CYPHER)  # noqa: SLF001


@pytest.mark.asyncio
async def test_no_branch_with_an_overlay_means_one_cheap_question() -> None:
    graph = _graph(branches=[])

    outcome = await _link_to_entities(
        graph, PID, f"{PID}::knowledge/note/n", ["crm_report_builder.py"],  # type: ignore[arg-type]
    )

    assert outcome.bindings[0].on_branches == ()
    assert not graph.asked(knowledge_counting._OVERLAY_MATCHES_CYPHER)  # noqa: SLF001


@pytest.mark.asyncio
async def test_the_branches_survive_storage_and_the_read_path() -> None:
    stored = serialise_bindings([PatternBinding("crm_report_builder.py", 0, NO_MATCH, ("PROJ-10454",))])
    assert parse_bindings(stored)[0].on_branches == ("PROJ-10454",)
    assert parse_bindings('[{"pattern": "p", "matched": 0, "verdict": "no_match"}]')[0].on_branches == (), (
        "a verdict stored before the field existed reads as 'no branch recorded', never an error"
    )

    class _NoEdges:
        async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:
            return []

    resolved = await resolve_pattern_bindings(
        _NoEdges(), PID, f"{PID}::knowledge/note/n", ["crm_report_builder.py"], stored=stored,  # type: ignore[arg-type]
    )
    assert resolved[0].on_branches == ("PROJ-10454",), "the read path passes the recorded branches on"
