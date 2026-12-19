"""Which text of an entry a reader gets: the entry's own (the head) or one of its revisions (ADR-233, BR-D5, BR-D6).

What this does NOT do yet. Only the delivery reads splice it (the hook's, the brief's and a replacement's,
``queries.KNOWLEDGE_FOR_*`` and ``INHERITED_KNOWLEDGE_CYPHER``), the read by address (``GET_KNOWLEDGE_CYPHER``),
the batch of bodies (``reads._knowledge_batch_cypher``, on the reader's line), ``why_was_chosen`` (no line),
the readers that name another entry (:func:`text_of`: a declared supersession, a deletion's successor), the listing
(:data:`REVISED_TEXT` through :func:`chosen`: its page, count, facets, titles read and the entries an empty page
hands over) and knowledge review's reads on a known line (``claim_line_text``); the gate
``tests/unit/test_graph_service/test_every_reader_of_an_entry_s_text_selects_its_revision.py`` names every
reader still waiting (BR-4.4). An edit records a revision on the writer's line (``line_edits``). The
conflict it marks reaches the read by address (``revision_conflict``) and the writer's edit, which is then based on both
texts (``line_edits.WriterView.based_on``); the rival it names is read by its own address
(:data:`REVISION_BY_ADDRESS`, ``GET_REVISION_CYPHER``) — a head rival by the head's own address, ``<entry>@head``
(:func:`text_address`, :data:`HEAD_BY_ADDRESS`): the entry's address reads the winner. Knowledge review raises a pair
task about the two (``claim_revision_conflicts``). The hook's delivery, the brief and the listing name the rival too
(``revision_conflict``, BR-4.6c), and review's verdict rides beside it (``claim_delivery``).
Its blind spots, by construction:

- Where a text stands on the reader's line is ``visibility.ANCHOR_PLACE``'s answer, with its blind spots (a merge
  the sweep has not placed reads as the oldest arrival).
- At one observation of one line the head is taken as newer than every revision on that line: the head is the
  newest text of its own line (BR-D3), and nothing records the order of a head's edit against a revision
  written in the same observation of that line.
- On the reader's own line the HEAD's place is its point (newest when it has none), and a REVISION's is the
  observation it was WRITTEN at (``written_seq``), then its point, then the line's newest
  (``visibility._CHOICE_PLACE``). The point answers when the text's work appeared, which for work written over an
  uncommitted tree is the LANDING observation — later than the text: a copy of the head's text kept at an edit took it
  and outranked the head that had replaced it, so a closed entry read as in progress and held the program's next step
  (RM-7.14, measured on RM-7.6). A revision written on another line carries no ``written_seq`` and is that line's
  newest, like the head.
- A wide or unfiltered reader has no nearest line, and gets the head.

How a reader uses it, alias ``k`` for the entry, the scope's :meth:`ReadScope.params` sent with the statement::

    MATCH (k:KnowledgeEntry …) WHERE <other filters> AND {text_seen(scope)}
    WITH DISTINCT k <the reader's own ORDER BY … LIMIT …>
    WITH k, {SELECTED_TEXT} AS text
    RETURN text.title, text.content, text.content_hash, …, text.conflict

The order matters, and it is measured (BR-D8, 2026-12-04, the stand's graph): a ``WITH … AS text WHERE …`` before
the reader's ``ORDER BY … LIMIT`` keeps the planner from cutting to the limit before the reader's other
projections, and the hook's delivery query on a branch with a cut cost +172 % instead of +0.8 %. So whether a text is
left to read is decided in ``WHERE`` (:func:`text_seen`), and the text is chosen after the limit.

The choice, for an entry with revisions and a reader on lines (BR-D5): every text whose anchor the reader sees
(the head and each revision, judged per anchor by ``visibility.ANCHOR_SEEN_BY_THE_READER`` — the one rule), each
placed by its best anchor: nearest line first (``hops``), then the latest observation on that line — the
anchor's point on a line of the reader's own line of ``BRANCHED_FROM``, the merge's on the line it was merged
into for a line that reached the reader by a merge. The first wins. A text on ANOTHER line at the same distance
that is neither an ancestor nor a descendant of the winner along ``based_on`` is a conflict: the reader gets the
winner and the rival's address in ``conflict``.

An entry without revisions (``revision_seq`` never set) takes the head at the cost of one property read: the
reader's own predicate already decided it is seen.
"""

from __future__ import annotations

from graph_service.domain import visibility
from graph_service.domain.knowledge.project_scope import project_knowledge

#: What follows an entry's address in the address of its HEAD's text (BR-4.6b-2b, ``revisions.head_text_address``):
#: no node carries it.
HEAD_TEXT_SUFFIX = "@head"


def _head_text(entry: str) -> str:
    """The head's text as the map a reader projects. Keys spelled out: ``PROFILE`` does not count the reads of a map
    projection ``k {.x}``, and a measured read must cost what it reads. The head is never a tombstone (its deletion
    is ``deleted_at``)."""
    return (
        f"{{revision: '', title: {entry}.title, content: {entry}.content, content_hash: {entry}.content_hash, "
        f"format: {entry}.format, tags: {entry}.tags, tombstone: false, conflict: ''}}"
    )


_HEAD_TEXT = _head_text("k")

def text_address(text: str) -> str:
    """The address of the text node ``text`` — a revision's own ``<entry>@<n>``, the head's ``<entry>@head``
    (``revisions.head_text_address``): what a rival is named by, so that reading the name reads that text."""
    return f"CASE WHEN {text}:KnowledgeRevision THEN {text}.fqn ELSE {text}.fqn + '{HEAD_TEXT_SUFFIX}' END"


#: The chosen text ``t`` — the head or a revision — and its rival's address. Labels and properties are written out,
#: not interpolated: the gates that derive governed labels read literals.
_CHOSEN_TEXT = (
    "{revision: CASE WHEN t:KnowledgeRevision THEN t.fqn ELSE '' END, title: t.title, content: t.content, "
    "content_hash: t.content_hash, format: t.format, tags: t.tags, "
    f"tombstone: t:KnowledgeRevision AND t.tombstone = 'true', conflict: coalesce({text_address('conflicts[0]')}, '')}}"
)


def _texts_seen(k: str) -> str:
    """Every text of the entry ``k`` with each of its anchors the reader sees: ``t`` the text's node, ``a`` the
    anchor, ``b`` its line."""
    return (
        f"CALL ({k}) {{ "
        f"MATCH ({k})-[a:ANCHORED_IN]->(b:Branch) RETURN {k} AS t, a, b "
        "UNION ALL "
        f"MATCH (t:KnowledgeRevision)-[:REVISION_OF]->({k}) MATCH (t)-[a:ANCHORED_IN]->(b:Branch) RETURN t, a, b "
        "} "
        f"WITH {k}, t, a, b WHERE {visibility.ANCHOR_SEEN_BY_THE_READER} "
    )


def _ranked(k: str) -> str:
    """Each text at its best anchor, every text ranked: nearest line, then latest observation, then — at one
    observation of one line — the head before a revision and a later revision before an earlier one."""
    return (
        f"WITH {k}, t, b, place ORDER BY place.hops, place.at DESC "
        f"WITH {k}, t, head(collect({{hops: place.hops, at: place.at, line: b.fqn}})) AS best "
        f"WITH {k}, t, best, CASE WHEN t:KnowledgeRevision THEN t.revision "
        f"ELSE coalesce({k}.revision_seq, 0) + 1 END AS made "
        "ORDER BY best.hops, best.at DESC, made DESC "
        f"WITH {k}, collect({{t: t, hops: best.hops, line: best.line}}) AS ranked "
    )


def _descendants(start: str) -> str:
    """The hashes of every text of ``family`` edited, directly or through others, from ``start``'s (inclusive).

    ``based_on`` is a JSON array of hashes; a hash is hex, so its quoted spelling inside the array is exact.
    One step per text of the family reaches every one.
    """
    return (
        f"reduce(acc = [{start}], step IN family | acc + [f IN family WHERE NOT f.h IN acc "
        "AND any(h IN acc WHERE f.on CONTAINS ('\"' + h + '\"')) | f.h])"
    )


def _winner_and_conflict(k: str) -> str:
    """The winner, and the first text of each other line at its distance that is neither its ancestor nor its
    descendant along ``based_on`` (BR-D5)."""
    return (
        f"WITH {k}, ranked, ranked[0] AS won "
        # The first text of its line at the winner's distance: an earlier text of a line is its history, the
        # winner's own line included.
        f"WITH {k}, won, [i IN range(1, size(ranked) - 1) WHERE ranked[i].hops = won.hops "
        "AND none(j IN range(0, i - 1) WHERE ranked[j].line = ranked[i].line) | ranked[i].t] AS rivals, "
        f"[x IN [(kin:KnowledgeRevision)-[:REVISION_OF]->({k}) | kin] + [{k}] | "
        "{h: x.content_hash, on: coalesce(x.based_on, '[]')}] AS family "
        "WITH won.t AS t, [r IN rivals WHERE NOT ("
        f"won.t.content_hash IN {_descendants('r.content_hash')} "
        f"OR r.content_hash IN {_descendants('won.t.content_hash')})] AS conflicts "
    )


#: Every text of entry ``k`` the reader's line sees, ranked as :data:`SELECTED_TEXT` ranks them — the first is the one
#: it chooses (``read_here``) — each as ``{address, branch, hops, title, content_hash, tombstone, read_here}``: the
#: address reads that text (:func:`text_address`), ``branch`` names the line its best anchor stands on, ``hops`` how
#: far that line is from the reader's — 0 for the reader's own line, which holds the branches merged into it too. A
#: list of the texts the choice weighed, for a person deciding which to read (BR-4.7b) — not a choice of its own; a
#: rival a conflict names is among them. ``[]`` where there is nothing to choose among: an entry without revisions, a
#: scope that narrows nothing. Needs ``ReadScope.params()``.
LINE_TEXTS = (
    f"CASE WHEN k.revision_seq IS NULL OR $scope_kind <> '{visibility.SCOPE_LINES}' OR {project_knowledge()} THEN [] "
    "ELSE COLLECT { "
    f"{_texts_seen('k')}{visibility.anchor_place('k')}{_ranked('k')}"
    "UNWIND range(0, size(ranked) - 1) AS i "
    "WITH i, ranked[i].t AS t, ranked[i].hops AS hops, ranked[i].line AS line ORDER BY i "
    "OPTIONAL MATCH (lb:Branch {fqn: line}) "
    f"RETURN {{address: {text_address('t')}, branch: coalesce(lb.name, ''), hops: hops, title: t.title, "
    "content_hash: t.content_hash, tombstone: t:KnowledgeRevision AND coalesce(t.tombstone, '') = 'true', "
    "read_here: i = 0} "
    "} END"
)


def _selected_text(k: str) -> str:
    return (
        f"CASE WHEN {k}.revision_seq IS NULL OR $scope_kind <> '{visibility.SCOPE_LINES}' OR {project_knowledge(k)} "
        f"THEN {_head_text(k)} "
        "ELSE COLLECT { "
        f"{_texts_seen(k)}{visibility.anchor_place(k)}{_ranked(k)}{_winner_and_conflict(k)}"
        f"RETURN {_CHOSEN_TEXT} "
        "}[0] END"
    )


#: The text of entry ``k`` this reader gets, as a map — ``revision`` (the revision's address, ``''`` for the
#: head), ``title``, ``content``, ``content_hash``, ``format``, ``tags``, ``tombstone`` (a real boolean) and
#: ``conflict`` (another line's text it conflicts with, ``''`` for none) — or ``null`` when the reader sees none.
#: Needs ``$scope_kind``, ``$chain_lines``, ``$chain_fqns`` and the anchor parameters: ``ReadScope.params()``.
SELECTED_TEXT = _selected_text("k")

#: The text a read of ``k`` BY ITS ADDRESS gets (``get_knowledge``): the one :data:`SELECTED_TEXT` chooses, or the
#: head when the reader sees no text of the entry — a read by address answers whatever the reader's line sees, as it
#: did before revisions; the line decides only which text. Never ``null``.
TEXT_BY_ADDRESS = f"coalesce({SELECTED_TEXT}, {_HEAD_TEXT})"


#: The text of the revision ``r`` ITSELF, read by its own address ``<entry>@<n>`` — the rival a conflict names, a text
#: a review weighs (BR-4.6b) — as the map :data:`SELECTED_TEXT` projects; ``conflict`` is ``''``: a text asked for by
#: its address is that text, not a choice among the entry's.
REVISION_BY_ADDRESS = (
    "{revision: r.fqn, title: r.title, content: r.content, content_hash: r.content_hash, format: r.format, "
    "tags: r.tags, tombstone: coalesce(r.tombstone, '') = 'true', conflict: ''}"
)

#: The reader's line sees the revision ``r`` — one of its anchors, judged by the one rule: a branch's edit is not read
#: from a line it has not reached, by its address or any other way. A scope that narrows nothing sees every one.
REVISION_SEEN_BY_ADDRESS = (
    "EXISTS { MATCH (r)-[a:ANCHORED_IN]->(b:Branch) "
    f"WHERE {visibility.ANCHOR_SEEN_BY_THE_READER} }}"
)

#: The HEAD's text of entry ``k`` read by its own address ``<entry>@head`` (BR-4.6b-2b) — the rival a conflict names
#: when it is the head — as :data:`REVISION_BY_ADDRESS` projects a revision's: ``revision`` is the address asked
#: (``$fqn``), ``conflict`` is ``''``. The head is never a tombstone (its deletion is ``deleted_at``).
HEAD_BY_ADDRESS = (
    "{revision: $fqn, title: k.title, content: k.content, content_hash: k.content_hash, format: k.format, "
    "tags: k.tags, tombstone: false, conflict: ''}"
)

#: The reader's line sees the head of ``k`` — one of the entry's own anchors, by the one rule, as
#: :data:`REVISION_SEEN_BY_ADDRESS` judges a revision: the head of an entry written on a branch is that branch's text.
HEAD_SEEN_BY_ADDRESS = (
    f"({project_knowledge()} OR EXISTS {{ MATCH (k)-[a:ANCHORED_IN]->(b:Branch) "
    f"WHERE {visibility.ANCHOR_SEEN_BY_THE_READER} }})"
)


#: The text a LISTING shows of ``k`` where it is not the head's own, as a map with the keys of :data:`SELECTED_TEXT`;
#: ``null`` where the head is the text — an entry without revisions, or a scope that narrows nothing — and where the
#: reader sees no text of the entry. A deletion on the reader's line is shown as the text it was made over (the
#: one its ``based_on`` names), still ``tombstone`` and carrying the deletion's address in ``revision``: a listing
#: that asks for the deleted finds such an entry by what it said, as it finds an entry whose head was deleted.
#: Read with :func:`chosen`, which falls back to the head: no property of the head is read for an entry without
#: revisions (the head's map would read its body). Needs ``ReadScope.params()``.
REVISED_TEXT = (
    f"CASE WHEN k.revision_seq IS NULL OR $scope_kind <> '{visibility.SCOPE_LINES}' OR {project_knowledge()} THEN null "
    f"ELSE COLLECT {{ WITH k, {SELECTED_TEXT} AS sel "
    "OPTIONAL MATCH (gone:KnowledgeRevision)-[:REVISION_OF]->(k) WHERE sel.tombstone AND gone.fqn = sel.revision "
    "WITH sel, head([x IN [k] + [(kin:KnowledgeRevision)-[:REVISION_OF]->(k) "
    "WHERE coalesce(kin.tombstone, '') <> 'true' | kin] "
    "WHERE gone IS NOT NULL AND coalesce(gone.based_on, '') CONTAINS ('\"' + x.content_hash + '\"') "
    "| {revision: sel.revision, title: x.title, content: x.content, content_hash: x.content_hash, format: x.format, "
    "tags: x.tags, tombstone: true, conflict: sel.conflict}]) AS over "
    "RETURN coalesce(over, sel) }[0] END"
)

_HEAD_VALUE = {"revision": "''", "tombstone": "false", "conflict": "''"}


def chosen(prop: str, text: str = "") -> str:
    """One property of the text a listing shows of ``k`` (:data:`REVISED_TEXT`), the head's where that is null.

    ``text`` names a ``REVISED_TEXT`` already bound by the statement (after its cut); omitted, the choice is spelled
    in place — for a filter or an order, where an entry without revisions pays one property read for it.
    """
    head = _HEAD_VALUE.get(prop, f"k.{prop}")
    return f"coalesce(({text or REVISED_TEXT}).{prop}, {head})"


def _revision_seen(k: str) -> str:
    """Some revision of the entry ``k`` stands on an anchor the reader sees. Only an entry that has revisions is
    asked."""
    return (
        f"({k}.revision_seq IS NOT NULL AND EXISTS {{ MATCH (t:KnowledgeRevision)-[:REVISION_OF]->({k}) "
        f"MATCH (t)-[a:ANCHORED_IN]->(b:Branch) WHERE {visibility.ANCHOR_SEEN_BY_THE_READER} }})"
    )


_REVISION_SEEN = _revision_seen("k")


#: The text chosen is not a deletion. Only an entry with a deletion on some line pays for the choice here: otherwise
#: no candidate is one, and a reader that sees the head or a revision always has a text chosen. ``null`` (nothing
#: chosen) reads as a deletion.
CHOICE_IS_LIVE = (
    "(k.revision_seq IS NULL "
    "OR NOT EXISTS { MATCH (d:KnowledgeRevision)-[:REVISION_OF]->(k) WHERE d.tombstone = 'true' } "
    f"OR NOT coalesce(({SELECTED_TEXT}).tombstone, true))"
)


def _some_text_seen(k: str) -> str:
    """The reader sees some text of the entry ``k``, judged per anchor by the scope's parameters alone — for an
    entry the reader did not select itself, where no ``scope.predicate`` of the reader's narrows it. A scope that
    narrows nothing sees every entry, anchored or not."""
    return (
        f"($scope_kind = '{visibility.SCOPE_UNFILTERED}' OR {project_knowledge(k)} "
        f"OR EXISTS {{ MATCH ({k})-[a:ANCHORED_IN]->(b:Branch) WHERE {visibility.ANCHOR_SEEN_BY_THE_READER} }} "
        f"OR {_revision_seen(k)})"
    )


def text_of(entry: str, name: str) -> str:
    """A ``CALL`` that binds ``name`` to the text the reader's line chooses of ANOTHER entry, bound as ``entry`` —
    one a reader's answer names beside the entry it asked for (a declared supersession, a deletion's successor).

    No row when the reader sees no text of that entry, or the text it gets is its line's deletion: an entry the
    reader's line does not see, or deleted, is not named to it. Needs ``ReadScope.params()``, as
    :data:`SELECTED_TEXT` does.

    The choice is spelled over ``entry`` itself, not re-bound as ``k``: inside a subquery expression Neo4j refuses
    a name the enclosing query still uses. For the same reason the enclosing query must not have bound, where this
    is spliced, a name the choice binds — ``t``, ``a``, ``b``, ``c``, ``place``, ``best``, ``ranked``, … .
    """
    return (
        f"CALL ({entry}) {{ WITH {entry} WHERE {_some_text_seen(entry)} "
        f"WITH {entry}, {_selected_text(entry)} AS seen_text WHERE seen_text IS NOT NULL "
        f"AND NOT seen_text.tombstone RETURN seen_text AS {name} }} "
    )


#: A machine draft's stamp (``provisional_until``) is its head's: a review from another line is that line's revision
#: without it (BR-4.3c-2b-2). In ``WHERE``, beside the reader's other filters, a stamped entry stays a candidate only
#: if it has revisions; :data:`CHOSEN_TEXT_IS_NO_DRAFT` decides once the text is chosen.
DRAFT_HEAD_HAS_A_REVISION = "(k.provisional_until IS NULL OR k.revision_seq IS NOT NULL)"

#: After ``WITH k, {SELECTED_TEXT} AS text``: the draft's stamp hides the entry only where the head is the text.
CHOSEN_TEXT_IS_NO_DRAFT = "(k.provisional_until IS NULL OR text.revision <> '')"

#: The address of the chosen text, as citations name it: the entry's for the head, the revision's own otherwise.
CHOSEN_ADDRESS = "CASE text.revision WHEN '' THEN k.fqn ELSE text.revision END"


def cited_by_the_chosen_text(edge: str) -> str:
    """The chosen text is one of the texts a ``TOUCHED`` edge names (BR-D4): an edge without ``texts``, written
    before the marks, is the head's. Read after the choice."""
    return f"{CHOSEN_ADDRESS} IN coalesce({edge}.texts, [k.fqn])"


def text_seen(scope: visibility.ReadScope, *, deleted_too: bool = False) -> str:
    """The reader's condition on entry ``k``: it sees the entry's own text or a revision of it, and the text it gets
    is not a deletion on its line — unless ``deleted_too``: a reader asking for the deleted then judges
    :data:`CHOICE_IS_LIVE` itself, beside the head's ``deleted_at``.

    ``'true'`` for a scope that does not narrow — the head is then the text, and the head is never a tombstone. The
    caller splices it where it splices ``scope.predicate``.
    """
    if not scope.filtered:
        return "true"
    seen = f"({project_knowledge()} OR {scope.predicate} OR {_REVISION_SEEN})"
    return seen if deleted_too else f"{seen} AND {CHOICE_IS_LIVE}"
