"""Canonical text of a UUID, shared by the areas that compare ids as text."""

from __future__ import annotations

from uuid import UUID


def _canonical_uuid(value: str) -> str:
    """Normalise a UUID string to its lowercase canonical form.

    Postgres compares ``uuid`` values bytewise, which only agrees with Python's
    string comparison for the canonical lowercase form. Every id that feeds the
    ``project_a_id < project_b_id`` ordering must pass through here, or a
    caller-supplied uppercase UUID would order one way in Python and the other
    way in the CHECK constraint.

    Raises:
        ValueError: the value is not a UUID.
    """
    return str(UUID(value))
