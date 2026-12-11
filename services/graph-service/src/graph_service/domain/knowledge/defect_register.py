"""The defect register read narrowly: its counts, and each entry's row when asked (ADR-234, DF-7.7).

The listing's own selection and the reader's visibility (`listing._prepared_listing`, `listing._listing_head`, for
the ask "every live entry tagged ``defect``"), with none of what the listing carries to each entry — no enrichment,
no review position: one statement, collected into one record. The text of each entry (its title and tags) is the
one its reader's line sees (`revision_select.SELECTED_TEXT`), so a status moved on a branch counts on that branch.
The counts come from `defect_tags.register_counts`, the one place they are counted.

Each row is dated by the text it carries (``updated_at``): the head's last write, or the creation of the revision
the reader is given — the Defects page orders closed defects by it (DF-8.3).

What it does NOT do: drafts and provisional entries stay out (the listing's default layers); the selection reads the
head's tags, as the listing does until BR-4.4 converts it — an entry whose revision alone carries ``defect`` is not
selected, and one whose revision dropped it is selected and then not counted. A revision that keeps the head's text
from before an edit on the entry's own line (``HeadText``) is dated by that edit, not by when its text was written:
a revision carries no time of its text, only of itself.
"""

from __future__ import annotations

from typing import Any

from graph_service.domain import visibility
from graph_service.domain.knowledge import defect_tags
from graph_service.domain.knowledge.listing import ListingAsk, _listing_head, _prepared_listing
from graph_service.domain.knowledge.revision_select import SELECTED_TEXT
from graph_service.domain.knowledge.rows import _parse_tags, _timestamp
from graph_service.repository import Neo4jRepository

#: When the chosen text was written: the head's last write, or the creation of the revision chosen.
_TEXT_WRITTEN_AT = (
    "CASE WHEN text.revision = '' THEN k.updated_at ELSE COLLECT { "
    "MATCH (r:KnowledgeRevision)-[:REVISION_OF]->(k) WHERE r.fqn = text.revision RETURN r.created_at }[0] END"
)

#: Every entry of the register as ``[fqn, title, tags, created_at, updated_at]``, its text chosen after the
#: selection. ``{selection}`` and ``{page}`` are the listing's (`_listing_head`); a text no line of the reader sees
#: is ``null``.
DEFECT_REGISTER_CYPHER = """
// knowledge:defect-register
MATCH (k:KnowledgeEntry)
WHERE {selection}
{page}WITH k, {selected} AS text WHERE text IS NOT NULL
RETURN collect([k.fqn, text.title, text.tags, k.created_at, {written_at}]) AS entries
"""


def _build_defect_register_cypher(**filters: Any) -> str:  # noqa: ANN401 — the listing's filter keys
    """`DEFECT_REGISTER_CYPHER` for the listing's filters."""
    selection, page = _listing_head(**filters)
    return DEFECT_REGISTER_CYPHER.format(
        selection=selection, page=page, selected=SELECTED_TEXT, written_at=_TEXT_WRITTEN_AT,
    )


def register_ask(
    project_id: str, caller_user_id: str, line: visibility.ReaderLine, *, branch_scoped: bool,
) -> ListingAsk:
    """The listing's ask for the register: every live entry tagged ``defect`` on the reader's line, newest first."""
    return ListingAsk(
        project_id=project_id, caller_user_id=caller_user_id, tags=(defect_tags.DEFECT_TAG,), line=line,
        apply_branch_scope=branch_scoped, sort_by="created_at",
    )


async def read_defect_register(repo: Neo4jRepository, ask: ListingAsk, *, rows: bool) -> dict[str, Any]:
    """``{"counts": …}`` over every entry ``ask`` selects that carries ``defect`` in the text its reader sees, and
    ``"rows"`` — fqn, title, tags, created_at, updated_at, newest first — when ``rows`` is asked."""
    scope, filters, params = await _prepared_listing(repo, ask)
    # SELECTED_TEXT names the scope's parameters whether or not the scope narrows; `_listing_params` binds them only
    # when it does.
    found = await repo.query(_build_defect_register_cypher(**filters), **{**scope.params(), **params})
    listed = (found[0].get("entries") if found else None) or []
    entries = [
        {
            "fqn": str(fqn or ""), "title": str(title or ""), "tags": _parse_tags(tags), "created_at": created_at,
            "updated_at": _timestamp({"updated_at": updated_at}, "updated_at"),
        }
        for fqn, title, tags, created_at, updated_at in listed
    ]
    entries = [entry for entry in entries if defect_tags.DEFECT_TAG in entry["tags"]]
    answer: dict[str, Any] = {"counts": defect_tags.register_counts(entry["tags"] for entry in entries)}
    if rows:
        answer["rows"] = entries
    return answer
