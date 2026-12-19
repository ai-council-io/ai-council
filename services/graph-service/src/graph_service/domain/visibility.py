"""Which knowledge a reader on a given branch may see (ADR-061, B2.3).

Sits above :mod:`branches` (the reachability traversal) and :mod:`anchors` (what
is bound where). Every read of knowledge that knows its reader's branch is narrowed
here — listing, single reads, delivery to the hooks, conventions, knowledge review.

Visibility is decided by commits, not only by branches (ADR-233): an ancestor's anchor counts
only if its point (``ANCHORED_IN.point_seq``) was observed before the reader's fork with that
ancestor (``FORKED_AT``) — compared by the one rule :func:`_seen_before`; a fork not known
(not recorded yet, recorded before the branch moved, named unknown by git) reads as before
and says so (``ReadScope.cutoff_unknown``). A reader that sends its measured base
(``merge-base(HEAD, default branch)``) has the default line cut there instead of by the stored fork, and a
reader the graph does not place reads the default line's view cut by it; a base not placed on the line's
journal yet reads that line as before. An anchor's ``commit_sha`` is never a filter: it
is the handle a squash or rebase is rebound by. The reader's own line and what was merged
into it have no cutoff, and a point compared across a force-push of the ancestor is read as
observed earlier — the named blind spot of the journal (ADR-233, BR-D2).
A write by an existing entry asks the same question (:func:`writer_scope`) — by address
(:func:`unseen_by_writer`) or by title (``rows._find_entry_by_title_type``) — and may
change only what its line sees; but an edit it may make still changes the one body
every branch reads (program BR, knowledge base, tag ``br-index``).

Why there is a cache at all
---------------------------
The hooks ask the knowledge base about **every file** of a turn. Adding a graph
traversal to each of those calls is how a phase meant to improve correctness ends
up remembered for making the product slow.

What is cached, and what deliberately is not
--------------------------------------------
The cache holds the **reachability traversal** — the lines a reader draws from,
each with its distance: the expensive part, and the part that changes only when the
branch graph changes. The set of visible branches, the layers a layered read stacks
and the lines a nearest-position read ranks are all read from it (:func:`reachable_lines`).
The final "which entries are anchored to these branches" lookup runs live on every
call: it is a single indexed match, and caching it would mean an agent writing an
entry and then not finding it. A knowledge base that hides what you just told it is
worse than a slow one.

The cache itself — its key, its TTL, and who drops it when — lives in
:mod:`graph_service.domain.reachability_cache`. It is dropped by every write of
the branch graph, not only by the sweep: a write that records a branch nobody has
pushed (ADR-116) changes the answer for a reader who asked about that branch a
moment before it existed, and until 2026-09-21 that reader was served "no such
branch" — the default view, without the entry just written — for a whole TTL.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field, replace
from typing import Any

from ai_council_shared.branch_vocabulary import BRANCH_ALL
from ai_council_shared.overlays import (
    branch_overlay_key,
    overlay_project_id,
    task_overlay_key,
)

from graph_service.domain import reachability_cache, reader_bases
from graph_service.domain.anchors import ANCHOR_PENDING
from graph_service.domain.branches import (
    BranchReader,
    BranchStore,
    DefaultBranch,
    branch_fqn,
    default_branches,
    visible_branches_by_distance,
)

logger = logging.getLogger(__name__)

#: Property marking an overlay node kept only so an edge has an end to
#: attach to (B4.1.c). Mirrors the writer's constant; a stub must never win
#: a merge against the real node it stands in for.
OVERLAY_STUB_PROPERTY = "overlay_stub"

def _seen_before(point: str, seq: str, tip: str) -> str:
    """The one comparison of ADR-233 (BR-D2), as Cypher: ``point`` was observed before the fork.

    Strictly earlier, or in the fork's own observation when the fork IS that observation's tip.
    When one observation brought the fork and commits after it, the observation's tip is later than
    the fork, and what it brought is not before it. Both the anchors of an ancestor and the merges
    into it are judged by this one text.
    """
    return f"({point} < {seq} OR ({point} = {seq} AND {tip}))"


#: Why a fork cannot be used, or ``''``: not recorded, named unknown by git, recorded before the
#: branch moved (the sweep re-asks it), or recorded in an epoch the ancestor has since left.
_FORK_UNKNOWN = (
    "CASE WHEN f IS NULL THEN 'no fork with ' + l.name + ' has been recorded yet' "
    "WHEN f.seq IS NULL THEN 'git could not name the fork with ' + l.name + ': ' + coalesce(f.unknown, '') "
    "WHEN (f.branch_epoch IS NOT NULL AND f.branch_epoch <> me.tip_epoch) OR f.branch_tip <> me.tip_sha "
    "THEN 'the fork with ' + l.name + ' was recorded before the branch moved' "
    "WHEN coalesce(f.epoch, -1) <> coalesce(l.tip_epoch, -1) "
    "THEN l.name + ' was rewritten since the fork with it was recorded' "
    "ELSE '' END"
)

_MERGE_VERDICT = (
    "CASE WHEN unknown <> '' THEN 'unknown' "
    "WHEN m.merge_seq IS NULL THEN 'unknown' "
    f"WHEN {_seen_before('m.merge_seq', 'seq', 'is_tip')} THEN 'seen' "
    "ELSE 'after' END"
)

#: One row per line ``l`` with its cutoff (``unknown``, ``seq``, ``is_tip``) and the verdict of every merge into it,
#: each judged by its last hop — the edge that brought it onto ``l``.
#:
#: Each line merged in is reached once per last hop, never once per PATH: the walk up from the last hop is a
#: `DISTINCT` subquery, which Neo4j plans as a pruning expand. A walk that bound the path enumerated every route
#: through the merge graph — on the stand 3.4 M maps for one reader, the whole heap, every hour
#: (`knowledge/note/bb308445f28d493292154cd6925dc111`).
_CUTOFF_ROW = f"""
RETURN l.fqn AS line, unknown, seq, is_tip, retry,
  COLLECT {{
    MATCH (x:Branch)-[m:MERGED_INTO]->(l)
    CALL (x) {{
      MATCH (s:Branch)-[:MERGED_INTO*0..]->(x)
      RETURN DISTINCT s
    }}
    RETURN DISTINCT {{fqn: s.fqn, verdict: {_MERGE_VERDICT},
            why: CASE WHEN unknown <> '' THEN unknown
                      ELSE 'the merge of ' + s.name + ' into ' + l.name + ' is not placed on its journal: '
                           + coalesce(m.merge_unknown, 'not asked yet') END}}
  }} AS merged
"""

# Seeks as `branches.VISIBLE_BRANCHES` does. The line ``$base_line`` (or none, for ``''``) is cut where the reader's
# measured base says (:class:`BaseCut`), not by the stored fork.
READER_CUTOFFS = f"""
// visibility:reader-cutoffs
MATCH (me:Branch {{project_id: $project_id, name: $name}})
USING INDEX SEEK me:Branch(project_id, name)
WHERE $repo_id = '' OR me.repo_id = $repo_id
MATCH (me)-[:BRANCHED_FROM*1..]->(l:Branch)
WHERE l <> me
WITH DISTINCT me, l
OPTIONAL MATCH (me)-[f:FORKED_AT]->(l)
WITH l, CASE WHEN l.fqn = $base_line THEN $base_unknown ELSE {_FORK_UNKNOWN} END AS unknown,
     CASE WHEN l.fqn = $base_line THEN $base_seq ELSE f.seq END AS seq,
     CASE WHEN l.fqn = $base_line THEN $base_tip ELSE f.is_tip END AS is_tip,
     CASE WHEN l.fqn = $base_line THEN '' ELSE f.retry END AS retry
{_CUTOFF_ROW}"""

#: The default line read by a reader standing on it without a line of its own in the graph — an unpushed branch,
#: a task's stand: cut where the reader's measured base says.
BASE_CUTOFFS = f"""
// visibility:base-cutoffs
MATCH (l:Branch {{fqn: $base_line}})
WITH l, $base_unknown AS unknown, $base_seq AS seq, $base_tip AS is_tip, '' AS retry
{_CUTOFF_ROW}"""


@dataclass(frozen=True)
class BaseCut:
    """The default line's cutoff a reader's measured base gives (ADR-233 BR-D2; BR-3.3b).

    ``seq``/``is_tip`` when the base is placed on the line's journal; ``unknown`` the reason when it is not — the
    line then reads as before. ``own``: the reader has no line of its own in the graph and reads the default
    line's view, so the default line itself is cut, not only as an ancestor.
    """

    line: str
    seq: int | None = None
    is_tip: bool = False
    unknown: str = ""
    own: bool = False

    @property
    def key(self) -> str:
        """The cache key's fourth part: the same lines cut by the same number."""
        return f"{self.line}|{self.seq}|{self.is_tip}|{self.unknown}|{self.own}"

    def params(self) -> dict[str, Any]:
        return {
            "base_line": self.line, "base_seq": self.seq, "base_tip": self.is_tip, "base_unknown": self.unknown,
        }


#: The parameters of a read cut by no base.
_NO_BASE = {"base_line": "", "base_seq": None, "base_tip": False, "base_unknown": ""}


@dataclass(frozen=True)
class ReaderLine:
    """Where a reader stands, as one value: every reader of a governed label takes it whole (BR-3.3c).

    ``branch`` — the reader's branch (``''``: none, read as the default branches; ``BRANCH_ALL``: every line);
    ``repo_id`` — the repository, when the branch should be read in exactly one; ``task_id`` — the task stand,
    whose uncommitted entries only it reads; ``base`` — ``merge-base(HEAD, default branch)`` measured in the
    reader's tree, which cuts the default line (:func:`_named_lines`, :func:`_default_scope_by_base`).
    """

    branch: str = ""
    repo_id: str = ""
    task_id: str = ""
    base: str = ""


#: A reader that states nothing about where it stands.
NO_LINE = ReaderLine()

_SEEN = "seen"
_UNKNOWN = "unknown"


async def _with_cutoffs(
    store: BranchReader, lines: reachability_cache.Lines, reader: tuple[str, str, str], base: BaseCut | None,
) -> reachability_cache.Lines:
    """``lines`` with the cutoff of each ancestor and of each line merged into one (ADR-233, BR-D2).

    One more query, only for a reader that has an ancestor or a base: the reader's own line and what was
    merged into it are read without a cutoff — unless the reader reads the default line's view by its base
    (``base.own``). A merged line reached through several ancestors counts if any of its merges came before
    the fork with that ancestor. ``reader`` is ``(project_id, repo_id, branch)``.
    """
    project_id, repo_id, branch = reader
    own = base is not None and base.own
    if base is not None and base.own:
        rows = await store.query(BASE_CUTOFFS, **base.params())
    elif all(line.hops == 0 for line in lines):
        return lines
    else:
        rows = await store.query(
            READER_CUTOFFS, project_id=project_id, repo_id=repo_id, name=branch,
            **(base.params() if base else _NO_BASE),
        )
    forks = {str(row["line"]): row for row in rows}
    arrivals: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        for merge in row.get("merged") or []:
            arrivals.setdefault(str(merge["fqn"]), []).append(merge)
    return tuple(
        _cut(line, forks.get(line.fqn), arrivals.get(line.fqn, []), own=line.hops == 0 and not own)
        for line in lines
    )


def _cut(
    line: reachability_cache.ReachableLine, fork: dict[str, Any] | None, arrivals: list[dict[str, Any]], *,
    own: bool,
) -> reachability_cache.ReachableLine:
    if own:
        return line
    if not line.merged:
        if fork is None:
            return replace(line, cutoff_unknown=f"no fork with {line.name} has been recorded yet")
        if fork.get("unknown"):
            return replace(line, cutoff_unknown=str(fork["unknown"]))
        return replace(
            line, cutoff=reachability_cache.Cutoff(seq=int(fork["seq"]), is_tip=fork.get("is_tip") is True),
            cutoff_unknown=_join_warnings(line.cutoff_unknown, str(fork.get("retry") or "")),
        )
    if any(merge["verdict"] == _SEEN for merge in arrivals):
        return line
    unknown = [str(merge["why"]) for merge in arrivals if merge["verdict"] == _UNKNOWN]
    if unknown or not arrivals:
        return replace(line, cutoff_unknown=unknown[0] if unknown else f"no merge of {line.name} was found")
    return replace(line, after_fork=True)



def _join_warnings(*warnings: str) -> str:
    return "; ".join(dict.fromkeys(filter(None, warnings)))


async def reachable_lines(
    store: BranchReader,
    *,
    project_id: str,
    repo_id: str,
    branch: str,
    base: BaseCut | None = None,
) -> reachability_cache.Lines:
    """The lines a reader on ``branch`` draws from, farthest first, each with its distance — cached.

    One traversal answers every reachability question a read asks — which branches are
    visible, which overlays a layered read stacks, which line is nearest — so it is asked
    once per branch graph and kept; a read that walked it per call paid 288–320 ms on a base
    line with 2 444 merged branches (2026-10-06, `visibility.read_layers` on a stand project).
    ``base`` cuts the default line where a reader's measured base says; those lines are kept apart,
    under the base's number.

    The generation is taken BEFORE the traversal: a write that lands while it runs drops
    the project's answers, and this one — read from the graph before that write — must then
    not be kept (see :func:`reachability_cache.put`).
    """
    key: reachability_cache.CacheKey = (project_id, repo_id, branch, base.key if base else "")
    cached = reachability_cache.get(key)
    if cached is not None:
        return cached
    generation_at_read = reachability_cache.generation(project_id)
    lines = tuple(
        reachability_cache.ReachableLine(
            fqn=row["fqn"], name=row["name"], repo_id=row["repo_id"], hops=row["hops"],
            merged=row["merged"], is_default=row.get("is_default") is True,
            cutoff_unknown=str(row.get("parent_unknown") or "") if not row["merged"] else "",
        )
        for row in await visible_branches_by_distance(
            store, project_id=project_id, repo_id=repo_id, name=branch,
        )
    )
    lines = await _with_cutoffs(store, lines, (project_id, repo_id, branch), base)
    reachability_cache.put(key, lines, generation_at_read=generation_at_read)
    return lines


async def visible_branches(
    store: BranchReader,
    *,
    project_id: str,
    repo_id: str,
    branch: str,
) -> list[str]:
    """Branch FQNs a reader on ``branch`` may draw knowledge from: the cached lines, by name."""
    lines = await reachable_lines(store, project_id=project_id, repo_id=repo_id, branch=branch)
    return [line.fqn for line in lines]


VISIBLE_ENTRIES = """
// visibility:entries
MATCH (k:KnowledgeEntry)-[a:ANCHORED_IN]->(b:Branch)
WHERE b.fqn IN $branch_fqns
  AND a.anchor_state <> $pending
  AND (k.deleted_at IS NULL OR k.deleted_at = '')
RETURN DISTINCT k.fqn AS fqn
"""


async def visible_entry_fqns(
    store: BranchReader,
    *,
    project_id: str,
    repo_id: str,
    branch: str,
) -> list[str]:
    """Knowledge entries a reader on ``branch`` may see.

    Entries still ``pending`` are excluded: their work is not committed anywhere
    Council can see, so they belong to their own task stand and nowhere else
    (ADR-061 §4). Soft-deleted entries are excluded for the same reason they are
    everywhere else — they answer nobody by design.

    Branches deleted without ever being merged are already out, because the
    reachability traversal drops them (ADR-061 §12).
    """
    branch_fqns = await visible_branches(
        store, project_id=project_id, repo_id=repo_id, branch=branch,
    )
    if not branch_fqns:
        return []
    rows = await store.query(
        VISIBLE_ENTRIES, branch_fqns=branch_fqns, pending=ANCHOR_PENDING,
    )
    return [row["fqn"] for row in rows]


#: Cypher fragment restricting ``k`` to entries anchored on a visible branch.
#: Spliced into the reading queries rather than materialising the entry list:
#: a project has hundreds of entries and passing them all as a parameter would
#: undo the point of caching the (small) branch set instead.
#: When an anchor may be read at all, independent of WHICH branches the reader
#: can reach. Defined once because both predicates below need it and a copy
#: would drift: the wide view was born as "no filter" and thereby dropped both
#: of these rules, which is how an archived entry resurfaced under a branch name
#: that had since been taken over by unrelated work (found end-to-end
#: 2026-08-05).
_ADMISSIBLE_ANCHOR = (
    # A reader inside a task sees its OWN uncommitted work (ADR-061 §4).
    # Without this clause a `pending` entry is invisible to everyone including
    # its author, and an agent that cannot read back what it just wrote is being
    # lied to about its own work.
    #
    # An anchor with NO task is a different thing wearing the same state.
    # `pending` only means "no commit Council can see"; on a branch nobody has
    # pushed that is the state of the BRANCH, not private stand work, and there
    # is no stand for it to be private to. Such an anchor belongs to its branch
    # for every reader — without this clause, writing on an unpushed branch and
    # then reading from inside any stand lost the entry.
    "(a.anchor_state <> $pending OR a.task_id = '' OR a.task_id = $task_id) "
    # The anchor must belong to the branch's CURRENT incarnation. A deleted
    # branch whose name is later reused is a different line of work sharing only
    # a string, and its predecessor's archived knowledge must not come back to
    # life on it (D7, found live 2026-08-02). Both sides default to '1', so every
    # anchor written before this existed keeps matching.
    "AND coalesce(a.incarnation, '1') = coalesce(b.incarnation, '1')"
)

#: An anchor ``a`` on line ``b`` of a line the reader cuts counts only if its point was seen before the fork.
#: An anchor with no point yet (its work not on the line, or a writer's reading still awaited) counts for its
#: own line only.
_BEFORE_THE_CUT = (
    "a.point_seq IS NOT NULL AND any(c IN $cut_lines WHERE c.fqn = b.fqn AND "
    + _seen_before("a.point_seq", "c.seq", "c.tip")
    + ")"
)


def _anchor_admits(lines: str, condition: str = "") -> str:
    """The anchor ``a`` on ``b`` is on a line of the parameter ``lines``, may be read, and meets ``condition``."""
    return f"b.fqn IN ${lines} AND {_ADMISSIBLE_ANCHOR}{f' AND {condition}' if condition else ''}"


def _anchored_in(lines: str, condition: str = "", node: str = "k") -> str:
    """An anchor of ``node`` on a line of the parameter ``lines`` that may be read, and meets ``condition``."""
    return f"EXISTS {{ MATCH ({node})-[a:ANCHORED_IN]->(b:Branch) WHERE {_anchor_admits(lines, condition)} }}"


def _uncut_predicate(node: str) -> str:
    return _anchored_in("branch_fqns", node=node)


def _visible_predicate(node: str) -> str:
    return f"({_anchored_in('uncut_fqns', node=node)} OR {_anchored_in('cut_fqns', _BEFORE_THE_CUT, node)})"


def _wide_predicate(node: str) -> str:
    return f"EXISTS {{ MATCH ({node})-[a:ANCHORED_IN]->(b:Branch) WHERE {_ADMISSIBLE_ANCHOR} }}"


#: A reader with no cutoff on any line — the reachable branches alone.
UNCUT_ANCHOR_PREDICATE = _uncut_predicate("k")

#: A reader with a cutoff on some line: an anchor on an uncut line counts as for an uncut reader; on a cut line
#: only if its point was seen before the fork (``_BEFORE_THE_CUT``).
#:
#: Two existence tests over two lists, the cuts a list of ``{fqn, seq, tip}``: the form measured on the stand's
#: graph (`knowledge/note/006c02a5466a43d392cdcf5e5ee72551`), where it also reads fewer anchors than one test over
#: every line. Not a map indexed by ``b.fqn``.
VISIBLE_ANCHOR_PREDICATE = _visible_predicate("k")

#: The reader who asked for EVERY branch. It drops the reachability restriction
#: and NOTHING else: "every branch" is not "every stand", and it is not "work
#: that was abandoned and whose name somebody else now uses".
WIDE_ANCHOR_PREDICATE = _wide_predicate("k")

#: The same rule judged per anchor ``a`` on ``b``, for a read that ranks a node's anchors instead of asking whether
#: one exists — the choice of an entry's revision (``knowledge.revision_select``). One text for every scope, the
#: scope a parameter (``$scope_kind``, :meth:`ReadScope.params`): ``unfiltered`` admits every anchor, ``wide``
#: the admissible ones, ``lines`` those the reader's lines admit — an uncut scope sends every line as uncut, so
#: the cut half matches nothing.
ANCHOR_SEEN_BY_THE_READER = (
    "CASE $scope_kind WHEN 'unfiltered' THEN true "
    f"WHEN 'wide' THEN {_ADMISSIBLE_ANCHOR} "
    f"ELSE ({_anchor_admits('uncut_fqns')}) OR ({_anchor_admits('cut_fqns', _BEFORE_THE_CUT)}) END"
)

#: An anchor with no observation at all stands on its line's newest work: larger than any observation (Neo4j's largest
#: integer).
_UNPLACED = "9223372036854775807"

#: Where a text stands on the reader's own line for the CHOICE among an entry's texts (``revision_select``):
#:
#: - the HEAD by its point, the line's newest when it has none — the head is the newest text of its line (BR-D3);
#: - a REVISION by the observation it was WRITTEN at (``written_seq``), then its point, then the line's newest. The
#:   point answers "when did this text's work appear on the line", which for a text written over uncommitted work is
#:   the LANDING observation, later than the text (BR-D1): a copy of the head's text kept at an edit took the landing
#:   of its old work, outranked the head that had replaced it, and a closed entry read ``status-in-progress`` (RM-7.14,
#:   measured on RM-7.6). ``written_seq`` is copied with the text, so it names the moment that text came onto the line
#:   whatever its work did later. A revision written ON another line carries none and is that line's newest, like the
#:   head; the choice between them at one line is ``revision_select._ranked``'s ``made`` (the head last).
#:
#: This is the choice only — the visibility cutoff keeps reading ``point_seq`` (``ANCHOR_SEEN_BY_THE_READER``).
_CHOICE_PLACE = (
    f"CASE WHEN t:KnowledgeRevision THEN coalesce(a.written_seq, a.point_seq, {_UNPLACED}) "
    f"ELSE coalesce(a.point_seq, {_UNPLACED}) END"
)

#: Where an anchor ``a`` on line ``b`` stands for the reader, as ``place`` ``{hops, at}`` — one row per place, for a
#: read that ranks a node's anchors by nearest line, then latest observation (``knowledge.revision_select``, ADR-233
#: BR-D5). Expects ``k``, ``t``, ``a``, ``b`` and the scope's ``$chain_lines``/``$chain_fqns``; leaves ``k``, ``t``,
#: ``b``, ``place``.
#:
#: On the reader's own line of ``BRANCHED_FROM`` the place is the text's own (:data:`_CHOICE_PLACE` — the choice among
#: an entry's texts, not the visibility cutoff, which keeps reading ``point_seq``: the head's point, a revision's
#: written observation). A line that reached the reader by a merge stands at the distance of the line it was merged
#: into, at that
#: merge's observation on it — every merge up the merge graph from ``b`` onto a line of the chain (a branch is merged
#: into few, so the walk up is short). What it does not see: a merge the sweep has not placed on its target's journal
#: (``merge_seq`` absent) reads as the OLDEST arrival; a visible line placed nowhere (none expected) as the farthest.
def anchor_place(entry: str) -> str:
    """:data:`ANCHOR_PLACE` for an entry bound as ``entry`` rather than ``k``."""
    return (
        f"WITH {entry}, t, b, a, [l IN $chain_lines WHERE l.fqn = b.fqn | l.hops] AS own "
        f"WITH {entry}, t, b, CASE WHEN size(own) > 0 "
        f"THEN [{{hops: own[0], at: {_CHOICE_PLACE}}}] "
        "ELSE COLLECT { "
        "MATCH (b)-[:MERGED_INTO*0..]->(:Branch)-[m:MERGED_INTO]->(onto:Branch) WHERE onto.fqn IN $chain_fqns "
        "RETURN DISTINCT {hops: [l IN $chain_lines WHERE l.fqn = onto.fqn | l.hops][0], at: coalesce(m.merge_seq, -1)} "
        "} END AS places "
        "UNWIND CASE WHEN size(places) = 0 THEN [{hops: 2147483647, at: -1}] ELSE places END AS place "
    )


ANCHOR_PLACE = anchor_place("k")

#: The values of ``$scope_kind``.
SCOPE_UNFILTERED = "unfiltered"
SCOPE_WIDE = "wide"
SCOPE_LINES = "lines"


@dataclass(frozen=True)
class ChainLine:
    """A line on the reader's own line of ``BRANCHED_FROM`` — the reader's branch or an ancestor — and how far.

    A line merged into one of these reached the reader through it, at its distance; its order on it is the merge's
    observation on that line (ADR-233, BR-D5).
    """

    fqn: str
    hops: int


@dataclass
class ReadScope:
    """How a read should be narrowed, and why it is not narrowed at all."""

    #: Branch FQNs the reader may draw from. Empty means "do not filter".
    branch_fqns: list[str] = field(default_factory=list)
    #: Set when the filter was deliberately skipped.
    unfiltered_reason: str = ""
    #: The reader asked for EVERY branch. Still filtered — see
    #: :data:`WIDE_ANCHOR_PREDICATE` — just not by reachability.
    wide: bool = False

    @property
    def filtered(self) -> bool:
        return bool(self.branch_fqns) or self.wide

    @property
    def predicate(self) -> str:
        """The Cypher this scope narrows with. Chosen here so no call site has
        to remember that "wide" is a different predicate rather than none."""
        return self.predicate_of("k")

    def predicate_of(self, node: str) -> str:
        """:attr:`predicate` for a node bound as ``node`` — the same rule over a revision's anchors (ADR-233)."""
        if self.wide:
            return _wide_predicate(node)
        return _visible_predicate(node) if self.cutoffs else _uncut_predicate(node)

    @property
    def kind(self) -> str:
        """What :data:`ANCHOR_SEEN_BY_THE_READER` reads this scope as (``$scope_kind``)."""
        if self.wide:
            return SCOPE_WIDE
        return SCOPE_LINES if self.filtered else SCOPE_UNFILTERED

    #: The stand this read comes from, if any. Only its own pending entries are
    #: admitted; empty matches nothing, which is what every reader outside a
    #: task must get.
    task_id: str = ""
    #: Ancestor line FQN → ``{"seq", "tip"}``: anchors there count if seen before the fork.
    cutoffs: dict[str, dict[str, Any]] = field(default_factory=dict)
    #: Set when some line's cutoff could not be applied — that line reads as before.
    cutoff_unknown: str = ""
    #: The reader's own line of ``BRANCHED_FROM`` — what a choice among an entry's texts ranks by. Empty for a
    #: wide or unfiltered scope: there is no nearest line, and the entry's own text is chosen.
    chain: tuple[ChainLine, ...] = ()

    def params(self) -> dict[str, Any]:
        return {
            "branch_fqns": self.branch_fqns,
            "pending": ANCHOR_PENDING,
            "task_id": self.task_id,
            "uncut_fqns": [fqn for fqn in self.branch_fqns if fqn not in self.cutoffs],
            "cut_fqns": [fqn for fqn in self.branch_fqns if fqn in self.cutoffs],
            "cut_lines": [
                {"fqn": fqn, "seq": self.cutoffs[fqn]["seq"], "tip": self.cutoffs[fqn]["tip"]}
                for fqn in self.branch_fqns if fqn in self.cutoffs
            ],
            "scope_kind": self.kind,
            "chain_lines": [{"fqn": line.fqn, "hops": line.hops} for line in self.chain],
            "chain_fqns": [line.fqn for line in self.chain],
        }


def _chain_of(lines: reachability_cache.Lines) -> tuple[ChainLine, ...]:
    """The lines of ``lines`` on the reader's own line of ``BRANCHED_FROM``, each at its smallest distance."""
    nearest: dict[str, int] = {}
    for line in lines:
        if line.fqn and not line.merged:
            nearest[line.fqn] = min(line.hops, nearest.get(line.fqn, line.hops))
    return tuple(ChainLine(fqn=fqn, hops=hops) for fqn, hops in nearest.items())


def _scope_of(lines: reachability_cache.Lines, task_id: str) -> ReadScope:
    """The scope of a reader drawing from ``lines``, with their cutoffs."""
    return ReadScope(
        branch_fqns=list(dict.fromkeys(line.fqn for line in lines if not line.after_fork)),
        task_id=task_id,
        cutoffs={
            line.fqn: {"seq": line.cutoff.seq, "tip": line.cutoff.is_tip} for line in lines if line.cutoff
        },
        cutoff_unknown="; ".join(dict.fromkeys(line.cutoff_unknown for line in lines if line.cutoff_unknown)),
        chain=_chain_of(lines),
    )


async def scope_for_read(
    store: BranchStore,
    *,
    project_id: str,
    line: ReaderLine,
    apply_branch_scope: bool,
) -> ReadScope:
    """The one place that decides whether a read over a governed label is narrowed.

    Branch scope is the FIFTH read predicate of `KnowledgeEntry` / `Convention`
    (ADR-078 names all five). The other four live in one pure string function,
    `drafts.delivery_visibility_filter(alias)`; this one cannot join them, because it
    needs the branch graph resolved before it can say anything. So what is shared is
    the DECISION rather than the predicate — and that turns out to be the half that
    was being forgotten.

    Measured 2026-08-24: five domain modules apply the four-term filter, three apply
    branch scope, and of the graph's request messages only eight could express a
    branch at all. `find_knowledge_gaps` and `get_ticket_code_links` were therefore
    not forgotten call sites — their callers had no parameter to pass.

    `apply_branch_scope` is keyword-only and has no default on purpose. A new read
    path cannot reach this function without answering the question, and answering it
    with `False` leaves a `unfiltered_reason` in the scope rather than silence.
    """
    if not apply_branch_scope:
        return ReadScope(unfiltered_reason="branch scope not requested")
    return await read_scope(store, project_id=project_id, line=line)


async def read_scope(store: BranchStore, *, project_id: str, line: ReaderLine) -> ReadScope:
    """Work out what a reader on ``line.branch`` may see, degrading in two ways.

    The two degradations mean different things and must not be collapsed:

    * **The project has no branch graph at all** — nothing has ever been swept.
      Filtering here would empty the knowledge base of every project that has
      not run an analysis since this phase shipped. So: do not filter, and say
      why. This is the case that decides whether turning visibility on is safe
      to deploy.
    * **The branch is unknown to the graph** — a local branch nobody has pushed,
      or a name that does not exist. That reader gets the **default branches**:
      the base layer, which is what ADR-061 §13 prescribes for a reader whose
      branch cannot be placed. Showing everything instead would leak other
      feature branches to them.

    An empty ``branch`` is the second case by construction — a caller who names
    no branch is a reader without one.

    **A third case, and it must be ASKED for.** ``BRANCH_ALL`` is a reader who
    wants every branch — the analyst working through a project rather than an
    agent standing on a line of work. Before it existed, "no branch named"
    carried both meanings at once and both got the base layer: silently short
    for the analyst, correct for the agent. Widening the silent case instead
    would be the worse repair, because the reader most likely to say nothing is
    the one with the least claim to see everything.

    Not gated. The boundary is RELEVANCE — knowledge kept beside the code it
    describes — and a reader who can see the repository can see its branches.
    What the wide view owes its reader is a label on every entry, not a refusal.

    ``line.base`` (merge-base of HEAD and the default branch) cuts the default line: :func:`_named_lines`.
    """
    branch, repo_id, task_id, base = line.branch, line.repo_id, line.task_id, line.base
    if branch == BRANCH_ALL:
        # Still narrowed, just not by reachability: a project with no branch
        # graph has nothing to narrow BY, and applying the predicate there would
        # answer an unswept project with silence.
        if await default_branches(store, project_id):
            return ReadScope(wide=True, task_id=task_id)
        return ReadScope(
            unfiltered_reason=(
                "this project has no branch graph yet — nothing has been swept, "
                "so every entry is shown"
            ),
        )
    if branch:
        lines = await _named_lines(store, (project_id, repo_id, branch), base)
        if lines:
            return _scope_of(lines, task_id)

    defaults = await default_branches(store, project_id)
    if not defaults:
        return ReadScope(
            unfiltered_reason=(
                "this project has no branch graph yet — nothing has been swept, "
                "so every entry is shown"
            ),
        )
    if base:
        return await _default_scope_by_base(store, (project_id, repo_id, task_id), base, defaults)

    return await _default_scope(store, project_id, task_id, defaults)


async def _default_scope(
    store: BranchStore, project_id: str, task_id: str, defaults: list[DefaultBranch],
) -> ReadScope:
    """The base layer, for a reader without a placeable branch and without a base."""
    # Reader without a placeable branch: the base layer, which is what the
    # default branch SEES — not the node it is. The same traversal a named
    # reader gets, run once per repository default and unioned.
    #
    # Taking the bare FQNs instead cost every merged branch's knowledge (D22,
    # measured live 2026-08-03 the moment this defaulted on): a reader on
    # ``master`` drew from 11 branches, a reader who named nothing drew from 2,
    # and the difference was entirely work that had been MERGED INTO master —
    # in the default branch by construction. The branchless reader is the
    # common one (the UI, any call omitting ``branch``),
    # so the two must be the same reader described two ways.
    reachable: list[reachability_cache.ReachableLine] = []
    for d in defaults:
        seen = await reachable_lines(store, project_id=project_id, repo_id=d.repo_id, branch=d.name)
        # A default the traversal cannot place still contributes itself: losing
        # the base layer entirely is worse than losing what it absorbed.
        reachable.extend(seen or (
            reachability_cache.ReachableLine(
                fqn=branch_fqn(project_id, d.repo_id, d.name), name=d.name, repo_id=d.repo_id, hops=0,
                merged=False, is_default=True,
            ),
        ))
    return ReadScope(
        branch_fqns=list(dict.fromkeys(line.fqn for line in reachable)),
        task_id=task_id,
        chain=_chain_of(tuple(reachable)),
    )


async def _named_lines(
    store: BranchStore, reader: tuple[str, str, str], base: str,
) -> reachability_cache.Lines:
    """The lines of a reader on a branch the graph knows, ``(project_id, repo_id, branch)``, its default-line
    ancestor cut by its base when it sent one. Placing the base may leave a question for the branch sweep
    (:func:`reader_bases.reader_base`) — the one write of a read; not placed yet, that line reads as before."""
    project_id, repo_id, branch = reader
    lines = await reachable_lines(store, project_id=project_id, repo_id=repo_id, branch=branch)
    cut = await _base_cut(store, project_id, base, _measured_line(lines), own=False) if lines else None
    if cut is not None:
        return await reachable_lines(store, project_id=project_id, repo_id=repo_id, branch=branch, base=cut)
    if base and any(line.hops == 0 and not line.merged and line.cutoff_unknown for line in lines):
        return await _add_measured_default(store, project_id, lines, base)
    return lines


async def _add_measured_default(
    store: BranchStore, project_id: str, lines: reachability_cache.Lines, base: str,
) -> reachability_cache.Lines:
    """A proved base can place a reader whose branch has no established parent."""
    seen_repos = {line.repo_id for line in lines if line.hops == 0 and not line.merged}
    defaults = [line for line in await default_branches(store, project_id) if line.repo_id in seen_repos]
    if len(defaults) != 1 or any(line.is_default and not line.merged for line in lines):
        return lines
    default = defaults[0]
    own = reachability_cache.ReachableLine(
        fqn=branch_fqn(project_id, default.repo_id, default.name), name=default.name,
        repo_id=default.repo_id, hops=0, merged=False, is_default=True,
    )
    cut = await _base_cut(store, project_id, base, own, own=True)
    if cut is None or cut.unknown:
        return lines
    reached = await reachable_lines(
        store, project_id=project_id, repo_id=default.repo_id, branch=default.name, base=cut,
    )
    known = {line.fqn for line in lines}
    return (*lines, *(replace(line, hops=line.hops + 1) for line in reached if line.fqn not in known))


async def _default_scope_by_base(
    store: BranchStore, reader: tuple[str, str, str], base: str, defaults: list[DefaultBranch],
) -> ReadScope:
    """The base layer for a reader the graph does not place, ``(project_id, repo_id, task_id)``, with its
    repository's default line cut by its base (scenario 6 of ADR-233: a task's stand on an unpushed branch)."""
    project_id, repo_id, task_id = reader
    lines, unknown = await _default_lines_by_base(store, project_id, repo_id, base, defaults)
    scope = _scope_of(lines, task_id)
    if unknown:
        scope.cutoff_unknown = "; ".join(filter(None, (scope.cutoff_unknown, unknown)))
    return scope


def _measured_line(lines: reachability_cache.Lines) -> reachability_cache.ReachableLine | None:
    """The default line a reader's base cuts: the one ancestor on its own line of ``BRANCHED_FROM`` that is its
    repository's default. None for a reader on the default line itself — its own line has no cutoff."""
    found = [line for line in lines if line.is_default and not line.merged and line.hops > 0]
    return found[0] if len(found) == 1 else None


async def _base_cut(
    store: BranchStore, project_id: str, base: str, line: reachability_cache.ReachableLine | None, *, own: bool,
) -> BaseCut | None:
    """Where the reader's ``base`` places it on ``line``, or None when there is nothing to cut by."""
    if not base or line is None:
        return None
    if not reader_bases.FULL_SHA.fullmatch(base):
        logger.warning("a reader's base is not a full commit sha (%r); %s reads as before", base[:80], line.name)
        return BaseCut(line=line.fqn, unknown=f"the reader's base is not a full commit sha: {base[:80]!r}", own=own)
    placed = await reader_bases.reader_base(
        store, project_id=project_id, repo_id=line.repo_id, line=line.name, sha=base,
    )
    if placed.state == reader_bases.BASE_KNOWN:
        return BaseCut(line=line.fqn, seq=placed.seq, is_tip=placed.is_tip, own=own)
    return BaseCut(line=line.fqn, unknown=f"the reader's base on {line.name}: {placed.reason}", own=own)


async def _default_lines_by_base(
    store: BranchStore, project_id: str, repo_id: str, base: str, defaults: list[DefaultBranch],
) -> tuple[reachability_cache.Lines, str]:
    """The base layer's lines for a reader the graph does not place, its repository's default line cut by its base,
    and why no line was cut, or ``''``.

    The base names one repository's history: with no repository named and several defaults, it cuts none.
    """
    mine = [d for d in defaults if d.repo_id == repo_id] if repo_id else defaults
    measured = mine[0] if len(mine) == 1 else None
    lines: list[reachability_cache.ReachableLine] = []
    unknown = "" if measured else "the reader's base names no single repository's default line"
    for d in defaults:
        own = reachability_cache.ReachableLine(
            fqn=branch_fqn(project_id, d.repo_id, d.name), name=d.name, repo_id=d.repo_id, hops=0, merged=False,
            is_default=True,
        )
        cut = await _base_cut(store, project_id, base, own, own=True) if d is measured else None
        reached = await reachable_lines(store, project_id=project_id, repo_id=d.repo_id, branch=d.name, base=cut)
        # A default the traversal cannot place still contributes itself, as below.
        lines.extend(reached or (own,))
    return tuple(lines), unknown


def _unseen_by_writer(seen: str) -> str:
    """Of ``$fqns``, the entries of the project a writer on its line reads no text of.

    ``seen`` is the reader's own condition on the entry (``revision_select.text_seen``): the line reads the head,
    or a revision of it. Negating that predicate alone would judge by the head's anchors, and a line cut before
    the head moved reads the entry through a revision — it sees the entry whose edit it makes (BR-4.8a).
    """
    return (
        "// visibility:unseen-by-writer\n"
        "UNWIND $fqns AS fqn "
        "MATCH (k:KnowledgeEntry {fqn: fqn, project_id: $pid}) "
        f"WITH k, {seen} AS seen "
        "WHERE NOT seen "
        "RETURN k.fqn AS fqn, "
        "[(k)-[:ANCHORED_IN]->(b:Branch) | b.name] AS branches"
    )


@dataclass(frozen=True)
class WriterLine(ReaderLine):
    """The line a write is made from: a reader's line, since a writer changes only what a reader there sees
    (ADR-061 §4, §13).

    ``BRANCH_ALL`` is refused with ValueError: a write comes from one line, and "every line" is a
    survey's view, not a place anyone writes from.
    """

    def __post_init__(self) -> None:
        if self.branch == BRANCH_ALL:
            msg = f"a write comes from one line; {BRANCH_ALL!r} names every line — send the branch you work on, or none"
            raise ValueError(msg)


@dataclass(frozen=True)
class UnseenEntry:
    """An entry a writer addressed and its line does not see, with the branches it lives on."""

    fqn: str
    branches: tuple[str, ...]


async def writer_scope(store: BranchStore, *, project_id: str, line: WriterLine) -> ReadScope:
    """What a writer on ``line`` may write over: the `read_scope` of a reader on that line.

    Both writes by an existing entry ask this — the one that names its entry (`unseen_by_writer`)
    and the one that finds it by title (`rows._find_entry_by_title_type`) — so a writer never
    reaches more than the same reader would read.
    """
    return await read_scope(store, project_id=project_id, line=line)


async def unseen_by_writer(
    store: BranchStore, *, project_id: str, line: WriterLine, fqns: list[str],
) -> list[UnseenEntry]:
    """The entries among ``fqns`` a writer on ``line`` may not change: those a reader there cannot see.

    The writer is a reader on its line — the same `read_scope`, with both of its
    degradations: a project with no branch graph narrows nothing, and a branch the graph
    does not know (or none) is read as the default branches. An address that matches no
    entry is not in the answer; whether it exists is the write's own question.
    """
    scope = await writer_scope(store, project_id=project_id, line=line)
    if not scope.filtered or not fqns:
        return []
    # A local import, and deliberate: `revision_select` splices this module's `ReadScope`, so the dependency runs
    # the other way. The condition is the reader's own, never a second spelling of "the line sees it" (invariant 2).
    from graph_service.domain.knowledge.revision_select import text_seen

    rows = await store.query(
        _unseen_by_writer(text_seen(scope, deleted_too=True)), fqns=fqns, pid=project_id, **scope.params(),
    )
    return [
        UnseenEntry(fqn=row["fqn"], branches=tuple(sorted({str(b) for b in row["branches"] or []})))
        for row in rows
    ]


async def reader_lines(
    store: BranchReader,
    *,
    project_id: str,
    repo_id: str,
    branch: str,
) -> dict[str, int]:
    """The lines a reader on ``branch`` draws from, each with its distance from the reader.

    Read from the cached traversal (:func:`reachable_lines`): every call after the first, until
    the branch graph is written, costs no query.

    The same reachability `read_scope` narrows by, for a read where the NEAREST line wins rather
    than every visible line counting alike — a claim of an entry is the position of the line
    nearest the reader (ADR-195). Degrades the way `read_scope` does, for the reason it gives: a
    branch unknown to the graph, or none named, reads as each repository's default branch, and
    the defaults' sets are unioned with each line at its smallest distance. A project with no
    branch graph has no lines, and the answer is empty.

    The reader asking for every branch (``BRANCH_ALL``) is refused: "every line" has no nearest
    one, and answering for the default branch instead would hand that reader a view it did not
    ask for, unlabelled.
    """
    if branch == BRANCH_ALL:
        msg = f"a nearest-line read needs one line; {BRANCH_ALL!r} names every line"
        raise ValueError(msg)
    if branch:
        reached = await reachable_lines(store, project_id=project_id, repo_id=repo_id, branch=branch)
        if reached:
            return _nearest(reached)
    lines: dict[str, int] = {}
    for default in await default_branches(store, project_id):
        reached = await reachable_lines(
            store, project_id=project_id, repo_id=default.repo_id, branch=default.name,
        )
        # A default the traversal cannot place still answers for itself, as in `read_scope`.
        own = reachability_cache.ReachableLine(
            fqn=branch_fqn(project_id, default.repo_id, default.name), name=default.name,
            repo_id=default.repo_id, hops=0, merged=False,
        )
        for fqn, hops in _nearest(reached or (own,)).items():
            lines[fqn] = min(hops, lines.get(fqn, hops))
    return lines


def _nearest(reached: reachability_cache.Lines) -> dict[str, int]:
    nearest: dict[str, int] = {}
    for line in reached:
        if line.fqn:
            nearest[line.fqn] = min(line.hops, nearest.get(line.fqn, line.hops))
    return nearest


@dataclass(frozen=True)
class ReadLayer:
    """One scope a layered read consults, and where it came from."""

    #: The ``project_id`` to query — the base project, or an overlay id.
    scope: str
    #: ``base`` | ``ancestor`` | ``branch`` | ``working`` — for logs and for the
    #: UI to say which layer an answer came from.
    kind: str
    #: Branch this layer belongs to, empty for the base.
    branch: str = ""


async def read_layers(
    store: BranchReader,
    *,
    project_id: str,
    repo_id: str,
    branch: str,
    task_id: str = "",
) -> list[ReadLayer]:
    """The scopes a reader consults, in application order (ADR-061 §5).

    Base first, then each reachable ancestor's overlay from the farthest in,
    then the reader's own branch, then — inside a task stand — its uncommitted
    working copy. **Later layers override earlier ones**, which is the whole
    reason the order is computed rather than assumed: a nearer ancestor
    describes the code more recently than a farther one, and two ancestors
    changing the same file is ordinary rather than exotic.

    The reader's own branch appears in the traversal at distance 0, so it lands
    last among the branch layers by construction — no special case, and no risk
    of the special case being forgotten.

    A reader with no branch gets the base alone. That is not a degradation: it
    is exactly what someone outside any checkout should see.

    **A line merged into the reader's line is not a layer of code** — though its
    knowledge is the reader's (`visible_branches`, `reader_lines`). Its overlay is
    its own copy of the files it changed, as of its tip; the line that took it
    holds those commits in its own code — the base after its analysis, a branch in
    its own overlay — and moves on. Stacked over that line, the old copy would hide
    every later change to those files for good, and, at an ancestor's distance, it
    would win or lose against that ancestor by the order of the names. Measured
    live 2026-10-08: ``main`` moved a function a merged branch had once changed,
    and the knowledge-review sweep read the merged copy and raised nothing. The
    price is the ordinary one: between a merge and the next analysis of the line
    that took it, the merged commits are not in that line's code yet — as any
    commit is not, until it is analysed.
    """
    layers = [ReadLayer(scope=project_id, kind="base")]
    if not branch:
        return layers

    reachable = await reachable_lines(store, project_id=project_id, repo_id=repo_id, branch=branch)
    for line in reachable:
        if line.merged:
            continue
        layers.append(
            ReadLayer(
                scope=overlay_project_id(project_id, branch_overlay_key(line.repo_id, line.name)),
                kind="branch" if line.name == branch else "ancestor",
                branch=line.name,
            ),
        )

    if task_id:
        layers.append(
            ReadLayer(
                scope=overlay_project_id(project_id, task_overlay_key(task_id)),
                kind="working",
                branch=branch,
            ),
        )
    return layers


def merge_layered(
    layers: list[tuple[str, list[dict[str, Any]]]],
    *,
    key: str = "fqn",
) -> list[dict[str, Any]]:
    """Collapse per-layer rows into one answer, later layers winning.

    Takes ``(scope, rows)`` pairs rather than bare row lists, and that is not
    bookkeeping. **Overlay FQNs are rebased into the overlay's namespace**
    (B4.1.b), so the same file is ``pid::file/a.py`` in the base and
    ``pid::overlay/branch/r/f::file/a.py`` in an overlay. Keyed on the raw FQN
    the two are different rows, both survive, and the overlay overrides nothing
    — the layering silently degrades into concatenation, which reads as a
    project that has every file twice.

    So identity is the FQN with its own layer's scope prefix removed: what the
    entity is, independent of which layer describes it.

    One exception to "later wins": **a stub never beats a real node**. An
    overlay keeps stubs — FQN and label only — so its edges have something to
    attach to (B4.1.c). Letting one win would replace a fully described node
    with a husk, and the reader would see an entity that appears to have lost
    all its properties.
    """
    merged: dict[str, dict[str, Any]] = {}
    for scope, rows in layers:
        prefix = f"{scope}::"
        for row in rows:
            raw = str(row.get(key) or "")
            if not raw:
                continue
            identity = raw[len(prefix):] if raw.startswith(prefix) else raw
            existing = merged.get(identity)
            if existing is not None and _is_stub(row) and not _is_stub(existing):
                continue
            merged[identity] = row
    return list(merged.values())


def _is_stub(row: dict[str, Any]) -> bool:
    return str(row.get(OVERLAY_STUB_PROPERTY) or "") == "true"
