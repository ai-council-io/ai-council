"""Which knowledge THIS session received through Council, and which branches it lives on — a new entry's origin.

HK-D25, second amendment: an entry inherits the lines of what it was made from, and what a session received through
Council is known exactly, per MCP session. `tools/origin_line.py` turns it into a line for a new entry whose writer's
own line was not measured.

What it cannot do, first:
- It lives on the MCP connection (``incoming_connection()``), so it dies with it: a reconnect or a restart of
  mcp-server forgets the session's reads, and a transport with no session (MCP 2026-07-28 over HTTP) remembers
  nothing. Forgetting falls back to the table HK-D25 gives a session with no evidence — never to a guess.
- It counts only ``get_knowledge``: an entry handed over whole. Excerpts in a brief, titles in a listing, a hook's
  delivery and knowledge another tool quotes reach the agent too, and are not seen here.
"""

from __future__ import annotations

import weakref
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from mcp_server.incoming import incoming_connection

__all__ = ["KNOWLEDGE_ORIGIN", "KnowledgeOrigin"]


def _short(fqn: str) -> str:
    return fqn.rsplit("::", 1)[-1]


@dataclass
class KnowledgeOrigin:
    """Per connection: project → entry → the branches the entry lived on when this session read it."""

    _by_connection: weakref.WeakKeyDictionary[Any, dict[str, dict[str, tuple[str, ...]]]] = field(
        default_factory=weakref.WeakKeyDictionary,
    )

    def remember(self, project_id: str, fqn: str, branches: Iterable[object]) -> None:
        """Record that this session was handed ``fqn``; nothing without a session."""
        connection = incoming_connection()
        if connection is None:
            return
        names = tuple(sorted({str(b) for b in branches if b}))
        self._by_connection.setdefault(connection, {}).setdefault(project_id, {})[_short(fqn)] = names

    def received(self, project_id: str) -> dict[str, tuple[str, ...]]:
        """What this session was handed in ``project_id``: entry → its branches (empty: knowledge of the project)."""
        connection = incoming_connection()
        if connection is None:
            return {}
        return dict(self._by_connection.get(connection, {}).get(project_id, {}))


#: One per process, holding nothing of its own: every value sits under the connection that put it.
KNOWLEDGE_ORIGIN = KnowledgeOrigin()
