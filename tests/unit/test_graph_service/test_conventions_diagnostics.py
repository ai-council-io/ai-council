"""Binding diagnostics returned by create_convention.

A convention whose ``fqn_match`` pattern is a guess never binds, and the only
feedback used to be ``bound_count=0`` — the author had to divine the stored FQN
shape (which carries the REPOSITORY segment: ``file/<repo>/<path>``).

The domain therefore reports, alongside the count: how many entities EACH
condition matched (a dead condition inside an ``OR`` is invisible in the total),
a sample of what actually got bound, and — when nothing matched — real FQNs from
the project so the author can see the shape instead of guessing it.
"""
from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from graph_service.domain.conventions import ConventionContractRefused, create_convention

PID = "proj-1"

_UI_CONDITIONS: dict[str, Any] = {
    "operator": "OR",
    "conditions": [
        {"type": "fqn_match", "pattern": ".*ui/src/.*Page\\.tsx"},
        {"type": "fqn_match", "pattern": "file/ui/src/.*Input.*"},  # dead: no repo segment
    ],
}


def _repo(*, bound: int, per_condition: list[int], entity_fqns: list[str]) -> MagicMock:
    """Fake Neo4jRepository routing each real query shape to a canned answer."""
    counts = iter(per_condition)

    async def fake_query(cypher: str, **_: Any) -> list[dict[str, Any]]:
        if "c.binding_conditions AS bc" in cypher:  # _READ_BINDING_INFO_CYPHER
            return [{
                "bc": json.dumps(_UI_CONDITIONS),
                "scope": "entity",
                "enabled": "true",
            }]
        if "CREATE (c)-[:APPLIES_TO" in cypher:
            return [{"bound": bound}]
        if "count(n) AS matched" in cypher:  # per-condition probe
            return [{"matched": next(counts)}]
        if "MATCH (c:Convention {fqn: $conv_fqn})-[:APPLIES_TO]->(n)" in cypher:
            return [{"fqn": f"{PID}::file/ai-council/ui/src/pages/A.tsx"}][: min(bound, 1)]
        if "n.fqn CONTAINS '::file/'" in cypher:  # project shape sample
            return [{"fqn": f} for f in entity_fqns]
        return []

    repo = MagicMock()
    repo.query = AsyncMock(side_effect=fake_query)
    repo.upsert_node = AsyncMock()
    # The project holds no rule of the name (the identity read answers []), so create writes.
    repo.create_node_if_absent = AsyncMock(return_value=True)
    return repo


async def _create(repo: MagicMock) -> dict[str, Any]:
    return await create_convention(
        repo, PID, "UI rule", "body",
        binding_conditions=_UI_CONDITIONS,
        scope="entity",
    )


class TestPerConditionCounts:
    @pytest.mark.asyncio
    async def test_dead_condition_inside_or_is_reported(self) -> None:
        repo = _repo(bound=45, per_condition=[45, 0], entity_fqns=[])
        result = await _create(repo)

        diag = result["binding_diagnostics"]["per_condition"]
        assert [c["matched"] for c in diag] == [45, 0]
        assert diag[1]["pattern"] == "file/ui/src/.*Input.*"
        assert diag[1]["type"] == "fqn_match"

    @pytest.mark.asyncio
    async def test_bound_sample_shows_what_was_actually_bound(self) -> None:
        repo = _repo(bound=45, per_condition=[45, 0], entity_fqns=[])
        result = await _create(repo)

        sample = result["binding_diagnostics"]["bound_sample"]
        # Display form — the ``<project_id>::`` prefix is never written by authors.
        assert sample == ["file/ai-council/ui/src/pages/A.tsx"]


class TestZeroBinding:
    @pytest.mark.asyncio
    async def test_real_entity_fqns_are_offered_as_the_shape_to_copy(self) -> None:
        repo = _repo(
            bound=0,
            per_condition=[0, 0],
            entity_fqns=[
                f"{PID}::file/ai-council/ui/src/features/chat/components/ChatInput.tsx",
                f"{PID}::python_class/ai-council.services.graph-service.src.x.Y",
            ],
        )
        result = await _create(repo)

        examples = result["binding_diagnostics"]["entity_fqn_examples"]
        assert examples == [
            "file/ai-council/ui/src/features/chat/components/ChatInput.tsx",
            "python_class/ai-council.services.graph-service.src.x.Y",
        ]
        assert all(PID not in e for e in examples)

    @pytest.mark.asyncio
    async def test_examples_are_omitted_when_the_binding_worked(self) -> None:
        repo = _repo(bound=45, per_condition=[45, 0], entity_fqns=["x"])
        result = await _create(repo)

        assert "entity_fqn_examples" not in result["binding_diagnostics"]


class TestNoDiagnosticsWhenNotApplicable:
    @pytest.mark.asyncio
    async def test_project_scope_has_no_binding_diagnostics(self) -> None:
        repo = _repo(bound=0, per_condition=[], entity_fqns=[])
        result = await create_convention(
            repo, PID, "Global rule", "body", scope="project",
        )
        assert "binding_diagnostics" not in result

    @pytest.mark.asyncio
    async def test_entity_scope_without_conditions_is_refused_before_anything_is_written(
        self,
    ) -> None:
        """Until ADR-148 this rule was created, answered with no diagnostics, and reached no one.
        The binding contract now refuses it before a node exists, so there is nothing to diagnose."""
        repo = _repo(bound=0, per_condition=[], entity_fqns=[])
        with pytest.raises(ConventionContractRefused):
            await create_convention(repo, PID, "Rule", "body", scope="entity")
        repo.create_node_if_absent.assert_not_awaited()
