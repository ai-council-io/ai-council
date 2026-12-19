"""Reads of the `:Ticket` projection — list, detail, attachments, batch resolve.

These four queries used to live in three other services: api-gateway drew the
list and the detail screens, rag-service's ticket advice fetched the header, and
the orchestrator's distillation resolved ids to material. Four hand-written
projections of one node, in four repositories, is how a schema change breaks
three readers that nobody thought to look at (ADR-078).

## The detail read is the one that had to move

`get_ticket_detail` folds in the distilled note through
`(:KnowledgeEntry)-[:DISTILLED_FROM]->(:Ticket)`. The api-gateway copy carried
**no visibility predicate at all** — not the soft-delete stamp, not the archive
stamp, not the provisional expiry, not the draft filter — so an entry the
knowledge base considers hidden rendered on the ticket screen anyway, complete
with the body its author had deleted. It is the same defect as the canonical
export (AF-123) and the briefing leak of 2026-08-02, and it is why `:KnowledgeEntry`
is a governed label: a query that does not carry the predicate does not return
less, it returns something wrong.

Here the fold uses :func:`delivery_visibility_filter`, so the note a reader sees
is the note the knowledge base would deliver to them and nothing else.

## Parsing lives here too, not just the Cypher

`journals` and `attachments` are stored by ticketing-service as JSON-array
strings, because a Neo4j node property is scalar. Whoever reads the node has to
know that — so it is domain knowledge, and it was the concrete reason the
gateway held ticket logic at all. It degrades rather than raising: a garbled
property makes an empty list and a log line, never a 500 on a detail screen.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from graph_service.domain import visibility
from graph_service.domain.branches import BranchStore
from graph_service.domain.drafts import delivery_visibility_filter
from graph_service.repository import GraphQuery

logger = logging.getLogger(__name__)

__all__ = [
    "get_ticket_attachments",
    "get_ticket_detail",
    "list_tickets",
    "resolve_tickets",
]

#: Ticket props stored as JSON-array strings (a node property is scalar), parsed
#: back into arrays on the way out.
_JSON_ARRAY_PROPS = ("journals", "attachments")

#: Default page size for the list read. The caller may ask for less.
_LIST_LIMIT = 200

#: How many ids one batch resolve will answer for. A distillation unit names a
#: handful; a request for thousands is a mistake, not a workload.
_RESOLVE_LIMIT = 200

_LIST_RETURN = (
    "RETURN t.fqn AS fqn, t.external_id AS external_id, t.source_id AS source_id, "
    "t.tracker AS tracker, t.subject AS subject, t.status AS status, "
    "t.priority AS priority, t.assignee AS assignee, t.author AS author, "
    "t.url AS url, toString(t.created_on) AS created_on, "
    "toString(t.updated_on) AS updated_on, t.distill_state AS distill_state"
)

#: A ticket number as a person types it: `53368` or `#53368`.
_TICKET_NUMBER = re.compile(r"^#?(\d+)$")
#: A tracker key as a person types it: `KC-12`, `kc-12`, `#KC-12` (Jira's issue keys).
_TICKET_KEY = re.compile(r"^#?([A-Za-z][A-Za-z0-9_]*-\d+)$")


def _search_predicate(search: str) -> str:
    """What a search keeps. ``search`` is "", "number", "key" or "text" — which the query names.

    A number is also the number of a key: people say "twelve" for Jira's KC-12, so `12` keeps
    every ticket whose key ends in `-12` beside the tickets numbered 12 (``$keyed`` is ``-12``).
    """
    if search == "number":
        return (
            "(t.external_id = $number OR t.external_id STARTS WITH $number "
            "OR t.external_id ENDS WITH $keyed)"
        )
    if search == "key":
        return "(t.external_id = $number OR t.external_id STARTS WITH $number)"
    if search == "text":
        return (
            "(toLower(coalesce(t.subject, '')) CONTAINS $text "
            "OR toLower(coalesce(t.assignee, '')) CONTAINS $text)"
        )
    return ""


def _list_where(*, by_source: bool, search: str, by_status: bool) -> str:
    """The listing's filter: the project, the source, the search, the status."""
    parts = ["t.project_id = $pid"]
    if by_source:
        parts.append("t.source_id = $source_id")
    if predicate := _search_predicate(search):
        parts.append(predicate)
    if by_status:
        parts.append("t.status = $status")
    return " AND ".join(parts)


def _list_order(search: str) -> str:
    """Newest first, the fqn breaking ties so SKIP/LIMIT pages neither repeat nor skip a ticket;
    a number or key asked for leads with the tickets that carry exactly it."""
    order = "t.updated_on DESC, t.fqn ASC"
    exact = {
        "number": "t.external_id = $number OR t.external_id ENDS WITH $keyed",
        "key": "t.external_id = $number",
    }.get(search)
    if exact:
        order = f"CASE WHEN {exact} THEN 0 ELSE 1 END, {order}"
    return order


def _search_params(typed: str) -> tuple[str, dict[str, str]]:
    """Which search ``typed`` asks for, and the values its predicate reads."""
    if number := _TICKET_NUMBER.match(typed):
        return "number", {"number": number.group(1), "keyed": f"-{number.group(1)}"}
    if key := _TICKET_KEY.match(typed):
        return "key", {"number": key.group(1).upper()}
    return ("text", {"text": typed.lower()}) if typed else ("", {})


def _list_tickets_cyphers(*, by_source: bool, search: str, by_status: bool) -> tuple[str, str, str]:
    """The listing's three statements: the page, the filter's total, the status facet.

    The facet reads the BASE — the project and the source, neither the search nor the status —
    so its set of statuses and their order do not move while the reader types or clicks, and
    counts per status what the search keeps (``tickets``, zero included). A chosen status
    therefore never vanishes from its own row. Its ``base`` column sums to the base's size.

    A pure function of the filter's SHAPE — the values travel as parameters — so the plan gates
    rebuild every variant from here (`_BUILDER_VALUES` in the fqn gate).
    """
    where = _list_where(by_source=by_source, search=search, by_status=by_status)
    base_where = _list_where(by_source=by_source, search="", by_status=False)
    predicate = _search_predicate(search)
    hits = f"sum(CASE WHEN {predicate} THEN 1 ELSE 0 END)" if predicate else "count(*)"
    page = (
        f"MATCH (t:Ticket) WHERE {where} {_LIST_RETURN} "
        f"ORDER BY {_list_order(search)} "
        "SKIP toInteger($offset) LIMIT toInteger($limit)"
    )
    count = f"MATCH (t:Ticket) WHERE {where} RETURN count(t) AS total"
    facet = (
        f"MATCH (t:Ticket) WHERE {base_where} "
        f"RETURN t.status AS status, count(*) AS base, {hits} AS tickets "
        "ORDER BY base DESC, status ASC"
    )
    return page, count, facet


_NOTE_FILTER = delivery_visibility_filter("k")

#: Detail adds the heavy ``description`` + ``content_hash`` fields, the display
#: metadata (category/done_ratio/estimated_hours/spent_hours/start_date/due_date,
#: stored as string props) and the ``journals`` / ``attachments`` JSON strings.
#:
#: The note fold is scoped to the project AND filtered by what this reader may
#: see. Both were missing from the copy this replaces: without `k.project_id` a
#: note from another project could win the `ORDER BY`, and without the filter a
#: deleted, archived, provisional or foreign draft note reached the screen.
#: Where the note-selecting predicate goes. Branch scope is the FIFTH read predicate
#: of a governed label (ADR-078 names all five); the other four are `_NOTE_FILTER`.
#: Until 2026-08-24 `TicketDetailRequest` had no branch field at all, so the omission
#: was not a forgotten call site — a caller had nothing to pass.
_NOTE_WHERE_SLOT = "__NOTE_WHERE__"

#: Whether the tracker calls this ticket finished, as a real boolean — or NULL when the node
#: never carried the flag (projected before ADR-108, or by a tracker that says nothing).
#:
#: A node property is written as text, and this one has been stored in three spellings:
#: Python's ``"True"`` / ``"False"`` (the orchestrator wrote ``str(bool)`` until 2026-09-28),
#: a Neo4j BOOLEAN (set by hand during the ADR-112 live check), and the graph's own
#: ``"true"`` / ``"false"``. Every consumer of these reads — the MCP ``get_ticket`` render,
#: the status-mapping screen — tests the value by truthiness, and ``"False"`` is truthy:
#: 618 open GitHub issues reached the distillation agent as ``closed="true"``. So the
#: decoding happens here, once, for every spelling; nothing downstream sees text.
_IS_CLOSED = (
    "CASE WHEN t.status_is_closed IS NULL THEN NULL "
    "ELSE toLower(toString(t.status_is_closed)) = 'true' END"
)


def _detail_cypher(branch_predicate: str) -> str:
    """The detail query, with branch scope spliced beside the other four terms."""
    where = _NOTE_FILTER + (f" AND {branch_predicate}" if branch_predicate else "")
    # `str.replace`, not `str.format`: the query carries literal Cypher braces.
    return _DETAIL_TEMPLATE.replace(_NOTE_WHERE_SLOT, where)


_DETAIL_TEMPLATE = (
    "MATCH (t:Ticket) WHERE t.project_id = $pid AND t.external_id = $external_id "
    "OPTIONAL MATCH (k:KnowledgeEntry {project_id: $pid})-[:DISTILLED_FROM]->(t) "
    f"WHERE {_NOTE_WHERE_SLOT} "
    "WITH t, k ORDER BY CASE WHEN k.fqn = t.knowledge_fqn THEN 0 ELSE 1 END, k.updated_at DESC, k.fqn "
    "WITH t, head(collect(k)) AS note "
    "RETURN t.fqn AS fqn, t.external_id AS external_id, t.source_id AS source_id, "
    "t.tracker AS tracker, t.subject AS subject, t.description AS description, "
    "t.status AS status, t.priority AS priority, t.assignee AS assignee, "
    "t.author AS author, t.url AS url, toString(t.created_on) AS created_on, "
    "toString(t.updated_on) AS updated_on, t.content_hash AS content_hash, "
    "t.distill_state AS distill_state, t.category AS category, "
    "t.done_ratio AS done_ratio, t.estimated_hours AS estimated_hours, "
    f"t.status_id AS status_id, {_IS_CLOSED} AS status_is_closed, "
    "t.spent_hours AS spent_hours, t.start_date AS start_date, "
    "t.due_date AS due_date, t.journals AS journals, "
    "t.attachments AS attachments, "
    "note.fqn AS knowledge_fqn, note.title AS knowledge_title, "
    "note.content AS knowledge_content, note.format AS knowledge_format LIMIT 1"
)

_ATTACHMENTS_CYPHER = (
    "MATCH (t:Ticket) WHERE t.project_id = $pid AND t.external_id = $external_id "
    "RETURN t.attachments AS attachments, t.source_id AS provider LIMIT 1"
)

_RESOLVE_CYPHER = (
    "MATCH (t:Ticket {project_id: $pid}) "
    "WHERE t.external_id IN $ids "
    "RETURN t.external_id AS external_id, t.subject AS subject, "
    "       t.description AS description, t.url AS url, t.fqn AS fqn, "
    "       t.status AS status, t.tracker AS tracker, "
    "       t.distill_state AS distill_state "
    "LIMIT toInteger($limit)"
)


def _parse_json_array(raw: object, *, external_id: str, prop: str) -> list[Any]:
    """Parse a JSON-array node property into a list, degrading to ``[]``.

    The property is written by ticketing-service (``build_ticket_graph``); an
    absent or garbled value must degrade rather than fail the detail read, so we
    log the cause and return an empty array (the convention: log-and-degrade).
    """
    if not raw:
        return []
    if not isinstance(raw, str):
        logger.warning("Ticket %s: %s node prop is not a string", external_id, prop)
        return []
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError) as exc:
        logger.warning("Ticket %s: unparseable %s JSON prop (%s)", external_id, prop, exc)
        return []
    if not isinstance(parsed, list):
        logger.warning("Ticket %s: %s JSON prop is not an array", external_id, prop)
        return []
    return parsed


async def list_tickets(
    repo: GraphQuery,
    project_id: str,
    *,
    source_id: str = "",
    limit: int = _LIST_LIMIT,
    offset: int = 0,
    query: str = "",
    status: str = "",
) -> dict[str, Any]:
    """The project's tickets, newest first, one page at a time (ADR-203).

    ``query`` is a ticket number (``53368`` / ``#53368`` — that ticket first, and a key with that
    number such as Jira's ``KC-53368``, then numbers starting with it), a tracker key (``KC-12``,
    any case — that ticket first, then keys starting with it), or text matched case-insensitively
    against the subject and the assignee.
    ``status`` narrows to one tracker status.

    The answer carries ``total`` (the whole filter), ``has_more``, ``base_total`` (the project's,
    or the source's, tickets before any search or status) and ``statuses`` — every status the base
    holds, in the base's order, with how many of it the search keeps (zero included) — so neither
    typing nor choosing a status moves or hides a status chip. The Tickets page used to read the
    newest 200 and search only those: on keycloak (4 126 tickets, 2026-10-12) #53368 sat 235th
    and could not be reached at all.

    WHAT IT DOES NOT DO: use an index. Each statement scans the ``:Ticket`` label and narrows by
    ``project_id`` (a single-label scan, which ADR-117's gate admits). Measured at ten times
    keycloak's issues (205 450 tickets) on a test Neo4j: about half a second per call, three
    statements together.

    Three statements per call; none returns more rows than the page or the status vocabulary.
    """
    search, searched = _search_params(query.strip())
    params: dict[str, Any] = {
        "pid": project_id,
        "limit": str(max(1, limit)),
        "offset": str(max(0, offset)),
        **searched,
    }
    if source_id:
        params["source_id"] = source_id
    if status:
        params["status"] = status

    page, count, facet = _list_tickets_cyphers(
        by_source=bool(source_id), search=search, by_status=bool(status),
    )
    rows = await repo.query(page, **params)
    counted = await repo.query(count, **params)
    total = int(counted[0]["total"]) if counted else len(rows)
    vocabulary = await repo.query(facet, **params)
    return {
        "tickets": rows,
        "total": total,
        "offset": max(0, offset),
        "limit": max(1, limit),
        "has_more": max(0, offset) + len(rows) < total,
        "base_total": sum(int(row["base"]) for row in vocabulary),
        # A ticket without a status counts in the totals and names no facet: there is nothing to
        # choose it by.
        "statuses": [
            {"status": str(row["status"]), "tickets": int(row["tickets"])}
            for row in vocabulary if row.get("status")
        ],
    }


#: What statuses this source's tickets ACTUALLY carry, with how many of each and how
#: the tracker classifies them. Derived from the tickets rather than fetched from the
#: tracker's `/issue_statuses.json`: it needs no credential, it cannot drift from what
#: the project holds, and a status nobody's ticket uses needs no classification. The
#: `status_id` is what the operator's mapping is keyed by, and it is the one thing a
#: person cannot read off the tracker's own screens.
_STATUS_VOCABULARY_CYPHER = (
    "MATCH (t:Ticket) WHERE t.project_id = $pid AND t.source_id = $source_id "
    "AND t.status_id IS NOT NULL "
    "RETURN t.status_id AS status_id, t.status AS status, "
    f"{_IS_CLOSED} AS is_closed, count(*) AS tickets "
    "ORDER BY tickets DESC, status ASC"
)


async def list_ticket_statuses(
    repo: GraphQuery, project_id: str, source_id: str,
) -> dict[str, Any]:
    """The status vocabulary one binding's tickets use (ADR-112).

    An EMPTY list is a fact with two meanings that the caller must keep apart, so it is
    returned as an empty list rather than an error: a binding whose tickets have not been
    synced yet, and a binding whose tickets predate the tracker's own classification
    (`status_id` was projected from 2026-09-18, ADR-108). Both mean "nothing to classify
    yet", and neither is a failure of this read.
    """
    rows = await repo.query(
        _STATUS_VOCABULARY_CYPHER, pid=project_id, source_id=source_id,
    )
    return {"statuses": rows}


async def get_ticket_detail(
    repo: BranchStore,
    project_id: str,
    external_id: str,
    *,
    caller_user_id: str = "",
    line: visibility.ReaderLine = visibility.NO_LINE,
    apply_branch_scope: bool = False,
) -> dict[str, Any]:
    """One ticket in full, or ``{"ticket": None}`` when this project has none.

    ``None`` and an error are different answers and are never merged: "no such
    ticket" is something the caller shows the user, and "I could not look" is
    something the caller must not present as an answer at all — so a failure
    raises rather than returning an empty ticket.
    """
    scope = await visibility.scope_for_read(
        repo, project_id=project_id, line=line, apply_branch_scope=apply_branch_scope,
    )
    rows = await repo.query(
        _detail_cypher(scope.predicate if scope.filtered else ""),
        pid=project_id,
        external_id=external_id,
        uid=caller_user_id,
        **scope.params(),
    )
    if not rows:
        return {"ticket": None}
    values = dict(rows[0])
    for prop in _JSON_ARRAY_PROPS:
        values[prop] = _parse_json_array(
            values.get(prop), external_id=external_id, prop=prop,
        )
    return {"ticket": values}


async def get_ticket_attachments(
    repo: GraphQuery, project_id: str, external_id: str,
) -> dict[str, Any]:
    """The attachment manifest and the source binding of one ticket.

    Separate from the detail read because the caller is an inline image fetch:
    it validates a requested filename against what the ticket actually carries,
    and must not pay for the description to do it.
    """
    rows = await repo.query(
        _ATTACHMENTS_CYPHER, pid=project_id, external_id=external_id,
    )
    if not rows:
        return {"found": False, "attachments": [], "provider": ""}
    row = dict(rows[0])
    return {
        "found": True,
        "attachments": _parse_json_array(
            row.get("attachments"), external_id=external_id, prop="attachments",
        ),
        "provider": str(row.get("provider") or ""),
    }


async def resolve_tickets(
    repo: GraphQuery, project_id: str, external_ids: list[str],
) -> dict[str, Any]:
    """Resolve several ticket ids at once to quotable material.

    Ids that answer to no ticket of this project simply do not come back. A
    placeholder would be worse than an omission: "ticket #123" with nothing
    behind it is exactly the empty rationale the distillation gate refuses.
    """
    wanted = [t.strip() for t in external_ids if t and t.strip()][:_RESOLVE_LIMIT]
    if not wanted:
        return {"tickets": []}
    rows = await repo.query(
        _RESOLVE_CYPHER, pid=project_id, ids=wanted, limit=str(_RESOLVE_LIMIT),
    )
    return {"tickets": rows}
