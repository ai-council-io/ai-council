"""Every field `GetTaskDiff` produces must survive the gateway — values included.

Sibling of `test_enrichment_survives_the_gateway.py`, for the OTHER envelope of the
same service. That hop has eaten a field in this repository four times (`deleted_at`,
`deleted`, `branches`, `has_more`) plus twice more on the enrichment envelope, and the
diff envelope had no gate at all — which is how peer session `47` found it.

Two halves, because this envelope can lose a field in two different ways:

* **the roster** — derived from the proto message, so a field added tomorrow fails here
  until someone decides in writing whether it crosses;
* **the values** — `commits_ahead` is a TRI-STATE whose "not measurable" arm is `-1`.
  A schema constraint would reject exactly that arm, and its loss reads as ordinary
  silence rather than as an error: the panel would print a confident number where it
  must print an em dash. `commits_omitted`, declared four lines below it, DOES carry
  `ge=0` — so killing `unknown` is one copied line away, and that is the mutation this
  file exists to catch.
"""

from __future__ import annotations

import inspect

import pytest
from ai_council_proto.ai_council.task_workspace.v1 import GetTaskDiffResponse
from api_gateway.schemas.tasks import TaskDiffResponse

#: Proto fields that deliberately stop at the boundary. An entry here is a DECISION and
#: must carry its reason — never a way to silence this test.
_NOT_CROSSING: dict[str, str] = {}

#: The four bases `resolve_unpushed` can answer from, plus the multi-repo disagreement,
#: each with the count shape that basis actually produces. `unknown` is the load-bearing
#: row: it is the ONLY one whose count is negative.
_BASES = [
    ("upstream", 0),
    ("remote_ref", 1),
    ("branch_absent", 2),
    ("mixed", 3),
    ("unknown", -1),
]


def _producer_fields() -> set[str]:
    return set(GetTaskDiffResponse.__dataclass_fields__)


def test_the_producer_roster_is_not_empty() -> None:
    """A derivation that finds nothing would make every assertion below vacuous."""
    assert len(_producer_fields()) >= 8


@pytest.mark.parametrize("name", sorted(_producer_fields()))
def test_the_schema_declares_the_field(name: str) -> None:
    if name in _NOT_CROSSING:
        pytest.skip(f"deliberate: {_NOT_CROSSING[name]}")
    assert name in TaskDiffResponse.model_fields, (
        f"GetTaskDiffResponse returns {name!r} and the gateway schema does not declare "
        "it, so pydantic drops it one hop before the reader — silently"
    )


@pytest.mark.parametrize("name", sorted(_producer_fields()))
def test_the_route_fills_the_field(name: str) -> None:
    """The other half: a schema can declare a field the route never passes."""
    if name in _NOT_CROSSING:
        pytest.skip(f"deliberate: {_NOT_CROSSING[name]}")
    from api_gateway.routes import tasks  # noqa: PLC0415

    src = inspect.getsource(tasks.get_task_diff)
    assert f"{name}=" in src, (
        f"the diff route builds its response without {name!r}, so the schema declares "
        "a field that is always empty"
    )


@pytest.mark.parametrize(("basis", "count"), _BASES)
def test_every_basis_survives_validation(basis: str, count: int) -> None:
    """Each basis must reach the reader carrying its OWN count.

    Not one basis and a control: a set of five where four are non-negative would pass
    against a schema that rejects the fifth, and the fifth is the one that matters.
    """
    validated = TaskDiffResponse.model_validate({
        "head_sha": "abc", "working_tree_hash": "wt", "etag": "e",
        "base_commit": "base",
        "commits_ahead": count, "commits_ahead_basis": basis,
    })

    dumped = validated.model_dump()
    assert dumped["commits_ahead_basis"] == basis
    assert dumped["commits_ahead"] == count, (
        f"basis {basis!r} reached the reader with count {dumped['commits_ahead']} "
        f"instead of {count} — a tri-state that cannot express its unknown arm reports "
        "a confident number where the panel must print an em dash"
    )


def test_the_unknown_arm_is_negative_and_that_is_the_point() -> None:
    """Pins WHY the row above is dangerous, so a future reader cannot mistake it.

    If `unknown` ever stops being negative, this file's argument changes and the `ge=0`
    mutation stops being expressible — better to fail here than to keep a gate guarding
    a hazard that no longer exists.
    """
    unknown_count = dict(_BASES)["unknown"]

    assert unknown_count < 0
    assert all(c >= 0 for b, c in _BASES if b != "unknown")


def test_an_empty_timeline_is_a_list_not_an_absence() -> None:
    """A task with no local commits still carries the key, saying so plainly."""
    healthy = TaskDiffResponse.model_validate({
        "head_sha": "abc", "working_tree_hash": "wt", "etag": "e",
        "base_commit": "base",
    })

    assert healthy.model_dump()["commits"] == []
