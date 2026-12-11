"""The Cypher the knowledge domain reads and writes entries with, as module constants.

Who may see a draft, which fields an entry carries back, how delivery finds the entries of an
entity or a file, and the soft-delete and archive stamps — each spelled once, here, and read by
the functions of `graph_service.domain.knowledge`. Gates derive their populations from these
constants through `tests/knowledge_modules.py`, so a query added here is judged without a list.
"""

from __future__ import annotations

from ai_council_shared.blind_reading import BLIND_READING_PARAM

from graph_service.domain.drafts import delivery_visibility_filter, draft_visibility_filter
from graph_service.domain.held import HELD_COLUMNS
from graph_service.domain.knowledge.revision_select import (
    CHOSEN_TEXT_IS_NO_DRAFT,
    DRAFT_HEAD_HAS_A_REVISION,
    HEAD_BY_ADDRESS,
    HEAD_SEEN_BY_ADDRESS,
    LINE_TEXTS,
    REVISION_BY_ADDRESS,
    REVISION_SEEN_BY_ADDRESS,
    SELECTED_TEXT,
    TEXT_BY_ADDRESS,
    cited_by_the_chosen_text,
    text_of,
)
from graph_service.domain.pattern_bindings import PATTERN_BINDINGS
from graph_service.domain.provisional import PROMOTED_AT, PROMOTED_FROM_HASH
from graph_service.domain.supersessions import DECLARED_SOURCE
from graph_service.domain.visibility import ReadScope

# Draft visibility filter: show non-drafts to everyone, drafts only to owner.
# When $uid is empty string, only non-drafts are returned (backward-compatible).
# Built by `drafts.draft_visibility_filter` rather than written out here: the
# same rule has to hold for conventions and for the canonical export, and the
# export is where a second copy of it went missing entirely (AF-123).
_DRAFT_FILTER = draft_visibility_filter("k")
_DELIVERY_FILTER = delivery_visibility_filter("k")
#: The delivery filter of a read that chooses the entry's text: a machine draft stays a candidate when it has
#: revisions, and the chosen text decides (`revision_select.CHOSEN_TEXT_IS_NO_DRAFT`).
_DELIVERY_FILTER_BY_TEXT = delivery_visibility_filter("k", draft_stamp=DRAFT_HEAD_HAS_A_REVISION)

#: The delivered supersession notice, as every knowledge read must carry it (AF-134, AF-241).
#:
#: ONE fragment spliced into six queries rather than six copies, for the reason this module
#: has already paid for twice: a projection and its row-mapping are separate lists, and a
#: column present in five of six queries produces an entry that silently claims to have no
#: notice on whichever path was forgotten.
#:
#: Only a DECLARED edge is delivered (`supersessions`): an author stated that one entry replaces
#: another, and that holds whatever later happens to either body — a typo, a re-anchor or an
#: appended correction to the retired entry must not drop the notice that it was retired, so no
#: body-hash test applies. The judged contradictions this fragment also carried were removed with
#: the contradiction judge (KC-2.21); start-up clears their edges, and the source test keeps a
#: stray one from reading as an author's statement. A declaration always names its stale end
#: (`supersessions.declare_supersession`), so every row carries a direction; the undirected
#: shape and its delivery count belonged to the judge and went with it.
#:
#: A BLIND reader (`$blind_reading`, ADR-195, R-KR-20) is shown none of it: the reviewer of the
#: known-answer run, whose set is built from these very links. The repository passes the
#: posture to every query (`repository.with_reading_posture`), so a read that splices this
#: fragment cannot forget it — a path that ran it without the parameter would fail, not leak.
#:
#: The other entry is named by the text the reader's line sees of it, and not named at all where that line does not
#: see it or deleted it (BR-4.4b-2): the edge carries no line, a declaration is made from a line both heads stand on,
#: and each reader shows it by the visibility of both entries. Needs ``ReadScope.params()``.
KNOWLEDGE_CONTRADICTIONS_PROJECTION = (
    # The edge is ``said``, not ``c``: the choice of the other entry's text binds ``c`` (see ``text_of``).
    "COLLECT { MATCH (k)-[said:CONTRADICTS]-(o:KnowledgeEntry) "
    f" WHERE NOT ${BLIND_READING_PARAM} AND said.source = '{DECLARED_SOURCE}' "
    "   AND o.deleted_at IS NULL "
    f"{text_of('o', 'other')}"
    " RETURN {fqn: o.fqn, title: other.title, reason: said.reason, source: said.source, "
    "    since: said.since, "
    "    direction: CASE WHEN said.stale_fqn IS NULL OR said.stale_fqn = '' THEN '' "
    "                    WHEN said.stale_fqn = k.fqn THEN 'this_is_stale' "
    "                    ELSE 'sibling_is_stale' END, "
    "    stale_reason: coalesce(said.stale_reason, '')} } AS contradictions"
)

#: Whether this entry was ASSEMBLED out of other entries, spliced into every query that
#: reads one (AF-232).
#:
#: One constant rather than five copies, for the reason `KNOWLEDGE_CONTRADICTIONS_PROJECTION`
#: is one: five hand-maintained RETURN lists is five chances to add a property that is
#: written and never read. `promoted_at` is the cautionary tale — written since AM-6.2,
#: returned by no query, rendered nowhere.
KNOWLEDGE_ASSEMBLY_PROJECTION = (
    "k.assembled_at AS assembled_at, "
    "coalesce(k.assembled_from_count, '') AS assembled_from_count"
)

# Draft fields for RETURN clauses
_DRAFT_RETURN = "k.is_draft AS is_draft, k.draft_owner_id AS draft_owner_id, "

#: What a read of one entry by its address returns beside a text: everything that is the ENTRY's rather than one
#: text's (BR-D4) — its links to code, branches, lifecycle, review and promotion stamps. A text's columns (title, body,
#: format, tags, hash, citation) and its deletion are each read's own: :data:`ENTRY_HEAD_CYPHER` reads the head's,
#: :data:`GET_KNOWLEDGE_CYPHER` the text the reader's line sees.
_ENTRY_COLUMNS = (
    "k.fqn AS fqn, k.type AS type, "
    "k.affected_patterns AS affected_patterns, "
    "k.created_at AS created_at, k.updated_at AS updated_at, "
    # Three columns `_entry_from_row` has always read and this query never returned, so they
    # were silently empty on every `get_knowledge`: an entry read here appeared to be on NO
    # branch, whatever the graph held. `branches` is the field the convention records as
    # having died three separate times across four services; this was a fourth death, in the
    # one query that fetches a single entry by name.
    #
    # Found by deriving the expectation from the SHAPER rather than from a column list —
    # every key it pulls out of a row must be produced by the query feeding it. A list here
    # would have been written by whoever forgot one.
    "k.applies_when AS applies_when, "
    # How many entities this entry currently reaches. The FOURTH column `_entry_from_row`
    # has read from a query that never returned it — after `branches`, `branch_keys` and
    # `applies_when` above, and the `provenance_*` group below. `integer()` defaults to 0,
    # so a single read did not fail: it ANSWERED, and the answer was "bound to nothing".
    #
    # Measured 2026-09-10 on the live install: ten of ten well-linked entries read 0 through
    # `GET /knowledge/{fqn}` — including one with 1 294 live edges — while the write path
    # returned the true count for the same entries. Found by a peer session, which nearly
    # recorded one of its own entries as unanchored on the strength of it; the knowledge base
    # recommends this very field as the right instrument for judging whether an anchor is
    # alive, so a structural zero here tells every such audit that everything is dead.
    #
    # `COUNT {}` rather than a collected list: an entry here can hold thousands of edges and
    # only the number is wanted. Edges and distinct entities are one population by
    # construction — `LINK_DOCUMENTS_CYPHER` MERGEs one edge per entity and appends to
    # `r.patterns` — so this agrees with the `count(DISTINCT n)` the write path reports.
    "COUNT { (k)-[:DOCUMENTS]->() } AS linked_count, "
    "[(k)-[:ANCHORED_IN]->(ab:Branch) | ab.name] AS branches, "
    "[(k)-[:ANCHORED_IN]->(ab:Branch) | ab.repo_id + '\t' + ab.name] AS branch_keys, "
    # Anchors on a branch that is neither the base graph's branch nor the repository
    # default — the same rule the LIST query applies, spelled the same way. It is what
    # separates an orphan from a branch's knowledge: such an entry can hold zero DOCUMENTS
    # edges and still describe something real, so a reader given the count above WITHOUT
    # this one is equipped to draw exactly the wrong conclusion from a zero.
    "COUNT { (k)-[:ANCHORED_IN]->(ab:Branch) "
    "WHERE coalesce(ab.is_base, 'false') <> 'true' "
    "AND coalesce(ab.is_default, 'false') <> 'true' } AS off_base_anchors, "
    "k.archived_at AS archived_at, "
    "k.archived_by AS archived_by, k.archive_reason AS archive_reason, "
    "k.author_ids AS author_ids, "
    "k.validation_state AS validation_state, "
    # AM-10.1 + AM-6.1. MEASURED MISSING 2026-08-15 while giving the provisional layer a
    # reader: `_entry_from_row` calls `read_provenance` unconditionally, so every entry read
    # through THIS query reported `source="unknown", recorded=false` — a claim about the
    # entry, produced by a query that never asked. The same hop AM-10.1 and AM-11.4 were
    # each caught by, in the single-entry path neither of them touched.
    #
    # It is the review flow that makes it matter: a reviewer lists drafts, opens one, and
    # decides whether to promote it. Without these the opened draft names neither where it
    # came from nor which merge request to go read.
    # The citation (`provenance_source`, `_files`, `_basis`) is the text's (BR-4.3c-2b-3): each read takes it from the
    # text it hands over, beside the text's columns.
    "k.provisional_until AS provisional_until, "
    # HK-D25: why the entry is held, when it was, the lines it offers and its author's lines — absent on every entry
    # that is not (`held.py`).
    f"{HELD_COLUMNS}"
    "k.provenance_work_ref AS provenance_work_ref, "
    "k.is_draft AS is_draft, k.draft_owner_id AS draft_owner_id, "
    # AF-36. The promotion stamp, on the ONE read that fetches a single entry whole.
    # `promoted_at` has been written since AM-6.2 and returned by no query — the comment on
    # `_PROMOTION_PROPERTIES` calls it this file's cautionary tale — so an entry that had been
    # reviewed out of the provisional layer read exactly like one that never was. Both halves
    # travel: the instant answers "was this promoted", the hash answers "out of WHICH text",
    # and `draft_history` below is what makes the second answerable rather than decorative.
    f"k.{PROMOTED_AT} AS {PROMOTED_AT}, "
    f"k.{PROMOTED_FROM_HASH} AS {PROMOTED_FROM_HASH}, "
    # The linker's per-pattern decision, so a reader can be told WHICH anchor is dead and
    # why. Read together with the live edge counts below: this says what was decided, the
    # edges say what is bound, and their disagreement is itself a diagnosis (SEVERED).
    f"k.{PATTERN_BINDINGS} AS {PATTERN_BINDINGS}, "
    f"{KNOWLEDGE_ASSEMBLY_PROJECTION}, "
    f"{KNOWLEDGE_CONTRADICTIONS_PROJECTION}"
)


#: The head's columns, as a read by address names them. AF-82: ``content_hash`` is the value a writer sends back to
#: prove it read THIS body.
_HEAD_TEXT_COLUMNS = (
    "k.title AS title, k.content AS content, k.format AS format, k.tags AS tags, k.content_hash AS content_hash, "
    "k.provenance_source AS provenance_source, k.provenance_files AS provenance_files, "
    "k.provenance_basis AS provenance_basis, k.deleted_at AS deleted_at, k.merged_into AS merged_into"
)

#: One entry by its address, with its HEAD's text — the row a write by an existing entry is composed onto:
#: ``line_edits.edit_basis`` puts the text the writer's line sees in place of the head's (BR-4.3). A reader asks
#: :data:`GET_KNOWLEDGE_CYPHER`.
ENTRY_HEAD_CYPHER = (
    "MATCH (k:KnowledgeEntry {fqn: $fqn, project_id: $pid}) "
    f"WHERE {_DRAFT_FILTER} "
    f"RETURN {_ENTRY_COLUMNS}, {_HEAD_TEXT_COLUMNS}"
)

#: The parameters :data:`ENTRY_HEAD_CYPHER` is sent with: the head's row names a supersession's other entry by ITS
#: head too — the writer's line chooses the text being edited (``line_edits``), not the neighbours of the row.
ENTRY_HEAD_PARAMS = ReadScope(unfiltered_reason="a writer's row is the head's").params()

#: What a read by address returns of entry ``k``, its text ``text`` and the text's node ``node``: the entry's columns,
#: the text's, and the citation of the text — the head's for a deletion. One tail for :data:`GET_KNOWLEDGE_CYPHER` and
#: :data:`GET_REVISION_CYPHER`.
_BY_ADDRESS_TAIL = (
    "WITH k, text, node, CASE WHEN text.tombstone THEN k ELSE node END AS cited "
    f"RETURN {_ENTRY_COLUMNS}, "
    "text.title AS title, text.content AS content, text.format AS format, text.tags AS tags, "
    "text.content_hash AS content_hash, text.revision AS revision, text.tombstone AS tombstone, "
    "text.conflict AS revision_conflict, "
    "cited.provenance_source AS provenance_source, cited.provenance_files AS provenance_files, "
    "cited.provenance_basis AS provenance_basis, "
    "CASE WHEN text.tombstone THEN node.created_at ELSE k.deleted_at END AS deleted_at, "
    "CASE WHEN text.tombstone THEN node.merged_into ELSE k.merged_into END AS merged_into"
)

#: One entry by its address, with the text the reader's line sees (BR-4.4b; ``revision_select``), the scope's
#: ``params()`` sent with it. A read by address is not a read by visibility: a line that sees no text of the entry
#: gets the head, as every reader did before revisions (``revision_select.TEXT_BY_ADDRESS``).
#:
#: ``revision`` names the text handed over (``''`` for the head). A deletion on the reader's line (``tombstone``)
#: reads as the entry deleted when the line deleted it, with the line's own successor; its text is the text the
#: deletion was made over, which ``reads.get_knowledge`` puts in place — the tombstone carries none. The citation of
#: a deletion's text is the head's: nothing records which text's citation the deletion inherited.
GET_KNOWLEDGE_CYPHER = (
    "MATCH (k:KnowledgeEntry {fqn: $fqn, project_id: $pid}) "
    f"WHERE {_DRAFT_FILTER} "
    f"WITH k, {TEXT_BY_ADDRESS} AS text "
    # The chosen text's node is ``node``, not ``t``: ``SELECTED_TEXT`` binds ``t`` inside the supersession beside it
    # (``KNOWLEDGE_CONTRADICTIONS_PROJECTION``), and Neo4j refuses a name a nested subquery shadows.
    "WITH k, text, CASE text.revision WHEN '' THEN k "
    "ELSE head([(r:KnowledgeRevision)-[:REVISION_OF]->(k) WHERE r.fqn = text.revision | r]) END AS node "
    f"{_BY_ADDRESS_TAIL}"
)

#: One revision by ITS OWN address ``<entry>@<n>`` (BR-4.6b): the rival a conflict names, a text a review weighs. The
#: row is its entry's, with the revision's text; only a reader whose line sees one of the revision's anchors gets it
#: (``revision_select.REVISION_SEEN_BY_ADDRESS``) — unlike the entry's own address, a revision is one branch's text,
#: and that branch's edit stays on it until merged. A deletion reads as :data:`GET_KNOWLEDGE_CYPHER`'s does.
GET_REVISION_CYPHER = (
    "// knowledge:get-revision\n"
    "MATCH (r:KnowledgeRevision {fqn: $fqn, project_id: $pid})-[:REVISION_OF]->(k:KnowledgeEntry) "
    f"WHERE {_DRAFT_FILTER} AND {REVISION_SEEN_BY_ADDRESS} "
    f"WITH k, {REVISION_BY_ADDRESS} AS text, r AS node "
    f"{_BY_ADDRESS_TAIL}"
)

#: The HEAD's text of an entry by its own address ``<entry>@head`` (BR-4.6b-2b), ``$entry`` the entry's address and
#: ``$fqn`` the one asked: the text on the entry's node whichever text the line reads — the rival a conflict names when
#: it is the head, which the entry's own address cannot read (it gives the winner). Only a reader whose line sees one
#: of the entry's anchors gets it (``revision_select.HEAD_SEEN_BY_ADDRESS``), as :data:`GET_REVISION_CYPHER` reads a
#: revision; a deletion of the entry reads as :data:`GET_KNOWLEDGE_CYPHER`'s does.
GET_HEAD_TEXT_CYPHER = (
    "// knowledge:get-head-text\n"
    "MATCH (k:KnowledgeEntry {fqn: $entry, project_id: $pid}) "
    f"WHERE {_DRAFT_FILTER} AND {HEAD_SEEN_BY_ADDRESS} "
    f"WITH k, {HEAD_BY_ADDRESS} AS text, k AS node "
    f"{_BY_ADDRESS_TAIL}"
)

#: Every text of an entry with revisions that the reader's line sees, ranked as the read by address chooses — what the
#: Knowledge page lists beside the entry (``revision_select.LINE_TEXTS``, BR-4.7b), ``$entry`` the entry's address
#: whichever of its texts was asked for. No row for an entry without revisions: there is nothing to choose among.
LINE_TEXTS_CYPHER = (
    "// knowledge:line-texts\n"
    "MATCH (k:KnowledgeEntry {fqn: $entry, project_id: $pid}) WHERE k.revision_seq IS NOT NULL "
    f"WITH k, {LINE_TEXTS} AS texts "
    "RETURN texts"
)

#: Whether the project holds a revision by this address at all — asked only when :data:`GET_REVISION_CYPHER` found
#: none, so a refusal can say "not on your line" rather than "no such text".
REVISION_EXISTS_CYPHER = (
    "// knowledge:revision-exists\n"
    "MATCH (r:KnowledgeRevision {fqn: $fqn, project_id: $pid}) RETURN count(r) > 0 AS known"
)

#: Whether the project holds the entry whose head text was asked for — :data:`REVISION_EXISTS_CYPHER`'s twin for
#: :data:`GET_HEAD_TEXT_CYPHER`.
HEAD_EXISTS_CYPHER = (
    "// knowledge:head-exists\n"
    "MATCH (k:KnowledgeEntry {fqn: $entry, project_id: $pid}) RETURN count(k) > 0 AS known"
)

#: How many edges each pattern currently explains. Aggregated in the database, so the answer
#: is one row per DISTINCT pattern however many thousand edges an entry has.
BOUND_PATTERN_COUNTS_CYPHER = (
    "MATCH (k:KnowledgeEntry {fqn: $fqn})-[r:DOCUMENTS]->() "
    "UNWIND coalesce(r.patterns, []) AS pattern "
    "RETURN pattern, count(*) AS bound"
)

#: Body size past which hook delivery cannot send an entry WHOLE — the line between the
#: renderer's first tier (the body) and its second (priced as a verbatim quote of the opening;
#: printed since KC-1.1, 2026-10-01, as the entry's title and a pointer).
#:
#: **What it no longer does is decide order.** Read today by `_delivery_crossing_result`,
#: which tells an author when a write moves their entry across it, and by nothing that ranks.
#:
#: The same number as `HOOK_DELIVERY_BUDGET_CHARS` in the two hook formatters, repeated here
#: because those are standalone scripts that take no package imports by design; the drift is
#: caught by `tests/unit/test_hooks/test_delivery_fits_the_channel.py`.
#:
#: From 2026-08-23 to 2026-09-08 it also sank heavy entries to the end of the delivery.
#: Selection ran on recency and the byte budget ran afterwards, in the renderer, and the two
#: never spoke: the query handed over the five newest entries and the budget admitted whichever
#: of THOSE fitted. Measured 2026-08-23 on 18 files carrying knowledge — 43 % of the selected
#: entries were admitted, one entry on 11 files and none on 3 — while an entry that would have
#: fitted, ranked sixth by recency, was never a candidate at all. Then an entry that did not fit
#: arrived as a bare NAME, so a heavy one at the top spent a slot on nothing. The middle tier
#: removed that cost and with it the reason to sink the entry; why the clause went is written
#: at `DELIVERY_ORDER`. That it stays gone is held twice: the Cypher by the unit gate above,
#: the delivered order against a real Neo4j by `tests/integration/test_delivery_says_why_neo4j.py`.
DELIVERY_BODY_BUDGET = 8_000

#: How many candidates the store hands over — a POPULATION bound, no longer a selection.
#:
#: Was 5, then 10, and at both values the number was itself a ranking decision made by
#: recency. Measured on the live base 2026-09-08 across the 6 370 entities carrying
#: knowledge: 195 (3.1 %) have more than ten candidates and the cap decided who was named
#: on every one of them, discarding 1 736 entries that nothing recorded; 17 have more than
#: thirty; **three** have more than sixty. Widest 126, p99 18.
#:
#: At 60 the cap stops choosing on all but three entities, and what remains for the ranker
#: is which TIER an entry gets — a question it answers for 3 019 entities (47 %), fifteen
#: times the population the cap was deciding. Naming an entry costs ~140 characters and
#: `_omissions_that_fit` drops names FIRST when the channel runs short, so the reader
#: cannot lose context to a wider cap.
#:
#: **What it does cost, stated rather than reassured about.** Every candidate's body
#: crosses the wire whether or not the renderer will print it. Over the 223 hot entities:
#: 222 KB per delivery at ten candidates, 290 KB at sixty (+31 %), worst case 886 KB. That
#: is a localhost hop, and it is the honest ceiling on this shape — a store that shipped
#: bodies only for the entries a tier could use would need the tier decision, which lives
#: in the renderer with the budget. Splitting it across two components to save wire is a
#: separate change with its own measurement, not a detail of this one.
DELIVERY_CANDIDATES = 60

#: Which candidates, and in what order — the answer is now "all of them, unordered here".
#:
#: `ORDER BY size(content) > 8000, k.updated_at DESC` used to rank the delivery in Cypher.
#: Both terms are gone and for different reasons:
#:
#: * `updated_at` moves on ANY write, so "somebody re-verified this" and "a bot appended a
#:   line" were one number. It put the most-rewritten entries first: over ten days the
#:   channel carried 100.9 MB and **70 % of it was four curatorial changelogs**. Ranking
#:   moved to `ai_council_shared.knowledge_ranking`, which both this path and the brief
#:   now share, and where recency survives as a TIEBREAK — the one place a rewrite
#:   cannot buy rank.
#: * `size(...) > 8000` sank heavy bodies because a body that could not fit was once
#:   deliverable only whole or as a bare name. Since the renderer gained a middle tier
#:   (2026-09-08) such an entry has a priced place of its own — a verbatim quote and a
#:   pointer, ~420 characters on top of its name line — so sorting it down hid a relevant
#:   entry to avoid a cost nobody was charged. Since KC-1.1 (2026-10-01) that place prints
#:   the title and the pointer at the quote's price, which reopens the trade this bullet
#:   closed: the price now buys a title, and the room is weighed in KC-1.1's own measurement
#:   after the rollout (`knowledge/note/cf88a837caeb4689ad3bd90f1f27597f`), not re-decided here.
#:
#: The clause is kept as ONE fragment, as before, so the two context queries cannot drift
#: into bounding their deliveries differently. `updated_at DESC` remains only as the rule
#: for WHICH sixty when an entity has more — on the three entities where that happens, and
#: stated because it is the residual blind spot: on those three the population handed to
#: the ranker is still chosen by the field this change exists to stop ranking by.
DELIVERY_ORDER = f"ORDER BY k.updated_at DESC LIMIT {DELIVERY_CANDIDATES}"

#: Where a delivery read stops filtering and cuts to its own limit; each entry's text is chosen after it (ADR-233
#: BR-D6, the order ``revision_select`` prescribes and measures). The reader's predicate is spliced before it
#: (``reads._with_branch_scope``), so it stands once in each delivery read, after its ``WHERE``.
DELIVERY_CUT = " WITH DISTINCT k"

#: The text a delivery hands over — the one the reader's line sees (``text``, `revision_select.SELECTED_TEXT`) — and
#: its hash, the version every delivery names (KC-0.1, `delivery_key`); and the address of another line's text it
#: conflicts with, '' for none (ADR-233 BR-D5, BR-4.6c): the reader is told beside the entry, not only on a read by
#: address.
_CHOSEN_TEXT_COLUMNS = (
    "text.title AS title, text.content AS content, text.format AS format, text.content_hash AS content_hash, "
    "coalesce(text.conflict, '') AS revision_conflict"
)


#: How many entries were eligible, before the delivery's limit chose among them.
#:
#: A weighting rule learns from choices, and a choice whose alternatives were never written
#: down is not a choice on the record — it is just an outcome. Measured on this base
#: 2026-08-23: 7 933 entities carry knowledge, on **769** of them the limit actually selects,
#: and it discards **3 874** eligible entries with worst case 61 candidates for 5 slots.
#: Nothing anywhere recorded that this happened.
#:
#: The delivery's filter on the head — ``delivery_visibility_filter`` takes the alias, so the
#: count cannot drift from the selection the way an inlined copy would. What it does not count:
#: the reader's line (it never did), and a machine draft a branch's review turned into that
#: branch's revision (the delivery admits it by the chosen text, BR-4.4a). A ``COUNT`` subquery,
#: read once per delivered row in the ``RETURN``.
#:
#: The same number on every row of one delivery. It describes the delivery, not the entry,
#: and repeating it is the price of not reshaping three call paths to carry one integer.
#:
#: Counted over ``$fqns`` — every delivery asks about a SET of entities: the file a path names,
#: its modules and what they define (`file_scope`, ADR-186), or an entity read by its own FQN,
#: which is a set of one. Until ADR-186 the single-entity reads carried a second copy of this
#: projection counting the one matched node.
#:
#: DISTINCT entries, not paths: a ``COUNT`` subquery counts every (entry, entity) match, and an
#: entry documenting a file's class AND its methods matched once per entity — measured 2026-09-30
#: on the stand's keycloak `GzipResourceEncodingProvider.java`, 10 counted for 2 entries.
KNOWLEDGE_CANDIDATES_PROJECTION = (
    "COUNT { MATCH (kk:KnowledgeEntry {project_id: $pid})-[:DOCUMENTS]->(nn:Entity) "
    f"WHERE nn.fqn IN $fqns AND {delivery_visibility_filter('kk')} RETURN DISTINCT kk }} "
    "AS candidates"
)

#: Why THIS entry reached THIS file — the anchor on the edge that matched.
#:
#: Measured 2026-08-23 across three sessions working the same problem: delivery never failed.
#: The answer reached 0d's context at 22% of their path and mine at 57%, twice each, and
#: neither of us recognised it. What both arrivals lacked was not accuracy — it was a sentence
#: saying what the content had to do with the work in front of us. A correct paragraph sitting
#: next to your file, not addressed to it, is read as background and skipped.
#:
#: The edge already knows: ``r.patterns`` records the author anchor that matched, written by
#: every linker (20 673 of 28 515 live edges carry one). It was computed at bind time and
#: dropped at read time — one hop from where delivery renders it.
#:
#: A pattern comprehension rather than an aggregation: it keeps the row shape per ``k``, so the
#: delivery's cut to its limit (`DELIVERY_CUT`) stays one row per entry.
#:
#: Over ``$fqns``, the set the delivery asked about — see `KNOWLEDGE_CANDIDATES_PROJECTION`.
KNOWLEDGE_MATCHED_BY_PROJECTION = (
    "[(k)-[dr:DOCUMENTS]->(dn:Entity) WHERE dn.fqn IN $fqns | dr.patterns] AS matched_by"
)

#: The columns `ai_council_shared.knowledge_ranking` reads and the wire payload does not
#: carry. One fragment across both context queries, for the reason `DELIVERY_ORDER` is one:
#: a signal projected by one delivery and not the other is a term that scores half the
#: deliveries and nothing on the rest, and the ranked list comes back looking fine either
#: way. `tests/unit/test_graph_service/test_delivery_ranks_its_candidates_instead_of_taking_the_ten_newest.py`
#: derives the expected set from the ranker's own AST, so adding a term there fails the
#: build until it is projected here.
#:
#: `anchor_breadth` is the entry's `:DOCUMENTS` out-degree — how much of the project it
#: claims to be about. It is deliberately the whole project's count and not the count
#: within this delivery: an entry anchored to 300 entities is making a project-wide claim
#: wherever it happens to be read.
KNOWLEDGE_RANKING_SIGNALS_PROJECTION = (
    "k.created_at AS created_at, k.updated_at AS updated_at, "
    "COUNT { (k)-[:DOCUMENTS]->(:Entity) } AS anchor_breadth"
)

#: An entity read asks about the target AND what holds it (`file_scope.EntityScope`, ADR-186 amendment
#: 2026-10-27): its file and that file's modules. An entry that documents none of `$own` is about the
#: holder only, and the reader asked about the target — so such entries come after the target's own,
#: ahead of every other ordering term, and the capped candidate read never trades the target's entry for
#: one about its file. On a large module the file's entries outnumber and, by breadth, outscore a class's.
# `owned`, not `o`: this module binds `o` to another :KnowledgeEntry elsewhere, and the governed-label
# gate resolves aliases per module — a shared short name made :Entity read as a guarded label.
KNOWLEDGE_HOLDER_ONLY_PROJECTION = (
    "NOT EXISTS { MATCH (k)-[:DOCUMENTS]->(owned:Entity) WHERE owned.fqn IN $own } AS holder_only"
)

#: `DELIVERY_ORDER` with the target's own entries first — derived from it, so the two cannot drift.
ENTITY_DELIVERY_ORDER = DELIVERY_ORDER.replace("ORDER BY ", "ORDER BY holder_only, ", 1)

# Context delivery: only active, non-deleted entries.
#
# `$fqns` is what the entity speaks for (`file_scope.entity_speaks_for`): the entity itself, for a
# file its modules and everything they define (ADR-186), and for code inside a file what holds it.
# DISTINCT because one entry can document several of them.
KNOWLEDGE_FOR_ENTITY_CYPHER = (
    "MATCH (k:KnowledgeEntry {project_id: $pid})-[:DOCUMENTS]->"
    "(n:Entity {project_id: $pid}) "
    f"WHERE n.fqn IN $fqns AND {_DELIVERY_FILTER_BY_TEXT}"
    f"{DELIVERY_CUT}, {KNOWLEDGE_HOLDER_ONLY_PROJECTION} {ENTITY_DELIVERY_ORDER} "
    f"WITH k, holder_only, {SELECTED_TEXT} AS text WHERE {CHOSEN_TEXT_IS_NO_DRAFT} "
    f"RETURN k.fqn AS fqn, k.type AS type, {_CHOSEN_TEXT_COLUMNS}, "
    "[(k)-[:ANCHORED_IN]->(ab:Branch) | ab.name] AS branches, "
    "k.author_ids AS author_ids, "
    # Always False here: this query reaches entries only through :DOCUMENTS, so every row
    # is anchored by an author. Projected rather than left absent so the ranker reads the
    # same key on both delivery paths instead of falling back to a default on one of them.
    "false AS touched_only, "
    f"{KNOWLEDGE_RANKING_SIGNALS_PROJECTION}, "
    f"{KNOWLEDGE_MATCHED_BY_PROJECTION}, "
    f"{KNOWLEDGE_CANDIDATES_PROJECTION}, "
    f"{KNOWLEDGE_ASSEMBLY_PROJECTION}, "
    f"{KNOWLEDGE_CONTRADICTIONS_PROJECTION}, "
    "holder_only"
)

# Context delivery for the BRIEFING (rag-service `brief_me_on`). Same entity,
# different question: the brief takes a broad set and shows more of it, so it
# reads 50 rows where context delivery reads 60 and renders three tiers out of
# them. It also renders `created_at` beside each entry, which the context query
# has no reason to return.
#
# The brief used to RANK for itself, in rag-service, with a scoring function of
# its own. It no longer does (2026-09-08): the ranking signals — anchor breadth and
# the kind of anchor — exist only on the graph node, so a ranker at the far end of
# the RPC scored them as constants and came back looking ordered. Rank where the signals are, and let the reader
# choose how many. rag-service now slices what this returns.
#
# It lives here rather than in rag-service because that is where the visibility
# predicate and the draft filter live. The briefing used to run its own copy
# through the generic Query RPC and therefore saw neither: no branch scope, and
# another user's drafts in the brief (found 2026-08-02).
#
# Asked about the same set as `KNOWLEDGE_FOR_ENTITY_CYPHER` (ADR-186): a brief of a file reads
# what is written about its classes and methods too.
KNOWLEDGE_FOR_BRIEFING_CYPHER = (
    "MATCH (k:KnowledgeEntry {project_id: $pid})-[:DOCUMENTS]->"
    "(n:Entity {project_id: $pid}) "
    f"WHERE n.fqn IN $fqns AND {_DELIVERY_FILTER_BY_TEXT}"
    f"{DELIVERY_CUT}, {KNOWLEDGE_HOLDER_ONLY_PROJECTION} ORDER BY holder_only, k.created_at DESC LIMIT 50 "
    f"WITH k, holder_only, {SELECTED_TEXT} AS text WHERE {CHOSEN_TEXT_IS_NO_DRAFT} "
    # The text's hash is the version the brief hands over. The reader's hook keys what it was shown by it
    # (`delivery_key`, KC-0.1), so an entry read here is not sent again on the next file — and one edited since is.
    f"RETURN k.fqn AS fqn, k.type AS type, {_CHOSEN_TEXT_COLUMNS}, "
    "[(k)-[:ANCHORED_IN]->(ab:Branch) | ab.name] AS branches, "
    "k.author_ids AS author_ids, "
    # Always False here, for the same reason as in `KNOWLEDGE_FOR_ENTITY_CYPHER`: this
    # query reaches entries only through :DOCUMENTS, so every row is anchored by an author.
    "false AS touched_only, "
    f"{KNOWLEDGE_RANKING_SIGNALS_PROJECTION}, "
    f"{KNOWLEDGE_MATCHED_BY_PROJECTION}, "
    f"{KNOWLEDGE_CANDIDATES_PROJECTION}, "
    f"{KNOWLEDGE_ASSEMBLY_PROJECTION}, "
    f"{KNOWLEDGE_CONTRADICTIONS_PROJECTION}, "
    "holder_only"
)


# Same, for every entity a file path speaks for (its code entity and its
# :File node) — knowledge may be attached to either.
KNOWLEDGE_FOR_ENTITIES_CYPHER = (
    # :TOUCHED joins the automatically captured half to delivery — an entry now reaches whoever
    # opens a file the work ACTUALLY touched, not only one the author guessed a pattern for.
    # `touched_only` keeps the two claims apart at the surface that shows them: an entry the
    # author never anchored here is a weaker signal than one they did, and a reader who cannot
    # tell them apart has been handed the conflation this edge exists to avoid.
    "MATCH (k:KnowledgeEntry {project_id: $pid})-[:DOCUMENTS|TOUCHED]->"
    "(n:Entity {project_id: $pid}) "
    f"WHERE n.fqn IN $fqns AND {_DELIVERY_FILTER_BY_TEXT}"
    f"{DELIVERY_CUT} {DELIVERY_ORDER} "
    f"WITH k, {SELECTED_TEXT} AS text, "
    "NOT EXISTS { MATCH (k)-[:DOCUMENTS]->(d:Entity) WHERE d.fqn IN $fqns } AS touched_only "
    # A TOUCHED edge belongs to the texts it names (BR-D4): an entry reached only through files another of its
    # texts cites is not this reader's.
    f"WHERE {CHOSEN_TEXT_IS_NO_DRAFT} AND (NOT touched_only OR EXISTS {{ "
    "MATCH (k)-[cite:TOUCHED]->(cited:Entity) WHERE cited.fqn IN $fqns "
    f"AND {cited_by_the_chosen_text('cite')} }}) "
    # The text's hash is the version delivered. What the reader holds is keyed by it on both ends
    # (`delivery_key`, KC-0.1): without it every row keys over the empty version, and an entry
    # corrected since the reader saw it would be withheld as "already held".
    f"RETURN k.fqn AS fqn, k.type AS type, {_CHOSEN_TEXT_COLUMNS}, touched_only, "
    "[(k)-[:ANCHORED_IN]->(ab:Branch) | ab.name] AS branches, "
    "k.author_ids AS author_ids, "
    f"{KNOWLEDGE_RANKING_SIGNALS_PROJECTION}, "
    f"{KNOWLEDGE_MATCHED_BY_PROJECTION}, "
    f"{KNOWLEDGE_CANDIDATES_PROJECTION}, "
    f"{KNOWLEDGE_ASSEMBLY_PROJECTION}, "
    f"{KNOWLEDGE_CONTRADICTIONS_PROJECTION}"
)

#: Entries that REPLACE one speaking for the code, read by their address (R-KR-25): a replacement
#: inherits the replaced entry's anchors at read time (`claim_delivery.deliver`), so it is not reached
#: through :DOCUMENTS. The columns are the delivery queries' own, so the same shapers and renderers
#: read it; `$fqns` is still the code the reader opened — the projections that measure an entry
#: against it (matched_by, candidates, ranking) answer for the replacement as they would for any
#: entry not anchored there. Visibility, drafts and the reader's line are judged exactly as for
#: the entries found by their anchors.
INHERITED_KNOWLEDGE_CYPHER = (
    "MATCH (k:KnowledgeEntry {project_id: $pid}) "
    f"WHERE k.fqn IN $inherit AND {_DELIVERY_FILTER_BY_TEXT}"
    f"{DELIVERY_CUT} "
    f"WITH k, {SELECTED_TEXT} AS text WHERE {CHOSEN_TEXT_IS_NO_DRAFT} "
    f"RETURN k.fqn AS fqn, k.type AS type, {_CHOSEN_TEXT_COLUMNS}, false AS touched_only, "
    "[(k)-[:ANCHORED_IN]->(ab:Branch) | ab.name] AS branches, "
    "k.author_ids AS author_ids, "
    f"{KNOWLEDGE_RANKING_SIGNALS_PROJECTION}, "
    f"{KNOWLEDGE_MATCHED_BY_PROJECTION}, "
    f"{KNOWLEDGE_CANDIDATES_PROJECTION}, "
    f"{KNOWLEDGE_ASSEMBLY_PROJECTION}, "
    f"{KNOWLEDGE_CONTRADICTIONS_PROJECTION}"
)

# Soft-delete: set deleted_at timestamp
SOFT_DELETE_KNOWLEDGE_CYPHER = (
    "MATCH (k:KnowledgeEntry {fqn: $fqn, project_id: $pid}) "
    "WHERE k.deleted_at IS NULL "
    "SET k.deleted_at = $now "
    "RETURN k.fqn AS fqn, k.deleted_at AS deleted_at"
)

# Restore: remove deleted_at
RESTORE_KNOWLEDGE_CYPHER = (
    "MATCH (k:KnowledgeEntry {fqn: $fqn, project_id: $pid}) "
    "WHERE k.deleted_at IS NOT NULL "
    "REMOVE k.deleted_at "
    "RETURN k.fqn AS fqn, k.title AS title, k.type AS type, k.content AS content"
)

# Soft archive (AM-3.3): a stamp in the spirit of ADR-054's `validation_state` — it
# records HOW the entry was looked at, never what it says. Separate from
# `deleted_at` on purpose: both hide an entry from delivery, and if one field
# carried both causes they would be indistinguishable a week later. This project
# already paid for that lesson on conventions, where collapsing three reasons for
# inactivity let a policy re-sync revive what a human had deliberately removed.
ARCHIVE_KNOWLEDGE_CYPHER = (
    "MATCH (k:KnowledgeEntry {fqn: $fqn, project_id: $pid}) "
    "WITH k, k.archived_at AS was_archived "
    "SET k.archived_at = coalesce(was_archived, $now), "
    "    k.archived_by = CASE WHEN was_archived IS NULL "
    "                         THEN $uid ELSE k.archived_by END, "
    "    k.archive_reason = CASE WHEN was_archived IS NULL "
    "                           THEN $reason ELSE k.archive_reason END "
    "RETURN k.fqn AS fqn, k.archived_at AS archived_at, was_archived"
)

# Unarchive: remove the stamp, touch nothing else. Never clears `deleted_at` —
# unarchiving must not resurrect an entry somebody deleted.
UNARCHIVE_KNOWLEDGE_CYPHER = (
    "MATCH (k:KnowledgeEntry {fqn: $fqn, project_id: $pid}) "
    "WHERE k.archived_at IS NOT NULL "
    "REMOVE k.archived_at, k.archived_by, k.archive_reason "
    "RETURN k.fqn AS fqn, k.title AS title"
)

#: How an entry's previous `DOCUMENTS` edges leave: INSIDE the statement that writes the new ones
#: (ADR-193). One statement is one transaction, so a reader sees the entry's old links or its new
#: ones, never none, and a statement that fails leaves the old ones standing. Until 2026-10-01 the
#: delete was a statement of its own, sent before the patterns were even counted: the rebind that
#: follows every keycloak analysis relinks 1 956 entries in 54 s (graph-service log, "Linked
#: knowledge", 2026-09-30 21:54:57–21:55:51Z), and each of them was bound to nothing for the length
#: of its counts and its link — and until the next rebind when the link failed.
#:
#: ``$held`` names the patterns whose count could not be read this time. Their edges stay, trimmed
#: to the held patterns: an unreadable count is not "matched nothing" (`_count_normalised_matches`),
#: and removing its edges treated it as exactly that.
_RELEASE_PREVIOUS_LINKS = (
    "CALL (k) { MATCH (k)-[old:DOCUMENTS]->() "
    "WHERE none(p IN coalesce(old.patterns, []) WHERE p IN $held) DELETE old } "
    "CALL (k) { MATCH (k)-[kept:DOCUMENTS]->() "
    "SET kept.patterns = [p IN kept.patterns WHERE p IN $held] } "
)

#: An entry that links nothing new this time: its previous links go, but for what ``$held`` keeps.
RELEASE_DOCUMENTS_CYPHER = (
    "MATCH (k:KnowledgeEntry {fqn: $k_fqn}) " + _RELEASE_PREVIOUS_LINKS
    + "RETURN COUNT { (k)-[:DOCUMENTS]->() } AS linked"
)

COUNT_DOCUMENTS_EDGES_CYPHER = (
    "MATCH (k:KnowledgeEntry {fqn: $fqn, project_id: $pid})"
    "-[r:DOCUMENTS]->() "
    "RETURN count(r) AS linked"
)
