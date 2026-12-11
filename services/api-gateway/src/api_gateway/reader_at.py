"""Where a reader stands, as the query states it: ``branch``, ``repo_id`` and ``base`` (ADR-061 §13, ADR-233).

``base`` is ``git merge-base HEAD <default branch>`` measured in the reader's tree — by the context hook, or by
the hook whose reading the branch memo kept for an MCP call. graph-service cuts the default line at it. The
gateway forwards the three as sent and decides nothing by them; a route declares
``reader: Annotated[ReaderAt, Depends(reader_at)] = NOWHERE`` and the query names stay the ones callers send.
Empty fields: nothing was measured.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ReaderAt:
    """The reader's branch, the repository when named, and the base its tree measured beside the branch."""

    branch: str = ""
    repo_id: str = ""
    base: str = ""


NOWHERE = ReaderAt()


def reader_at(branch: str = "", repo_id: str = "", base: str = "") -> ReaderAt:
    """The query's three coordinates as one value — the names the callers send are unchanged."""
    return ReaderAt(branch=branch, repo_id=repo_id, base=base)
