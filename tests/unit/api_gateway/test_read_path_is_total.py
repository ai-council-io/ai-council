"""No stored value can cost a project its convention or knowledge list.

The 2026-07-28 incident had one shape (an empty condition list) but a general
form: **the read path was not total.** Neo4j enforces nothing about property
types, ``ResponseValidationError`` is not per-item, so any row the response
model could not represent took the whole payload down with an anonymous 500.
Fixing the one shape that had actually occurred would have left the class open —
and it did, twice: NULL properties (a projected column always exists, so
``row.get(key, default)`` never fires its default) and non-object
``binding_conditions`` were both found afterwards, by looking rather than by
reasoning.

So the property under test is the class, not a list of shapes: feed the row
shaper arbitrary junk in arbitrary fields and the response model must still
serialise. The shaper coerces into its declared contract — coerce, never drop,
so an anomaly stays visible instead of being silently coerced out of sight.

Deterministic: the generator is seeded, so a failure is reproducible from the
printed row.
"""

from __future__ import annotations

import random
from typing import Any

import pytest
from api_gateway.schemas.conventions import ConventionListResponse
from api_gateway.schemas.knowledge import KnowledgeListResponse
from graph_service.domain.conventions import _row_to_convention
from graph_service.domain.knowledge.rows import _entry_from_row

#: Values a JSON/Neo4j property can physically hold, including the ones our
#: writers never produce — the store does not know about our writers.
HOSTILE_VALUES: list[Any] = [
    None, 0, 1, -3, 3.5, 10**20, True, False,
    "", "x", "{}", "[]", "null", "true",
    [], {}, [1], ["a"], [None], [{"fqn": "a"}], {"a": 1},
    {"operator": 5, "conditions": "not-a-list"},
]

CONVENTION_COLUMNS = [
    "fqn", "name", "description", "severity", "category", "scope", "enabled",
    "bound_count", "bound_entities", "binding_conditions", "author_ids",
    "is_draft", "draft_owner_id", "retired_by", "superseded_by_fqn",
    "content_hash", "seeded_content_hash",
]

KNOWLEDGE_COLUMNS = [
    "fqn", "type", "title", "format", "tags", "author_ids", "linked_count",
    "created_at", "updated_at", "deleted_at", "validation_state", "content",
    "affected_patterns", "is_draft", "draft_owner_id",
]


def _rows(columns: list[str], seed: int, count: int) -> list[dict[str, Any]]:
    rng = random.Random(seed)
    return [
        {
            column: rng.choice(HOSTILE_VALUES)
            for column in rng.sample(columns, rng.randint(1, len(columns)))
        }
        for _ in range(count)
    ]


class TestConventionReadPathIsTotal:
    @pytest.mark.parametrize("seed", [1, 777, 20260728])
    def test_no_row_can_fail_the_list(self, seed: int) -> None:
        for row in _rows(CONVENTION_COLUMNS, seed, 400):
            entry = _row_to_convention(row, {})
            try:
                ConventionListResponse.model_validate(
                    {"conventions": [entry], "total": 1},
                )
            except Exception as exc:  # noqa: BLE001 — the point is that nothing escapes
                pytest.fail(f"row {row!r} broke the list: {exc}")

    def test_the_two_shapes_that_actually_occurred(self) -> None:
        """Pinned by name, because they are the ones that reached production."""
        empty_conditions = _row_to_convention(
            {"scope": "entity", "binding_conditions": '{"operator":"AND","conditions":[]}'},
            {},
        )
        all_null = _row_to_convention(dict.fromkeys(CONVENTION_COLUMNS), {})
        response = ConventionListResponse.model_validate(
            {"conventions": [empty_conditions, all_null], "total": 2},
        )
        assert len(response.conventions) == 2
        assert all(c.binds_nothing for c in response.conventions)

    def test_an_anomalous_value_is_shown_not_swallowed(self) -> None:
        """Coerce, never drop: the reader must still see what is stored, or the
        fix would repeat the original sin at the other end of the pipe."""
        entry = _row_to_convention(
            {"binding_conditions": '{"operator":"AND","conditions":[{"type":7}]}'}, {},
        )
        conditions = ConventionListResponse.model_validate(
            {"conventions": [entry], "total": 1},
        ).conventions[0].binding_conditions
        assert conditions is not None
        assert conditions.conditions[0].type == "7"


class TestKnowledgeReadPathIsTotal:
    @pytest.mark.parametrize("seed", [1, 777, 20260728])
    def test_no_row_can_fail_the_list(self, seed: int) -> None:
        for row in _rows(KNOWLEDGE_COLUMNS, seed, 400):
            entry = _entry_from_row(row, include_content=True)
            try:
                KnowledgeListResponse.model_validate({"entries": [entry], "total": 1})
            except Exception as exc:  # noqa: BLE001 — the point is that nothing escapes
                pytest.fail(f"row {row!r} broke the list: {exc}")
