"""Every graph-service Cypher that reads an entry's text chooses it through one fragment (ADR-233 BR-D6; BR-4.2).

An entry has one head and, with ADR-233, revisions — one line's text of it each. Which text a reader gets is
decided in ONE place, ``graph_service.domain.knowledge.revision_select.SELECTED_TEXT`` (invariant 4 of program
BR). A statement that reads ``k.content``, ``k.content_hash`` or ``k.title`` of a ``:KnowledgeEntry`` without it
hands every reader the head, whatever line it stands on.

## The population, derived

Every named unit of graph-service's source — a module-level constant or function, a method of a class — whose
string literals read one of those three properties off an alias the same module binds to ``:KnowledgeEntry``, or
that splices the fragment (a converted reader projects ``text.title``, no property of the entry).
An assignment to the property (``SET k.content = …``) is a write, not a read, and is not counted. The unit is the
ROLE: a fragment spliced into one statement does not vouch for its neighbour (control below).

## Four states

- the unit splices ``SELECTED_TEXT`` — chosen;
- ``AWAITS_BR_4_3`` — a write road by an existing entry: it compares or copies the head, and BR-4.3 makes it
  compare with the text the writer's line sees and write a revision;
- ``AWAITS_BR_4_4`` — a reader BR-4.4 converts;
- ``EXEMPT`` — reads the head's own text on purpose, with the reason.

The two awaiting tables only shrink: a unit that already chooses and is still listed is a stale claim and fails.

## What it cannot see

- Cypher assembled from names it does not resolve: an alias bound in another module (a projection constant
  spliced elsewhere) counts only if its own module binds the alias too.
- A unit that splices the fragment and then projects ``k.content`` beside it — the splice is checked, not the
  projection.
- Cypher spelled over an alias passed in as a parameter (``f"{entry}.title"``): the fragment's own pieces in
  ``revision_select``, which are spelled that way so a reader can choose the text of a second entry (``text_of``).
- rag-service and mcp-server are outside the walk: they read no entry text except from graph-service's answers,
  because the boundary gate (``tests/unit/test_architecture/test_graph_boundary.py``) refuses Cypher naming a
  governed label outside graph-service, and both labels are governed (asserted below).
"""

from __future__ import annotations

import ast
import inspect
import pathlib
import re

import graph_service
import pytest
from ai_council_shared.graph_labels import GOVERNED_LABELS
from graph_service.domain.knowledge import revision_select, revisions

GRAPH_SERVICE = pathlib.Path(inspect.getsourcefile(graph_service) or "").parent

_ENTRY_ALIAS = re.compile(r"[(\[]\s*(\w+)\s*:KnowledgeEntry\b")
#: The left side of an assignment in a SET list: a write of the property, not a read — also an assignment that
#: opens a string, the piece of a SET list a writer assembles (``set_parts.append("k.title = $title")``).
_WRITTEN = re.compile(r"(?:\bSET\s+|,\s*|^)\w+\.(?:content|content_hash|title)\s*=(?!=)", re.MULTILINE)
_TEXT_PROPS = "content|content_hash|title"
_CHOOSES = "SELECTED_TEXT"

_READER = "a reader of the text: BR-4.4 makes it splice SELECTED_TEXT"
_NAMED_AGAIN = (
    "reads the entries an answer about review names by their heads — the text of an entry with no revision on any "
    "line; the rows it marks `revised` are named again before a title or a hash is used, by "
    "claim_line_text.TEXT_NAMES_CYPHER, which chooses: "
)
_REQUIREMENT_NUMBERS = (
    "the coverage report names no line (GetRequirementCoverageRequest carries the project only) and reads every "
    "entry's head, whose stored numbers are that head's text's; an entry with revisions is read again by "
    "requirement_coverage.REVISED_CYPHER, which chooses the text the default line reads (BR-4.4e)"
)
_HEAD_S_STORED_VALUES = (
    "a start's pass completing what a head stores beside its body (length, requirement numbers) — the head's own "
    "text. A revision stores none: who weighs a line's text measures that text where it reads it "
    "(claim_review_queue, claim_line_text, requirement_coverage.REVISED_CYPHER) (BR-4.4e)"
)
_REWRITES_THE_HEAD = (
    "a maintenance pass that rewrites a stored body and its hash (ADR-053, ADR-054, ADR-144), on heads only: a "
    "revision is never rewritten — its hash is what later texts name in based_on and positions in entry_hash — and "
    "its body came through the edit road, which validates it and sits behind the refusal of a glued call; what that "
    "leaves unseen is named in each pass's docstring (BR-4.4e)"
)

_KNOWN_ANSWER = (
    "draws the reviewer's calibration from an answer the base holds about two heads — a declaration made from a "
    "line both heads stand on, or an acquittal of the texts the judge read — and the head is the text that answer is "
    "about; a probe with an entry it marks `revised` is asked only on a line claim_line_text.kept_on_their_lines "
    "finds still reading those texts (BR-4.4d-3)"
)

AWAITS_BR_4_3: dict[str, str] = {}

AWAITS_BR_4_4: dict[str, str] = {}

EXEMPT: dict[str, str] = {
    "domain.claim_delivery:TITLES_CYPHER": _NAMED_AGAIN + "under the reader's own scope (names_read, BR-4.4d-4)",
    "domain.claim_journal:JOURNAL_PAGE_CYPHER": _NAMED_AGAIN + "on each row's line (names_on_lines, BR-4.4d-4)",
    "domain.claim_journal:PROPOSAL_PAGE_CYPHER": _NAMED_AGAIN + "on each row's line (names_on_lines, BR-4.4d-4)",
    "domain.claim_delivery:HISTORY_CYPHER": (
        "a ticket's history is the head's: the distillation's provenance, and the number a note without an edge "
        "names is read from the title and ticket_id tag the reconciler stamped the head by (ticket_links, exempt "
        "for the same reason) — the same on every line (BR-4.4d-4)"
    ),
    "domain.claim_revision_conflicts:RIVAL_TEXTS_CYPHER": (
        "reads one text BY ITS OWN ADDRESS — the rival a conflict task names: a revision's, or the head's own "
        "(<entry>@head, BR-4.6b-2b-1). The choice among an entry's texts was made when the conflict was found "
        "(CONFLICTS_ON_LINE_CYPHER, through REVISED_TEXT); the reviewer is told the rival as it is (BR-4.6b-2a)"
    ),
    "domain.knowledge.revision_select:HEAD_BY_ADDRESS": (
        "reads the head's text BY ITS OWN ADDRESS (<entry>@head, GET_HEAD_TEXT_CYPHER) — the rival a conflict names "
        "when it is the head, which the entry's address, choosing the line's text, cannot read; only from a line "
        "that sees one of the entry's anchors (HEAD_SEEN_BY_ADDRESS, the one rule) (BR-4.6b-2b-1)"
    ),
    "domain.requirement_coverage:REQUIREMENTS_CYPHER": _REQUIREMENT_NUMBERS,
    "domain.requirement_coverage:ITEMS_CYPHER": _REQUIREMENT_NUMBERS,
    "domain.entry_length:COMPLETE_CYPHER": _HEAD_S_STORED_VALUES,
    "domain.entry_requirements:READ_BODIES_CYPHER": _HEAD_S_STORED_VALUES,
    "domain.entry_requirements:WRITE_CYPHER": _HEAD_S_STORED_VALUES,
    "domain.hash_backfill:_SELECT_KNOWLEDGE_CYPHER": _REWRITES_THE_HEAD,
    "domain.call_markup_repair:CANDIDATES_CYPHER": _REWRITES_THE_HEAD,
    "domain.call_markup_repair:_write": _REWRITES_THE_HEAD,
    "domain.knowledge.revalidation:_REVALIDATE_SELECT_CYPHER": _REWRITES_THE_HEAD,
    "domain.claim_review_calibration:REPLACED_CYPHER": _KNOWN_ANSWER,
    "domain.claim_review_calibration:JUDGED_CYPHER": _KNOWN_ANSWER,
    "domain.claim_review_calibration:CODE_OUTDATED_CYPHER": _KNOWN_ANSWER,
    "domain.claim_review_calibration:CODE_HOLDS_CYPHER": (
        "draws positions written about the head's text — what the entry was written against is the head's; a row "
        "it marks `revised` stands only where claim_line_text.kept_on_their_lines finds its line still reading that "
        "text (BR-4.4d-3)"
    ),
    "domain.claim_review_calibration:CARRIED_CYPHER": (
        "lists a finished set's answers by the heads, and an entry with a revision whatever its head; a row it marks "
        "`revised` is carried only where claim_line_text.kept_on_their_lines finds the probe's line still reading "
        "the texts the answer was given about (BR-4.4d-3)"
    ),
    "domain.claim_reviews:ENTRY_STATES_CYPHER": (
        "reads a borrowed position's or a waiting work's entries by address and answers with the head's hash, which "
        "is the text of an entry with no revision on any line; the rows it marks `revised` are read again on the "
        "line the task is raised on by claim_line_text.texts_on_line before anything is compared (BR-4.4d-2b)"
    ),
    "domain.claim_pairs:_TO_PAIR_OF_THE_LINES": (
        "lists, across every line at once, only entries with no revision, whose text is the head's on every line; "
        "an entry with one is listed on each line by TO_PAIR_REVISED_CYPHER, which chooses (BR-4.4d-2b)"
    ),
    "domain.claim_pairs:PAIR_ENTRY_STATES_CYPHER": (
        "reads a pair raise's entries by address and answers with the head's text, the text of an entry with no "
        "revision on any line; the rows it marks `revised` are read again on the line of the ask by "
        "claim_line_text.pair_states_on_line before anything is compared (BR-4.4d-2b)"
    ),
    "domain.claim_reviews:PENDING_PAIRS_CYPHER": (
        "reads every pending pair of the project at once with the heads' texts; a row with a revised entry is read "
        "again on its request's line by claim_line_text.pair_states_on_line, its entry's text compared there, "
        "before a pair is turned (BR-4.4d-2b)"
    ),
    "domain.claim_reviews:OWN_POSITIONS_CYPHER": (
        "reads every served line's positions at once and answers with the head's hash, which is the text of an "
        "entry with no revision on any line; the rows it marks `revised` are read again on their own line by "
        "claim_line_text.texts_on_line before anything is compared (BR-4.4d-2)"
    ),
    "domain.knowledge.queries:_HEAD_TEXT_COLUMNS": (
        "the head's columns of ENTRY_HEAD_CYPHER, the row a write by an existing entry is composed onto: "
        "line_edits.edit_basis puts the text the writer's line sees in place of the head's (BR-4.3); a reader asks "
        "GET_KNOWLEDGE_CYPHER"
    ),
    "domain.knowledge.promotion:_PROVISIONAL_HEAD_CYPHER": (
        "captures the head's own draft text before the write that promotes it replaces it — and promotes only a "
        "write the head takes (BR-4.3c-2b-2: a review from another line is that line's revision, the head stays "
        "the draft)"
    ),
    "domain.knowledge.rows:REQUIREMENT_NUMBER_HOLDERS_CYPHER": (
        "a requirement's number is the project's: every text of every entry holds it, the head and each revision "
        "on any line, deleted or not — no one line's view (BR-4.3c-2b-2)"
    ),
    "domain.supersessions:FETCH_DECLARATION_SIDES_CYPHER": (
        "the hashes of the two heads a declaration marks — made only from a line both heads stand on, so the head "
        "is the text that line sees (BR-4.3c-2b-2)"
    ),
    "domain.knowledge.line_edits:EDITED_HEAD_ROW": (
        "an edit of the head reads back, in the statement that wrote it, the head it has just written — on the "
        "writer's own line (BR-4.3: an edit from another line is a revision and never reaches it)"
    ),
    "domain.knowledge.line_edits:_HEAD_LENGTH_CYPHER": (
        "the head's body length, read only when the edit has no line to record it on and so replaces the head; "
        "with a line, ``seen_length`` measures the text SELECTED_TEXT gives the writer's line"
    ),
    "domain.knowledge.line_edits:HEAD_EDIT_ON_ITS_OWN_LINE_CYPHER": (
        "it compares the head's own hash: the head takes the edit only while it still holds the text just copied "
        "into a revision (BR-D3) — the writer's text was compared before, through SELECTED_TEXT"
    ),
    "domain.knowledge.promotion_head:_STILL_AS_READ": (
        "it compares the head's own hash: it is spliced only into the edit that replaces the head (no line to record "
        "the edit on, so the writer's text IS the head's), which takes it only while the head still holds the hash "
        "the caller proved it read (defect 5ff834aa) — it writes, it gives no reader a text"
    ),
    "domain.knowledge.revisions:HEAD_REVISION_CYPHER": (
        "it copies the head's OWN text into a revision before an edit on the head's line replaces it (BR-D3): the "
        "head is its subject by construction, and it writes, it gives no reader a text"
    ),
    "domain.knowledge.draft_entries:_APPROVE_KNOWLEDGE_CYPHER": (
        "it approves a draft, and a draft has no revisions (BR-D4: a draft is one line's and one owner's entry); "
        "it returns the approved entry's address and title to its author"
    ),
    "domain.knowledge.lifecycle:_HEAD_STATE_CYPHER": (
        "a deletion and a restore judge the head's own state — its draft owner and whether every line lost it — and "
        "name the head in the receipt of the head's deletion; the text the writer's line sees is chosen by "
        "line_edits.writer_view (BR-4.3c)"
    ),
    "domain.knowledge.queries:RESTORE_KNOWLEDGE_CYPHER": (
        "it undoes the head's deletion, which is every line's, and returns the head's text for the vector it "
        "re-indexes; a line's deletion is undone by a revision of that line (line_edits, BR-4.3c)"
    ),
    "domain.knowledge.line_edits:TEXT_BEFORE_A_DELETION_CYPHER": (
        "it reads, by hash, the one text a line's deletion was made over, to write it back on that line (BR-4.3c): "
        "the text is named, not chosen for a reader"
    ),
    "domain.knowledge.lifecycle:_MOVE_SUBJECT_CYPHER": (
        "a move takes the head to the writer's lines, and the revisions it kept on the lines it leaves with it "
        "(anchors.DETACH_ANCHORS, BR-4.3c-2): the head is its subject, and the receipt names the entry by its head"
    ),
    "domain.knowledge.queries:UNARCHIVE_KNOWLEDGE_CYPHER": (
        "it undoes the head's archive, which is every line's, and is refused from a line the head is not on "
        "(line_edits.unless_on_the_head_s_line, BR-4.3c-2): on the head's own line the head is that line's latest text"
    ),
    "repository:_BOOTSTRAP_INDEXES": "an index definition on the property, not a read of any entry",
    "domain.anchors:ARCHIVED_ENTRIES": (
        "a survey with no reader's line: the entries whose every line was deleted unmerged, named by their head, "
        "whose anchors are what makes them archived. Not seen: a revision left on a deleted branch of an entry that "
        "lives on (an archive of revisions is not built)"
    ),
    "domain.knowledge.listing:_TITLES_OUT_OF_SCRIPT_CYPHER": (
        "a census of the project's titles, not a reader's view: how many entries no letter of the query's scripts "
        "can reach, counted over every head with no reader's line — the same number for every caller, as its "
        "docstring says (BR-4.4c). A title a revision gives an entry on some line is not counted"
    ),
    "domain.knowledge.listing:_WORD_ELSEWHERE_CYPHER": (
        "a census of the project's bodies and tags for an empty page, not a reader's view: how many heads carry the "
        "word, counted with no reader's line like its neighbours (BR-4.4c); the entries it hands over are read on the "
        "reader's line (_ENTRIES_BY_TAG_CYPHER). A body a revision gives an entry on some line is not counted"
    ),
    "domain.knowledge.listing:KNOWLEDGE_REVISION_TITLES_CYPHER": (
        "every text of the listed entries, not a reader's view: the head's hash only seeks the project's index (as "
        "KNOWLEDGE_TITLES_CYPHER's), the selection is the listing's own (it splices the choice), and what is read is "
        "each revision's own title and hash — the hourly vector reconcile keys a point on every text (BR-4.5b-3b)"
    ),
    "domain.ticket_links:_UNLINKED_TICKET_NOTES_CYPHER": (
        "the reconciler stamps the head's provenance by the head's own title and tags: a ticket note is written once "
        "by the distillation, and the stamp is the head's — no reader's view"
    ),
}


def _strings(node: ast.AST) -> str:
    return "\n".join(
        leaf.value for leaf in ast.walk(node) if isinstance(leaf, ast.Constant) and isinstance(leaf.value, str)
    )


def _named_units(tree: ast.Module) -> list[tuple[str, ast.AST]]:
    units: list[tuple[str, ast.AST]] = []
    for statement in tree.body:
        if isinstance(statement, ast.ClassDef):
            units.extend(
                (f"{statement.name}.{member.name}", member)
                for member in statement.body
                if isinstance(member, ast.FunctionDef | ast.AsyncFunctionDef)
            )
        elif isinstance(statement, ast.FunctionDef | ast.AsyncFunctionDef):
            units.append((statement.name, statement))
        elif isinstance(statement, ast.Assign | ast.AnnAssign):
            target = statement.targets[0] if isinstance(statement, ast.Assign) else statement.target
            if isinstance(target, ast.Name):
                units.append((target.id, statement))
    return units


#: The names that splice the fragment: itself, the read by address, the text of another entry a reader names, and
#: the listing's text (``REVISED_TEXT``, read through ``chosen``).
_CHOOSERS = (_CHOOSES, "TEXT_BY_ADDRESS", "text_of", "REVISED_TEXT", "chosen")


def _chooses(unit: ast.AST) -> bool:
    return any(
        (isinstance(node, ast.Name) and node.id in _CHOOSERS)
        or (isinstance(node, ast.Attribute) and node.attr in _CHOOSERS)
        for node in ast.walk(unit)
    )


def text_readers(source: str, module: str) -> dict[str, bool]:
    """``module:unit`` → whether it chooses, for every unit of ``source`` reading an entry's text."""
    tree = ast.parse(source)
    aliases = set(_ENTRY_ALIAS.findall(_strings(tree)))
    found: dict[str, bool] = {}
    for name, unit in _named_units(tree):
        text = _WRITTEN.sub(" ", _strings(unit))
        chooses = _chooses(unit)
        if chooses or any(re.search(rf"\b{re.escape(alias)}\.(?:{_TEXT_PROPS})\b", text) for alias in aliases):
            found[f"{module}:{name}"] = chooses
    return found


def _population() -> dict[str, bool]:
    found: dict[str, bool] = {}
    for path in sorted(GRAPH_SERVICE.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        module = ".".join(path.relative_to(GRAPH_SERVICE).with_suffix("").parts)
        found.update(text_readers(path.read_text(encoding="utf-8"), module))
    return found


def test_the_walk_finds_the_readers_it_must() -> None:
    """A walk that finds nothing certifies everything: the hook's delivery query and the head's copy must be in it."""
    population = _population()
    assert len(population) >= 40, f"only {len(population)} readers of an entry's text found: {sorted(population)}"
    for known in (
        "domain.knowledge.queries:KNOWLEDGE_FOR_ENTITIES_CYPHER", "domain.knowledge.revisions:HEAD_REVISION_CYPHER",
    ):
        assert known in population, f"{known} reads an entry's text and is missing from the walk"
    assert population["domain.knowledge.queries:KNOWLEDGE_FOR_ENTITIES_CYPHER"], "the hook's delivery chooses its text"
    assert not population["domain.knowledge.revisions:HEAD_REVISION_CYPHER"], "the head's copy reads the head"


def test_every_reader_of_an_entry_s_text_chooses_it_or_is_named() -> None:
    classified = set(AWAITS_BR_4_3) | set(AWAITS_BR_4_4) | set(EXEMPT)
    unanswered = sorted(unit for unit, chooses in _population().items() if not chooses and unit not in classified)
    assert not unanswered, (
        f"{unanswered} read an entry's title, body or hash without revision_select.SELECTED_TEXT: every reader would "
        "get the head, whatever line it stands on (ADR-233 BR-D6). Splice the fragment, or name the unit with a reason."
    )


def test_no_unit_is_named_twice() -> None:
    tables = (AWAITS_BR_4_3, AWAITS_BR_4_4, EXEMPT)
    twice = sorted(
        unit for i, table in enumerate(tables) for unit in table if any(unit in other for other in tables[i + 1:])
    )
    assert not twice, f"classified in two tables: {twice}"


def test_the_waiting_tables_only_shrink() -> None:
    """A unit that chooses, or that no longer reads an entry's text, is a stale line — and a claim nobody checks."""
    population = _population()
    stale = sorted(
        unit for table in (AWAITS_BR_4_3, AWAITS_BR_4_4, EXEMPT) for unit in table
        if unit not in population or population[unit]
    )
    assert not stale, f"{stale} choose the text already or no longer read it: take them off the table"


def test_a_classification_carries_a_reason() -> None:
    empty = sorted(unit for table in (AWAITS_BR_4_3, AWAITS_BR_4_4, EXEMPT) for unit, why in table.items() if not why)
    assert not empty, f"classified with no reason: {empty}"


def test_the_one_fragment_is_the_one_that_chooses() -> None:
    assert all(name in vars(revision_select) for name in _CHOOSERS), "the gate names a fragment the module lacks"
    assert revision_select.SELECTED_TEXT in revision_select.TEXT_BY_ADDRESS
    assert revision_select.SELECTED_TEXT in revision_select.REVISED_TEXT
    assert revision_select.REVISED_TEXT in revision_select.chosen("title")
    # The fragment spells the revision's label and edge out (the governed-label gates read literals): the writer's.
    assert f"(t:{revisions.REVISION_LABEL})-[:{revisions.REVISION_OF}]->(k)" in revision_select.SELECTED_TEXT


def test_no_service_but_graph_service_may_read_an_entry_s_text() -> None:
    """The boundary gate refuses Cypher naming a governed label outside graph-service; both texts' labels are."""
    assert {"KnowledgeEntry", "KnowledgeRevision"} <= GOVERNED_LABELS


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param(
            'A = "MATCH (k:KnowledgeEntry) RETURN k.content"\n'
            'B = f"MATCH (k:KnowledgeEntry) WHERE k.title <> \'\' WITH k, {SELECTED_TEXT} AS text RETURN text"',
            {"m:A": False, "m:B": True},
            id="a-neighbour-s-splice-does-not-vouch-for-a-unit",
        ),
        pytest.param(
            'C = f"MATCH (k:KnowledgeEntry) WITH k, {SELECTED_TEXT} AS text RETURN text.title AS title"',
            {"m:C": True},
            id="a-converted-reader-reads-no-property-of-the-entry-and-is-still-in-the-walk",
        ),
        pytest.param(
            'W = "MATCH (k:KnowledgeEntry {fqn: $f}) SET k.content = $c, k.title = $t"',
            {},
            id="a-write-is-not-a-read",
        ),
        pytest.param(
            'M = "MATCH (k:KnowledgeEntry)"\ndef parts():\n    return ["k.title = $title", "k.content_hash = $h"]',
            {},
            id="a-piece-of-a-set-list-is-a-write",
        ),
        pytest.param(
            'C = "MATCH (k:KnowledgeEntry {fqn: $f}) WHERE k.content_hash = $h SET k.content = $c"',
            {"m:C": False},
            id="a-comparison-before-the-write-is-a-read",
        ),
        pytest.param(
            'def f():\n    return "MATCH (e:KnowledgeEntry) RETURN e.title"',
            {"m:f": False},
            id="any-alias-the-module-binds",
        ),
    ],
)
def test_the_walk_tells_a_reader_from_its_neighbour(source: str, expected: dict[str, bool]) -> None:
    """The control: without it the tests above pass by finding nothing, or by crediting the whole module."""
    assert text_readers(source, "m") == expected
