"""How many code entities a knowledge entry's patterns reach, counted without writing anything.

One pattern per query, each pinned to the index its literal allows and bounded by
:data:`PATTERN_COUNT_BUDGET_S`: a count that cannot finish is left out and read as "not counted",
never as "matched nothing". The overlay counts say which live branches hold code a pattern names.
Linking (`graph_service.domain.knowledge`) reads these counts before it writes any edge.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from ai_council_shared.branch_vocabulary import BRANCH_STATUS_ACTIVE
from ai_council_shared.overlays import branch_overlay_key, overlay_project_id

from graph_service.domain.pattern_bindings import COUNT_UNKNOWN, MAX_PATTERN_MATCHES
from graph_service.domain.pattern_matching import mandatory_literal
from graph_service.domain.pattern_matching import normalize_pattern_for_match as _normalize_pattern_for_match

if TYPE_CHECKING:
    from graph_service.repository import Neo4jRepository

logger = logging.getLogger(__name__)


#: The precision guard's threshold now lives beside the rule that applies it
#: (`graph_service.domain.pattern_bindings`), because three linkers have to agree on where
#: the line falls. Kept reachable under the old name for the call sites and gates that
#: already read it from here.
_MAX_PATTERN_MATCHES = MAX_PATTERN_MATCHES


#: How many entities each normalised pattern matches. Shared by the linking guard above
#: and by the ticket-link diagnosis (AF-69), which has to explain why a pattern produced
#: no link: "matched nothing" and "matched too much and was dropped" are different
#: failures with different fixes, and only this count separates them. Kept in one place so
#: the explanation cannot drift from the decision it explains.
#: A module's MEMBERS are not the module, and one rule says so wherever a pattern meets the
#: graph.
#:
#: Measured 2026-08-23 on this project's base: an author writing ``state_service.servicer`` —
#: a module path, and exactly what they meant — matched 350 entities, because the substring
#: normalisation also catches every function, endpoint and class defined inside that module.
#: ``claude_code_runner`` matched 279 the same way and was recorded ``topic_word``: over the
#: cap of 30, dropped, the entry delivering nothing through that anchor. The author was not
#: careless; "module" in their head and "module" in the graph are different objects, and the
#: graph counts 349 members per module.
#:
#: There is no containment EDGE to lean on — a ``:PythonModule`` holds only ``IMPORTS`` and
#: ``MAPPED_TO`` — so membership is read off the FQN, which is
#: ``<project>::<kind>/<dotted-or-path body>``. A member's body is the module's body plus a
#: dotted suffix, and nothing else in the graph has that shape: a ``:File`` body carries
#: slashes and cannot start with a dotted module path.
#:
#: What it does NOT do is the point. Collapsing is not a cap: a pattern that is a generic word
#: still matches broadly and is still refused. Measured on the same base:
#:
#:     claude_code_runner              279 → 7     now binds
#:     graph_service.domain.knowledge   61 → 2     now binds
#:     servicer                       2353 → 184   still refused
#:     task                           2531 → 649   still refused
#:
#: So the guard keeps rejecting topic words and stops rejecting module paths, which is the
#: distinction it was always meant to draw.
# An FQN is ``<project>::<kind>/<body>``; everything below reasons about the BODY, because no
# containment edge exists to read membership from — :PythonModule carries only IMPORTS and
# MAPPED_TO, and :Directory carries nothing at all.
_FQN_BODY = "substring({v}.fqn, size(split({v}.fqn, '/')[0]) + 1)"

# A pattern naming a CONTAINER means the container, not everything inside it. Substring matching
# cannot tell the two apart: ``state_service.servicer`` — a module path, and exactly what its
# author meant — matched 350 entities because every function, endpoint and class defined there
# shares the dotted prefix, and ``services/graph-service`` matched 62 because every file under it
# shares the slash prefix. Over the precision guard's cap of 30 such a pattern is not "bound
# broadly", it is DROPPED, so the author who wrote the right thing reached nobody.
#
# Two container kinds, two separators, one rule. Modules nest by '.', directories and packages
# nest by '/', and both are needed: collapsing only modules leaves an architectural note about a
# service undeliverable BY CONSTRUCTION — its natural anchor is the service directory, the graph
# holds 57 files under it, and no pattern the author could have written would fit under the cap.
#
# The separator is load-bearing and not decoration. ``svc.mod`` is a string prefix of
# ``svc.modutils`` and ``graph-service`` of ``graph-service-v2``; those are PEERS, not members.
# Measured on this graph: 84 module pairs where one name prefixes another. Without the trailing
# separator each of those would have had one container swallow its sibling.
_CONTAINER_KINDS = (
    ("mods", "x:PythonModule OR x:TSModule OR x:CodeModule", "."),
    ("dirs", "x:Directory OR x:PythonPackage OR x:TSPackage OR x:CodePackage", "/"),
)

_COLLECT_CONTAINER_BODIES = ", ".join(
    f"[x IN ns WHERE {pred} | " + _FQN_BODY.format(v="x") + f"] AS {alias}"
    for alias, pred, _sep in _CONTAINER_KINDS
) + " "

_NOT_A_MEMBER_OF_A_MATCHED_CONTAINER = " AND ".join(
    f"NOT any(p IN {alias} WHERE "
    + _FQN_BODY.format(v="n")
    + f" STARTS WITH p + '{sep}')"
    for alias, _pred, sep in _CONTAINER_KINDS
)

#: Pins the plan of every query that narrows a pattern by its mandatory literal.
#:
#: ``CONTAINS`` is served by the fqn TEXT index (``idx_fqn_text_entity``, created in
#: ``repository.py``) only when the planner CHOOSES that index, and it stopped choosing it. A
#: ``CONTAINS`` on a parameter gets a default selectivity, so once a database holds enough projects
#: the ``project_id`` RANGE seek looks cheaper — on production, estimate 53 634 rows against the
#: text index's 142 000, actual 176 712 against a few hundred. Measured over big-crm's full
#: corpus, 2026-09-23 (read-only): 1 959 literal-bearing patterns, 325 ms per pattern as planned
#: (196 paired samples, max 4.1 s) against p50 3.6 ms / p99 75 ms / max 3.6 s pinned — ~700 s
#: against 19.6 s, identical counts on every paired sample. The local stand had drifted the same
#: way (89 ms against 18 ms on 70 753 entities), so the plan the 2026-08-23 fix was verified with
#: had quietly stopped being the plan. A hint is a property of the query text; a cost estimate is
#: a property of the data, and the data keeps growing.
#:
#: Only for a pattern that HAS a literal. ``CONTAINS ''`` through the index reads every indexed
#: entity of every project: measured on production at more than 100 s for one pattern, against
#: 0.3 s for the project seek. A pattern with no literal is pinned to that seek instead
#: (:data:`PROJECT_INDEX_HINT`) — left to the planner, the same query text would get whichever of
#: the two plans the estimates favour that day, and one of them is the 100 s one.
#:
#: So every query here exists twice — ``X_CYPHER`` through the text index and ``X_NO_LITERAL_CYPHER``
#: through the project index — built from one text and differing by the hint alone, so the two
#: cannot drift apart. A hint on an index that is missing is NOT an error here: this deployment
#: runs with Neo4j's default ``dbms.cypher.hints_error = false``, so the query plans without the
#: index, answers the same, and is slow — the server says so only as a notification (measured
#: 2026-09-26 on the shipped 5.26.30 image and on the stand). What names a missing index is the
#: repository's bootstrap, whose boot check logs every expected index that is not ONLINE.
TEXT_INDEX_HINT = "USING TEXT INDEX n:Entity(fqn) "

#: The same pinning, through the index that holds only BASE graphs (``idx_fqn_text_base``,
#: ``repository.py``) — for the pattern count and link, which only ever answer about a base
#: ``project_id``. ``idx_fqn_text_entity`` above holds every branch overlay too, and on an install
#: with busy branches the overlays ARE that index: measured 2026-09-29 on the stand, 2.95 of 3.51
#: million entities, so ``CONTAINS 'mcp'`` walked 217 157 entries to keep 3 487 and one count cost
#: up to 4.4 s — ai-council's rebind covered 184 of 1 949 entries in its 100 s. Readers that DO
#: span overlays (`_overlay_matches_cypher`, the path resolver in ``conventions.py``) keep
#: :data:`TEXT_INDEX_HINT`. The node is matched as ``n:Entity:BaseEntity`` so either index may be
#: named by the hint.
BASE_TEXT_INDEX_HINT = "USING TEXT INDEX n:BaseEntity(fqn) "

#: The plan of a pattern with no literal: the RANGE index on ``project_id`` (bootstrap,
#: ``repository.py``), the only index its predicates can use. See :data:`TEXT_INDEX_HINT`.
PROJECT_INDEX_HINT = "USING INDEX n:Entity(project_id) "


def _count_matches_cypher(hint: str) -> str:
    """The per-pattern count behind the precision guard, pinned to the plan ``hint`` names."""
    return (
        "UNWIND range(0, size($regexes) - 1) AS i "
        "WITH i, $regexes[i] AS rx, $lits[i] AS lit "
        # A literal prefilter in front of the regex, and the regex still decides.
        #
        # Neo4j's ``=~`` can use no index — not one of the 44 RANGE indexes on ``fqn`` — so every
        # pattern scans all 55 610 entities. ``CONTAINS`` against a TEXT index is served by
        # ``NodeIndexContainsScan``. Measured in one driver session over the same ten patterns:
        # ``=~`` 2 155 ms, ``CONTAINS`` 230 ms, identical counts — 9.4x, and this half is ~91 % of
        # a rebind's cost.
        #
        # ``$lits[i]`` is a substring every matching FQN MUST contain (``mandatory_literal``), or
        # the empty string when no safe one exists — then the guard below is trivially true, and the
        # pattern is sent the twin pinned to the project seek (see :data:`TEXT_INDEX_HINT`). Narrowing
        # only; the ``=~`` that follows is unchanged, so a wrong prefilter cannot admit anything,
        # only the extractor's contract stops it excluding something.
        "OPTIONAL MATCH (n:Entity:BaseEntity {project_id: $pid}) " + hint
        + "WHERE NOT n:KnowledgeEntry AND NOT n:Convention "
        # ``CONTAINS lit`` and NOT ``(lit = '' OR n.fqn CONTAINS lit)``. The two say the same
        # thing and cost 194x apart: a disjunction stops the planner turning CONTAINS into
        # ``NodeIndexContainsScan``, so it falls back to a full scan and the prefilter buys
        # nothing. Measured by f2 — 0.14 s against 27.11 s — and reproduced here as "1.0x
        # speedup" before the form was corrected. ``CONTAINS ''`` is true of every string, so in
        # the project-seek twin a pattern with no safe literal is decided by the regex alone.
        "AND n.fqn CONTAINS lit AND n.fqn =~ rx "
        # `collect` drops nulls, so a regex that matched nothing yields an empty list and the
        # count below is 0 — the OPTIONAL MATCH contract is unchanged.
        #
        # Counted by list comprehension rather than by UNWIND + count: UNWIND over an empty list
        # produces NO row, and the caller reads this result BY INDEX. A pattern that matches
        # nothing would then take the next pattern's count, which is the silent kind of wrong.
        "WITH i, collect(n) AS ns "
        "WITH i, ns, " + _COLLECT_CONTAINER_BODIES
        + "RETURN i AS idx, size([n IN ns WHERE "
        + _NOT_A_MEMBER_OF_A_MATCHED_CONTAINER
        + "]) AS cnt"
    )


_COUNT_MATCHES_CYPHER = _count_matches_cypher(BASE_TEXT_INDEX_HINT)
_COUNT_MATCHES_NO_LITERAL_CYPHER = _count_matches_cypher(PROJECT_INDEX_HINT)

#: How long ONE pattern's count may take before it is recorded as not countable.
#:
#: A count bounds itself instead of relying on the pass around it, because one pattern can outlast
#: any pass. On big-crm (2026-09-23, read-only) an entry's only pattern was ``.*``: it
#: matches all 176 712 entities, and the container collapse is quadratic in the matches, so the
#: count had not finished after five minutes. The entry had never been decided, so the
#: least-recently-bound order put it FIRST; the activity was killed on it at two minutes, it was
#: never stamped, and the next pass began with it again — zero entries rebound, every pass. The
#: slowest of the other 1 959 counts took 3.6 s pinned; the bound is four times that.
#:
#: A count that hits it is cancelled — the driver closes its connection and Neo4j ends the
#: transaction within a second (measured on the local stand, against a control that kept running
#: when nothing cancelled it) — and the pattern is recorded ``unknown``. That is a fact about the
#: PATTERN, so its entry is still decided and stamped and cannot hold the head of later passes.
#:
#: What it does not bound, and what it gets wrong: a legitimate anchor whose count needs longer —
#: a directory with too many descendants to collapse in time — reads ``unknown`` too, and stays
#: unlinked until its count fits. None of the 1 959 literal-bearing patterns measured came within
#: a quarter of the bound.
PATTERN_COUNT_BUDGET_S = 15.0

_UNCOUNTABLE_WARNING = (
    "Counting pattern %r for %s did not finish within %.0f s: recorded as unknown, not as a "
    "count. A pattern this slow to count almost always matches most of the project (`.*`, "
    "`*.php`) — narrow it to the module, class or file it means"
)


async def _count_one(
    repo: Neo4jRepository,
    project_id: str,
    regex: str,
    *,
    seconds: float,
) -> int | None:
    """One pattern's match count, or ``None`` when it did not finish within ``seconds``.

    Sent the plan its literal allows (:data:`TEXT_INDEX_HINT`). Raises whatever the query raises:
    what a failure MEANS is the caller's to decide, and the two callers decide differently.
    """
    lit = mandatory_literal(regex) or ""
    cypher = _COUNT_MATCHES_CYPHER if lit else _COUNT_MATCHES_NO_LITERAL_CYPHER
    try:
        rows = await asyncio.wait_for(
            repo.query(cypher, pid=project_id, regexes=[regex], lits=[lit]),
            timeout=seconds,
        )
    except TimeoutError:
        return None
    by_index = {int(row.get("idx", -1)): int(row.get("cnt", 0)) for row in rows}
    return by_index.get(0, 0)


async def _count_normalised_matches(
    repo: Neo4jRepository,
    project_id: str,
    normalised: list[tuple[str, str]],
    *,
    context: str,
    cache: dict[str, int] | None = None,
) -> list[int]:
    """Match count per already-normalised pattern, :data:`COUNT_UNKNOWN` where none was read.

    Unknown rather than zero: a failed count and a pattern that matches nothing lead to opposite
    conclusions, and the linker turns the first into "link nothing through this pattern" while
    the diagnosis turns it into a declared ``unknown``.

    One pattern per query, each under :data:`PATTERN_COUNT_BUDGET_S` and sent the plan its literal
    allows. That is what lets one pattern that cannot be counted cost its neighbours nothing: in a
    single query for the whole list, the ``.*`` of production took every count of its entry down
    with it. With the index pinned a count is milliseconds, so the round trips are cheap.

    ``cache`` memoises regex → count for the duration of ONE pass over many entries. A count
    is a property of the pattern and the graph, not of the entry that happens to carry it, so
    within a pass the same regex must give the same answer — and asking twice costs the query
    twice (a scan of the project's entities, for a pattern with no literal).

    Measured on this project 2026-08-23: 991 entries carry **6 395** pattern occurrences but
    only **3 456** distinct patterns — 1.85 duplicates each — and counting is ~91 % of a
    rebind's cost. Deduplicating a pass therefore removes almost half of a 26-minute job for
    nothing but a dictionary. Deliberately per-pass and not global: between passes the graph
    changes, and a stale count is exactly the wrong thing to hand the precision guard.

    What is remembered as unknown, and what is not: a count that ran out of its bound is a fact
    about the PATTERN, so it is cached — asking again within the pass would spend the bound again.
    A count whose query FAILED is not cached: a failure may be transient, and the next entry
    carrying the pattern asks again.
    """
    answered: dict[str, int] = {}
    for pattern, regex in normalised:
        if regex in answered or (cache is not None and regex in cache):
            continue
        try:
            counted = await _count_one(
                repo, project_id, regex, seconds=PATTERN_COUNT_BUDGET_S,
            )
        except Exception:
            logger.warning(
                "Entity pattern count failed for %s (pattern %r may be an invalid regex)",
                context, pattern,
                exc_info=True,
            )
            answered[regex] = COUNT_UNKNOWN
            continue
        if counted is None:
            logger.warning(_UNCOUNTABLE_WARNING, pattern, context, PATTERN_COUNT_BUDGET_S)
            counted = COUNT_UNKNOWN
        answered[regex] = counted
        if cache is not None:
            cache[regex] = counted
    known = cache if cache is not None else {}
    return [answered[rx] if rx in answered else known[rx] for _pattern, rx in normalised]


#: The live branches of a project whose overlay has been computed — the only overlays worth asking.
#: An overlay can outlive its branch (12 of 170 measured), and naming a deleted branch as the place a
#: file lives would send the reader to code that is gone; `overlay_sha` is set when an overlay is
#: written, so a branch without it has nothing to find.
#:
#: Seeks as `branches.DEFAULT_BRANCHES` says (KR-31): 26 719 store accesses a call on the stand when it read every
#: branch of the installation (2026-11-02). Its tag names it to the plan gate.
_BRANCH_OVERLAYS_CYPHER = (
    "// knowledge:branch-overlays\n"
    "MATCH (b:Branch {project_id: $pid}) "
    "USING INDEX SEEK b:Branch(project_id, name) "
    "WHERE b.name IS NOT NULL AND b.status = $active AND coalesce(b.overlay_sha, '') <> '' "
    "RETURN b.repo_id AS repo_id, b.name AS name"
)

def _overlay_matches_cypher(hint: str) -> str:
    """Per pattern, which of the given branch overlays hold a match.

    The SAME literal prefilter, regex and plan pinning (:data:`TEXT_INDEX_HINT`) as
    `_COUNT_MATCHES_CYPHER`, so "the base has none, this branch has one" compares like with like.
    The project index serves ``IN $scopes`` as well as it serves ``= $pid``.
    `$scopes` are composed from `:Branch` nodes with the shared builder, never parsed out of a
    node, and they are branch overlays only: a task overlay is somebody's uncommitted work.
    """
    return (
        "UNWIND range(0, size($regexes) - 1) AS i "
        "WITH i, $regexes[i] AS rx, $lits[i] AS lit "
        "OPTIONAL MATCH (n:Entity) " + hint
        + "WHERE n.project_id IN $scopes AND NOT n:KnowledgeEntry AND NOT n:Convention "
        "AND n.fqn CONTAINS lit AND n.fqn =~ rx "
        "WITH i, collect(DISTINCT n.project_id) AS hit "
        "RETURN i AS idx, hit"
    )


_OVERLAY_MATCHES_CYPHER = _overlay_matches_cypher(TEXT_INDEX_HINT)
_OVERLAY_MATCHES_NO_LITERAL_CYPHER = _overlay_matches_cypher(PROJECT_INDEX_HINT)

#: Key, inside a pass's overlay cache, under which the branch scopes themselves are kept. No
#: regex can equal it: a normalised pattern never starts with a NUL.
_SCOPES_KEY = "\x00scopes"


async def _branches_carrying(
    repo: Neo4jRepository,
    project_id: str,
    unmatched: list[tuple[str, str]],
    *,
    cache: dict[str, Any] | None = None,
) -> dict[str, tuple[str, ...]]:
    """For patterns that match nothing in the base: the live branches whose overlay matches them.

    ## Why it exists

    Knowledge binds to BASE entities only, so a pattern naming a file that exists only on a branch
    is `no_match` — truly. But the advice for `no_match` is the advice for a typo or for code outside
    the analysed snapshot, and on production (2026-09-22) it sent an author to fix three correct
    patterns on files of branch `PROJ-10454` that `search_code` found at once. This names the branch,
    so the renderer can say "nothing to fix here; it binds once the branch reaches the base".

    ## Where it runs, and what it costs

    On the WRITE path only (and the rebind), next to the count that produced the verdict — never on
    a read; `resolve_pattern_bindings` explains why. One query lists the project's branches with a
    computed overlay, and only when some pattern is `no_match`; one more asks their overlays, and
    only when there is one. Both are memoised per pass in ``cache``, as the base counts are.

    ## What it cannot see

    * A branch whose overlay has not been computed yet — its files are nowhere in the graph.
    * A pattern spelled with the repository segment (`ai-council/services/…`): the base is analysed
      from the project root and an overlay from one repository's tree, so such a pattern can miss
      the overlay while the file is there. Patterns without that segment — the documented
      practice — are unaffected.
    * Anything that happened after the verdict was stored. The branches are the ones live when the
      entry was last written or rebound: a verdict stored before this existed carries none (seen
      live 2026-09-23 — two entries anchored on the same branch-only file, one written after the
      deploy with its branches, one before with the plain typo advice), and a branch created or
      merged since is not reflected until the next rebind, which runs after every analysis.

    A failed lookup returns nothing, and the verdict stays the plain `no_match` it was before this
    existed: the lookup can only ever add a branch, never withdraw a diagnosis.
    """
    if not unmatched:
        return {}
    memo: dict[str, Any] = cache if cache is not None else {}
    try:
        scopes = memo.get(_SCOPES_KEY)
        if scopes is None:
            rows = await repo.query(
                _BRANCH_OVERLAYS_CYPHER, pid=project_id, active=BRANCH_STATUS_ACTIVE,
            )
            scopes = {
                overlay_project_id(
                    project_id, branch_overlay_key(str(r["repo_id"]), str(r["name"])),
                ): str(r["name"])
                for r in rows if r.get("repo_id") and r.get("name")
            }
            memo[_SCOPES_KEY] = scopes
        if not scopes:
            return {}
        wanted = [rx for _p, rx in unmatched if rx not in memo]
        lits = {rx: mandatory_literal(rx) or "" for rx in wanted}
        # Two groups, one per plan (see :data:`TEXT_INDEX_HINT`); each answer is keyed back to
        # its own pattern, never by position across the groups.
        for cypher, group in (
            (_OVERLAY_MATCHES_CYPHER, [rx for rx in wanted if lits[rx]]),
            (_OVERLAY_MATCHES_NO_LITERAL_CYPHER, [rx for rx in wanted if not lits[rx]]),
        ):
            if not group:
                continue
            rows = await repo.query(
                cypher,
                scopes=sorted(scopes),
                regexes=group,
                lits=[lits[rx] for rx in group],
            )
            by_index = {int(r.get("idx", -1)): r.get("hit") or [] for r in rows}
            for i, rx in enumerate(group):
                memo[rx] = tuple(sorted({scopes[s] for s in by_index.get(i, []) if s in scopes}))
    except Exception:
        logger.warning("Branch overlay lookup failed for %s", project_id, exc_info=True)
        return {}
    return {pattern: memo[rx] for pattern, rx in unmatched if memo.get(rx)}


async def count_pattern_matches(
    repo: Neo4jRepository,
    project_id: str,
    patterns: list[str],
) -> dict[str, int]:
    """How many entities each raw ``affected_patterns`` string matches.

    The public face of the counter, for callers that hold the author's patterns rather
    than normalised regex. A pattern that cannot be normalised at all is reported as 0 —
    it can never produce a link, which is exactly what the caller needs to know.

    A pattern whose count could not be read — its query failed, or it ran out of
    :data:`PATTERN_COUNT_BUDGET_S` — is LEFT OUT. Absent means "not counted" to every reader;
    a 0 would say "matched nothing", and the ticket diagnosis would then send its reader to
    repair a source binding that is not broken.
    """
    normalised: list[tuple[str, str]] = []
    unusable: list[str] = []
    for pattern in patterns:
        safe = _normalize_pattern_for_match(pattern)
        if safe is None:
            unusable.append(pattern)
        else:
            normalised.append((pattern, safe))

    counts = {pattern: 0 for pattern in unusable}
    if not normalised:
        return counts

    counted = await _count_normalised_matches(
        repo, project_id, normalised, context=f"project {project_id}",
    )
    for (original, _regex), cnt in zip(normalised, counted, strict=True):
        if cnt != COUNT_UNKNOWN:
            counts[original] = cnt
    return counts


_HOLDS_CODE_CYPHER = (
    "MATCH (n:Entity:BaseEntity {project_id: $pid}) WHERE n:File "
    "WITH n LIMIT 1 RETURN count(n) AS files"
)


@dataclass(frozen=True)
class PatternReach:
    """How far each pattern reaches into a project's code — three answers, never two."""

    #: Pattern -> the code entities it matches; 0 is a count.
    counted: dict[str, int]
    #: Patterns not counted: the count failed, ran out of its bound, or the allowance was spent.
    uncounted: list[str]
    #: Whether the project holds analysed code at all. Without it every pattern reaches nothing,
    #: which says nothing about the pattern.
    holds_code: bool


async def count_pattern_reach(
    repo: Neo4jRepository, project_id: str, patterns: list[str], *, budget_s: float,
) -> PatternReach:
    """How many of the project's code entities each pattern matches, within ``budget_s`` seconds.

    For a caller that must choose between readings of a value — the import, judging a bundle's
    references the bundle itself cannot settle (ADR-215, amendment 2026-10-23).

    What it does not do: count a branch overlay (the base graph only, as the linker's guard); read
    a pattern as anything but what `count_pattern_matches` reads (same normaliser, same plan, a
    pattern that cannot be normalised is 0); answer 0 for a pattern it did not count — those, and
    every pattern after the allowance is spent, are named ``uncounted``.
    """
    deadline = time.monotonic() + budget_s
    counted: dict[str, int] = {}
    uncounted: list[str] = []
    for pattern in dict.fromkeys(patterns):
        reached = await _reach_of(repo, project_id, pattern, deadline - time.monotonic())
        if reached is None:
            uncounted.append(pattern)
        else:
            counted[pattern] = reached
    rows = await repo.query(_HOLDS_CODE_CYPHER, pid=project_id)
    holds_code = bool(rows) and int(rows[0].get("files") or 0) > 0
    return PatternReach(counted=counted, uncounted=uncounted, holds_code=holds_code)


async def _reach_of(repo: Neo4jRepository, project_id: str, pattern: str, seconds: float) -> int | None:
    """One pattern's count within ``seconds``, or None when it was not counted."""
    if seconds <= 0:
        return None
    regex = _normalize_pattern_for_match(pattern)
    if regex is None:
        return 0
    try:
        return await _count_one(
            repo, project_id, regex, seconds=min(PATTERN_COUNT_BUDGET_S, seconds),
        )
    except Exception:
        logger.warning(
            "Pattern reach count failed for project %s (pattern %r): recorded as not counted",
            project_id, pattern, exc_info=True,
        )
        return None


async def _counted_within(
    repo: Neo4jRepository,
    project_id: str,
    patterns: list[str],
    *,
    cache: dict[str, int],
    deadline: float,
    context: str,
) -> bool:
    """Count ``patterns`` into the pass's ``cache``, one at a time, stopping at ``deadline``.

    True when every usable pattern has an answer to link with; False when the PASS ran out first,
    in which case the caller must not start the entry.

    Two ways a count can be cut, and they must not be confused. When the pattern's OWN bound
    (:data:`PATTERN_COUNT_BUDGET_S`) runs out, that is a fact about the pattern: it is cached as
    unknown, the entry is decided and stamped, and the frontier moves past it — the ``.*`` that
    held the head of every pass on big-crm. When what is left of the PASS is shorter than
    that bound and runs out, it says nothing about the pattern, so nothing is recorded and the
    entry is left exactly as it was for the next pass to begin with.

    A pattern whose count FAILS is left out of the cache, not reported as a stop: the linker asks
    again and records the failure as ``UNKNOWN``, which is its job, not this one's.
    """
    for pattern in patterns:
        regex = _normalize_pattern_for_match(pattern)
        if regex is None or regex in cache:
            continue
        left = deadline - time.monotonic()
        if left <= 0:
            return False
        seconds = min(PATTERN_COUNT_BUDGET_S, left)
        try:
            counted = await _count_one(repo, project_id, regex, seconds=seconds)
        except Exception:
            logger.warning(
                "Entity pattern count failed for %s (pattern %r may be an invalid regex)",
                context, pattern,
                exc_info=True,
            )
            continue
        if counted is None:
            if seconds < PATTERN_COUNT_BUDGET_S:
                return False
            logger.warning(_UNCOUNTABLE_WARNING, pattern, context, PATTERN_COUNT_BUDGET_S)
            counted = COUNT_UNKNOWN
        cache[regex] = counted
    return True
