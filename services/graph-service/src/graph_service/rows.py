"""Reading Neo4j result rows without letting a NULL through.

Neo4j has no column constraints: a node written by an older version of the
code — or by a path that simply never set a property — has that property
missing. Cypher still projects the column, so the row arrives with the key
PRESENT and the value ``None``.

That is the trap. ``row.get(key, default)`` looks like it handles it and does
not: the default only fires when the key is absent, which for a projected
column never happens. The ``None`` travels on to the gateway, whose response
models type these as ``str``/``int``, and pydantic refuses it — even where the
field has a default of its own. ``ResponseValidationError`` is not per-item, so
a single such row fails the WHOLE payload: a project loses its entire list to an
anonymous 500. That is how the 2026-07-28 convention incident played out, one
property short of this exact shape.

So every domain that shapes a Cypher row for the wire reads it through
:func:`prop`.
"""

from __future__ import annotations

from typing import Any, TypeVar

_T = TypeVar("_T")


def prop(row: dict[str, Any], key: str, default: _T) -> _T:
    """Column ``key`` of ``row``, with NULL treated as "not supplied".

    Only NULL is an absence. A present ``0`` or ``""`` is an answer and is
    returned as-is — collapsing those into the default would silently rewrite
    stored data, which is the other half of the same class of bug.
    """
    value = row.get(key)
    return default if value is None else value  # type: ignore[return-value]


def text(row: dict[str, Any], key: str, default: str = "") -> str:
    """:func:`prop` for a column the wire contract declares as a string.

    Neo4j will happily store a list or a number where our writers only ever put
    a string, and nothing in the database enforces otherwise. Such a value does
    not just fail the gateway's response model — it can break this service
    first: an ``fqn`` that arrived as a list made ``default_hashes.get(fqn)``
    raise ``TypeError: unhashable type``.

    Coerce rather than drop. ``str(7)`` still tells the reader what is stored,
    while dropping it would hide the anomaly — and hiding reshaped input is the
    defect this whole incident started from.
    """
    value = row.get(key)
    if value is None:
        return default
    return value if isinstance(value, str) else str(value)


def integer(row: dict[str, Any], key: str, default: int = 0) -> int:
    """:func:`prop` for a column the wire contract declares as an integer.

    Today these are Cypher aggregates (``count(r)``, ``size(...)``) and cannot
    be anything else — but "cannot" is a property of the current queries, not of
    the store, and the read path must not depend on it. Anything uncountable
    falls back to the default rather than failing the whole response.
    """
    value = row.get(key)
    if isinstance(value, bool) or value is None:
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default
