"""A stored convention carries only the half of a binding its scope reads (ADR-148, reconciliation).

Every write has been judged by the binding contract since ADR-140/148, but the rules written before
it are still in the graph. Measured on the stand 2026-09-23: four live project rules in ai_council
carried conditions — created WITH them between April and June, when nothing refused the pair — and
one soft-deleted rule did too. Conditions on a project or path rule are never evaluated, so taking
them away changes no delivery; it does change the stored body, so the hash moves and every change is
audited with what was taken.

What a start cannot decide stays exactly as it is: a rule the removal would leave inert (an entity
rule with no conditions, a path rule with no globs) keeps its foreign half, because that half is the
only record of what its author meant it to reach. The read path flags such a rule for its author.

The Cypher itself — compare-and-set, the edge sweep — is judged against a real Neo4j in
``tests/integration/test_convention_binding_reconciliation_neo4j.py``; a stand-in repository cannot
contradict the author of the query.
"""

from __future__ import annotations

import json
import logging
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import graph_service.main as main_mod
import pytest
from ai_council_shared.content_hash import convention_content_hash
from graph_service.audit import emit_binding_reconciliations
from graph_service.domain import conventions
from graph_service.domain.conventions import (
    BindingReconciliation,
    BindingReconciliationOutcome,
    plan_binding_reconciliation,
    reconcile_convention_bindings,
)

PID = "a1000000-0000-4000-8000-000000000001"
COND = {"operator": "OR", "conditions": [{"type": "fqn_match", "pattern": "scripts/hooks/.*"}]}
GLOBS = ["scripts/hooks/**", "scripts/install-hooks.sh"]
#: How the pre-ADR-140 gateway stored "no conditions" for a rule sent with none: an OBJECT with an
#: empty list. It is not a foreign half (it binds nothing), and rewriting it would move the hash of
#: every such rule for nothing.
EMPTY_OBJECT = {"operator": "AND", "conditions": []}


def _hash(scope: str | None, conditions: dict[str, Any] | None, globs: list[str] | None, name: str) -> str:
    return convention_content_hash(
        name=name, description="d", severity="must", category="architecture",
        scope=scope or "entity", binding_conditions=conditions, path_globs=globs,
    )


def _row(
    name: str,
    scope: str | None,
    conditions: dict[str, Any] | None = None,
    globs: list[str] | None = None,
) -> dict[str, Any]:
    """A convention as the scan returns it — stored the way the legacy writers stored it."""
    return {
        "fqn": f"{PID}::convention/{name}",
        "project_id": PID,
        "name": name,
        "description": "d",
        "severity": "must",
        "category": "architecture",
        "scope": scope,
        "binding_conditions": json.dumps(conditions) if conditions else "",
        "path_globs": json.dumps(globs) if globs else "",
        "content_hash": _hash(scope, conditions, globs, name),
    }


class TestWhatAScopeDoesNotRead:
    def test_a_project_rule_loses_its_conditions(self) -> None:
        row = _row("single-unified-hook-installer", "project", COND)
        plan = plan_binding_reconciliation(row)
        assert plan is not None
        assert (plan.conditions_before, plan.conditions_after) == (COND, None)
        assert (plan.globs_before, plan.globs_after) == ((), ())
        assert plan.content_hash_before == row["content_hash"]
        # The hash every writer computes for the body that remains — not a hash of its own.
        assert plan.content_hash_after == _hash("project", None, None, "single-unified-hook-installer")
        assert plan.content_hash_after != plan.content_hash_before

    def test_a_path_rule_loses_its_conditions_and_keeps_its_globs(self) -> None:
        plan = plan_binding_reconciliation(_row("p", "path", COND, GLOBS))
        assert plan is not None
        assert plan.conditions_after is None
        assert plan.globs_after == tuple(GLOBS)
        assert plan.content_hash_after == _hash("path", None, GLOBS, "p")

    def test_an_entity_rule_loses_its_globs_and_keeps_its_conditions(self) -> None:
        plan = plan_binding_reconciliation(_row("e", "entity", COND, GLOBS))
        assert plan is not None
        assert (plan.conditions_after, plan.globs_after) == (COND, ())
        assert plan.globs_before == tuple(GLOBS)
        assert plan.content_hash_after == _hash("entity", COND, None, "e")

    def test_a_project_rule_loses_its_globs(self) -> None:
        plan = plan_binding_reconciliation(_row("g", "project", None, GLOBS))
        assert plan is not None
        assert (plan.conditions_after, plan.globs_after) == (None, ())

    def test_a_rule_stored_without_a_scope_is_read_as_an_entity_rule(self) -> None:
        # Nodes older than the property: every reader coalesces a missing scope to entity.
        plan = plan_binding_reconciliation(_row("legacy", None, COND, GLOBS))
        assert plan is not None
        assert (plan.scope, plan.conditions_after, plan.globs_after) == ("entity", COND, ())

    @pytest.mark.parametrize(
        ("scope", "conditions", "globs"),
        [
            ("entity", COND, None),
            ("project", None, None),
            ("path", None, GLOBS),
            ("project", EMPTY_OBJECT, None),
        ],
        ids=["entity-with-conditions", "clean-project", "path-with-globs", "project-empty-object"],
    )
    def test_a_rule_on_the_contract_is_not_touched(
        self, scope: str, conditions: dict[str, Any] | None, globs: list[str] | None,
    ) -> None:
        assert plan_binding_reconciliation(_row("ok", scope, conditions, globs)) is None

    @pytest.mark.parametrize(
        ("scope", "conditions", "globs"),
        [("path", COND, None), ("entity", None, GLOBS), ("entity", EMPTY_OBJECT, GLOBS)],
        ids=["path-without-globs", "entity-without-conditions", "entity-with-empty-object"],
    )
    def test_a_rule_the_removal_would_leave_inert_keeps_everything(
        self, scope: str, conditions: dict[str, Any] | None, globs: list[str] | None,
    ) -> None:
        # Its foreign half is the only record of what it was meant to reach.
        assert plan_binding_reconciliation(_row("inert", scope, conditions, globs)) is None

    def test_a_scope_the_product_does_not_know_is_not_judged(self) -> None:
        # A pass that writes decides only what it can read: which half an unknown scope reads is
        # not something it knows, so nothing is taken.
        assert plan_binding_reconciliation(_row("odd", "Project", COND, GLOBS)) is None


def _repo(
    rows: list[dict[str, Any]], *, edges: int = 0, moved: frozenset[str] = frozenset(),
) -> tuple[MagicMock, list[dict[str, Any]], list[str]]:
    """A stand-in answering the three statements the pass runs, recording writes and sweeps."""
    writes: list[dict[str, Any]] = []
    sweeps: list[str] = []

    async def query(cypher: str, **params: Any) -> list[dict[str, Any]]:
        if "APPLIES_TO" in cypher and "DELETE r" in cypher:
            sweeps.append(cypher)
            return [{"dropped": edges}]
        if "SET c.binding_conditions" in cypher:
            writes.append(params)
            return [] if params["fqn"] in moved else [{"fqn": params["fqn"]}]
        if "RETURN c.fqn AS fqn, c.project_id AS project_id" in cypher:
            return rows
        return []

    repo = MagicMock()
    repo.query = AsyncMock(side_effect=query)
    return repo, writes, sweeps


@pytest.mark.asyncio
class TestThePass:
    async def test_it_writes_the_remaining_binding_against_the_hash_it_read(self) -> None:
        row = _row("fix-every-error-you-encounter", "project", {
            "operator": "AND", "conditions": [{"type": "fqn_match", "pattern": ".*"}],
        })
        repo, writes, _ = _repo([row])
        outcome = await reconcile_convention_bindings(repo)
        assert [r.fqn for r in outcome.reconciled] == [row["fqn"]]
        assert len(writes) == 1
        write = writes[0]
        assert write["expected_hash"] == row["content_hash"]
        # Only the foreign half is taken; the kept one is not rewritten.
        assert (write["drop_conditions"], write["drop_globs"]) == (True, False)
        assert write["new_hash"] == _hash("project", None, None, "fix-every-error-you-encounter")

    async def test_a_rule_edited_meanwhile_is_not_reported_as_reconciled(self) -> None:
        row = _row("edited", "project", COND)
        repo, writes, _ = _repo([row], moved=frozenset({row["fqn"]}))
        outcome = await reconcile_convention_bindings(repo)
        assert len(writes) == 1
        assert outcome.reconciled == ()

    async def test_a_rule_it_cannot_decide_is_named_and_not_written(self) -> None:
        row = _row("inert-path", "path", COND)
        repo, writes, _ = _repo([row])
        outcome = await reconcile_convention_bindings(repo)
        assert writes == []
        assert outcome.reconciled == ()
        assert [fqn for fqn, _ in outcome.left_for_author] == [row["fqn"]]
        assert "path_globs" in outcome.left_for_author[0][1]

    async def test_a_rule_on_the_contract_is_neither_written_nor_named(self) -> None:
        repo, writes, _ = _repo([_row("ok", "project", EMPTY_OBJECT)])
        outcome = await reconcile_convention_bindings(repo)
        assert (writes, outcome.reconciled, outcome.left_for_author) == ([], (), ())

    async def test_edges_of_rules_that_do_not_bind_by_edges_go_in_every_project(self) -> None:
        # 27 edges on a project rule that had been an entity rule for one minute (2026-07-11).
        repo, _, sweeps = _repo([], edges=27)
        outcome = await reconcile_convention_bindings(repo)
        assert outcome.edges_dropped == 27
        assert len(sweeps) == 1
        # Every project: a project nobody re-analyses never reaches the per-analysis sweep.
        assert "$pid" not in sweeps[0]
        assert "coalesce(c.scope, 'entity') <> 'entity'" in sweeps[0]

    async def test_a_steady_state_start_writes_nothing(self) -> None:
        repo, writes, _ = _repo([])
        outcome = await reconcile_convention_bindings(repo)
        assert (writes, outcome.reconciled, outcome.left_for_author, outcome.edges_dropped) == (
            [], (), (), 0,
        )


class _Recording:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def emit(self, **kwargs: Any) -> None:
        self.calls.append(kwargs)


def _reconciled() -> BindingReconciliation:
    plan = plan_binding_reconciliation(_row("gRPC channels only via shared helpers", "project", COND))
    assert plan is not None
    return plan


@pytest.mark.asyncio
async def test_each_change_is_audited_with_what_was_taken() -> None:
    # The removed half lives on only in this row, so it is the whole undo.
    plan = _reconciled()
    audit = _Recording()
    await emit_binding_reconciliations(audit, [plan])
    assert len(audit.calls) == 1
    call = audit.calls[0]
    assert (call["entity_type"], call["entity_id"], call["action"], call["project_id"]) == (
        "convention", plan.fqn, "update", PID,
    )
    before, after = call["payload_before"], call["payload_after"]
    assert (before["scope"], before["binding_conditions"], before["path_globs"]) == ("project", COND, [])
    assert (after["scope"], after["binding_conditions"], after["path_globs"]) == ("project", None, [])
    assert (before["content_hash"], after["content_hash"]) == (
        plan.content_hash_before, plan.content_hash_after,
    )
    assert "ADR-148" in after["reason"]


@pytest.mark.asyncio
async def test_the_start_runs_the_pass_and_hands_its_changes_to_the_audit(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    plan = _reconciled()
    inert = f"{PID}::convention/inert-path"
    monkeypatch.setattr(
        conventions, "reconcile_convention_bindings",
        AsyncMock(return_value=BindingReconciliationOutcome(
            reconciled=(plan,), left_for_author=((inert, "a path rule with no globs"),), edges_dropped=27,
        )),
    )
    emit = AsyncMock()
    monkeypatch.setattr(main_mod, "emit_binding_reconciliations", emit)

    with caplog.at_level(logging.INFO, logger=main_mod.__name__):
        await main_mod._repair_stored_records(MagicMock())

    emit.assert_awaited_once()
    assert emit.await_args_list[0].args[1] == (plan,)
    messages = [(r.levelname, r.getMessage()) for r in caplog.records]
    assert any(level == "INFO" and plan.fqn in text for level, text in messages)
    assert any(level == "INFO" and "27" in text for level, text in messages)
    # What no start can decide is a WARNING that names the rule and why.
    assert any(
        level == "WARNING" and inert in text and "a path rule with no globs" in text
        for level, text in messages
    )
