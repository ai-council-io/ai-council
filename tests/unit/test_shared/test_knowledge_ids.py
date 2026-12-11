"""Tests for the shared knowledge_point_id helper."""
from __future__ import annotations

from uuid import UUID

from ai_council_shared.knowledge_ids import knowledge_point_id


def test_returns_a_valid_uuid_string() -> None:
    point_id = knowledge_point_id("project::knowledge/decision/foo-bar")
    # Round-trip through UUID parsing — invalid strings would raise.
    assert UUID(point_id) is not None


def test_is_deterministic_for_the_same_fqn() -> None:
    fqn = "project::knowledge/decision/foo-bar"
    assert knowledge_point_id(fqn) == knowledge_point_id(fqn)


def test_distinct_fqns_get_distinct_ids() -> None:
    a = knowledge_point_id("project::knowledge/decision/foo-bar")
    b = knowledge_point_id("project::knowledge/decision/baz-qux")
    assert a != b
