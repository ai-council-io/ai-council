"""What a project's deletion or clear is marked with (ADR-180)."""

from __future__ import annotations

#: The two purges a project can be under (ADR-180), as the column and the CHECK spell them.
PURGE_DELETE = "delete"
PURGE_CLEAR = "clear"
PURGE_KINDS = frozenset({PURGE_DELETE, PURGE_CLEAR})
