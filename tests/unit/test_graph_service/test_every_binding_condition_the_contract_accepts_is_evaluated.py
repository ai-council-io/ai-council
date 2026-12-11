"""The write contract and the binding engine agree on what a condition is — in both directions.

`ai_council_shared.convention_binding` decides what a write may carry; `_build_match_cypher`
decides what binds. They are two readers of one format, and the defect this project keeps
meeting is the gap between two readers: the flat input model accepted conditions the engine
then skipped with a log line (an unknown `type`, an `fqn_match` with no `pattern`), and the
rule sat in the store binding less than its author wrote.

So the population is read off the contract, not listed here: every kind the contract accepts
must produce a Cypher fragment, and what the contract stores for it must be exactly what the
engine reads. The control is an unknown kind, which the engine must still turn into nothing —
without it, an engine that returned a fragment for anything would pass.
"""

from __future__ import annotations

import typing

import pytest
from ai_council_shared.convention_binding import CONDITION_TYPES, BindingConditions
from graph_service.domain.conventions import _build_match_cypher

PID = "a1000000-0000-4000-8000-000000000001"


def _one_condition_of(kind: str) -> dict[str, typing.Any]:
    """The smallest condition of `kind` the contract accepts, built from its own schema."""
    schema = BindingConditions.model_json_schema()
    member = next(
        body for body in schema["$defs"].values()
        if body.get("properties", {}).get("type", {}).get("const") == kind
    )
    values: dict[str, typing.Any] = {"type": kind}
    for field in member.get("required", []):
        if field == "type":
            continue
        spec = member["properties"][field]
        values[field] = ["Class"] if spec.get("type") == "array" else "services"
    return BindingConditions.model_validate({"conditions": [values]}).model_dump(
        mode="json",
    )["conditions"][0]


@pytest.mark.parametrize("kind", CONDITION_TYPES)
def test_every_kind_the_contract_accepts_becomes_a_match(kind: str) -> None:
    cypher, params = _build_match_cypher(
        {"operator": "AND", "conditions": [_one_condition_of(kind)]}, PID,
    )
    assert cypher, f"the engine skips a {kind!r} condition the contract accepts"
    assert params["pid"] == PID


def test_an_unknown_kind_still_becomes_nothing() -> None:
    """The control for the test above."""
    cypher, _ = _build_match_cypher(
        {"operator": "AND", "conditions": [{"type": "fqn_matchh", "pattern": "x"}]}, PID,
    )
    assert cypher == ""


def test_the_contract_names_exactly_the_kinds_its_schema_carries() -> None:
    """CONDITION_TYPES is derived, not typed out; this pins that the two stay one list."""
    schema = BindingConditions.model_json_schema()
    kinds = {
        body["properties"]["type"]["const"]
        for body in schema["$defs"].values()
        if "const" in body.get("properties", {}).get("type", {})
    }
    assert kinds == set(CONDITION_TYPES)
