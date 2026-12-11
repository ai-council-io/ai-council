"""How a knowledge entry reaches the code it is about: its ``:DOCUMENTS`` edges.

An entry's `affected_patterns` are resolved to code entities one pattern at a time, and each edge
carries the author's spelling of the pattern that produced it (`LINK_DOCUMENTS_CYPHER`), so a
reader can tell which anchor reaches code. The previous edges are released in the same statement
that writes the new ones. `_link_and_record` links one entry and records what it reached;
`rebind_all_knowledge` relinks a project after an analysis; `link_knowledge_for_entities` relinks
the entries whose patterns can reach entities that have just been written. The writers of entries
live in `graph_service.domain.knowledge.entries`.
"""

from __future__ import annotations

import logging
import time
from dataclasses import replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from graph_service.domain.fqn import qualify_fqn
from graph_service.domain.knowledge.counting import (
    _COLLECT_CONTAINER_BODIES,
    _NOT_A_MEMBER_OF_A_MATCHED_CONTAINER,
    BASE_TEXT_INDEX_HINT,
    PROJECT_INDEX_HINT,
    _branches_carrying,
    _count_normalised_matches,
    _counted_within,
)
from graph_service.domain.knowledge.queries import (
    _RELEASE_PREVIOUS_LINKS,
    BOUND_PATTERN_COUNTS_CYPHER,
    COUNT_DOCUMENTS_EDGES_CYPHER,
    RELEASE_DOCUMENTS_CYPHER,
)
from graph_service.domain.knowledge.rows import _parse_tags
from graph_service.domain.pattern_bindings import (
    BOUND,
    COUNT_UNKNOWN,
    INVALID_PATTERN,
    MAX_PATTERN_MATCHES,
    NO_MATCH,
    PATTERN_BINDINGS,
    SEVERED,
    TOPIC_WORD,
    UNKNOWN,
    LinkOutcome,
    PatternBinding,
    classify,
    normalise_with_verdicts,
    parse_bindings,
    reusable_topic_counts,
    unusable_patterns,
)
from graph_service.domain.pattern_matching import mandatory_literal
from graph_service.domain.pattern_matching import normalize_pattern_for_match as _normalize_pattern_for_match
from graph_service.domain.rebind_budget import REBIND_BUDGET_S

if TYPE_CHECKING:
    from graph_service.repository import Neo4jRepository

logger = logging.getLogger(__name__)


#: Build the ``:DOCUMENTS`` edges, one pattern at a time, and stamp each edge with the
#: AUTHOR's spelling of the pattern that produced it.
#:
#: Per-pattern rather than one `OR` over every regex, and that is the whole point: an edge
#: that cannot name its producer cannot be judged. With the stamp, "which of my anchors is
#: actually reaching code" is a cheap aggregation over edges that stays true after a
#: re-analysis severs some of them — where a count cached on the entry would go on claiming
#: links that no longer exist.
#:
#: ``MERGE`` rather than ``CREATE`` because two patterns may reach the same entity; the list
#: then carries both and ``count(DISTINCT n)`` still reports one link, not two.
def _link_documents_cypher(hint: str) -> str:
    """The linking query, pinned to the plan ``hint`` names — see :data:`TEXT_INDEX_HINT`."""
    return (
        "MATCH (k:KnowledgeEntry {fqn: $k_fqn}) "
        + _RELEASE_PREVIOUS_LINKS
        + "UNWIND range(0, size($regexes) - 1) AS i "
        "WITH k, $regexes[i] AS rx, $patterns[i] AS pattern, $lits[i] AS lit "
        # Same prefilter, and the same plan pinning, as the count that admitted this pattern —
        # see `_COUNT_MATCHES_CYPHER` and :data:`TEXT_INDEX_HINT`.
        "MATCH (n:Entity:BaseEntity {project_id: $pid}) " + hint
        + "WHERE NOT n:KnowledgeEntry AND NOT n:Convention "
        # ``CONTAINS lit`` and NOT ``(lit = '' OR n.fqn CONTAINS lit)``. The two say the same
        # thing and cost 194x apart: a disjunction stops the planner turning CONTAINS into
        # ``NodeIndexContainsScan``, so it falls back to a full scan and the prefilter buys
        # nothing. Measured by f2 — 0.14 s against 27.11 s — and reproduced here as "1.0x
        # speedup" before the form was corrected. ``CONTAINS ''`` is true of every string, so a
        # pattern with no safe literal behaves exactly as it did, with the plan intact.
        "AND n.fqn CONTAINS lit AND n.fqn =~ rx "
        # Same rule as the count that admitted this pattern — see `_COUNT_MATCHES_CYPHER`. If the
        # two ever disagree, a pattern passes the guard on the collapsed count and then writes
        # edges to every member, which is the state this change exists to end.
        "WITH k, pattern, collect(n) AS ns "
        "WITH k, pattern, ns, " + _COLLECT_CONTAINER_BODIES
        + "UNWIND ns AS n "
        "WITH k, pattern, n, mods, dirs WHERE " + _NOT_A_MEMBER_OF_A_MATCHED_CONTAINER + " "
        "MERGE (k)-[r:DOCUMENTS]->(n) "
        "SET r.patterns = CASE "
        "WHEN r.patterns IS NULL THEN [pattern] "
        "WHEN pattern IN r.patterns THEN r.patterns "
        "ELSE r.patterns + pattern END "
        # Per pattern, WHAT it reached — the author is the only one who can judge whether
        # thirteen entities across four services are one subject, and until now nothing told
        # them there were thirteen. Free: these are the nodes the MERGE above just wrote to,
        # so nothing is re-matched and nothing is re-scanned. A rescan of this shape on the
        # READ path took Neo4j to 89 % of its heap.
        "WITH pattern, collect(DISTINCT n) AS ns "
        "WITH collect({pattern: pattern, bound: size(ns), "
        "examples: [x IN ns[0..3] | x.fqn]}) AS per_pattern, collect(ns) AS node_lists "
        # The total must be counted over the UNION, not summed from the rows above: two
        # patterns may bind the same entity, and `linked_count` has always meant distinct
        # entities. Flatten, then let Neo4j deduplicate.
        "WITH per_pattern, reduce(acc = [], l IN node_lists | acc + l) AS flat "
        "UNWIND flat AS n "
        "RETURN per_pattern, count(DISTINCT n) AS linked"
    )


LINK_DOCUMENTS_CYPHER = _link_documents_cypher(BASE_TEXT_INDEX_HINT)
LINK_DOCUMENTS_NO_LITERAL_CYPHER = _link_documents_cypher(PROJECT_INDEX_HINT)


def _bound_examples(rows: list[dict[str, Any]]) -> tuple[tuple[str, tuple[str, ...]], ...]:
    """Examples per bound pattern, out of what :data:`LINK_DOCUMENTS_CYPHER` returned.

    Tolerant by design, and the direction of the tolerance is the point: a row this
    function cannot read produces NO entry, never an empty one. "We did not report
    examples for this pattern" and "this pattern reached nothing" lead to opposite
    repairs, and only the second is worth telling an author about — which the dead-anchor
    report already does, from the verdict rather than from here.

    A graph-service that predates the per-pattern rows answers with `linked` alone; this
    then returns nothing at all and every count above it keeps working.
    """
    if not rows:
        return ()
    raw = rows[0].get("per_pattern")
    if not isinstance(raw, list):
        return ()
    out: list[tuple[str, tuple[str, ...]]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        pattern = str(item.get("pattern", ""))
        if not pattern:
            continue
        examples = item.get("examples")
        if not isinstance(examples, list):
            continue
        out.append((pattern, tuple(str(x) for x in examples if x)))
    return tuple(out)


async def _release_links(repo: Neo4jRepository, knowledge_fqn: str, *, held: list[str]) -> int:
    """Take the entry's previous links away in one statement, but for what ``held`` keeps."""
    rows = await repo.query(RELEASE_DOCUMENTS_CYPHER, k_fqn=knowledge_fqn, held=held)
    return int(rows[0].get("linked", 0)) if rows else 0


async def _links_now(repo: Neo4jRepository, project_id: str, knowledge_fqn: str) -> int:
    """How many entities the entry is linked to, read back from the store."""
    rows = await repo.query(COUNT_DOCUMENTS_EDGES_CYPHER, fqn=knowledge_fqn, pid=project_id)
    return int(rows[0].get("linked", 0)) if rows else 0


async def _link_to_entities(
    repo: Neo4jRepository,
    project_id: str,
    knowledge_fqn: str,
    patterns: list[str],
    *,
    count_cache: dict[str, int] | None = None,
    overlay_cache: dict[str, Any] | None = None,
    counted_on: dict[str, str] | None = None,
) -> LinkOutcome:
    """Link a knowledge entry to entities matching FQN patterns, and say what each did.

    ``counted_on`` names, per regex, the date of a count the background pass REUSED rather than
    took (see :func:`reusable_topic_counts`); every other count is dated now.

    Patterns may use glob syntax (``**``, ``*``, ``?``) or regex. A pattern that matches more
    than :data:`MAX_PATTERN_MATCHES` entities is dropped — it is a topic word, not a precise
    reference (see the constant).

    Returns a :class:`LinkOutcome` rather than a bare count. The count alone was the defect:
    it answers "did ANY anchor land", and 412 of this project's 919 entries with patterns had
    a dead anchor while answering yes. Every verdict here is computed anyway — the counts
    behind the precision guard ARE the diagnosis — and used to be thrown away one line after
    being taken.

    The entry's previous links are replaced INSIDE the statement that writes the new ones
    (:data:`_RELEASE_PREVIOUS_LINKS`, ADR-193): a reader sees the old set or the new, and a link
    statement that fails changes nothing — the outcome then carries the cause and counts the links
    the entry kept. A pattern whose count could not be read keeps the links it had.

    What it does not do: survive a store that answers neither the link nor the count of what is
    linked. That raises: a number made up for the receipt would read as the entry's reach.
    """
    if not patterns:
        return LinkOutcome(await _release_links(repo, knowledge_fqn, held=[]))

    # Normalise patterns: bare strings → substring regex, globs → anchored regex, explicit
    # anchors → power-user passthrough. The original travels next to the regex because every
    # reader downstream — the log line, the stamp on the edge, the report to the author —
    # speaks in the spelling the author used, not in the regex it became.
    normalised, bindings = normalise_with_verdicts(patterns)
    if not normalised:
        return LinkOutcome(await _release_links(repo, knowledge_fqn, held=[]), tuple(bindings))

    # How many entities each pattern would match — so an over-broad one is dropped rather
    # than allowed to flood the graph with noise edges.
    # An unreadable count arrives as COUNT_UNKNOWN and classifies as UNKNOWN, NOT as "matched
    # nothing": the two lead to opposite repairs. Per pattern, so one pattern that could not be
    # counted leaves its neighbours' verdicts — and their links — alone.
    counted = await _count_normalised_matches(
        repo, project_id, normalised, context=knowledge_fqn, cache=count_cache,
    )

    kept_regexes: list[str] = []
    kept_patterns: list[str] = []
    dropped: list[str] = []
    held: list[str] = []
    counted_now = _rebind_now().isoformat()
    reused = counted_on or {}
    for (original, regex), cnt in zip(normalised, counted, strict=True):
        verdict = classify(cnt)
        # A count that could not be read was not taken, so it carries no date.
        dated = reused.get(regex, counted_now) if cnt >= 0 else ""
        bindings.append(PatternBinding(original, cnt, verdict, counted_at=dated))
        if verdict == TOPIC_WORD:
            dropped.append(f"{original} ({cnt})")
        elif verdict == BOUND:
            kept_regexes.append(regex)
            kept_patterns.append(original)
        elif verdict == UNKNOWN:
            held.append(original)

    # A pattern that matches nothing in the base may match on a branch: say which, so the author is
    # not sent to repair a correct pattern (see `_branches_carrying`).
    on_branches = await _branches_carrying(
        repo, project_id,
        [(original, regex) for (original, regex), cnt in zip(normalised, counted, strict=True)
         if classify(cnt) == NO_MATCH],
        cache=overlay_cache,
    )
    if on_branches:
        bindings = [
            replace(b, on_branches=tuple(on_branches[b.pattern]))
            if b.verdict == NO_MATCH and b.pattern in on_branches else b
            for b in bindings
        ]

    ordered = _in_author_order(patterns, bindings)

    if dropped:
        logger.info(
            "Knowledge %s: dropped %d over-broad affected_pattern(s) (>%d matches): %s",
            knowledge_fqn, len(dropped), MAX_PATTERN_MATCHES, ", ".join(dropped),
        )
    if not kept_regexes:
        return LinkOutcome(await _release_links(repo, knowledge_fqn, held=held), ordered)

    # One query per entry, through the text index only when EVERY kept pattern carries a literal.
    # Splitting the entry by plan would cost `linked` its meaning — a distinct count over the
    # union, and two patterns may reach the same entity — so an entry with one literal-less
    # pattern is linked whole through the project seek: a few entries paying the slower plan,
    # never a wrong count.
    lits = [mandatory_literal(rx) or "" for rx in kept_regexes]
    try:
        rows = await repo.query(
            LINK_DOCUMENTS_CYPHER if all(lits) else LINK_DOCUMENTS_NO_LITERAL_CYPHER,
            pid=project_id,
            k_fqn=knowledge_fqn,
            regexes=kept_regexes,
            patterns=kept_patterns,
            lits=lits,
            held=held,
        )
    except Exception as exc:
        logger.warning(
            "Entity linking failed for %s; the entry keeps the links it had",
            knowledge_fqn,
            exc_info=True,
        )
        return LinkOutcome(
            await _links_now(repo, project_id, knowledge_fqn), ordered,
            error=f"{type(exc).__name__}: {exc}",
        )

    linked = int(rows[0].get("linked", 0)) if rows else 0
    if held:
        # The statement counts what it wrote; the edges an unknown pattern kept are the entry's too.
        linked = await _links_now(repo, project_id, knowledge_fqn)
    logger.info(
        "Linked knowledge %s to %d entities (%d pattern(s) kept, %d dropped)",
        knowledge_fqn, linked, len(kept_regexes), len(dropped),
    )
    return LinkOutcome(linked, ordered, _bound_examples(rows))


async def resolve_pattern_bindings(
    repo: Neo4jRepository,
    project_id: str,
    knowledge_fqn: str,
    patterns: list[str],
    *,
    stored: object = None,
) -> list[PatternBinding]:
    """What each of this entry's anchors is doing RIGHT NOW, and why.

    **What it does not do: it never measures an anchor.** Counting a pattern's matches is a
    regex over every entity in the project (:data:`_COUNT_MATCHES_CYPHER`), and a READ may not
    spend work proportional to the project's size. An anchor no source below explains is
    reported :data:`UNKNOWN` / :data:`COUNT_UNKNOWN` — "nobody has evaluated this one yet" —
    which is deliberately NOT ``is_dead``: nothing was measured, so nothing is claimed, and the
    author is not sent to repair a pattern that may be perfectly good. The anchors panel renders
    that state; it must never read as a clean bill.

    That restraint is why the limit is stated here rather than in a report. Measured on the
    live installation 2026-09-07: this function counted on every ``get_knowledge``, eleven of
    those scans ran concurrently (6.6-87.1 s each), Neo4j reached 89 % of its heap, the
    gateway's ``gateway.graph`` breaker opened, and every knowledge WRITE returned 503 for
    ~30 s. The scans starved the background rebind — the one thing that ends them — so the
    diagnostic was preventing its own cure.

    Two sources, in the order a reader would trust them, both already written down:

    1. **The edges.** A pattern that explains at least one ``:DOCUMENTS`` edge is bound, full
       stop. This is the only source that survives a re-analysis honestly.
    2. **The stored decision.** For a pattern with no edges, why the linker refused it —
       already computed, free to read. A stored ``linked`` verdict beside zero edges is not a
       contradiction to hide: it is :data:`SEVERED`, and it is the one state whose repair is
       "re-link", not "fix your pattern".

    The measuring belongs to the WRITE and to the background pass, where it is paid once per
    entry instead of once per read: every path that sets ``affected_patterns`` records a
    verdict through :func:`_link_and_record`, and :func:`rebind_all_knowledge` — least-recently
    -bound first, one shared count cache, under :data:`REBIND_BUDGET_S` — drains the entries
    written before that was true. An entry can therefore stay ``UNKNOWN`` until a write or a
    rebind reaches it, and saying so is the point.
    """
    # Accept the short fqn every surface prints — see `qualify_fqn`.
    knowledge_fqn = qualify_fqn(project_id, knowledge_fqn)
    if not patterns:
        return []

    bound: dict[str, int] = {}
    try:
        for row in await repo.query(BOUND_PATTERN_COUNTS_CYPHER, fqn=knowledge_fqn):
            bound[str(row.get("pattern", ""))] = int(row.get("bound", 0) or 0)
    except Exception:
        logger.warning(
            "Could not read bound patterns for %s", knowledge_fqn, exc_info=True,
        )

    decided = {b.pattern: b for b in parse_bindings(stored)}
    # Decided without asking the graph, and asked FIRST: `count_pattern_matches` reports an
    # unusable pattern as 0 matches — right for its own purpose and wrong here, because 0
    # renders as "the code moved" and this string never was a pattern. Two diagnoses, two
    # different places to send the author.
    unusable = unusable_patterns(patterns)

    resolved: list[PatternBinding] = []
    for pattern in patterns:
        edges = bound.get(pattern, 0)
        if not edges and pattern in unusable and pattern not in decided:
            resolved.append(PatternBinding(pattern, 0, INVALID_PATTERN))
        elif edges:
            # The count the linker took is still the honest answer for "how broad is this",
            # and it is only ever >= the number of edges it produced.
            matched = decided[pattern].matched if pattern in decided else edges
            resolved.append(PatternBinding(pattern, matched, BOUND))
        elif pattern in decided:
            was = decided[pattern]
            verdict = SEVERED if was.verdict == BOUND else was.verdict
            resolved.append(PatternBinding(pattern, was.matched, verdict, was.on_branches))
        else:
            # No edge, no recorded decision, and it IS a usable pattern: nothing has ever
            # evaluated it. Say that, rather than measuring it here — see this function's
            # opening paragraph for what the measuring cost when it lived on this path.
            resolved.append(PatternBinding(pattern, COUNT_UNKNOWN, UNKNOWN))
    return resolved


#: ``REBIND_BUDGET_S`` — the pass's own wall-clock, shared with the convention rebind — lives in
#: :mod:`graph_service.domain.rebind_budget`, with its measured history.

_STORE_BINDINGS_CYPHER = (
    "MATCH (k:KnowledgeEntry {fqn: $fqn}) "
    f"SET k.{PATTERN_BINDINGS} = $bindings, "
    # WHEN the decision was taken, beside WHAT it was. The pass runs least-recently-bound first,
    # so a pass that DOES get cut short advances a frontier instead of redoing its own prefix.
    # With the fqn TEXT index the whole pass fits its budget and the ordering is merely sensible;
    # without it the ordering is the difference between converging and never reaching 92 % of the
    # base at all. See ``rebind_all_knowledge``.
    "k.bound_at = toString(datetime()) "
    "RETURN 1 AS ok"
)


async def _link_and_record(
    repo: Neo4jRepository,
    project_id: str,
    knowledge_fqn: str,
    patterns: list[str],
    *,
    count_cache: dict[str, int] | None = None,
    overlay_cache: dict[str, Any] | None = None,
    counted_on: dict[str, str] | None = None,
) -> LinkOutcome:
    """Link, then write the linker's decision onto the entry.

    The single entry point for the three write paths (create, update, merge), so a path
    cannot link without recording why — the asymmetry that let the incremental linker
    disagree with the writer in the first place.

    What is stored is the DECISION, not a cached link count: the edges answer "what is bound
    now", and a re-analysis can sever them without anyone rewriting the entry. Two questions,
    two homes, said out loud so the next reader does not merge them.
    """
    outcome = await _link_to_entities(
        repo, project_id, knowledge_fqn, patterns,
        count_cache=count_cache, overlay_cache=overlay_cache, counted_on=counted_on,
    )
    try:
        await repo.query(
            _STORE_BINDINGS_CYPHER, fqn=knowledge_fqn, bindings=outcome.as_json(),
        )
    except Exception:
        # The entry and its edges are already written; failing the whole call over the
        # explanation would trade a complete write for a lost one.
        logger.warning(
            "Could not store pattern bindings for %s", knowledge_fqn, exc_info=True,
        )
    return outcome


def _in_author_order(
    patterns: list[str], bindings: list[PatternBinding],
) -> tuple[PatternBinding, ...]:
    """Verdicts back in the order the author wrote their patterns.

    Normalisation splits the list into usable and unusable halves, so without this the
    report would read in an order nobody chose — and the author matches it against the
    `affected_patterns` they typed.
    """
    by_pattern = {b.pattern: b for b in bindings}
    ordered = [by_pattern[p] for p in patterns if p in by_pattern]
    seen = {p for p in patterns}
    ordered.extend(b for b in bindings if b.pattern not in seen)
    return tuple(ordered)


def _rebind_now() -> datetime:
    """The one clock that dates a pattern count — a seam, so a test can pin it."""
    return datetime.now(UTC)


async def rebind_all_knowledge(
    repo: Neo4jRepository,
    project_id: str,
) -> dict[str, Any]:
    """Re-link all active knowledge entries using their stored affected_patterns.

    Called after analysis completion (especially after filesystem scan)
    to pick up newly created entities (e.g. File nodes for non-code files).
    Skips soft-deleted entries.
    """
    # Ordered by staleness, so that a pass which does not finish still makes progress.
    #
    # The caller is a Temporal activity with a two-minute budget that swallows its own failure
    # as "(non-critical)". Measured on this project 2026-08-23: the counting half alone costs
    # 1.59 s per entry — 26 minutes for 991 entries — so the activity is killed having reached
    # about 75 of them, roughly 8 %, and says nothing.
    #
    # Unordered, Neo4j hands back the same entries in the same order every run, so the same 8 %
    # were rebound over and over and the remaining 92 % kept whatever bindings they were born
    # with, forever. That is not a slow convergence, it is none: entries written in April still
    # carried no ``pattern_bindings`` in August, and 11 of them sat at zero edges while their
    # anchors matched live code (``AgentRpcDispatcher`` — 8 matches, well under the guard's cap).
    #
    # Least-recently-bound first turns that into a rotating frontier: a truncated run advances
    # the entries nobody has reached rather than redoing its own prefix. Entries with no binding
    # record at all sort first — they have never been evaluated by the current rules.
    #
    # The CONTAINS prefilter once brought the whole pass to ~26 s. It did not stay there: the text
    # index it read filled up with branch overlays, and on 2026-09-29 this project's pass covered
    # 184 of 1 949 entries in its budget — so the ordering is load-bearing, not merely sensible.
    # Counts now read the base-only index (`BASE_TEXT_INDEX_HINT`) and skip recounting patterns
    # stored far over the cap (`reusable_topic_counts`); "least recently decided first" stays
    # because the next growth that outruns the budget will not announce itself either.
    rows = await repo.query(
        "MATCH (k:KnowledgeEntry {project_id: $pid}) "
        "WHERE k.affected_patterns IS NOT NULL AND k.deleted_at IS NULL "
        "RETURN k.fqn AS fqn, k.affected_patterns AS patterns, "
        f"k.{PATTERN_BINDINGS} AS bindings, k.bound_at AS bound_at "
        "ORDER BY k.pattern_bindings IS NOT NULL, coalesce(k.bound_at, '')",
        pid=project_id,
    )
    # Two different things, deliberately not summed into one denominator.
    #
    # COVERAGE is about entries this pass could have processed. Entries carrying an EMPTY
    # ``affected_patterns`` are not a coverage gap — there is nothing to bind, and no future
    # pass will change that. Counting them as "not reached" made a completely successful run
    # (967 of 967) report ``967 of 994`` with a warning, and the warning's advice — "the next
    # run advances the frontier" — was false for exactly those 27.
    #
    # But they must not vanish into a tidier denominator either. Measured 2026-08-23: all 27
    # hold zero :DOCUMENTS edges, and among them are three ``decision`` and two ``procedure``
    # entries — the types written specifically to be delivered. They reach no hook and no
    # agent, and silencing the number would turn a visible problem into an invisible one.
    #
    # So: coverage over what is bindable, and the anchorless said separately and by name.
    bindable = [r for r in rows if r.get("fqn") and _parse_tags(r.get("patterns", "[]"))]
    anchorless = len(rows) - len(bindable)
    available = len(bindable)

    total_bound = 0
    entry_count = 0
    # One cache for the whole pass: 991 entries carry 6 395 pattern occurrences over 3 456
    # distinct patterns, so without it nearly half the scans are repeats of an answer we
    # already have. Scoped to the pass because between passes the graph moves.
    count_cache: dict[str, int] = {}
    # The branch-overlay answers for `no_match` patterns, memoised for the pass like the counts.
    overlay_cache: dict[str, Any] = {}
    # Counts this pass took from what was stored instead of asking the graph, with the date each
    # was really taken on — see `reusable_topic_counts`. 64 of 96 seconds of one measured pass
    # went to recounting patterns 20x over the cap, only to drop them again.
    counted_on: dict[str, str] = {}
    now = _rebind_now()
    deadline = time.monotonic() + REBIND_BUDGET_S
    for row in bindable:
        # Stop CLEANLY when the budget is spent, rather than being killed mid-pass.
        #
        # Being killed is what hid this for months: the caller swallows the failure as
        # "(non-critical)", so a rebind that reached 8 % of the entries produced no log line at
        # all — not a warning, not a partial count, nothing. Returning under our own budget
        # means the caller always gets an answer, and the answer always states its coverage.
        if time.monotonic() >= deadline:
            break
        fqn = str(row.get("fqn", ""))
        patterns = _parse_tags(row.get("patterns", "[]"))
        for regex, (known, dated) in reusable_topic_counts(
            parse_bindings(row.get("bindings")), bound_at=str(row.get("bound_at") or ""), now=now,
        ).items():
            if regex not in count_cache:
                count_cache[regex] = known
                counted_on[regex] = dated
        # The budget above is checked between entries, and one entry can outlast what is left —
        # with the index unpinned a count on big-crm was 0.33 s, and one ``.*`` never
        # finished at all. Counting is ~91 % of an entry's cost and touches nothing, so it runs
        # FIRST, one pattern at a time, each bounded by its own time and by what is left of the
        # pass. An entry whose counts do not fit is not started: its edges stay as they were,
        # and the next pass, least-recently-bound first, begins there.
        if not await _counted_within(
            repo, project_id, patterns, cache=count_cache, deadline=deadline, context=fqn,
        ):
            break
        # Through the recording helper: the full rebind runs after every analysis, so it is
        # what keeps the stored decision in step with a graph that just changed — and the
        # incremental linker reads exactly that decision.
        total_bound += (
            await _link_and_record(
                repo, project_id, fqn, patterns,
                count_cache=count_cache, overlay_cache=overlay_cache, counted_on=counted_on,
            )
        ).linked
        entry_count += 1

    # Report COVERAGE, not just work done. The caller is an activity that swallows its own
    # failure as "(non-critical)", so a rebind killed at 8 % logged the same shape of success
    # line as one that finished — "Rebound 75 entries" reads fine until you know there were 991.
    # An operator could not tell the difference, and for months nobody did.
    logger.info(
        "Rebound %d of %d knowledge entries for project %s: %d total links",
        entry_count, available, project_id, total_bound,
    )
    if entry_count < available:
        logger.warning(
            "Knowledge rebind covered %d of %d entries for project %s — the remaining %d keep "
            "the bindings they already had. Least-recently-bound entries are processed first, "
            "so the next run advances the frontier.",
            entry_count, available, project_id, available - entry_count,
        )
    if anchorless:
        # NOT a coverage gap: these will never be delivered by any hook, and no rebind can
        # change it. Said out loud because the alternative is a quieter log and 27 entries
        # nobody knows about.
        logger.info(
            "%d knowledge entries in project %s carry no affected_patterns and will not be "
            "delivered to any file — they are reachable only by explicit search.",
            anchorless, project_id,
        )
    return {
        "entries_processed": entry_count,
        "entries_available": available,
        "total_links": total_bound,
    }


# One round-trip for the whole knowledge base: patterns are carried in as
# (entry, regex, pattern) triples and matched by Neo4j, so the regex semantics stay
# identical to the full rebind instead of being re-implemented in Python.
#
# The `pattern` beside the `regex` is the author's spelling, stamped onto the edge exactly
# as `LINK_DOCUMENTS_CYPHER` does. Two linkers writing the same edge with different amounts
# of provenance would make "which anchor produced this" depend on which one ran last.
SCOPED_LINK_CYPHER = (
    # Only the re-evaluated entities lose their links, and they lose them INSIDE the statement that
    # links them again (ADR-193): until 2026-10-01 one statement unlinked the edited file and the
    # next relinked it, and a read in between found no knowledge on the file just saved. Every other
    # DOCUMENTS edge in the project is left alone. Runs with an empty `$pairs` too: the unlink
    # still happens, and nothing is linked.
    "CALL () { UNWIND $scope_fqns AS f "
    "MATCH (:Entity {fqn: f})<-[old:DOCUMENTS]-(:KnowledgeEntry {project_id: $pid}) DELETE old } "
    "UNWIND $pairs AS pair "
    "MATCH (k:KnowledgeEntry {fqn: pair.k_fqn}) "
    "MATCH (n:Entity {project_id: $pid}) "
    "WHERE n.fqn IN $scope_fqns "
    "AND NOT n:KnowledgeEntry AND NOT n:Convention "
    "AND n.fqn =~ pair.regex "
    # The scope of one edited file holds BOTH its module node and the functions and classes
    # defined in it, so the module-collapse belongs here too. Without it this linker writes
    # member edges the full rebind would not, and "which anchor produced this edge" starts
    # depending on which linker ran last — the defect this file already carries a gate for.
    "WITH k, pair, collect(n) AS ns "
    "WITH k, pair, ns, " + _COLLECT_CONTAINER_BODIES
    + "UNWIND ns AS n "
    "WITH k, pair, n, mods, dirs WHERE " + _NOT_A_MEMBER_OF_A_MATCHED_CONTAINER + " "
    "MERGE (k)-[r:DOCUMENTS]->(n) "
    "SET r.patterns = CASE "
    "WHEN r.patterns IS NULL THEN [pair.pattern] "
    "WHEN pair.pattern IN r.patterns THEN r.patterns "
    "ELSE r.patterns + pair.pattern END "
    # Count EDGES, not matched pairs: an entry whose two patterns both hit the
    # same entity MERGEs ONE edge but yields two rows, and reporting "2 links"
    # for one link is how a metric starts lying.
    "RETURN count(DISTINCT [k.fqn, n.fqn]) AS linked"
)


async def link_knowledge_for_entities(
    repo: Neo4jRepository,
    project_id: str,
    fqns: list[str],
) -> dict[str, Any]:
    """Re-link active knowledge entries to a bounded set of entities.

    The counterpart of :func:`rebind_all_knowledge` for the incremental path:
    a file edited (or created) between full analyses gets its nodes rebuilt,
    and this is what re-attaches the knowledge that documents them. Entries
    are matched by their stored ``affected_patterns``, exactly as in a full
    rebind — only the candidate entities are restricted to *fqns*.

    "Exactly as in a full rebind" used to be false, and AF-210 is the measurement: the
    precision guard lives in :func:`_link_to_entities`, this path never applied it, and it
    runs on EVERY file edit. On this project's own base a pattern the write path refuses —
    ``.*chat.*``, 568 matches against a cap of 30 — explained 44 of one entry's 65 edges,
    written here. Which anchors an entry had therefore depended on which linker ran last.

    The guard's DECISION is read off the entry (``pattern_bindings``) rather than recomputed:
    a project-wide count for every distinct pattern in the base is a regex scan over every
    entity, and this path answers a file save. The decision is refreshed by every write and
    by the full rebind that follows each analysis — i.e. exactly when the graph changes
    underneath it. An entry with nothing on record binds as before, so entries written before
    the property existed keep working.

    Only the guard's refusal is honoured (``PatternBinding.is_refused``). A stored
    ``no_match`` is not a decision but a measurement of the graph the entry was written
    against, and the file this path is re-linking may be the very one it was waiting for —
    written in advance, or merged in from a branch (ADR-134). Refusing it kept such a file
    unreached until the next full analysis.

    ## What it leaves stale

    The stored verdict of a pattern bound here still says ``no_match`` until the next write or
    full rebind: this path counts nothing project-wide. Readers therefore take an edge over the
    stored verdict — `resolve_pattern_bindings` does.
    """
    # Accept the short fqn every surface prints — see `qualify_fqn`.
    fqns = [qualify_fqn(project_id, f) for f in fqns]
    if not fqns:
        return {"entries_processed": 0, "total_links": 0}

    rows = await repo.query(
        "MATCH (k:KnowledgeEntry {project_id: $pid}) "
        "WHERE k.affected_patterns IS NOT NULL AND k.deleted_at IS NULL "
        f"RETURN k.fqn AS fqn, k.affected_patterns AS patterns, "
        f"k.{PATTERN_BINDINGS} AS bindings",
        pid=project_id,
    )

    pairs: list[dict[str, str]] = []
    entry_count = 0
    for row in rows:
        fqn = row.get("fqn", "")
        patterns = _parse_tags(row.get("patterns", "[]"))
        if not fqn or not patterns:
            continue
        refused = {b.pattern for b in parse_bindings(row.get("bindings")) if b.is_refused}
        safe = [
            (pat, normalized)
            for pat in patterns
            if pat not in refused
            and (normalized := _normalize_pattern_for_match(pat)) is not None
        ]
        if not safe:
            continue
        pairs.extend(
            {"k_fqn": fqn, "regex": regex, "pattern": pat} for pat, regex in safe
        )
        entry_count += 1

    result = await repo.query(
        SCOPED_LINK_CYPHER, pid=project_id, scope_fqns=fqns, pairs=pairs,
    )
    linked = int(result[0].get("linked", 0)) if result else 0

    logger.info(
        "Scoped knowledge link: %d entries over %d entities → %d links (project %s)",
        entry_count, len(fqns), linked, project_id,
    )
    return {"entries_processed": entry_count, "total_links": linked}
