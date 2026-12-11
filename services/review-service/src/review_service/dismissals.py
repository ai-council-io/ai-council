"""Marking a finding "not an issue" on its change, and taking the mark back (ADR-162).

The mark is a `:ReviewDismissal` node in the project's BASE scope, keyed by the line
(`line_scope`, the overlay scope of the branch) and the finding's fingerprint. Why it
lives apart from the finding, and what it therefore cannot do, is in
`domain/dismissal.py` — read that first.

**What this does NOT do.** It does not serialise two marks of one finding: `MERGE`
without a uniqueness constraint can create both when two clicks race, so every reader
takes ONE mark per finding (`head(collect(d))`) and a restore removes all of them. It
does not remove a mark when the branch goes: `_drop_overlays_of_vanished` in
graph-service does, with the branch's overlay — the sweep that sees a branch vanish is
the one place that knows the line is over. A branch nobody ever pushed is never seen
vanishing, so its marks stay until the project is deleted, like its review state (the
age sweep `review_retention` is written and wired to nothing).

## One statement decides AND writes

The mark is refused when the line's current review does not raise the finding: a
page opened before a newer run must not mark what that run replaced. Checking with a
read and then writing would race `RETIRE_SUPERSEDED_FINDINGS`, so the check is the
`MATCH` of the same statement: no finding, no row, no mark.

Written through graph-service's `Query(write=True)`, the way `RETIRE_SUPERSEDED_
FINDINGS` is — review-service never opens Neo4j itself. The node carries no `:Entity`:
a person's judgement is not code, and nothing that walks entities (search, overviews,
exports) should meet it.
"""

from __future__ import annotations

import logging
from typing import Protocol

from ai_council_proto.ai_council.graph.v1 import GraphServiceStub, QueryRequest
from ai_council_shared.graph_labels import base_entity_mark
from ai_council_shared.graph_query import query_rows
from ai_council_shared.overlays import branch_overlay_id

from review_service.domain.dismissal import Dismissal
from review_service.graph_reader import mark_from_row
from review_service.line_findings import line_findings_match

logger = logging.getLogger(__name__)

#: Marks a finding the line's review raises, once. `ON CREATE SET` only: a second
#: mark — another person, a double click — answers with the first, so "who marked it
#: and when" cannot be moved by clicking again.
#:
#: The snapshot is taken from the finding in the same statement. It is what describes
#: the mark once the reviewer stops raising the finding (an UNMATCHED mark).
DISMISS_FINDING = f"""
// review:dismiss-finding
{line_findings_match('f', '$overlay_scope')}AND f.fingerprint = $fingerprint
WITH f LIMIT 1
MERGE (d:ReviewDismissal {{project_id: $pid, line_scope: $overlay_scope, fingerprint: $fingerprint}})
ON CREATE SET d.repo_id = $repo_id,
              d.branch = $branch,
              d.dismissed_by = $user_id,
              d.dismissed_by_name = $user_name,
              d.dismissed_at = datetime(),
              d.title = coalesce(f.title, ''),
              d.category = coalesce(f.category, ''),
              d.severity = coalesce(f.severity, ''),
              d.file_path = coalesce(f.file_path, ''),
              d.line = coalesce(toString(f.line), '')
// Born with :Entity: project reads and the purge reach nodes through Entity(project_id).
SET d:Entity
{base_entity_mark("d")}
RETURN d.fingerprint AS fingerprint,
       coalesce(d.dismissed_by, '') AS dismissed_by,
       coalesce(d.dismissed_by_name, '') AS dismissed_by_name,
       coalesce(d.dismissed_at, '') AS dismissed_at,
       coalesce(d.title, '') AS title,
       coalesce(d.category, '') AS category,
       coalesce(d.severity, '') AS severity,
       coalesce(d.file_path, '') AS file_path,
       coalesce(d.line, '') AS line
"""

#: Every mark of the finding on the line — one, unless two clicks raced the MERGE.
#: Whether or not the review still raises the finding: an unmatched mark is let go
#: the same way.
RESTORE_FINDING = """
// review:restore-finding
MATCH (d:ReviewDismissal {project_id: $pid, line_scope: $overlay_scope, fingerprint: $fingerprint})
DETACH DELETE d
RETURN count(*) AS removed
"""


class ReviewDismissalStore(Protocol):
    """Where marks are written. The servicer's dependency, satisfied by the class below."""

    async def dismiss(
        self, *, project_id: str, repo_id: str, branch: str, fingerprint: str,
        user_id: str, user_name: str,
    ) -> Dismissal | None: ...

    async def restore(
        self, *, project_id: str, repo_id: str, branch: str, fingerprint: str,
    ) -> int: ...


class GraphReviewDismissals:
    """Writes marks through graph-service.

    Takes the service's one stub rather than opening a channel, for the reason the
    reader and the writer give: a second channel is a second place deciding the
    transport deadline.

    A failed call RAISES. ``None`` from :meth:`dismiss` means "the line's review raises
    no such finding", and a transport failure answered the same way would tell the
    person their finding is gone when the graph merely did not answer.
    """

    def __init__(self, graph: GraphServiceStub) -> None:
        self._graph = graph

    async def dismiss(
        self, *, project_id: str, repo_id: str, branch: str, fingerprint: str,
        user_id: str, user_name: str,
    ) -> Dismissal | None:
        response = await self._graph.query(QueryRequest(
            cypher=DISMISS_FINDING,
            parameters={
                "pid": project_id,
                "overlay_scope": branch_overlay_id(project_id, repo_id, branch),
                "repo_id": repo_id,
                "branch": branch,
                "fingerprint": fingerprint,
                "user_id": user_id,
                "user_name": user_name,
            },
            project_id=project_id,
            write=True,
        ))
        for row in query_rows(response):
            return mark_from_row(row)
        return None

    async def restore(
        self, *, project_id: str, repo_id: str, branch: str, fingerprint: str,
    ) -> int:
        response = await self._graph.query(QueryRequest(
            cypher=RESTORE_FINDING,
            parameters={
                "pid": project_id,
                "overlay_scope": branch_overlay_id(project_id, repo_id, branch),
                "fingerprint": fingerprint,
            },
            project_id=project_id,
            write=True,
        ))
        for row in query_rows(response):
            raw = str(row.get("removed", "")).strip()
            if raw.isdigit():
                return int(raw)
        return 0
