"""Listing knowledge entries: the paged listing, its titles-only twin and its type facets.

`list_knowledge` and `list_knowledge_titles` share one prepared ask (`ListingAsk` →
`_prepared_listing`): the same filters, layers and order, so the narrow titles read lists exactly
what the full listing lists. An empty page is explained rather than left empty — what the words
matched elsewhere, which tags nobody carries, which branches hid an entry
(`_empty_page_signposts`, `_explain_empty_multiword_page`). Reading one entry and writing entries
live in `graph_service.domain.knowledge.entries`, which imports nothing from here.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass, fields, replace
from typing import TYPE_CHECKING, Any

from ai_council_shared.text_script import scripts_in
from neo4j.exceptions import Neo4jError

from graph_service.domain import visibility
from graph_service.domain.held import HELD_COLUMNS, LINE_UNMEASURED, held_filter
from graph_service.domain.knowledge import revision_select
from graph_service.domain.knowledge.queries import (
    _DELIVERY_FILTER,
    _DRAFT_FILTER,
    _DRAFT_RETURN,
    KNOWLEDGE_ASSEMBLY_PROJECTION,
    KNOWLEDGE_CONTRADICTIONS_PROJECTION,
)
from graph_service.domain.knowledge.reads import _read_scope
from graph_service.domain.knowledge.revision_select import REVISED_TEXT, chosen
from graph_service.domain.knowledge.rows import _entry_from_row, _parse_tags, tag_needles, tag_substrings
from graph_service.domain.provenance import SOURCE_DISTILL
from graph_service.domain.provisional import provisional_filter
from graph_service.domain.query_expansion import MatchMode, expand_positions, positional_match_predicate
from graph_service.rows import text

if TYPE_CHECKING:
    from graph_service.repository import Neo4jRepository

logger = logging.getLogger(__name__)

#: What the listing's `name_match` filter reads: the title and every former title, lowered, as
#: ONE expression (why one and not a disjunction is written where it is used).
#:
#: Named because a second reader has to hit it exactly. The precision benchmark
#: (`tests/integration/test_knowledge_listing_benchmark.py`) measures this filter against the
#: AM-4.2 predicate by splicing the old one in place of the predicate built from this string.
#: It restated the subject as `toLower(k.title)`, former titles arrived here, and the splice
#: stopped finding its target — the benchmark's "before" column went red on its own guard and
#: stayed red, because the integration suite runs in no gate.
#:
#: The title is the one the reader's line sees (`revision_select.chosen` over the selection's ``text``, BR-4.4c); the
#: former titles are the entry's own — the roads a rename of its head left open.
LIST_TITLE_FILTER_SUBJECT = f"toLower(coalesce({chosen('title', 'text')}, '') + ' ' + coalesce(k.former_titles, ''))"


#: The orders the listing may be asked for, each the Cypher expression it sorts on (ADR-203). The
#: Knowledge page used to sort the whole base in the browser; it now holds one page at a time, so
#: the server orders. A key not named here is refused rather than ignored: an order silently
#: replaced by recency reads as a working sort over the wrong entries.
#:
#: `updated_at` is a DATE_TIME on every node and `created_at` a STRING on every node, each uniform
#: (`test_one_timestamp_property_cannot_carry_two_types.py`), so both sort on their raw value. The title is the one the
#: reader's line sees, the selection's ``text`` (BR-4.4c).
KNOWLEDGE_SORT_KEYS: Mapping[str, str] = {
    "updated_at": "k.updated_at",
    "created_at": "k.created_at",
    "title": f"toLower(coalesce({chosen('title', 'text')}, ''))",
    "type": "k.type",
}


def _list_order(sort_by: str, sort_desc: bool) -> str:
    """``ORDER BY`` body: the chosen key, then the fqn, so SKIP/LIMIT pages are stable.

    Without the fqn as a last key two entries sharing a timestamp, a title or a type may trade
    places between two requests — the second page then repeats one of them and never shows the
    other. An empty ``sort_by`` is a caller that named no order: newest first, the listing's
    contract, whatever ``sort_desc`` says.
    """
    if not sort_by:
        sort_by, sort_desc = "updated_at", True
    expression = KNOWLEDGE_SORT_KEYS.get(sort_by)
    if expression is None:
        raise ValueError(
            f"sort_by must be one of {', '.join(sorted(KNOWLEDGE_SORT_KEYS))}; got {sort_by!r}",
        )
    return f"{expression} {'DESC' if sort_desc else 'ASC'}, k.fqn ASC"


@dataclass(frozen=True)
class ListingLayers:
    """Which layers of the base one listing reads, beyond what every reader is shown.

    ``include_provisional`` opens the REVIEW surface onto the machine-written layer (AM-6.1). The
    listing is the only read that takes it: the enforcement queries keep the guard unconditionally,
    because a draft reaching an agent as trusted context is the failure that layer exists to prevent.
    Asking widens the result rather than inverting it, and lapsed drafts come too — carrying
    ``provisional_expired``, not withheld, since hiding one from a caller who asked for drafts would be
    a soft delete wearing another name.

    ``only_my_drafts`` narrows to the caller's own Draft Mode drafts. With ``branch="*"`` it is the one
    listing that finds all of them: an author's drafts live on whatever branch they were written from
    (2026-09-25).

    ``exclude_ticket_history`` leaves out what a ticket's distillation wrote — ``provenance_source =
    distill``, the mark every surface reads as history (R-KR-47) — for a reader who did not ask for it
    (CD-1), and the listing counts what it left out (``ticket_history_hidden``).

    ``include_held`` lists the entries held because their line is not established (HK-D25, `domain/held.py`):
    saved, never deleted, and not knowledge until the system places them, so a reader who did not ask is not
    shown them. Each one listed carries its ``held_reason``.

    ``only_line_unmeasured`` narrows to the entries whose writer's branch was not measured (HK-D25 rule 8): placed as
    knowledge of the project, so visible wider than they may hold — the set a reader finds in order to move it. It
    narrows; it does not open the held layer, which ``include_held`` does.
    """

    include_provisional: bool = False
    include_held: bool = False
    only_line_unmeasured: bool = False
    only_my_drafts: bool = False
    exclude_ticket_history: bool = False


#: What a listing reads when its caller names no layer: the Knowledge page, and every read but the tools'.
EVERY_LAYER_A_READER_SEES = ListingLayers()


@dataclass(frozen=True)
class ListingAsk:
    """What one listing asks of the base — the keyword arguments of `list_knowledge`, held as one value.

    `list_knowledge_titles` takes it whole, and the servicer reads a request into it once for `ListKnowledge` and
    `ListKnowledgeTitles` alike, so the narrow read cannot select by a filter the listing does not apply (KR-54).
    """

    project_id: str
    entry_type: str | None = None
    include_deleted: bool = False
    caller_user_id: str = ""
    name_match: str = ""
    tags: tuple[str, ...] = ()
    tags_all: tuple[str, ...] = ()
    since: str = ""
    limit: int = 0
    offset: int = 0
    line: visibility.ReaderLine = visibility.NO_LINE
    apply_branch_scope: bool = False
    layers: ListingLayers = EVERY_LAYER_A_READER_SEES
    sort_by: str = "updated_at"
    sort_desc: bool = True
    match_tags: bool = False

    def arguments(self) -> dict[str, Any]:
        """These fields as `list_knowledge` takes them — one keyword each (held by a test of its signature)."""
        return {field.name: getattr(self, field.name) for field in fields(self)}


def _layer_clauses(layers: ListingLayers) -> list[str]:
    """What the listing's layers leave out of a read.

    AM-6.1: a provisional entry is machine-written and unchecked, so it stays out of a normal read
    regardless of who is asking — separate from Draft Mode, which is about an author's privacy. Expiry
    is a read-time comparison rather than a deletion job, so nothing is ever removed; an unpromoted
    draft simply stops being served — that guard reads the text (`_draft_clause`). CD-1: ticket history only when the
    caller asked it left out.
    """
    clauses = [clause for clause in (held_filter(layers.include_held),) if clause]
    if layers.only_line_unmeasured:
        clauses.append(f"k.{LINE_UNMEASURED} IS NOT NULL")
    if layers.exclude_ticket_history:
        clauses.append(f"coalesce(k.provenance_source, '') <> '{SOURCE_DISTILL}'")
    return clauses


def _draft_clause(layers: ListingLayers) -> str:
    """The machine draft's guard. Its stamp is the head's (BR-4.3c-2b-2): where the reader's line sees a revision of
    the entry, that text is no draft, and the entry is listed there (BR-4.4c)."""
    guard = provisional_filter(layers.include_provisional)
    return f"({guard} OR {chosen('revision', 'text')} <> '')" if guard else ""


def _tag_clauses(tags: list[str], tags_all: list[str] | None) -> list[str]:
    """The listing's tag conditions: any of `tags`, and every one of `tags_all` (ADR-234, decision 9).

    Tags persist as ONE JSON string (e.g. '["foo","bar"]'), so a tag is found as its JSON-quoted form inside it —
    quoted, so `foo` does not match `foo-bar`. The needles come from `tag_needles`, in both stored spellings: see
    there for why one is not enough. `$tag_all_needles` holds one list of needles per tag.

    The tags are the text's the reader's line sees, the selection's ``text`` (BR-4.4c).
    """
    seen = chosen("tags", "text")
    clauses = [f"any(needle IN $tag_needles WHERE {seen} CONTAINS needle)"] if tags else []
    if tags_all:
        clauses.append(f"all(needles IN $tag_all_needles WHERE any(needle IN needles WHERE {seen} CONTAINS needle))")
    return clauses


def _list_filter_clauses(
    *,
    include_deleted: bool,
    name_match: str,
    tags: list[str],
    since: str,
    branch_predicate: str,
    layers: ListingLayers,
    name_match_mode: MatchMode,
    match_tags: bool,
    tags_all: list[str] | None = None,
) -> tuple[list[str], list[str], str]:
    """The listing's filters: on the entry, on the text its reader sees, and the search itself (on the text).

    The page and its count take every clause; the type facets take the first half and COUNT the
    second (`_build_type_facets_cypher`), so a badge shows how many of its type the search
    leaves — zero included — rather than vanishing. One function builds both halves so the facets
    cannot be counted under filters the page never applied. The type filter is the caller's: it
    is the facet the counts are about.

    `revision_select.CHOICE_IS_LIVE` is the reader's line's own ``deleted_at IS NULL``: a text that line deleted is
    left out beside the head's deletion, and let in with it when the caller asks for the deleted (BR-4.4c).

    The text's clauses — the draft's stamp, the tags, the search — read ``text``, the text the reader's line sees,
    bound once per entry after the entry's clauses (`_selection`): Neo4j takes the choice, which aggregates inside, in
    no list predicate and in no ``ORDER BY``.
    """
    where_parts = ["k.project_id = $pid", _DRAFT_FILTER]
    if layers.only_my_drafts:
        # The caller's OWN Draft Mode drafts — a person looking for what they wrote privately.
        # Bound to `$uid` rather than trusting `_DRAFT_FILTER` to have hidden everyone else's:
        # the narrowing states whose drafts it means, and an empty caller matches nothing.
        where_parts.append("k.is_draft = 'true' AND k.draft_owner_id = $uid")
    if not include_deleted:
        where_parts.extend(("k.deleted_at IS NULL", revision_select.CHOICE_IS_LIVE))
    where_parts.extend(_layer_clauses(layers))
    if since:
        where_parts.append("k.created_at >= $since")
    if branch_predicate:
        where_parts.append(branch_predicate)
    text_parts = [part for part in (_draft_clause(layers), *_tag_clauses(tags, tags_all)) if part]

    search_parts: list[str] = []
    # AM-4.2 / AF-30: the title filter is a CONJUNCTION over the query's words, each word
    # satisfiable by any of its spellings — so an agent asking about `k8s` finds the entry
    # titled `kubernetes`, and one asking about `response budget` no longer gets seven
    # entries about budgets. This listing orders by recency and has no relevance rank, so
    # precision has to come from the filter; the measurement behind that is in
    # `expand_positions`. `expand_positions` is pure and is called with the same input by
    # the caller that binds `$name_positions`, so the two cannot disagree about whether the
    # filter applies — an emitted condition with no bound parameter would be a runtime error
    # rather than a wrong answer.
    if expand_positions(name_match):
        # Former titles are searched too, as ONE property expression rather than a disjunction.
        #
        # A rename otherwise cuts every path that reached the entry by its old wording. That
        # is a property of this query — it reads the title — and not a statistic; the figure
        # this shipped with was withdrawn by its author the same night (see `update_knowledge`
        # for what was wrong with it and what would measure the magnitude properly).
        #
        # Written as a concatenation and NOT as `(pred(title) OR pred(former))` deliberately.
        # This base has a measured scar there: a disjunction stopped Neo4j's planner turning
        # CONTAINS into an index seek and cost 194x — 0.14 s against 27.11 s — **with identical
        # match counts**, so a correctness check passed on the useless variant. That predicate
        # ran against an indexed property; `toLower(k.title)` can use no index either way, so
        # the hazard does not apply here. Keeping the shape single anyway costs nothing and
        # leaves no disjunction for the next reader to copy into a place where it does.
        search_parts.append(
            positional_match_predicate(LIST_TITLE_FILTER_SUBJECT, mode=name_match_mode),
        )
    if match_tags and name_match.strip():
        # ADR-203: the Knowledge page's box reads "titles or tags". The OR is the page's question,
        # not a planner hazard: neither side can use an index (`toLower` over the title, CONTAINS
        # over the tags string), and the caller binds `$tag_substrings` from `tag_substrings`.
        search_parts.append(
            f"any(needle IN $tag_substrings WHERE toLower(coalesce({chosen('tags', 'text')}, '')) CONTAINS needle)",
        )
    search = " OR ".join(search_parts)
    if len(search_parts) > 1:
        search = f"({search})"
    return where_parts, text_parts, search


def _selection(where_parts: list[str], text_parts: list[str]) -> str:
    """The ``WHERE`` body of a listing's selection: the entry's clauses, then the text the reader's line sees bound as
    ``text`` and its clauses. A caller writes ``MATCH (k:KnowledgeEntry) WHERE <selection>`` and may prepend a clause
    with ``AND``; ``k`` and ``text`` are in scope after it."""
    return (
        f"{' AND '.join(where_parts)} WITH k, {REVISED_TEXT} AS text WHERE {' AND '.join(text_parts) or 'true'}"
    )


def _listing_head(**filters: Any) -> tuple[str, str]:  # noqa: ANN401 — the listing's filter keys, as its builders take them
    """The listing's selection (`_selection`) and the cut of its page, from its filters — one composition for the page,
    its count and the narrow read of titles (KR-54), so the three cannot select by different conditions. The cut keeps
    ``k`` and ``text``.

    The keys are `_build_list_knowledge_cypher`'s keyword arguments; ``name_match_mode`` may be left out (``"all"``).
    """
    where_parts, text_parts, search = _list_filter_clauses(
        include_deleted=filters["include_deleted"], name_match=filters["name_match"], tags=filters["tags"],
        since=filters["since"], branch_predicate=filters["branch_predicate"], layers=filters["layers"],
        name_match_mode=filters.get("name_match_mode", "all"), match_tags=filters["match_tags"],
        tags_all=filters.get("tags_all"),
    )
    if filters["entry_type"]:
        where_parts.append("k.type = $type")
    if search:
        text_parts.append(search)
    cut = f"WITH k, text ORDER BY {_list_order(filters['sort_by'], filters['sort_desc'])} "
    if filters["offset"] > 0:
        cut += f"SKIP {int(filters['offset'])} "
    if filters["limit"] > 0:
        cut += f"LIMIT {int(filters['limit'])} "
    return _selection(where_parts, text_parts), cut


def _build_type_facets_cypher(
    *,
    entry_type: str | None = None,
    include_deleted: bool,
    name_match: str,
    tags: list[str],
    since: str,
    branch_predicate: str = "",
    layers: ListingLayers = EVERY_LAYER_A_READER_SEES,
    match_tags: bool = False,
    tags_all: list[str] | None = None,
    **_page: object,
) -> str:
    """How many entries of each type the base holds, and how many of them the search leaves.

    One row per type present in the base (every filter but the type and the search), with
    ``base`` — the type's size — and ``hits`` — how many the search keeps. The listing reads its
    type badges, its base size and its total from here, so they describe the whole filter and
    not the page that happened to come back (ADR-203). ``entry_type`` and the paging keys are
    accepted and ignored: the facet is ABOUT the type, and a count is not a page.
    """
    del entry_type, _page
    where_parts, text_parts, search = _list_filter_clauses(
        include_deleted=include_deleted, name_match=name_match, tags=tags, since=since,
        branch_predicate=branch_predicate, layers=layers, name_match_mode="all", match_tags=match_tags,
        tags_all=tags_all,
    )
    hits = f"sum(CASE WHEN {search} THEN 1 ELSE 0 END)" if search else "count(k)"
    return (
        f"MATCH (k:KnowledgeEntry) WHERE {_selection(where_parts, text_parts)} "
        f"RETURN k.type AS type, count(k) AS base, {hits} AS hits"
    )


#: After the page's cut: the node of the text the selection chose (a revision's, or the entry's) and the node its
#: citation is read from (BR-4.3c-2b-3; a line's deletion cites what the head cites, as a read by address). ``node``
#: and ``cited``, not ``t``: the declared supersession beside each row binds ``t`` in a nested subquery.
_TEXT_NODES = (
    f"WITH k, text, CASE {chosen('revision', 'text')} WHEN '' THEN k "
    "ELSE head([(rev:KnowledgeRevision)-[:REVISION_OF]->(k) WHERE rev.fqn = text.revision | rev]) END AS node "
    f"WITH k, text, node, CASE WHEN {chosen('tombstone', 'text')} THEN k ELSE node END AS cited "
)

#: The machine draft's stamp is its head text's (BR-4.3c-2b-2): a revision the reader's line sees is no draft.
_DRAFT_STAMP_COLUMN = f"CASE WHEN {chosen('revision', 'text')} = '' THEN k.provisional_until END AS provisional_until, "

#: The deletion a page asking for the deleted shows: the head's, or the one the reader's line made (its tombstone's).
_DELETED_COLUMNS = (
    f"CASE WHEN {chosen('tombstone', 'text')} THEN node.created_at ELSE k.deleted_at END AS deleted_at, "
    f"CASE WHEN {chosen('tombstone', 'text')} THEN node.merged_into ELSE k.merged_into END AS merged_into, "
)


#: Which text the reader's line lists — a revision's address, '' for the head — and another line's text it conflicts
#: with, '' for none (ADR-233 BR-D5, BR-4.6c): the read by address names both (`rows._text_read`).
_REVISION_COLUMNS = f"{chosen('revision', 'text')} AS revision, {chosen('conflict', 'text')} AS revision_conflict, "


def _build_list_knowledge_cypher(
    *,
    entry_type: str | None,
    include_deleted: bool,
    name_match: str,
    tags: list[str],
    since: str,
    limit: int,
    offset: int,
    branch_predicate: str = "",
    layers: ListingLayers = EVERY_LAYER_A_READER_SEES,
    name_match_mode: MatchMode = "all",
    sort_by: str = "updated_at",
    sort_desc: bool = True,
    match_tags: bool = False,
    tags_all: list[str] | None = None,
) -> tuple[str, str]:
    """Compose the (page, count) Cypher pair for list_knowledge.

    A single ``MATCH ... WHERE ...`` body is shared between the page query
    (``RETURN ... ORDER BY ... SKIP/LIMIT``) and the count query
    (``RETURN count(k) AS total``).  Both queries take the same parameters,
    so the caller doesn't have to duplicate filter wiring.

    ``name_match_mode`` picks which question the title filter asks — ``"all"`` (every word
    of the query, which is what was asked) or ``"any"`` (what a looser reading would have
    found, used to explain an empty page).  It is a mode on THIS builder rather than a
    second builder so the loose count keeps every other filter — branch scope, draft
    visibility, the provisional guard — identical to the strict one.  A hint counted under
    different visibility rules would promise entries the caller may not read.

    ``sort_by`` / ``sort_desc`` order the page (`KNOWLEDGE_SORT_KEYS`; an unknown key raises
    ``ValueError``), and the page is CUT before it is enriched: the per-entry OPTIONAL MATCHes
    run for the rows on the page, not for every entry the filter matched (ADR-203).

    Each row's text — title, format, tags, hash, citation, the draft's stamp — is the text the reader's line sees
    (`revision_select.REVISED_TEXT`, BR-4.4c); the address, type, dates, anchors and links are the entry's.
    """
    where_clause, cut = _listing_head(
        entry_type=entry_type, include_deleted=include_deleted, name_match=name_match, tags=tags, since=since,
        limit=limit, offset=offset, branch_predicate=branch_predicate, layers=layers, name_match_mode=name_match_mode,
        sort_by=sort_by, sort_desc=sort_desc, match_tags=match_tags, tags_all=tags_all,
    )
    order = _list_order(sort_by, sort_desc)

    return_fields = (
        f"k.fqn AS fqn, k.type AS type, {chosen('title', 'text')} AS title, "
        f"{chosen('format', 'text')} AS format, {chosen('tags', 'text')} AS tags, "
        "k.validation_state AS validation_state, "
        "k.created_at AS created_at, k.updated_at AS updated_at, "
        # Always returned, unlike `deleted_at`, and the asymmetry is deliberate. An
        # archived entry is NOT deleted: it stays in this listing so an operator can
        # find it and unarchive it, exactly as a deleted convention stays in the
        # convention listing. Hiding it here would make the archive a one-way door
        # with no handle on the inside.
        "k.archived_at AS archived_at, k.archived_by AS archived_by, "
        # AM-10.1: returned unconditionally. 817 entries predate provenance, and a
        # missing value must read as "unknown" rather than break the listing.
        "cited.provenance_source AS provenance_source, "
        "cited.provenance_files AS provenance_files, cited.provenance_basis AS provenance_basis, "
        # The unit of work a machine-written entry came out of (AM-11.3). Returned
        # unconditionally like the two above: `read_provenance` already reads it, so
        # withholding the column made `work_ref` empty on every listed entry while the
        # mapping looked complete.
        "k.provenance_work_ref AS provenance_work_ref, "
        # AM-6.1. Its PRESENCE is what marks an entry provisional, so a reader that cannot
        # see it cannot tell a draft from trusted knowledge — which is why opening the
        # review surface needs this column and not only the filter.
        f"{_DRAFT_STAMP_COLUMN}{HELD_COLUMNS}"
        "k.applies_when AS applies_when, "
        "k.archive_reason AS archive_reason, "
        # AF-31, MEASURED MISSING 2026-08-19. `GET_KNOWLEDGE_CYPHER` returns this and the
        # LISTING did not, and the two paths serve different readers — so a reader that lists
        # got `content_hash: ""` on every entry while the single-entry path got the real value.
        #
        # The cost was total for the contradiction-verdict cache (ADR-071): its
        # `content_signature` is a hash of BOTH entries' `content_hash`, so with the field
        # absent every pair signed as "empty + empty" — a constant that never changes when a
        # body changes. Verified against the live cache: all 83 stored signatures equalled
        # `content_signature(fqn_a, "", fqn_b, "")`, so an edited entry never invalidated its
        # verdict and a resolved contradiction stayed reported forever.
        #
        # Same shape as AF-82's own note two constants up ("without it on the read path the
        # compare-and-set has nothing to compare against"): the single-entry path was given the
        # field, the listing was not, and nothing connected the two.
        f"{chosen('content_hash', 'text')} AS content_hash, {_REVISION_COLUMNS}"
        # AF-232, spliced from the same constant the four delivery queries use, so a
        # listing cannot be the one surface that still shows an assembled entry as if
        # somebody had written it.
        f"{KNOWLEDGE_ASSEMBLY_PROJECTION}, "
    )
    if include_deleted:
        return_fields += _DELETED_COLUMNS
    return_fields += f"k.author_ids AS author_ids, {_DRAFT_RETURN}linked_count"

    # The page is cut HERE, on the entry alone, and only then enriched. Ordering and limiting
    # after the OPTIONAL MATCHes below made a page of 100 count links, collect branches and
    # project contradictions for every entry the filter matched (ADR-203).
    page_cypher = (
        f"MATCH (k:KnowledgeEntry) WHERE {where_clause} "
        f"{cut}{_TEXT_NODES}"
        "OPTIONAL MATCH (k)-[r:DOCUMENTS]->() "
        "WITH k, text, node, cited, count(r) AS linked_count "
        # Which branches the entry lives on (ADR-061). Collected here rather
        # than queried per entry: the Knowledge page lists hundreds at a time,
        # and a second round-trip each would be the whole cost of the feature.
        "OPTIONAL MATCH (k)-[:ANCHORED_IN]->(ab:Branch) "
        "WITH k, text, node, cited, linked_count, collect(DISTINCT ab.name) AS branches, "
        # The same placement as an IDENTITY: a branch name is not one across
        # repositories (ADR-046), and the merge guard compares these to decide
        # what may be merged. Names alone let two repositories' same-named branches
        # look interchangeable (D19).
        "     collect(DISTINCT CASE WHEN ab IS NOT NULL "
        "       THEN ab.repo_id + '\t' + ab.name END) AS branch_keys, "
        # Anchors on a branch that is neither the base graph's branch nor the
        # repository default. Their code lives in an overlay, so the entry can
        # have zero DOCUMENTS edges and still describe something real — which is
        # the difference between an orphan and a branch's knowledge (B5.2).
        "     count(DISTINCT CASE WHEN ab IS NOT NULL "
        "       AND coalesce(ab.is_base, 'false') <> 'true' "
        "       AND coalesce(ab.is_default, 'false') <> 'true' "
        "       THEN ab END) AS off_base_anchors "
        f"RETURN {return_fields}, branches, branch_keys, off_base_anchors, "
        f"{KNOWLEDGE_CONTRADICTIONS_PROJECTION} "
        # Again at the end: the aggregating WITHs above do not keep the cut's row order.
        f"ORDER BY {order}"
    )

    count_cypher = (
        f"MATCH (k:KnowledgeEntry) WHERE {where_clause} "
        "RETURN count(k) AS total"
    )

    return page_cypher.strip(), count_cypher


#: The narrow read of a project's entries (KR-54, KR-55): the listing's selection and page, four properties of each —
#: fqn, title, type and the content hash, the value the listing returns as `content_hash`.
#:
#: `{selection}` and `{page}` are the listing's own (`_listing_head`). The entries are sought by the project's index:
#: every writer gives an entry its hash, so the word on `content_hash` cuts nothing and lets the planner take the
#: composite index (0 entries without one of 38 206 on the stand, 2026-11-17); the selection's `k.project_id = $pid`
#: is the index's first half. They come back collected — one record, not thousands: the async driver pays about
#: 0.1 ms a record (`knowledge/note/c86fb0ca62ef43039efd65f9e0aa9fe2`).
#:
#: The title and the hash are the text's the reader's line sees, bound by the selection (BR-4.4c); the head's hash in
#: ``WHERE`` only seeks the index. `<selection>` and `<page>` are filled by `_build_knowledge_titles_cypher` — not
#: `str.format`: the choice spells braces of its own.
KNOWLEDGE_TITLES_CYPHER = (
    "// knowledge:titles\n"
    "MATCH (k:KnowledgeEntry)\n"
    "USING INDEX SEEK k:KnowledgeEntry(project_id, content_hash)\n"
    "WHERE k.content_hash IS NOT NULL AND <selection>\n"
    f"<page>RETURN collect([k.fqn, {chosen('title', 'text')}, k.type, {chosen('content_hash', 'text')}]) AS entries\n"
)


def _build_knowledge_titles_cypher(**filters: Any) -> str:  # noqa: ANN401 — the listing's filter keys
    """`KNOWLEDGE_TITLES_CYPHER` for the listing's filters."""
    selection, page = _listing_head(**filters)
    return KNOWLEDGE_TITLES_CYPHER.replace("<selection>", selection).replace("<page>", page)


#: How many tagged entries to hand back on an empty page. Enough to answer, few enough that the
#: labelled block cannot be mistaken for the filter's own result.
_MAX_TAG_ENTRIES = 5


#: The entries behind the named tags — fetched only on an empty page, so the cost is paid where
#: today there is none, and only when there is something to hand over. Only entries the reader's line sees, by the
#: tags and under the title of the text it sees (BR-4.4c): `<seen>` is the reader's `revision_select.text_seen`.
_ENTRIES_BY_TAG_CYPHER = (
    "MATCH (k:KnowledgeEntry) "
    # `archived_at` as well as `deleted_at`: an archive is a reversible removal FROM DELIVERY,
    # so an archived entry handed back here would be exactly the thing an operator hid. Caught
    # by `test_delivery_excludes_archived_as_well_as_deleted`, which derives its list of
    # delivery cyphers rather than restating it — this query was new and it found it anyway.
    "WHERE k.project_id = $pid AND k.deleted_at IS NULL AND k.archived_at IS NULL "
    "  AND k.provisional_until IS NULL AND k.held_reason IS NULL "
    "  AND (k.is_draft IS NULL OR k.is_draft <> 'true') "
    # CD-1: what the listing left out is not handed back beside it either.
    f"  AND ($with_history OR coalesce(k.provenance_source, '') <> '{SOURCE_DISTILL}') "
    "  AND <seen> "
    f"WITH k, {REVISED_TEXT} AS text "
    f"WHERE any(needle IN $tag_json WHERE coalesce({chosen('tags', 'text')}, '') CONTAINS needle) "
    "WITH k, text ORDER BY k.updated_at DESC LIMIT $cap "
    f"RETURN k.fqn AS fqn, {chosen('title', 'text')} AS title, k.type AS type, {chosen('tags', 'text')} AS tags "
    "ORDER BY k.updated_at DESC"
)


#: How many distinct tags to name. Enough to act on, few enough to read; a listing of thirty
#: near-identical tags is the guess this replaces, wearing a different hat.
_MAX_NAMED_TAGS = 5


#: Where a word lives when no TITLE carries it. Counted only on the empty page, so the cost is
#: paid exactly where today there is none.
#: Entries whose TITLE carries no letter of any script the caller typed in. `name_match` reads
#: titles and nothing else, so a query written in one script cannot reach these by any wording:
#: the miss is a property of the surface, not of the query, and no amount of rephrasing fixes it.
#:
#: The predicate is deliberately "no letter of those scripts AT ALL" rather than "written in
#: another script". A Russian title quoting `grep_code` IS reachable by a Latin query, and counting
#: it here would inflate the number into a claim the data does not support.
_TITLES_OUT_OF_SCRIPT_CYPHER = (
    "MATCH (k:KnowledgeEntry) "
    # Same delivery predicate as its neighbours: a signpost that counts what delivery hides
    # promises a shelf that is not there.
    "WHERE k.project_id = $pid AND k.deleted_at IS NULL AND k.archived_at IS NULL "
    "  AND k.provisional_until IS NULL AND k.held_reason IS NULL "
    "  AND (k.is_draft IS NULL OR k.is_draft <> 'true') "
    "  AND NOT coalesce(k.title, '') =~ $pattern "
    "RETURN count(k) AS total, "
    "       count(CASE WHEN coalesce(k.tags, '[]') <> '[]' THEN 1 END) AS tagged, "
    "       count(CASE WHEN coalesce(k.tags, '') =~ $tag_pattern THEN 1 END) AS tagged_in_query_scripts"
)


def _letter_of(scripts: frozenset[str]) -> str:
    """A Java regex class matching a letter of any of ``scripts`` (`text_script` names).

    Neo4j's regex is Java's, whose `\\p{Is<script>}` takes the Unicode script name in any case —
    the same names `text_script` confirms with `\\p{Script=…}`, so no script is listed here.
    """
    return "[" + "".join(rf"\p{{Is{script}}}" for script in sorted(scripts)) + "]"


def _title_pattern(scripts: frozenset[str]) -> str:
    return "(?s).*" + _letter_of(scripts) + ".*"


def _tag_pattern(scripts: frozenset[str]) -> str:
    """The same letter, judged on an entry's STORED tags string.

    `tags_json` writes each character as itself; a row written before it holds `\\uXXXX` escapes
    until `normalise_stored_tags` rewrites it at graph-service start. A letter counts only outside
    an escape — the escape's `u` and hex digits are not letters of a tag. An ESCAPED non-ASCII
    letter is not decoded here, so such a row counts for no script: the count errs toward "no
    tag", never toward recommending a road that is not there.
    """
    return r"(?s).*(?<!\\)(?<!\\u[0-9a-fA-F]{0,3})" + _letter_of(scripts) + ".*"


async def _titles_out_of_script(
    repo: Neo4jRepository,
    project_id: str,
    name_match: str,
) -> dict[str, Any]:
    """Entries this query could not have reached whatever it said, because of its alphabets.

    ## The case, measured on the session that wrote this

    A session searched `name_match="green coincidence"`, got a page back, and concluded the base
    held no entry on the subject. It held one: `knowledge/note/1c3159abc28c4e38817bcf0cd6102bdd`,
    titled in Cyrillic, seven entities linked, tags all English. No Latin query can reach a title
    with no Latin letters in it, and nothing in the answer said so — the search returned rows, which reads as an answer.

    That last part is the whole point. Every other signpost on this listing is armed for the
    EMPTY page — `_word_elsewhere`, `_explain_empty_multiword_page`, and `out_of_scope` before
    AF-214 corrected it on the branch axis. A non-empty page is treated as a success, and it is
    the worse failure: ten wrong rows read as a finished answer where zero rows reads as a
    question. So this one fires on both, and its silence means "your alphabets reach every
    title here", never "nothing to report".

    ## Any script

    The query's scripts are `text_script.scripts_in` — every Unicode script it has a letter of, so
    a Latin-and-Cyrillic query is told about the Greek titles neither reaches. It used to know two
    scripts and fall silent whenever both were present (defect 77534ec1).

    ## What it does NOT claim

    Not that the reader missed these entries — most of a page's misses have ordinary causes.
    Only that a whole region of the base was outside the reach of the surface they used, with a
    number.

    ## Whether the tag filter crosses — measured, never asserted

    `tagged` counts the entries of that region carrying any tag at all — `tags=` finds an entry by
    any tag it carries, in any alphabet — and `tagged_in_query_scripts` those carrying one with a
    letter of the QUERY's scripts. Facts about this project's vocabulary, not about the filter. The
    renderer once stated "tags are English on both sides of that line" as a constant (defect
    77534ec1): true on one base, false on another, and never measured. What they cannot say:
    whether the reader knows WHICH tag; `tags_unmatched` names the near misses once they try.

    Costs one count per listing that carries a `name_match`. That is the hot path — 410 of 451
    knowledge reads in this project's history — and the count is a project property rather than
    a query property, so it is the same number for every caller until someone writes an entry.
    If it ever matters, cache it; do not gate it back to the empty page, which is the defect.

    A script newer than Neo4j's Java knows is refused by its regex engine; the census then says
    nothing and the cause goes to the log — a signpost must not take the listing down with it.
    """
    scripts = scripts_in(name_match)
    if not scripts:
        return {}
    try:
        rows = await repo.query(
            _TITLES_OUT_OF_SCRIPT_CYPHER, pid=project_id,
            pattern=_title_pattern(scripts), tag_pattern=_tag_pattern(scripts),
        )
    except Neo4jError:
        logger.warning(
            "Out-of-script title census for scripts %s failed in Neo4j; the listing goes without it",
            sorted(scripts), exc_info=True,
        )
        return {}
    unreachable = int(rows[0].get("total") or 0) if rows else 0
    if not unreachable:
        return {}
    return {
        "titles_out_of_script": {
            "count": unreachable,
            "query_scripts": sorted(scripts),
            "tagged": int(rows[0].get("tagged") or 0),
            "tagged_in_query_scripts": int(rows[0].get("tagged_in_query_scripts") or 0),
        },
    }


_WORD_ELSEWHERE_CYPHER = (
    "MATCH (k:KnowledgeEntry) "
    # Archived and provisional excluded here too: a count that includes what delivery hides
    # promises a shelf that is not there, which is the failure this whole signpost exists to
    # end. Both caught by the derived delivery-cypher gates, on a query written minutes before.
    "WHERE k.project_id = $pid AND k.deleted_at IS NULL AND k.archived_at IS NULL "
    "  AND k.provisional_until IS NULL AND k.held_reason IS NULL "
    "  AND (k.is_draft IS NULL OR k.is_draft <> 'true') "
    # CD-1: nor is it counted as the shelf the word is on.
    f"  AND ($with_history OR coalesce(k.provenance_source, '') <> '{SOURCE_DISTILL}') "
    "RETURN "
    "  sum(CASE WHEN toLower(coalesce(k.content, '')) CONTAINS $word THEN 1 ELSE 0 END) "
    "    AS in_body, "
    "  collect(CASE WHEN toLower(coalesce(k.tags, '')) CONTAINS $word "
    "    THEN k.tags ELSE null END)[..200] AS tag_blobs"
)


async def _word_elsewhere(repo: Neo4jRepository, ask: ListingAsk, scope: visibility.ReadScope) -> dict[str, Any]:
    """For an empty title filter: where the word DOES occur, so the answer is a step not a wall.

    ## The case this exists for, measured

    `list_knowledge(name_match=...)` carries 410 of 451 knowledge reads across 225 transcripts
    against 31 for `ask_question`, and 75 % of those filters are ONE ordinary word. Session f2
    then parsed the listings themselves: **122 of 414 (29 %) returned nothing at all.**

    The commonest filter word in this project's history is `agentmemory`, typed 36 times, and
    27 of those times the agent gave up and dropped the filter. On this base:

        entries whose TITLE contains it     0
        entries whose BODY contains it     27
        entries carrying it as a TAG       10

    A dead end printed on top of a full shelf. And it is the night's central finding arriving
    where it costs most: titles state conclusions, the filter reads titles, so the word an
    agent remembers is in the base and unreachable by the surface it reaches for.

    Nothing here guesses or ranks. It reports two counts the caller can act on — the body count
    says "the material is here, the title does not name it", the tag count names a filter that
    WILL work (`list_knowledge(tags=...)`).

    Silent when the page is non-empty, and silent when both counts are zero: an empty answer
    that is genuinely empty must keep saying so, or "we have nothing" and "you asked the wrong
    surface" become the same sentence.
    """
    word = ask.name_match.strip().lower()
    if not word:
        return {}
    with_history = not ask.layers.exclude_ticket_history
    rows = await repo.query(_WORD_ELSEWHERE_CYPHER, pid=ask.project_id, word=word, with_history=with_history)
    if not rows:
        return {}
    in_body = int(rows[0].get("in_body") or 0)
    # The TAGS THEMSELVES, not a count of entries whose tag string contains the word.
    #
    # Counting was the first shape and it sent readers into a second dead end. The count asked
    # `tags CONTAINS 'agentmemory'` — a substring, 10 entries — while `list_knowledge(tags=...)`
    # asks for a whole tag, `'"agentmemory"'`, of which there are none: the real tags are
    # `agentmemory-adoption`, `agentmemory-audit`, `audit-agentmemory`. Producer and consumer
    # asked different questions about one field, inside one answer.
    #
    # Found by session f2 by FOLLOWING the advice, which is the only way it could be found: the
    # mechanism worked, answered, and was wrong. That is worse than the silence it replaced —
    # silence promised nothing, and this cost a turn and produced a second zero.
    #
    # Naming the values removes the class rather than patching it. There is nothing left for
    # the reader to guess, and the check becomes mechanical: every value offered here is a
    # value the tag filter returns something for.
    tally: dict[str, int] = {}
    for blob in rows[0].get("tag_blobs") or []:
        for tag in _parse_tags(blob):
            if word in tag.lower():
                tally[tag] = tally.get(tag, 0) + 1
    tags_named = [
        {"tag": t, "entries": n}
        for t, n in sorted(tally.items(), key=lambda kv: (-kv[1], kv[0]))[:_MAX_NAMED_TAGS]
    ]
    # NOT `if not in_body and not tags_named: return {}` — that was here, and it made the
    # measured zero indistinguishable from the page that was never examined.
    #
    # This function has two exits that return nothing, and they mean opposite things. The one
    # at the top (and the caller's, which asks only for an empty page) means WE DID NOT LOOK: the
    # page had rows, so there was no question to answer. Returning `{}` here as well would have meant WE LOOKED AND THE
    # WORD IS NOWHERE — a finding — and the gateway's `int = 0` default then turned both into
    # the same integer. `knowledge/decision/528905664a…` forbids exactly that merge: "«We know
    # nothing about this» and «you asked the wrong surface» must not become one sentence."
    #
    # Measured 2026-09-10 through REST by a peer session, which read the fabricated zero and
    # concluded the word was in no body:
    #
    #     name_match=zzzznotaword   total=0    word_in_bodies=0   <- looked, honest zero
    #     name_match=knowledge      total=97   word_in_bodies=0   <- never looked
    #
    # So an examined page reports its zero. No renderer is disturbed: both the MCP formatter
    # and this service's own run inside `if not entries` and gate on `if in_bodies or
    # named_tags`, so a zero still prints nothing.
    # DO, do not advise — the boundary this base measured on this exact surface.
    #
    # An empty listing already carried a hint with a diagnosis, a number and a next step, and
    # across 25 real cases it was TAKEN FOUR TIMES. Seven agents left the base entirely and
    # **five went and wrote a new entry** — a duplicate of what was lying beside them, under a
    # different title, both now unreachable by the word people use. A failing filter does not
    # only lose an answer; it corrupts the base.
    #
    # The line that separates the hint that works from the one that does not:
    #
    #     to the AUTHOR at write time   taken — they are already writing, acting costs a line
    #     to the SEARCHER               ignored — they have spent a turn and want an answer
    #
    # So the tagged entries are RETURNED, not recommended. Labelled as a different answer to a
    # different question — they did not match the title filter and nothing here pretends they
    # did — but present, costing the reader no second turn.
    by_tag = await _entries_carrying(repo, ask.project_id, tags_named, with_history=with_history, scope=scope)
    return {
        "word_in_bodies": in_body,
        "word_in_tags": tags_named,
        "entries_by_tag": by_tag,
        # Echoed so the renderer can say WHAT was counted. On a multi-word filter this count is
        # for the whole phrase while `partial_total` beside it counts any single word, and a
        # reader given two numbers and no questions will assume they answer one.
        "name_match": ask.name_match,
    }


async def _entries_carrying(
    repo: Neo4jRepository, project_id: str, tags_named: list[dict[str, Any]], *, with_history: bool,
    scope: visibility.ReadScope,
) -> list[dict[str, Any]]:
    """The entries behind the tags an empty page names, handed over beside it — in the listing's own
    layers, so a ticket history the listing left out is not handed back here (CD-1), and on the reader's line: an
    entry of a branch the reader is not on is not handed over (ADR-061; `out_of_scope` counts what it hides)."""
    if not tags_named:
        return []
    rows = await repo.query(
        _ENTRIES_BY_TAG_CYPHER.replace("<seen>", revision_select.text_seen(scope)),
        **scope.params(),
        pid=project_id,
        tag_json=tag_needles(t["tag"] for t in tags_named),
        cap=_MAX_TAG_ENTRIES,
        with_history=with_history,
    )
    return [
        {
            "fqn": text(row, "fqn"), "title": text(row, "title"),
            "type": text(row, "type"), "tags": _parse_tags(row.get("tags")),
        }
        for row in rows
    ]


async def _empty_page_signposts(
    repo: Neo4jRepository, ask: ListingAsk, entries: list[dict[str, Any]], scope: visibility.ReadScope,
) -> dict[str, Any]:
    """Where the word lives (`_word_elsewhere`) — asked only for an empty page: a page with rows has
    no question to answer, and saying nothing then means "we did not look", never "nowhere"."""
    return {} if entries else await _word_elsewhere(repo, ask, scope)


#: How many of the project's commonest tags to name when a requested tag can match nothing and no
#: tag even contains it. The vocabulary that CAN answer, in a size a reader takes in at a glance.
_MAX_COMMON_TAGS = 10


#: For each requested tag, how many live entries carry it — by the listing filter's own test (a
#: needle of `tag_needles` inside the stored string), so "carried by none" here means exactly "the
#: filter could return none of it". One row per tag; the blobs are collected in the database and
#: never leave it.
_TAG_CARRIERS_CYPHER = (
    "MATCH (k:KnowledgeEntry) "
    f"WHERE k.project_id = $pid AND {_DELIVERY_FILTER} "
    "WITH collect(coalesce(k.tags, '')) AS blobs "
    "UNWIND $tag_needles AS wanted "
    "RETURN wanted.tag AS tag, size([blob IN blobs WHERE any(n IN wanted.needles WHERE blob CONTAINS n)]) "
    "  AS carriers"
)


#: Every live entry's tags — read only when a requested tag is carried by nothing, to name what
#: the project's tag vocabulary does hold.
_TAG_VOCABULARY_CYPHER = (
    "MATCH (k:KnowledgeEntry) "
    f"WHERE k.project_id = $pid AND {_DELIVERY_FILTER} AND k.tags IS NOT NULL "
    "RETURN k.tags AS tag_blob"
)


async def _tags_nobody_carries(
    repo: Neo4jRepository,
    project_id: str,
    tags: list[str],
    *,
    caller_user_id: str = "",
) -> dict[str, Any]:
    """The requested tags that no live entry carries, and what the project's tags hold instead.

    ## The case, from production (2026-09-22)

    An agent filtered `list_knowledge(tags=…)` by a Cyrillic word and got an empty page.
    `name_match` has three signposts for that page — where the word lives instead, which alphabet
    the titles are in, which branch hides a match — and `tags` had none, so "the base knows nothing
    about retros" and "there is no such tag here" looked the same.

    ## Why it fires on a full page too

    `tags` is ANY-of. With `tags="<a Cyrillic word>,measured"` the page is full of `measured` entries, and a
    reader holding rows believes every tag matched. A signpost armed only for the empty page is
    silent exactly where the reader is most certain — AF-342, a second time.

    ## What it reports, per tag that matches nothing

    * `near` — the tags that CONTAIN it, or that it contains (`agentmemory` against the real
      `agentmemory-audit`): the filter compares whole tags, and the near miss is the commonest
      cause. Named with their counts, never counted — a count sends the reader to invent the tag.
    * `scripts_absent` — the alphabets the unmatched tags are written in that no tag of the project
      uses at all. Rewording within that alphabet can never help, and only a reader told so stops.
    * `common` — the project's commonest tags, when some unmatched tag has no near miss: the only
      vocabulary left that can answer.

    ## What it does NOT claim

    It counts the live entries of the PROJECT, not the reader's branch view: "carried by none"
    is a fact about the base. A tag carried only on a branch the reader is not on is carried here,
    and `out_of_scope` is the signpost that says where. Silent when every requested tag is carried —
    and then it costs one query, and the vocabulary is not read.
    """
    wanted = list(dict.fromkeys(t for t in tags if t))
    if not wanted:
        return {}
    rows = await repo.query(
        _TAG_CARRIERS_CYPHER, pid=project_id, uid=caller_user_id,
        tag_needles=[{"tag": t, "needles": tag_needles([t])} for t in wanted],
    )
    carried = {str(r.get("tag")): int(r.get("carriers") or 0) for r in rows}
    missing = [t for t in wanted if not carried.get(t)]
    if not missing:
        return {}

    blobs = await repo.query(_TAG_VOCABULARY_CYPHER, pid=project_id, uid=caller_user_id)
    tally: dict[str, int] = {}
    for row in blobs:
        for tag in _parse_tags(row.get("tag_blob")):
            tally[tag] = tally.get(tag, 0) + 1
    by_weight = sorted(tally.items(), key=lambda kv: (-kv[1], kv[0]))

    unmatched = []
    for tag in missing:
        low = tag.lower()
        near = [
            {"tag": t, "entries": n} for t, n in by_weight
            if t.lower() != low and (low in t.lower() or t.lower() in low)
        ][:_MAX_NAMED_TAGS]
        unmatched.append({"tag": tag, "near": near})

    vocabulary_scripts = scripts_in(" ".join(tally))
    asked_scripts = scripts_in(" ".join(missing))
    common: list[dict[str, Any]] = []
    if any(not u["near"] for u in unmatched):
        common = [{"tag": t, "entries": n} for t, n in by_weight[:_MAX_COMMON_TAGS]]
    return {
        "tags_unmatched": {
            "tags": unmatched,
            "scripts_absent": sorted(asked_scripts - vocabulary_scripts),
            "common": common,
        },
    }


async def _tags_all_apart(
    repo: Neo4jRepository, project_id: str, tags_all: list[str], entries: list[dict[str, Any]], *,
    caller_user_id: str = "",
) -> dict[str, Any]:
    """How many live entries carry each `tags_all` tag on its own — asked only when the intersection came back empty.

    An empty intersection reads the same whether no entry carries one of the tags or each is carried and never
    together; the counts tell the two apart. Counted like `_tags_nobody_carries`, over the project's live entries
    and not the reader's branch view, so a tag carried only on another branch counts here.
    """
    wanted = list(dict.fromkeys(t for t in tags_all if t))
    if entries or not wanted:
        return {}
    rows = await repo.query(
        _TAG_CARRIERS_CYPHER, pid=project_id, uid=caller_user_id,
        tag_needles=[{"tag": t, "needles": tag_needles([t])} for t in wanted],
    )
    carried = {str(r.get("tag")): int(r.get("carriers") or 0) for r in rows}
    return {"tags_all_apart": [{"tag": t, "entries": carried.get(t, 0)} for t in wanted]}


def _listing_filters(ask: ListingAsk, scope: visibility.ReadScope) -> dict[str, Any]:
    """One description of a listing's filters, read by its page, its count, the loose count that explains an empty
    page and the narrow read of titles. Spelling them out twice is how one of them would come to select by a filter
    the others never applied."""
    return {
        "entry_type": ask.entry_type, "include_deleted": ask.include_deleted, "name_match": ask.name_match,
        "tags": list(ask.tags), "since": ask.since, "limit": ask.limit, "offset": ask.offset,
        # The reader's line sees a text of the entry (BR-4.4c) — deleted on that line or not: whether a deletion is
        # listed is `include_deleted`'s (`_list_filter_clauses`).
        "branch_predicate": revision_select.text_seen(scope, deleted_too=True) if scope.filtered else "",
        "layers": ask.layers, "sort_by": ask.sort_by, "sort_desc": ask.sort_desc, "match_tags": ask.match_tags,
        "tags_all": list(ask.tags_all),
    }


def _listing_params(ask: ListingAsk, scope: visibility.ReadScope) -> dict[str, Any]:
    """The parameters `_listing_filters` binds — the same pure functions decide whether each clause applies."""
    # Always, narrowed or not: the declared supersession every row carries chooses the other entry's text by the
    # scope's parameters (`KNOWLEDGE_CONTRADICTIONS_PROJECTION`), and Neo4j asks for every parameter the text names.
    params: dict[str, Any] = {"pid": ask.project_id, "uid": ask.caller_user_id, **scope.params()}
    if ask.entry_type:
        params["type"] = ask.entry_type
    if positions := expand_positions(ask.name_match):
        # A list of lists, one per query word: `all(pos IN … WHERE any(term IN pos …))`.
        params["name_positions"] = [list(position) for position in positions]
    if ask.since:
        params["since"] = ask.since
    if ask.tags:
        params["tag_needles"] = tag_needles(list(ask.tags))
    if ask.tags_all:
        params["tag_all_needles"] = [tag_needles([tag]) for tag in ask.tags_all]
    if ask.match_tags and ask.name_match.strip():
        params["tag_substrings"] = tag_substrings(ask.name_match)
    return params


async def _prepared_listing(
    repo: Neo4jRepository, ask: ListingAsk,
) -> tuple[visibility.ReadScope, dict[str, Any], dict[str, Any]]:
    """The reader's branch scope, the filters and their parameters of one listing — the listing's and the narrow
    read's, from one place."""
    scope = await _read_scope(repo, ask.project_id, ask.line, ask.apply_branch_scope)
    return scope, _listing_filters(ask, scope), _listing_params(ask, scope)


async def list_knowledge_titles(repo: Neo4jRepository, ask: ListingAsk) -> dict[str, Any]:
    """Every entry `list_knowledge` lists for ``ask``, in its order, each as its fqn, title, type and content hash.

    ## What it does not do

    No count, no type facets, no signposts for an empty page and no review positions: one statement over the
    listing's selection and page, four properties of each entry. A reader that needs ``total``, ``has_more`` or a
    ``claim`` asks the listing. Its readers: "Most-read knowledge" and the MCP Live feed turn addresses into titles
    (KR-54), and the hourly vector reconcile keys each vector's freshness on the hash (KR-55) — all three took them
    from the listing, the reconcile page after page: 3 415 394 store accesses a call for ai_council on 2026-11-18.
    """
    _scope, filters, params = await _prepared_listing(repo, ask)
    rows = await repo.query(_build_knowledge_titles_cypher(**filters), **params)
    named = rows[0].get("entries") if rows else None
    return {
        "entries": [
            {
                "fqn": str(fqn or ""), "title": str(title or ""), "type": str(kind or ""),
                "content_hash": str(digest or ""),
            }
            for fqn, title, kind, digest in (named or [])
        ],
    }


#: The narrow read of the revisions holding a text of the entries the listing selects (BR-4.5b-3b): each as its
#: address, its entry's fqn, its title, the entry's type and its content hash — no body. The selection and page are
#: the listing's own, as `KNOWLEDGE_TITLES_CYPHER`'s, so an entry the listing does not list (deleted, a draft, a
#: layer the ask leaves out) has none of its revisions here either. A deletion on a line (``tombstone``) holds no
#: text and is not one. Its reader is the hourly vector reconcile: each revision a reader may be handed has its own
#: point (BR-D7), and the read keys its freshness. Only an entry with revisions (``revision_seq``) is expanded.
KNOWLEDGE_REVISION_TITLES_CYPHER = (
    "// knowledge:revision-titles\n"
    "MATCH (k:KnowledgeEntry)\n"
    "USING INDEX SEEK k:KnowledgeEntry(project_id, content_hash)\n"
    "WHERE k.content_hash IS NOT NULL AND k.revision_seq IS NOT NULL AND <selection>\n"
    "<page>MATCH (rev:KnowledgeRevision)-[:REVISION_OF]->(k) WHERE coalesce(rev.tombstone, '') <> 'true'\n"
    "RETURN collect([rev.fqn, k.fqn, rev.title, k.type, rev.content_hash]) AS revisions\n"
)

#: The bodies of named revisions holding a text, by address, in one project (BR-4.5b-3b) — the reconcile's read of what
#: it rebuilds. A revision is never edited (BR-D4), so the body read is the one its listed hash names. Neither a
#: deletion on a line nor another project's revision is answered.
KNOWLEDGE_REVISION_BODIES_CYPHER = (
    "// knowledge:revision-bodies\n"
    "MATCH (rev:KnowledgeRevision) WHERE rev.fqn IN $revisions AND rev.project_id = $pid "
    "AND coalesce(rev.tombstone, '') <> 'true' "
    "RETURN collect([rev.fqn, rev.content]) AS revisions"
)


def _build_revision_titles_cypher(**filters: Any) -> str:  # noqa: ANN401 — the listing's filter keys
    """`KNOWLEDGE_REVISION_TITLES_CYPHER` for the listing's filters."""
    selection, page = _listing_head(**filters)
    return KNOWLEDGE_REVISION_TITLES_CYPHER.replace("<selection>", selection).replace("<page>", page)


async def list_revision_titles(repo: Neo4jRepository, ask: ListingAsk) -> dict[str, Any]:
    """Every revision holding a text of the entries `list_knowledge` lists for ``ask``, each as its address
    (``revision``), its entry's ``fqn``, ``title``, the entry's ``type`` and ``content_hash`` — the head's twin is
    `list_knowledge_titles`.

    What it does not do: judge which reader gets which text. The listing's selection and page pick the entries — for
    the reconcile's ask (every branch) the head is each entry's chosen text — and every revision of those is named,
    whichever line holds it: a branch cut before an edit reads the text the edit kept, so that text is a reader's too.
    """
    _scope, filters, params = await _prepared_listing(repo, ask)
    rows = await repo.query(_build_revision_titles_cypher(**filters), **params)
    named = rows[0].get("revisions") if rows else None
    return {
        "revisions": [
            {
                "revision": str(address or ""), "fqn": str(fqn or ""), "title": str(title or ""),
                "type": str(kind or ""), "content_hash": str(digest or ""),
            }
            for address, fqn, title, kind, digest in (named or [])
        ],
    }


async def revision_bodies(repo: Neo4jRepository, project_id: str, revisions: list[str]) -> dict[str, Any]:
    """The body of each named revision of ``project_id`` holding a text, as ``{"revisions": {address: body}}``. A
    name that is no such revision is absent from the answer, not an empty body."""
    if not revisions:
        return {"revisions": {}}
    rows = await repo.query(KNOWLEDGE_REVISION_BODIES_CYPHER, pid=project_id, revisions=list(revisions))
    named = rows[0].get("revisions") if rows else None
    return {"revisions": {str(address): str(body or "") for address, body in (named or []) if address}}


async def list_knowledge(
    repo: Neo4jRepository,
    project_id: str,
    entry_type: str | None = None,
    *,
    include_deleted: bool = False,
    caller_user_id: str = "",
    name_match: str = "",
    tags: list[str] | None = None,
    tags_all: list[str] | None = None,
    since: str = "",
    limit: int = 0,
    offset: int = 0,
    line: visibility.ReaderLine = visibility.NO_LINE,
    apply_branch_scope: bool = False,
    layers: ListingLayers = EVERY_LAYER_A_READER_SEES,
    sort_by: str = "updated_at",
    sort_desc: bool = True,
    match_tags: bool = False,
) -> dict[str, Any]:
    """List knowledge entries for a project, with optional filtering+pagination.

    All filters are AND-combined.  ``limit=0`` returns every match; the MCP tools and the
    Knowledge page both pass a page size (the page since ADR-203 — it held the whole base and
    froze the browser on it).

    ``sort_by`` / ``sort_desc`` pick the order (`KNOWLEDGE_SORT_KEYS`, newest first by default);
    ``match_tags`` lets ``name_match`` reach tags by substring as well as titles. ``total``,
    ``by_type`` and ``base_total`` are counted over the whole filter, never over the page:
    ``by_type`` holds every type the base holds with how many of it the search leaves (the type
    filter itself left out, so a badge reads 0 rather than vanishing), and ``base_total`` is the
    base without the search or the type.

    ``apply_branch_scope`` is what turns branch visibility ON for this read, and
    it defaults to off. While phase B2 is open the product must answer exactly as
    it does today for every caller that has not been switched over deliberately —
    a visibility rule applied to some readers and not others lies selectively,
    which is worse than not applying it at all. Passing a ``line`` without this
    flag is therefore a no-op, not a filter.

    With the flag on, ``line`` narrows the result to what a reader on that
    line may see (ADR-061 §13); omitted, the reader is one without a branch and
    gets the base layer. A project whose branches have never been swept is not
    filtered either way — the alternative is an empty knowledge base for every
    project that has not run an analysis since this shipped.

    ``layers`` names which layers of the base the caller reads (`ListingLayers`): the provisional
    drafts, only its own Draft Mode drafts, or the base without ticket history.
    """
    ask = ListingAsk(project_id=project_id, entry_type=entry_type, include_deleted=include_deleted,
        caller_user_id=caller_user_id, name_match=name_match, tags=tuple(tags or ()), tags_all=tuple(tags_all or ()),
        since=since, limit=limit, offset=offset, line=line, apply_branch_scope=apply_branch_scope, layers=layers,
        sort_by=sort_by, sort_desc=sort_desc, match_tags=match_tags)
    scope, filters, params = await _prepared_listing(repo, ask)
    positions = expand_positions(name_match)
    page_cypher, _count = _build_list_knowledge_cypher(**filters)

    rows = await repo.query(page_cypher, **params)
    entries = [_entry_from_row(r) for r in rows]

    # The size of the filter, its type facets and the base it searches — one aggregation over
    # the whole filter, never the page (ADR-203). It also answers `total`, so a paged read costs
    # this query instead of a separate count.
    by_type: dict[str, int] = {}
    base_total = 0
    for facet in await repo.query(_build_type_facets_cypher(**filters), **params):
        kind = facet.get("type")
        if not kind:
            continue
        by_type[str(kind)] = int(facet.get("hits") or 0)
        base_total += int(facet.get("base") or 0)
    total = by_type.get(entry_type, 0) if entry_type else sum(by_type.values())

    # How many entries this FILTER matches that are already retired.
    #
    # A listing excludes deleted entries, so an agent searching for what WAS the answer gets a
    # result that is not empty and is silently incomplete — the project's own rule that "an
    # empty result is a fact" does not cover a partial one. Measured 2026-08-22 across 223
    # transcripts: of 467 entries an agent ever opened, 95 (20 %) are deleted today, and 305 of
    # 318 reads of now-deleted entries happened BEFORE the deletion. The searcher looking for
    # something they half-remember is looking for exactly that set.
    #
    # A COUNT, never the entries: showing retired bodies in every listing is the noise this
    # base already fights, and one number plus `include_drafts`-style follow-up is enough to
    # act on. `get_knowledge` renders the retirement marker when they go and read it.
    #
    # Only when a FILTER is set. Unfiltered, "deleted matches" is just "every deleted entry",
    # which tells a caller nothing about what they asked for and costs a round trip to say it.
    deleted_matches = 0
    if not include_deleted and any((name_match, ask.tags, ask.tags_all, entry_type, since)):
        _, all_count_cypher = _build_list_knowledge_cypher(
            **{**filters, "include_deleted": True},
        )
        all_rows = await repo.query(all_count_cypher, **params)
        with_deleted = int(all_rows[0]["total"]) if all_rows else total
        deleted_matches = max(0, with_deleted - total)

    result: dict[str, Any] = {
        # Not conditional on `entries` being empty, unlike its neighbours — see the docstring.
        **await _titles_out_of_script(repo, project_id, name_match),
        # Nor is this one: `tags` is ANY-of, so a full page can hide a tag that matched nothing.
        **await _tags_nobody_carries(repo, project_id, [*ask.tags, *ask.tags_all], caller_user_id=caller_user_id),
        **await _tags_all_apart(repo, project_id, list(ask.tags_all), entries, caller_user_id=caller_user_id),
        **await _empty_page_signposts(repo, ask, entries, scope),
        "entries": entries,
        "total": total,
        "by_type": by_type,
        "base_total": base_total,
        "offset": offset,
        "limit": limit,
        "has_more": (limit > 0 and offset + len(entries) < total),
        # Retired entries this filter matches — see the comment where it is counted.
        "deleted_matches": deleted_matches,
        "ticket_history_hidden": await _ticket_history_left_out(repo, filters, params, total),
        # Why some line was read whole rather than as of the reader's fork or base (ADR-233), or ''. A
        # reader whose view is wider than its commit must be able to tell, as with `out_of_scope`.
        "cutoff_unknown": scope.cutoff_unknown,
    }
    result.update(
        await _explain_empty_multiword_page(
            repo, entries=entries, positions=positions, params=params, filters=filters,
        ),
    )
    result.update(await _matches_outside_branch_scope(
        repo, entries=entries, scope_filtered=scope.filtered, scoped_total=total, params=params, filters=filters,
    ))
    return result


async def _ticket_history_left_out(
    repo: Neo4jRepository, filters: dict[str, Any], params: dict[str, Any], total: int,
) -> int:
    """How many entries a ticket's distillation wrote this filter matches and the listing left out (CD-1).

    Counted over the whole filter, never the page, by the same filter with history let back in — the
    shape `deleted_matches` takes. 0 when the caller did not ask for history to be left out: nothing was.
    """
    layers: ListingLayers = filters["layers"]
    if not layers.exclude_ticket_history:
        return 0
    _, with_history = _build_list_knowledge_cypher(
        **{**filters, "layers": replace(layers, exclude_ticket_history=False)},
    )
    rows = await repo.query(with_history, **params)
    return max(0, (int(rows[0]["total"]) if rows else total) - total)


#: How many branches to name when a filter's only matches are out of scope. Enough to act on,
#: short enough to read: the answer is "switch to this branch", and a list of twelve is not an
#: instruction. The count is reported in full regardless.
MAX_OUT_OF_SCOPE_BRANCHES = 3


async def _matches_outside_branch_scope(
    repo: Neo4jRepository,
    *,
    entries: list[dict[str, Any]],
    scope_filtered: bool,
    scoped_total: int,
    params: dict[str, Any],
    filters: dict[str, Any],
) -> dict[str, Any]:
    """How many entries this filter matches that the reader's branch scope hides.

    The empty listing states a FACT about the base — "no title carries that word". Under
    branch scoping that statement can be false, and it was: session 0d reproduced
    `list_knowledge(name_match="verbatim")` answering "no title carries that word" while two
    live entries carry it in their titles, on `research/associative-memory`. Branches are not
    a corner here — stable 1154, develop 924, master 153, research/associative-memory 41.

    This is a different defect from an incomplete suggestion, and worse: a hint that advises
    badly costs a retry, an ANSWER THAT IS WRONG ABOUT THE BASE ends the search, because the
    searcher now believes the thing does not exist. Nothing downstream can recover from that —
    the reader has been told to stop looking.

    The same builder as the page, with the branch predicate removed and nothing else touched:
    a second query written by hand would answer a slightly different question and the
    discrepancy would read as a defect in the scoping rather than in the explanation.

    **It fires on a FULL page too, and that is the later half of the same defect.** It used to
    be armed only for an empty page carrying a filter — the case where the reader is already
    puzzled and looking for an explanation. A reader holding a full listing is not puzzled;
    they believe they are seeing the base, and nothing told them otherwise. That reader was the
    curator (removed with KC-2.21): it listed knowledge with no filter and no branch, got a full
    page, and reported `stats.total` as the size of the base. Measured 2026-08-24 on this
    install — 1 036 in the default view against 1 097 across all branches, so **61 entries**
    were never curated, never judged for contradiction, never retired, and every axis of the
    report was computed over a population the header named wrongly (AF-214, whose cause was
    recorded as not found).

    Silence is the wrong default in both cases; the empty page merely made it loud. Compare
    the dead-anchor split of 2026-08-23, where the loud symptom was likewise the smaller half.
    """
    if not scope_filtered:
        return {}

    unscoped = {**filters, "branch_predicate": ""}
    page_cypher, count_cypher = _build_list_knowledge_cypher(
        **{**unscoped, "limit": MAX_OUT_OF_SCOPE_BRANCHES * 4, "offset": 0},
    )
    count_rows = await repo.query(count_cypher, **params)
    unscoped_total = int(count_rows[0]["total"]) if count_rows else 0
    hidden = unscoped_total - scoped_total
    if hidden <= 0:
        return {}

    # Naming the branches answers "switch to which one", and that instruction is only
    # actionable when the reader got nothing and is deciding where to look next. A reader
    # holding a full page needs the NUMBER — that their view is partial — and buying names
    # for it would put a second query on the first call of every agent's turn.
    named = bool(filters.get("name_match") or filters.get("tags")
                 or filters.get("entry_type") or filters.get("since"))
    if entries or not named:
        return {"out_of_scope": {"total": hidden, "branches": [], "branches_total": 0}}

    return {"out_of_scope": await _hiding_branches(repo, page_cypher, params, hidden)}


#: Of the branches that hide matches, those whose merge into the default is unproven: the default
#: holds the tip, and no own work of the branch was ever seen (`:Branch.merge_unproven`, ADR-061
#: amendment 2026-10-28). Their knowledge is hidden for a reason the reader can act on, so it is named.
UNPROVEN_MERGES_CYPHER = """
// knowledge:unproven-merges
MATCH (b:Branch {project_id: $pid})
WHERE b.name IN $names AND b.merge_unproven = 'true'
  AND NOT EXISTS { MATCH (b)-[:MERGED_INTO]->(target:Branch) WHERE target.is_default = 'true' }
RETURN DISTINCT b.name AS name
"""


async def _hiding_branches(
    repo: Neo4jRepository, page_cypher: str, params: dict[str, Any], hidden: int,
) -> dict[str, Any]:
    """The branches that hold the hidden matches — a few named, all counted — and which of them have
    a merge into the default nobody could prove."""
    rows = await repo.query(page_cypher, **params)
    names = list(dict.fromkeys(str(n) for row in rows for n in (row.get("branches") or []) if n))
    unproven = await repo.query(UNPROVEN_MERGES_CYPHER, pid=params.get("pid"), names=names) if names else []
    return {
        "total": hidden,
        "branches": names[:MAX_OUT_OF_SCOPE_BRANCHES],
        "branches_total": len(names),
        "unproven": sorted(str(r["name"]) for r in unproven),
    }


async def _explain_empty_multiword_page(
    repo: Neo4jRepository,
    *,
    entries: list[dict[str, Any]],
    positions: tuple[tuple[str, ...], ...],
    params: dict[str, Any],
    filters: dict[str, Any],
) -> dict[str, Any]:
    """What a looser reading of a multi-word title filter would have found (AF-30).

    An empty page and an empty knowledge base look identical to a reader, and the difference
    decides what the reader does next: the KB-first gate makes this listing the FIRST call of
    an agent's turn, so "nothing came back" is routinely read as "the project knows nothing
    about this" — and the agent goes off to build a parallel to something that exists. That
    inversion is the same one the degraded markers of AM-1.6.b were built to stop, and the
    conjunction of AF-30 makes it MORE likely, not less: asking a stricter question means
    getting an honest empty answer more often.

    So an empty multi-word page is explained rather than left bare: how many entries match at
    least one of the words, and which words were required. Both come from the server, not
    from the renderer re-splitting the query — a second splitter in another service is how
    the two get to disagree about what was asked.

    The extra round-trip happens ONLY on the empty path and only for a multi-word query. A
    non-empty page needs no explanation, and a single-word query has no looser reading: the
    ``any`` and ``all`` forms of one position are the same predicate.
    """
    if entries or len(positions) < 2:
        return {}
    # Titles only: every sentence built from these counts is about TITLES ("No title carries
    # every word"), whatever the page itself searched (ADR-203's tag half is the page's).
    filters = {**filters, "match_tags": False}
    _page, loose_count_cypher = _build_list_knowledge_cypher(
        **filters, name_match_mode="any",
    )
    rows = await repo.query(loose_count_cypher, **params)
    partial_total = int(rows[0]["total"]) if rows else 0
    if not partial_total:
        # Nothing matches even one word. The strict answer already said everything true
        # about this query, and a "0 entries match some of it" line would be noise.
        return {}
    # WHICH word has the hit, not just how many entries some word reaches.
    #
    # The old line said "14 entries match at least one of them — search a single word", and
    # session f2 measured what agents do with it across 35 real retries after an empty listing.
    # Scored on whether the search ENDED IN AN OPENED ENTRY, not on whether rows came back:
    #
    #                                     opened an entry    second zero
    #     narrowed to their OWN words (n=14)      7 %            36 %
    #     picked a DIFFERENT word     (n=21)     10 %            19 %
    #
    # Narrowing is worse than changing on both scorings, and the hint advises narrowing. An
    # earlier form of this number (46 % against 23 %) counted a non-empty page as a success
    # and was retracted by its author: rows coming back is not the same as the searcher
    # finding what they came for. The ordering held; the magnitude did not. The mechanism is
    # visible in the one case they took apart by hand: `Short-FQN canonicalisation` with
    # `partial_total=1`, agent picked `Short-FQN` — the RARER-looking word, exactly as this
    # base's own measurements predict — and got zero, because the single entry matched on
    # `canonicalisation`. The count says how big the union is; the union's size is carried by
    # the COMMONEST word, so the number and the useful word are usually different words.
    #
    # One count per position, and only on an empty page: a query of two or three words costs
    # two or three short counts where today it costs nothing and answers nothing.
    per_word: list[dict[str, Any]] = []
    for position in positions:
        _p, one_word_cypher = _build_list_knowledge_cypher(
            **{**filters, "name_match": position[0]},
        )
        one_rows = await repo.query(one_word_cypher, **{**params, "name_positions": [position]})
        per_word.append({
            "word": position[0],
            "entries": int(one_rows[0]["total"]) if one_rows else 0,
        })
    return {
        "word_hits": per_word,
        "partial_total": partial_total,
        # Position 0 of each position IS the caller's word — the variants are ours, and
        # printing them back as if they had been asked for would misreport the query.
        "name_words": [position[0] for position in positions],
    }
