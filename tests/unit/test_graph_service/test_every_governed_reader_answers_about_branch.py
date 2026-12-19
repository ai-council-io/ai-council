"""Every domain module reading a branch-governed label answers about branch scope.

Branch scope is the FIFTH read predicate (ADR-078 lists it beside draft ownership,
provisional expiry, soft-delete and archive), and it is the only one that does not
live in the shared `delivery_visibility_filter`. It travels separately, so it is
applied where somebody remembered rather than by construction.

This gate makes forgetting loud. It does not make lying impossible — a module
classified `EXEMPT` on a wrong reason passes here, and that half is held by the
per-query mutation tests each fixed read carries.

## Why the FIRST design of this gate was thrown away

Its population was *modules that call `delivery_visibility_filter`* — modules
already applying the other four predicates. Recorded verdict on that, from the
session that caught it before it shipped:

    Such a gate catches whoever remembered four predicates and forgot the fifth,
    and is blind to whoever forgot all five — and that is the worst case, not the best.

**The population was selected by the property being measured.** A module reading a
governed label and applying NO predicate never entered the denominator, so the
gate would have certified the worst case by not looking at it.

So the population here is derived from what a module READS — a `MATCH` over a
`GOVERNED_LABELS` node pattern — using the registry the servicer's own boundary
check uses. It is the same derivation, and it must stay the same derivation: a
second copy would drift, and the drift would be invisible because both answers
look plausible.

## Three states, not two

`SCOPING` and `EXEMPT` are the obvious pair. The third exists because this gate
was blocked for nine days by its absence: one module could not be adjudicated
without reading its queries, and

    a declaration written without reading is a lie in the shape of a decision,

which is strictly worse than the silence it replaces — the whole point of the
marker is that a declaration and an omission stop looking alike. A gate that
forces a verdict on an unread module manufactures exactly that lie; a gate landed
red on it is a gate somebody switches off.

So `UNADJUDICATED` is a first-class state carrying the OPEN QUESTION, not a
placeholder. It passes, it is counted, and its question is printed. What it may
never be is empty of a reason.

## What the gate cannot see, stated where it is read

* A module that scopes and then **ignores** the resolved scope. Name-based
  checking cannot tell that from scoping; requiring a `.predicate`/`.params()`
  reference alongside would narrow it, and is not done here.
* A module that splices the predicate into the WRONG clause — it compiles, runs,
  and answers about a different thing. Not statically detectable at all; that is
  what the per-query mutation tests cover.
* Whether an EXEMPT reason is TRUE. Measured cost of that blind spot, 2026-09-02:
  `conventions.py` was exempt for nine days on a reason that named one delivery
  surface of two, and the second answered the base while its own caller had the
  reader's branch in hand.
"""

from __future__ import annotations

import ast
import importlib
import inspect
import pathlib
import re

from ai_council_shared.graph_labels import GOVERNED_LABELS
from graph_service import domain as domain_pkg

#: The IMPORTED `domain` package, so a copy of it first on PYTHONPATH is what the walk reads.
DOMAIN = pathlib.Path(inspect.getsourcefile(domain_pkg) or "").parent

#: The same shape the servicer's boundary check uses: a label anywhere in a read,
#: including past an edge (`(n)<-[:DOCUMENTS]-(k:KnowledgeEntry …)`). An earlier
#: version anchored on `MATCH (` and missed exactly that form — so a module fixed
#: the same afternoon did not appear in its own population.
_GOVERNED_NODE = re.compile(
    r"[(\[]\s*\w*\s*:(" + "|".join(sorted(GOVERNED_LABELS)) + r")\b",
)

#: Modules that resolve the reader's layers and pass them down.
SCOPING = {
    "knowledge.entries": "reaches visibility.scope_for_read",
    "knowledge.listing": (
        "reaches visibility.scope_for_read: every listing ask is prepared through "
        "`knowledge.reads._read_scope` (`_prepared_listing`), which returns that read scope"
    ),
    "knowledge.reads": "reaches visibility.scope_for_read",
    "knowledge.line_edits": (
        "reaches visibility.writer_scope — the read scope of a reader on the writer's line: the text it edits is "
        "the one that line sees (revision_select.SELECTED_TEXT under that scope's parameters)"
    ),
    "knowledge.defect_register": (
        "reaches visibility.scope_for_read through the listing's `_prepared_listing`; the one revision it reads "
        "(`_TEXT_WRITTEN_AT`, for its creation) is the one revision_select.SELECTED_TEXT chose under that scope"
    ),
    "knowledge.revision_select": (
        "constants only, judged by the reader's scope: every anchor of the head and of each revision is admitted "
        "by visibility.ANCHOR_SEEN_BY_THE_READER under the scope's own parameters (ReadScope.params), and an "
        "entry's revisions are asked for by text_seen(scope) through ReadScope.predicate_of"
    ),
    "knowledge.queries": (
        "constants only, no function: every query here is run by `knowledge.entries`, which reaches "
        "visibility.scope_for_read; the contradictions projection is also spliced by `claim_delivery`, "
        "judged under its own entry"
    ),
    "knowledge_gaps": "reaches visibility.scope_for_read",
    "tickets": "reaches visibility.scope_for_read",
    "claims": (
        "reaches visibility.reader_lines — the reachability scope_for_read narrows by, with each "
        "line's distance: a claim is its entry's position on the line of its CLAIMED_ON edge, and "
        "a reader takes the nearest reachable line's"
    ),
    "claim_reviews": (
        "per line, by construction: a line's own positions are read through their CLAIMED_ON edge, "
        "and what a line reads from other lines through visibility.reader_lines — the sweep asks "
        "about every active line in turn, never about none"
    ),
    "conventions": (
        "both delivery surfaces scope: get_conventions_for_path and — since "
        "2026-09-02 — get_conventions_for_entity, which feeds brief_me_on"
    ),
    "claim_delivery": (
        "reaches visibility.reader_lines through claims.claims_for_reader with the reader's "
        "branch (reader_claims); ANY_POSITION_CYPHER and TITLES_CYPHER read entries BY FQN, "
        "the ones the caller's own scoped read (the hook's, the brief's) already chose"
    ),
    "claim_journal": (
        "the journal and the verdicts not applied read ClaimDelta and ClaimReviewRequest and "
        "carry each row's line; the only governed read is an entry's TITLE, by the fqn of a row "
        "already chosen. Its line-scoped reader, claims_on_line (the Marks tab), went with "
        "KR-32 — what a reader on a line is told is claim_delivery's"
    ),
    "claim_application": (
        "per line, by construction: ENTRIES_CYPHER reads, by FQN, the entries of answered "
        "requests, and each verdict is written as the position on the line its request "
        "names — the CLAIMED_ON edge is the branch. A reader's scope enters at delivery "
        "(claim_delivery), never at application"
    ),
    "claim_carrying": (
        "per line, by construction: a carry candidate is read with the line its request names "
        "(CANDIDATES_CYPHER), its position by claim_fqn_for(entry, that line, incarnation) — the "
        "CLAIMED_ON edge is the branch — and the carried verdict is written on that line through "
        "claims.apply_claim_delta. No reader's scope enters (claim_delivery's, at delivery)"
    ),
    "claim_measuring": (
        "per line, by construction: a pending check is listed with the line its position stands on "
        "(PENDING_CYPHER walks CLAIMED_ON to an active Branch), completed against that line's code "
        "(claims.symbols_on_line on the position's own line) and written there through "
        "claims.apply_claim_delta. No reader's scope enters (claim_delivery's, at delivery)"
    ),
    "claim_confirming": (
        "per line, by construction: an unjudged raise is listed with the line its request names "
        "(UNJUDGED_CYPHER), its position read by claim_fqn_for(entry, that line, incarnation) — the "
        "CLAIMED_ON edge is the branch — judged against that line's code (claims.symbols_on_line on "
        "the request's own line) and the verdict written on the request. No reader's scope enters "
        "(claim_delivery's, at delivery)"
    ),
    "claim_pairs": (
        "per line, by construction: an entry is listed for comparison on a line it is that line's own on (a "
        "head's or a revision's anchor there or on a branch merged into it), its text chosen by "
        "visibility.read_scope for a reader standing on that line, and a raise reads the ask's entry and its "
        "neighbours as the ask's line reads them (claim_line_text.pair_states_on_line)"
    ),
    "claim_revision_conflicts": (
        "per line, by construction: an entry is read on a line it is that line's own on (a head's or a revision's "
        "anchor there or on a branch merged into it), its text and the conflict chosen by visibility.read_scope for a "
        "reader standing on that line (claim_line_text.line_text_scope); the rival text a lease stages is read by the "
        "address the request names (RIVAL_TEXTS_CYPHER), on the request's line"
    ),
    "claim_line_text": (
        "per line, by construction: the entry a delta writes a position of, the entries a lease's tasks and an "
        "applier's verdicts are about — each read by FQN, the ones a request names, with the text chosen by "
        "visibility.read_scope for a reader standing on that request's line (line_text_scope, BR-4.4d)"
    ),
    "claim_review_leasing": (
        "selects eligible work across the project, then loads and leases candidates on the selected "
        "line and emits its material through the queue's line-specific readers"
    ),
    "claim_review_queue": (
        "per line, by construction: a run leases one line's requests (LINE_DUE_CYPHER on "
        "line_fqn) and reads their entries — and a pair task's other entry — by FQN, the ones "
        "the request names. Since KC-2.19 the reviewer is told of no other entry: the "
        "neighbours read (narrowed by visibility.scope_for_read until then) is gone with the "
        "open question, and the reviewer's own token reads only its line"
    ),
}

#: Modules with no branch dimension, each with the evidence rather than an
#: assertion. A reason naming what was READ, never what was assumed.
EXEMPT = {
    "claim_review_diagnostic_queries": (
        "stock and event queries aggregate requests and probes across one project's branches "
        "for queue diagnostics; they return counts and costs, without entry text"
    ),
    "claim_review_fair_storage": (
        "the UTC-day budget sums requests and probes across the project; allocation and lease receipts "
        "are read by their own keys while the project lock is held"
    ),
    "held": (
        "its one statement, RELEASE_HELD_CYPHER, removes the hold from the entry a write has just created, by that "
        "entry's own fqn, inside the same create_knowledge call (HK-D25); it reads nothing and returns nothing a "
        "reader of knowledge is given"
    ),
    "claim_hold": (
        "its statements settle the hold of the entry an applied verdict on a base line or on one of its author's lines "
        "was about, by that entry's own fqn (HK-D25): they read that entry's author's lines and the project's branches "
        "of those names, and RELEASE_BY_REVIEW_CYPHER and KEEP_BY_REVIEW_CYPHER return that fqn as the store's "
        "confirmation — never an entry a reader of knowledge is given"
    ),
    "claim_author_lines": (
        "it finds the project's held entries by their state, not by a reader's line — the review asks each on the "
        "lines its author's working trees reported on (HK-D25), a line the request carries, chosen by the review; the "
        "text of each is chosen by that line's own scope (claim_line_text.line_text_scope), and nothing it reads is "
        "given to a reader of knowledge"
    ),
    "entry_length": (
        "its one statement, COMPLETE_CYPHER, runs once per start of graph-service and gives every entry of "
        "every line that lacks it the stored length of its body (KR-49); it returns a count, never an entry "
        "a reader of knowledge is given"
    ),
    "claim_carry": (
        "its one read, CARRY_AGREEMENT_CYPHER, counts a project's answered holdout requests over "
        "every line — the carry's agreement, shown on the admin panel and read by the sweep; it "
        "returns two numbers, never an entry or a position a reader of knowledge is given"
    ),
    "anchors": (
        "its queries read the ANCHORED_IN edges branch scope is COMPUTED FROM; "
        "narrowing them by branch is circular"
    ),
    "anchor_points": (
        "its statements write the point onto the ANCHORED_IN edges of one repository's lines — the "
        "edges branch scope is COMPUTED FROM — and return counts, or, to the branch sweep that asks git, "
        "the addresses of anchors still without one; never an entry a reader is given"
    ),
    "visibility": (
        "same: it is the module that resolves layers, so scoping it by the "
        "layers it resolves is circular"
    ),
    "project_purge": (
        "its assembled statements (KEPT_AFTER_CLEAR, DESCRIBE_*_SCOPE) name the governed labels only to COUNT what "
        "a clear of one project keeps or what a purge deletes — every node of the project, on every line; a count "
        "narrowed by branch would report a purge done with nodes left behind. Found 2026-12-04 when the walk "
        "learned to read assembled statements (BR-4.3b)"
    ),
    "hash_backfill": (
        "sweeps rows WHERE content_hash IS NULL; a narrowed sweep leaves rows "
        "permanently unhashed, so it must see every one"
    ),
    "knowledge.revalidation": (
        "a maintenance pass over the project's own entries: it re-checks every stored diagram and "
        "writes back each one it repaired, on whatever line the entry lives; it answers counts and "
        "the repaired bodies to the operator who ran it, never an entry a reader of knowledge is given"
    ),
    "knowledge.anchoring": (
        "its reads serve the write that just placed an entry: it reads that one entry by its address "
        "to anchor it on branches, and an entry's own anchors are the subject, not a reader's view; "
        "it returns the anchoring outcome, never an entry a reader of knowledge is given"
    ),
    "knowledge.delivery_report": (
        "it writes, it does not read for a reader: it rewrites one entry's patterns by its address after "
        "the write that made them and reports how the entry will reach readers; the entry is the "
        "project's on every line"
    ),
    "knowledge.promotion": (
        "its reads serve writes: it looks for the provisional draft of the same work in the whole "
        "project (a work's identity is the project's, not one line's) and promotes or captures one entry "
        "by its address; it returns the promoted address, never an entry a reader of knowledge is given"
    ),
    "knowledge.lifecycle": (
        "its reads serve the writes on one entry found by its address: deleting it, bringing it back, "
        "moving it to another branch. The entry is the same node on every line, so the read is the "
        "project's, and the move's branch is its own subject, checked against the target it names; "
        "it returns a receipt, never an entry a reader of knowledge is given"
    ),
    "knowledge.draft_entries": (
        "its reads serve the author's writes on their own drafts: approving one draft found by its "
        "address, clearing every draft of one user. A draft is its owner's whatever line it was "
        "written on, and the only thing returned is the approved entry's address and title, never an "
        "entry a reader of knowledge is given"
    ),
    "knowledge.imports": (
        "its reads serve the import's writes: it looks for an entry with the bundle's address in the "
        "whole project, because an imported entry's identity is the project's and a narrowed check "
        "would write a second copy; it returns the written address and counts, never an entry a "
        "reader of knowledge is given"
    ),
    "knowledge.merge": (
        "its reads serve the merge's writes: it reads the target and the sources by their addresses "
        "to fold them into one, and the branches they stand on are its own precondition — entries "
        "anchored on different branches are refused (`branch_placement_conflict`), not narrowed to "
        "one line; it returns a receipt of the merge, never an entry a reader of knowledge is given"
    ),
    "knowledge.revisions": (
        "its reads serve the revision's write: it reads one entry by its address to record a revision of "
        "it (ADR-233, BR-D4) — the head's own text and anchors, or a line's text on the branches the "
        "caller names — and the line is the caller's, judged before the call; it returns the revision's "
        "address and number, never an entry a reader of knowledge is given"
    ),
    "knowledge.archive": (
        "its reads serve the archive stamp: it reads one entry by its address to stamp it or take the "
        "stamp off, and an entry is archived on every line at once; it returns the address and the "
        "outcome, never an entry a reader of knowledge is given"
    ),
    "knowledge.provenance_links": (
        "its reads serve writes: it reads one entry by its address to decide whether provenance is "
        "already recorded, then sets it and writes the entry's TOUCHED edges. Provenance belongs to "
        "the entry whatever line it was written on, and it returns counts and the cited files, never "
        "an entry a reader of knowledge is given"
    ),
    "knowledge.linking": (
        "it writes the DOCUMENTS edges, and those bind an entry to the BASE graph only "
        "(`n:Entity:BaseEntity`): knowledge binds to the code Council analyses as the project's, so "
        "the relink reads every entry of the project whatever line it was written on. Branch overlays "
        "are read only to name where a pattern that matches nothing in the base does match "
        "(`_branches_carrying`). It returns counts and binding verdicts, never an entry a reader of "
        "knowledge is given"
    ),
    "knowledge.rows": (
        "its reads serve writers and the start, never a reader of knowledge: the upsert-by-title "
        "lookup and the requirement-number refusal look for a holder of the title or the number in "
        "the whole project, because a write's identity is the project's and not one line's; the tag "
        "respelling runs once per start over every entry. The entries a reader is given are read in "
        "`knowledge.entries`, which reaches visibility.scope_for_read"
    ),
    "decision_options": (
        "ADR-063(a): these edges carry no branch dimension — their history is "
        "the history of one line"
    ),
    "curation_retirement": (
        "a start-up pass that removes a retired stamp (the freshness properties, KC-2.21) from "
        "EVERY entry: what it settles is the graph's state, not a reader's view, so a pass "
        "narrowed to one branch would leave the stamp on every entry no branch it read covers"
    ),
    "supersession_wording": (
        "a start-up pass that gives EVERY review supersession edge written without words the "
        "words of the verdict that made it (KR-41): it settles the graph's state and returns two "
        "counts, never a position a reader is given, so a pass narrowed to one branch would leave "
        "the edges between positions of every other line without words"
    ),
    "export_subgraph": (
        "it CARRIES branch instead of filtering by it: _BRANCH_ANCHOR_PROJECTION "
        "puts each entry's anchors — name, repo_id, incarnation, anchor_state — "
        "into the bundle. A portability read that narrowed would silently drop "
        "entries, and the projection is the positive evidence that branch is "
        "handled, in the other direction"
    ),
    "ticket_links": (
        "its MENTIONS reconcile derives edges from DISTILLED_FROM notes, and "
        "those notes have no branch to carry: the producer is the "
        "agent-job-worker HOST runner (ADR-055) dispatched by the ticket sweep "
        "onto its own queue — no working tree, no reader's branch, and it names "
        "neither `anchors` nor `branch` when the agent calls store_knowledge, so "
        "resolve_anchors binds to the project defaults. Live graph 2026-09-02: "
        "221 distilled notes — 111 with no anchor at all, 110 on a default "
        "branch only, ZERO on a non-default branch, against a CONTROL of 339 "
        "entries elsewhere that ARE anchored to a non-default branch (so the "
        "query is not blind). Breaks the day the distiller runs inside a task "
        "workspace, or store_knowledge gains a branch argument it sets"
    ),
    "branches": (
        "its one read of entries, in LIST_BRANCHES, collects written_ahead_of_default from the entries "
        "ANCHORED_IN each listed branch — evidence that THAT branch carried work of its own, which the "
        "branch sweep reads to judge a fast-forward merge (ADR-061 amendment 2026-10-28); it returns "
        "commit ids per branch, never an entry or its text to a reader, so there is no reader's line "
        "to scope it by"
    ),
    "uncommitted": (
        "it reads the entry's OWN line — the branch its writer worked on (its first ANCHORED_IN, kept "
        "as uncommitted_line) — never a reader's: whether the writer's uncommitted work reached that "
        "line is a fact about the entry, the same for every reader, and the review pass that judges "
        "it has no reader at all"
    ),
    "requirement_coverage": (
        "a report on the project's SPEC, not a read for one reader: requirements and the items "
        "naming them are read from every branch because the spec is the project's (a branch's "
        "own edit of a requirement is what the branch review shows, R-KR-44), and tests are "
        "read off the base layer's :File marks, overlays not read — both stated first in the "
        "module's docstring (KC-2.13)"
    ),
    "call_markup_repair": (
        "a startup repair of STORED bodies (ADR-144), not a read for anyone: it must see every "
        "live entry carrying a call's markup, whatever branch it lives on, because a sweep "
        "narrowed to one branch would leave the others' bodies broken for good — the reason "
        "hash_backfill is exempt. It writes only what a lossless repair allows and links "
        "anchors through _link_and_record, the same entry point the write paths use"
    ),
    "entry_requirements": (
        "a record kept beside each STORED body, not a read for one reader (KR-51): the start's pass reads every "
        "entry whose requirement numbers are unread, whatever branch it lives on — a pass narrowed to one branch "
        "would leave the others unread for good, the reason hash_backfill and call_markup_repair are exempt — and "
        "its reader of bodies serves requirement_coverage, which reads the project's spec from every branch"
    ),
    "supersessions": (
        "a declaration names two entries by FQN, and its only read (FETCH_DECLARATION_SIDES_CYPHER) "
        "checks that both are live before the edge is written — an identity read, like "
        "get_knowledge, not a listing for one reader. The edge it writes is between the two "
        "entries themselves, so every reader who can see either entry meets the notice through "
        "KNOWLEDGE_CONTRADICTIONS_PROJECTION, which reads under that reader's own scope"
    ),
    "claim_review_calibration": (
        "measures the reviewer on the base's own answers: REPLACED_CYPHER and JUDGED_CYPHER "
        "must see every live pair the base declared replaced or the judge acquitted, whatever "
        "line it stands on — a draw narrowed to one reader's line would "
        "measure on part of the answers. Each probe then carries its own line (LINES_CYPHER: "
        "its latest request's line, or the live line it is anchored on), and the reviewer "
        "reads that line with a token that reads that branch"
    ),
    "claim_pair_admission": (
        "a lease-time admission of pair requests for one line: it reads the project's requests of that "
        "line and incarnation by FQN to reserve a pair already under review or close it as answered, "
        "and returns only the admitted rows to the lease — never an entry a reader of knowledge is given"
    ),
    "knowledge.project_scope": (
        "its statement, RESTRICT_TO_BRANCHES, narrows one entry found by its FQN from project knowledge "
        "to branch scope, and the predicate it reads is the one that decides that standing (HK-D25); it "
        "returns only whether the entry was project knowledge, never an entry a reader is given"
    ),
    "knowledge.promotion_head": (
        "its statements serve a reviewed write on one provisional entry found by its FQN (AM-6.2): capture "
        "the draft and replace the head under the hash the caller proved it read; it returns the written head's "
        "receipt, never an entry a reader of knowledge is given"
    ),
}

#: Read, and NOT settled. The question is the content of this state — an entry
#: whose reason does not pose one is a placeholder wearing a verdict's clothes.
#:
#: Empty since 2026-09-02, and that is the state working rather than a state
#: nobody uses: `ticket_links` and `freshness` both entered here and both left
#: within a day, one settled by a live measurement and one by reading the lines
#: of its own module that answer it.
UNADJUDICATED: dict[str, str] = {}


def _governed_modules() -> set[str]:
    """Modules whose non-docstring string constants read a governed label."""
    found: set[str] = set()
    # Recursive: the knowledge domain is a package (RF-2.6). A module is named by its dotted path
    # under `domain` — `knowledge` for the package's root, `knowledge.queries` for a module of it.
    for path in sorted(DOMAIN.rglob("*.py")):
        parts = path.relative_to(DOMAIN).with_suffix("").parts
        if parts[-1] == "__init__":
            parts = parts[:-1]
        if not parts:
            continue
        name = ".".join(parts)
        tree = ast.parse(path.read_text(encoding="utf-8"))
        docstrings = {
            id(node.body[0].value)
            for node in ast.walk(tree)
            if isinstance(
                node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef,
            )
            and node.body
            and isinstance(node.body[0], ast.Expr)
            and isinstance(node.body[0].value, ast.Constant)
            and isinstance(node.body[0].value.value, str)
        }
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and id(node) not in docstrings
                and _GOVERNED_NODE.search(node.value)
            ):
                found.add(name)
                break
        else:
            if _assembles_a_governed_read(name, tree):
                found.add(name)
    return found


def _assembles_a_governed_read(name: str, tree: ast.Module) -> bool:
    """A statement the module assigns at its top, assembled from pieces — an f-string over a helper of another
    module (``anchors.holds_a_text`` spells the labels of the texts a branch-sweep road carries, BR-4.3b) or over
    a constant — reads its labels as surely as a literal does, while the module's source no longer names them.
    Only names the module assigns itself: an imported statement is judged where it is written."""
    assigned = {
        target.id
        for node in tree.body
        if isinstance(node, ast.Assign | ast.AnnAssign)
        for target in (node.targets if isinstance(node, ast.Assign) else [node.target])
        if isinstance(target, ast.Name)
    }
    module = importlib.import_module(f"{domain_pkg.__name__}.{name}")
    return any(
        isinstance(value := getattr(module, key, None), str) and _GOVERNED_NODE.search(value) for key in assigned
    )


def test_the_walk_finds_a_population_at_all() -> None:
    """A gate whose walk finds nothing certifies everything."""
    modules = _governed_modules()
    assert len(modules) >= 8, (
        f"only {len(modules)} governed readers found under {DOMAIN}: "
        f"{sorted(modules)}. The walk is broken, and a broken walk passes every "
        "assertion below."
    )
    assert "knowledge.entries" in modules, (
        "the module that owns KnowledgeEntry reads is missing from its own "
        "population — the walk runs but does not understand what it reads"
    )


def test_every_governed_reader_is_classified() -> None:
    """Forgetting is loud: a new governed read fails until somebody answers."""
    classified = set(SCOPING) | set(EXEMPT) | set(UNADJUDICATED)
    unclassified = sorted(_governed_modules() - classified)

    assert not unclassified, (
        f"{unclassified} read a branch-governed label and are in none of "
        "SCOPING / EXEMPT / UNADJUDICATED. Branch scope is the fifth read "
        "predicate and the only one not carried by the shared visibility "
        "filter, so an unanswered module is one nobody has decided about — "
        "add it with a reason, not with a verdict."
    )


def test_no_classification_outlives_its_subject() -> None:
    """A stale entry is a claim about a module that no longer reads anything."""
    governed = _governed_modules()
    stale = sorted((set(SCOPING) | set(EXEMPT) | set(UNADJUDICATED)) - governed)

    assert not stale, (
        f"{stale} are classified here but no longer read a governed label. A "
        "classification nobody can check reads as coverage; remove it or fix "
        "the walk."
    )


def test_a_classification_carries_a_reason() -> None:
    """An empty reason is a rubber stamp, not a decision."""
    empty = sorted(
        name
        for table in (SCOPING, EXEMPT, UNADJUDICATED)
        for name, reason in table.items()
        if not reason.strip()
    )
    assert not empty, f"classified with no reason given: {empty}"


def test_an_unadjudicated_module_states_its_open_question() -> None:
    """The third state's content IS the question.

    Without this, `UNADJUDICATED` degrades into a bucket for anything awkward —
    which is the silence the exemption marker exists to replace, wearing a
    verdict's clothes.

    **This assertion is VACUOUS while UNADJUDICATED is empty, and that is said
    out loud rather than left to look like coverage.** It is a guard that arms
    when the state refills, not a measurement of anything today — so the
    mutation that proves it (an entry with no question) has to PLANT one, and a
    mutation run that does not is checking nothing here. Both entries the state
    has ever held left within a day of arriving.
    """
    mute = sorted(
        name for name, reason in UNADJUDICATED.items()
        if "OPEN QUESTION" not in reason
    )
    assert not mute, (
        f"{mute} are marked unadjudicated without naming what is unresolved. "
        "State the question, or settle it."
    )
