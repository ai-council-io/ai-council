"""Every field `EnrichTaskDiff` produces must be declared where the gateway projects it.

The route maps the proto field by field into a `response_model`, and pydantic drops what
a schema does not name — silently, with no error and no failing test. That hop has eaten
a field in this repository four times (`deleted_at`, `deleted`, `branches`, `has_more`).

It ate two more here, and nobody noticed for a whole feature: `smells_delta` and
`impact_summary` shipped with EnrichTaskDiff v2 (T-WD-011), were computed on every
enrichment, and were named by neither the schema nor the route — so the v2 surface had
no reader at all. `degraded` (AF-75) would have been the third.

So the expectation is DERIVED from the producer rather than restated: the roster is the
proto message's own field list. A field added to `EnrichTaskDiffResponse` tomorrow fails
this test until someone decides, in writing, whether it crosses the boundary.
"""

from __future__ import annotations

import inspect

import pytest
from ai_council_proto.ai_council.task_workspace.v1 import EnrichTaskDiffResponse
from api_gateway.schemas.tasks import TaskDiffEnrichmentResponse

_MARKER = {
    "kind": "diff_truncated",
    "target": "task-1",
    "detail": "7 untracked file(s) were omitted from the diff",
}

#: Proto fields that deliberately stop at the boundary. Empty today — and an entry here
#: is a DECISION that must carry its reason, never a way to silence this test.
_NOT_CROSSING: dict[str, str] = {}


def _producer_fields() -> set[str]:
    return set(EnrichTaskDiffResponse.__dataclass_fields__)


def test_the_producer_roster_is_not_empty() -> None:
    """A derivation that finds nothing would make every assertion below vacuous."""
    assert len(_producer_fields()) >= 6


@pytest.mark.parametrize("name", sorted(_producer_fields()))
def test_the_schema_declares_the_field(name: str) -> None:
    if name in _NOT_CROSSING:
        pytest.skip(f"deliberate: {_NOT_CROSSING[name]}")
    assert name in TaskDiffEnrichmentResponse.model_fields, (
        f"EnrichTaskDiffResponse returns {name!r} and the gateway schema does not "
        "declare it, so pydantic drops it one hop before the reader — silently"
    )


@pytest.mark.parametrize("name", sorted(_producer_fields()))
def test_the_route_fills_the_field(name: str) -> None:
    """The other half: a schema can declare a field the route never passes."""
    if name in _NOT_CROSSING:
        pytest.skip(f"deliberate: {_NOT_CROSSING[name]}")
    from api_gateway.routes import tasks  # noqa: PLC0415

    src = inspect.getsource(tasks.get_task_diff_enrichment)
    assert f"{name}=" in src, (
        f"the enrichment route builds its response without {name!r}, so the schema "
        "declares a field that is always empty"
    )


def test_a_marker_survives_validation() -> None:
    """The nested hop: a declared list still has to keep its parts."""
    validated = TaskDiffEnrichmentResponse.model_validate({
        "head_sha": "abc", "working_tree_hash": "wt", "etag": "e",
        "degraded": [_MARKER],
    })

    assert validated.model_dump()["degraded"] == [_MARKER]


def test_no_marker_is_an_empty_list_not_an_absence() -> None:
    """A healthy answer still carries the key, saying plainly that nothing failed."""
    healthy = TaskDiffEnrichmentResponse.model_validate({
        "head_sha": "abc", "working_tree_hash": "wt", "etag": "e",
    })

    assert healthy.model_dump()["degraded"] == []
