"""A convention's binding contract holds on every write, judged on the MERGED state (ADR-148).

Each scope binds exactly one way — `entity` by its conditions, `path` by its globs, `project` by
neither (`ai_council_shared.convention_binding.binding_contract_refusal`). ADR-140 put that check
at the gateway and the MCP tool, where it can judge only the fields a request carries: a partial
update never shows the stored half, so `scope=path` sent alone over an entity rule was judged by
nobody, and neither was a direct gRPC caller. Measured on the stand 2026-09-23: 6 of 463 live
rules broke the contract — 2 entity rules with no conditions (they reach nobody) and 4 project
rules still carrying conditions (which do nothing).

graph-service owns the node, so it judges the node: stored row plus update, in
`plan_binding_update`. A scope change carries the old scope's binding away with it — the UI sends
only the new scope's half, so refusing stored leftovers would refuse every scope switch — and the
APPLIES_TO edges go with it: before this, a rule moved from `entity` to `path` kept reaching the
entities its old conditions had bound, whatever its globs said.

What it does not do: rewrite rules already stored off-contract. Those are shown
(`contract_issue`), not repaired — whether a project rule's leftover conditions were meant as an
entity rule is its author's call. A text-only edit leaves the binding alone for the same reason.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock

import pytest
from ai_council_proto.ai_council.graph.v1 import UpdateConventionRequest
from ai_council_shared.content_hash import convention_content_hash
from graph_service.audit import NullAuditEmitter
from graph_service.domain import conventions
from graph_service.domain.conventions import (
    _READ_CONVENTION_BODY_CYPHER,
    DELETE_BINDINGS_CYPHER,
    GET_CONVENTION_CYPHER,
    UNBIND_OUTSIDE_ENTITY_SCOPE_CYPHER,
    ConventionContractRefused,
    _row_to_convention,
    create_convention,
    plan_binding_update,
    rebind_all_conventions,
    update_convention,
)
from graph_service.servicer import GraphServiceImpl
from grpclib.const import Status as GRPCStatus
from grpclib.exceptions import GRPCError

PID = "11111111-1111-1111-1111-111111111111"
FQN = f"{PID}::convention/keep-the-gateway-thin"
CONDITIONS = {"operator": "OR", "conditions": [{"type": "fqn_match", "pattern": "api_gateway"}]}
GLOBS = ["services/api-gateway/**"]


def _stored(scope: str, *, conditions: dict[str, Any] | None = None, globs: list[str] | None = None) -> dict[str, Any]:
    """A row as `_READ_CONVENTION_BODY_CYPHER` projects it — both halves JSON strings or empty."""
    return {
        "name": "Keep the gateway thin",
        "description": "No business logic in api-gateway.",
        "severity": "must",
        "category": "architecture",
        "scope": scope,
        "binding_conditions": json.dumps(conditions) if conditions else "",
        "path_globs": json.dumps(globs) if globs else "",
        "author_ids": "[]",
        "content_hash": "h" * 64,
    }


class _Repo:
    """Answers the reads the update path makes and records every query it was sent."""

    def __init__(self, stored: dict[str, Any] | None) -> None:
        self.stored = stored
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.create_node_if_absent = AsyncMock(return_value=True)

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:
        self.calls.append((cypher, params))
        if cypher == _READ_CONVENTION_BODY_CYPHER:
            return [self.stored] if self.stored else []
        if cypher == GET_CONVENTION_CYPHER:
            return [{**self.stored, "fqn": FQN}] if self.stored else []
        if "c.updated_at = $now" in cypher and " SET " in cypher:
            return [{"fqn": params["fqn"]}] if self.stored else []
        if cypher == DELETE_BINDINGS_CYPHER:
            return [{"deleted": 3}]
        return []

    def writes(self) -> list[dict[str, Any]]:
        return [p for c, p in self.calls if "c.updated_at = $now" in c and " SET " in c]

    def sent(self, cypher: str) -> bool:
        return any(c == cypher for c, _ in self.calls)


# ---------------------------------------------------------------------------
# The plan — pure: stored row + what the caller sent → what the node will hold
# ---------------------------------------------------------------------------


def test_a_text_only_edit_does_not_touch_the_binding() -> None:
    stored = _stored("project", conditions=CONDITIONS)
    assert plan_binding_update(stored, scope=None, conditions=None, globs=None) is None


def test_moving_an_entity_rule_to_path_drops_its_conditions_and_its_edges() -> None:
    plan = plan_binding_update(_stored("entity", conditions=CONDITIONS), scope="path", conditions=None, globs=GLOBS)

    assert plan is not None
    assert (plan.scope, plan.conditions, plan.globs) == ("path", None, GLOBS)
    assert plan.conditions_json == ""  # written, and written empty
    assert plan.unbind and not plan.rebind


def test_moving_a_path_rule_to_entity_drops_its_globs_and_binds() -> None:
    plan = plan_binding_update(_stored("path", globs=GLOBS), scope="entity", conditions=CONDITIONS, globs=None)

    assert plan is not None
    assert (plan.scope, plan.conditions, plan.globs) == ("entity", CONDITIONS, [])
    assert plan.globs_json == ""
    assert plan.rebind and not plan.unbind


@pytest.mark.parametrize(
    ("stored", "sent", "says"),
    [
        (_stored("entity", conditions=CONDITIONS), {"scope": "path"}, "path_globs"),
        (_stored("path", globs=GLOBS), {"scope": "entity"}, "conditions"),
        (_stored("path", globs=GLOBS), {"conditions": CONDITIONS}, "scope='entity' only"),
        (_stored("entity", conditions=CONDITIONS), {"globs": GLOBS}, "scope='path' only"),
        (_stored("path", globs=GLOBS), {"globs": []}, "path_globs"),
        (_stored("project"), {"conditions": CONDITIONS}, "scope='entity' only"),
    ],
    ids=[
        "entity-to-path-without-globs", "path-to-entity-without-conditions",
        "conditions-on-a-path-rule", "globs-on-an-entity-rule", "path-rule-emptied",
        "conditions-on-a-project-rule",
    ],
)
def test_a_merged_state_that_binds_wrongly_is_refused(stored: dict[str, Any], sent: dict[str, Any], says: str) -> None:
    with pytest.raises(ConventionContractRefused, match=says):
        plan_binding_update(
            stored, scope=sent.get("scope"), conditions=sent.get("conditions"), globs=sent.get("globs"),
        )


def test_clearing_the_globs_of_an_entity_rule_is_allowed() -> None:
    """The control for the refusals above: an empty list on a scope that ignores globs is not a
    contradiction, it is the cleanup the scope change would have done anyway."""
    plan = plan_binding_update(_stored("entity", conditions=CONDITIONS), scope=None, conditions=None, globs=[])

    assert plan is not None
    assert plan.globs == []
    assert plan.conditions == CONDITIONS


def test_restating_a_project_scope_clears_leftover_conditions() -> None:
    """One of the four live off-contract rules, brought back by any edit that names its scope."""
    plan = plan_binding_update(_stored("project", conditions=CONDITIONS), scope="project", conditions=None, globs=None)

    assert plan is not None
    assert (plan.conditions, plan.conditions_json, plan.unbind) == (None, "", True)


def test_a_project_rule_with_an_empty_condition_list_is_coherent() -> None:
    """`{"operator": "AND", "conditions": []}` is how older writers stored "no conditions" — it
    must read as none, or every such project rule would be refused on its next edit."""
    empty = {"operator": "AND", "conditions": []}
    plan = plan_binding_update(_stored("project", conditions=empty), scope="project", conditions=None, globs=None)

    assert plan is not None


# ---------------------------------------------------------------------------
# update_convention — the plan applied to the node
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_scope_change_writes_the_merged_body_and_hashes_it() -> None:
    repo = _Repo(_stored("entity", conditions=CONDITIONS))

    await update_convention(repo, PID, FQN, scope="path", path_globs=GLOBS)  # type: ignore[arg-type]

    (write,) = repo.writes()
    assert write["scope"] == "path"
    assert write["bc"] == ""
    assert write["path_globs"] == json.dumps(GLOBS)
    assert write["content_hash"] == convention_content_hash(
        name="Keep the gateway thin", description="No business logic in api-gateway.",
        severity="must", category="architecture", scope="path",
        binding_conditions=None, path_globs=GLOBS,
    )
    assert repo.sent(DELETE_BINDINGS_CYPHER), "the entity edges of the old scope survived the move"


@pytest.mark.asyncio
async def test_a_refused_update_writes_nothing() -> None:
    repo = _Repo(_stored("entity", conditions=CONDITIONS))

    with pytest.raises(ConventionContractRefused):
        await update_convention(repo, PID, FQN, scope="path")  # type: ignore[arg-type]

    assert repo.writes() == []
    assert not repo.sent(DELETE_BINDINGS_CYPHER)


@pytest.mark.asyncio
async def test_a_text_only_edit_of_an_off_contract_rule_leaves_its_binding_alone() -> None:
    repo = _Repo(_stored("project", conditions=CONDITIONS))

    await update_convention(repo, PID, FQN, description="Reworded.")  # type: ignore[arg-type]

    (write,) = repo.writes()
    assert "bc" not in write and "path_globs" not in write
    assert not repo.sent(DELETE_BINDINGS_CYPHER)


@pytest.mark.asyncio
async def test_moving_to_entity_binds_the_rule(monkeypatch: pytest.MonkeyPatch) -> None:
    bind = AsyncMock(return_value=4)
    monkeypatch.setattr(conventions, "bind_convention", bind)
    repo = _Repo(_stored("path", globs=GLOBS))

    await update_convention(
        repo, PID, FQN, scope="entity", binding_conditions=CONDITIONS,  # type: ignore[arg-type]
    )

    bind.assert_awaited_once_with(repo, PID, FQN)
    (write,) = repo.writes()
    assert write["path_globs"] == ""


# ---------------------------------------------------------------------------
# create_convention — refused before anything is read or written
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("scope", "bc", "globs"),
    [("entity", None, None), ("project", CONDITIONS, None), ("path", None, None), ("entity", CONDITIONS, GLOBS)],
    ids=["entity-without-conditions", "project-with-conditions", "path-without-globs", "entity-with-globs"],
)
async def test_the_owner_refuses_a_create_that_binds_wrongly(
    scope: str, bc: dict[str, Any] | None, globs: list[str] | None,
) -> None:
    repo = _Repo(None)

    with pytest.raises(ConventionContractRefused):
        await create_convention(
            repo, PID, name="Rule", description="Body.", scope=scope,  # type: ignore[arg-type]
            binding_conditions=bc, path_globs=globs,
        )

    assert repo.calls == [], "the refusal must come before the identity read"
    repo.create_node_if_absent.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_coherent_project_create_is_not_refused() -> None:
    """The control: the shape `test_content_hash_invariant.py` creates must still pass."""
    repo = _Repo(None)

    await create_convention(
        repo, PID, name="Rule", description="Body.", scope="project",  # type: ignore[arg-type]
        binding_conditions={"operator": "AND", "conditions": []},
    )

    repo.create_node_if_absent.assert_awaited_once()


# ---------------------------------------------------------------------------
# Edges are derived data: the full rebind drops the ones no scope binds by
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_full_rebind_drops_edges_of_rules_that_do_not_bind_by_edges() -> None:
    repo = _Repo(None)

    await rebind_all_conventions(repo, PID)  # type: ignore[arg-type]

    swept = [p for c, p in repo.calls if c == UNBIND_OUTSIDE_ENTITY_SCOPE_CYPHER]
    assert swept == [{"pid": PID}]


# ---------------------------------------------------------------------------
# What is stored off-contract is SHOWN, in the words the refusal would use
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("row", "says"),
    [
        (_stored("project", conditions=CONDITIONS), "scope='entity' only"),
        (_stored("entity"), "conditions"),
        (_stored("path"), "path_globs"),
        (_stored("entity", conditions=CONDITIONS, globs=GLOBS), "scope='path' only"),
    ],
    ids=["project-with-conditions", "entity-without-conditions", "path-without-globs", "entity-with-globs"],
)
def test_an_off_contract_rule_names_its_issue(row: dict[str, Any], says: str) -> None:
    assert says in _row_to_convention({**row, "fqn": FQN}, {})["contract_issue"]


@pytest.mark.parametrize(
    "row",
    [_stored("entity", conditions=CONDITIONS), _stored("path", globs=GLOBS), _stored("project")],
    ids=["entity", "path", "project"],
)
def test_a_coherent_rule_carries_no_issue(row: dict[str, Any]) -> None:
    assert _row_to_convention({**row, "fqn": FQN}, {})["contract_issue"] == ""


# ---------------------------------------------------------------------------
# The servicer turns the refusal into the status a caller can act on
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_refused_update_is_invalid_argument_on_the_wire() -> None:
    servicer = GraphServiceImpl(repository=_Repo(_stored("entity", conditions=CONDITIONS)), audit=NullAuditEmitter())  # type: ignore[arg-type]

    with pytest.raises(GRPCError) as raised:
        await servicer.update_convention(UpdateConventionRequest(project_id=PID, fqn=FQN, scope="path"))

    assert raised.value.status is GRPCStatus.INVALID_ARGUMENT
    assert "path_globs" in str(raised.value.message)


@pytest.mark.asyncio
async def test_an_update_of_a_missing_rule_is_not_found_on_the_wire() -> None:
    """It answered `{"error": "Convention not found"}` with status OK, which the gateway's write
    helper hands back as a 200 — a caller reading the status learned the edit had landed."""
    servicer = GraphServiceImpl(repository=_Repo(None), audit=NullAuditEmitter())  # type: ignore[arg-type]

    with pytest.raises(GRPCError) as raised:
        await servicer.update_convention(UpdateConventionRequest(project_id=PID, fqn=FQN, description="x"))

    assert raised.value.status is GRPCStatus.NOT_FOUND
