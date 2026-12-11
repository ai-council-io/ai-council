"""Where a reviewed line's model findings are: one Cypher match every review query shares.

WHAT THIS DOES NOT DO, first. It reaches only the findings stored under the address
`domain.authored` gives them, `<line scope>::finding/model/…`: a model finding written under
another address is invisible to every review read. Measured on the stand 2026-10-24, both
directions: 4 412 of 4 412 model findings sat under the prefix, and every node under it was a model
finding. The seam is pinned by running the real writer and reading its address back through this
match (`tests/unit/test_review_service/test_a_line_s_findings_are_read_where_they_are_written.py`).
It does not decide WHICH of the line's findings a query wants either — the caller appends its own
`AND …`.

## Why the address, and not the label

`:Finding` has no `project_id` index and never will: a label's only index is the `fqn` one its
writer creates (`Neo4jRepository._ensure_label_index`). A match written
`(f:Finding {project_id: $overlay_scope, source_kind: 'model'})` therefore read every finding of
every project to find one line's, and the queue did it once per reviewed line. On the stand
2026-10-24, 368 441 findings and four lines of one project: 2 951 039 db hits, 22 s — the gateway
answered `/review-queue` after 60 s and the review page stopped opening.

The scope's own index, `Entity(project_id)`, is not enough: a line's overlay also holds the code
nodes of every file its branch changed (61 999 in the widest overlay on the stand, for 9 findings),
so a seek on it costs the overlay — 138 201 db hits, 0.3 s, for the same queue. `Entity(project_id,
fqn)` (ADR-220) seeks the line's scope and the findings' prefix as one range: 566 db hits, 6 ms, the
same rows. The hint says SEEK, not only the index: a plain `USING INDEX` is satisfied by a SCAN of
that index too, and on a small store the planner chose one — every entry of the index read, the
prefix checked in a filter (three of these queries, measured on the test container 2026-10-24).

The label and `source_kind` stay as predicates — the prefix is how the findings are found, the
properties are what a model finding IS. And the match names the governed labels it leaves alone:
the `Query` RPC's plan guard refuses an `:Entity` match that does not (ADR-117).
"""

from __future__ import annotations

import re

from ai_council_shared.graph_labels import ENTITY_MARKER, governed_exclusion

from review_service.domain.authored import MODEL_FINDING_SEGMENT

_VARIABLE = re.compile(r"^[A-Za-z_]\w*$")
#: A parameter (`$overlay_scope`) or a property of a node already in hand (`s.project_id`).
_SCOPE = re.compile(r"^(\$\w+|[A-Za-z_]\w*\.\w+)$")

if not re.fullmatch(r"[\w:/.-]+", MODEL_FINDING_SEGMENT):
    msg = f"the finding segment is rendered into Cypher as a literal: {MODEL_FINDING_SEGMENT!r}"
    raise ValueError(msg)


def line_findings_match(variable: str, scope: str, *, optional: bool = False) -> str:
    """A match of the model findings of the line whose overlay scope is the Cypher ``scope``.

    Ends INSIDE the WHERE, as `project_scope_match` does, so the caller appends `AND …` or starts
    its next clause. ``scope`` is an expression: `$overlay_scope`, or `s.project_id` for a review
    state already matched.
    """
    if not _VARIABLE.match(variable):
        msg = f"not a Cypher variable name: {variable!r}"
        raise ValueError(msg)
    if not _SCOPE.match(scope):
        msg = f"not a parameter or a property: {scope!r}"
        raise ValueError(msg)
    clause = "OPTIONAL MATCH" if optional else "MATCH"
    return (
        f"{clause} ({variable}:{ENTITY_MARKER}) "
        f"USING INDEX SEEK {variable}:{ENTITY_MARKER}(project_id, fqn) "
        f"WHERE {variable}.project_id = {scope} "
        f"AND {variable}.fqn STARTS WITH {scope} + '{MODEL_FINDING_SEGMENT}' "
        f"AND {variable}:Finding AND {variable}.source_kind = 'model' "
        f"AND {governed_exclusion(variable)} "
    )
