"""Anchoring a knowledge entry to the branches it belongs to (ADR-061, B2.1).

Schema: ``knowledge/note/1149a495468347efa78da9a106d06e8a``, section «Branch dimension (ADR-061)».

Every knowledge write anchors here; readers consult the anchors through ``visibility``.

Four things here are decided rather than obvious.

**The unit of binding is a SET of (repository, branch) pairs**, not one branch.
Multi-repo is the normal shape (ADR-046) and one agent turn routinely edits
several repositories; an entry born from that work belongs to every branch it
touched. Hence edges, not fields on the node: the commit differs per repository,
so a single field would be wrong precisely where multi-repo stops being an edge
case (ADR-061 §1).

**The commit is filled in LATE.** An agent calls ``store_knowledge`` at the end of
its turn, while its edits are still uncommitted — committing is the human's job.
Anchoring to HEAD-at-write-time would therefore anchor to the *parent* branch's
commit and publish the entry there instantly, describing code that exists for
nobody, author included (observed 2026-08-01, task ``60f2cb65``). So an anchor
starts ``pending`` and is completed by the first branch sweep that sees its branch
with a tip (ADR-061 §2). A ``pending`` anchor written in a task stand is visible
inside that stand and nowhere else.

**The commit of an anchor is a repair handle, not the commit that holds the work.**
The sweep completes an anchor with the tip it sees, which may be older than the
work (an entry written over uncommitted code). Where the work is on the line is the
anchor's POINT — ``point_seq``/``point_sha``, an observation of the line's journal
(ADR-233, BR-D1) — set by ``anchor_points`` and by the landing pass, never by the
completion. Every writer of an anchor stamps ``written_seq`` (the observation
current at the write) and ``written_at``; an anchor without ``written_seq`` was
written before the point existed.

**An anchor to a branch the graph does not have is a silent disappearance.** The
edge writer MATCHes both ends, so a missing branch node yields no edge, no error
and an entry that simply stops being visible once reads move to this dimension.
:func:`anchor_entry` therefore checks first and REPORTS what it could not anchor,
rather than counting the write as done — the same rule the branch sweep applies
to an empty report.

That rule has to hold at every step of the write, and for a long time it held at
only one of the three (AF-125). The branch presence was probed, but the edge
write itself was counted from the call rather than from its result, and the
branch this module INVENTS was taken on the writer's word. Both are the same
mistake: a claim about the graph derived from having asked rather than from what
came back. So now presence is re-read after an invention, and the edge write is
assigned and checked — a refusal is a distinct report (``unwritable_branches``),
because "the branch is not there" and "the branch is there and the edge would not
write" call for different repairs. ``restore_anchors`` got this right first
(AF-28) and is the shape the rest follows.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol

from graph_service.domain.branches import (
    BRANCH_STATUS_DELETED,
    CypherRunner,
    branch_fqn,
    default_branches,
    is_git_branch_name,
    set_branch_parent,
    upsert_branch,
)

logger = logging.getLogger(__name__)

ANCHORED_IN = "ANCHORED_IN"

#: The work is not committed yet, so there is no commit to be visible from. The
#: entry belongs to its own task stand and must not leave it (ADR-061 §4).
ANCHOR_PENDING = "pending"
#: Normal state: the entry is reachable from ``commit_sha`` on its branch.
ANCHOR_ANCHORED = "anchored"
#: The commit was lost to a squash or rebase and could not be recovered. The
#: branch name still holds the entry, which is why it is kept as a handle
#: (ADR-061 §8).
ANCHOR_DANGLING = "dangling"


def holds_a_text(alias: str) -> str:
    """Cypher: the node bound to ``alias`` is a text of an entry — the entry (its head) or one of its revisions.

    Both stand on their lines by the same ``ANCHORED_IN`` and the one visibility rule reads both (ADR-233, BR-D4),
    so every road of the branch sweep that gives an anchor its point, commit, incarnation or end carries both. A
    label test rather than a label in the pattern: each road reaches the holder from the branch it seeks first.
    """
    return f"({alias}:KnowledgeEntry OR {alias}:KnowledgeRevision)"


def text_by_fqn(fqn: str, scope: str, alias: str = "k") -> str:
    """Cypher: bind ``alias`` to the text of an entry whose address is the expression ``fqn`` — an entry's or a
    revision's (``<entry>@<n>``), each label sought by its own ``fqn`` index. ``scope`` — the variables the
    subquery needs, as ``CALL (…)`` imports them."""
    return (
        f"CALL ({scope}) {{ MATCH ({alias}:KnowledgeEntry {{fqn: {fqn}}}) RETURN {alias} "
        f"UNION MATCH ({alias}:KnowledgeRevision {{fqn: {fqn}}}) RETURN {alias} }} "
    )


class AnchorStore(Protocol):
    """The narrow surface this module needs, same idiom as ``BranchStore``.

    ``write_transaction`` is here because the write path may have to CREATE the branch it is
    anchoring to — one Council has not observed yet (see :func:`_create_unseen_branch`). That
    goes through :func:`branches.upsert_branch`, which opens a transaction naming the label,
    for the same reason every other branch write does: the opener is what keeps
    ``:Branch(fqn)`` indexed (ADR-060 §1), and index creation cannot happen inside a data
    transaction.
    """

    def write_transaction(
        self, *labels: str,
    ) -> AbstractAsyncContextManager[CypherRunner]: ...

    def upsert_node(
        self, label: str, fqn: str, properties: dict[str, Any],
    ) -> Awaitable[dict[str, Any] | None]: ...

    def create_edge(
        self,
        source_fqn: str,
        target_fqn: str,
        rel_type: str,
        properties: dict[str, Any] | None = None,
    ) -> Awaitable[dict[str, Any] | None]: ...

    def query(
        self, cypher: str, **params: Any,  # noqa: ANN401 — Cypher params are dynamic
    ) -> Awaitable[list[dict[str, Any]]]: ...


@dataclass(frozen=True)
class BranchAnchor:
    """One (repository, branch) pair an entry is bound to."""

    repo_id: str
    branch: str
    #: Empty until the work is first committed — see the module docstring.
    commit_sha: str = ""
    #: The workspace task whose stand this entry was written in, while it waits
    #: for a commit. Without it a ``pending`` entry is invisible to EVERYONE,
    #: including its own author — and an agent that cannot read back what it just
    #: wrote is being lied to about its own work (ADR-061 §4). It also decides
    #: what a deleted task takes with it.
    task_id: str = ""

    @property
    def state(self) -> str:
        return ANCHOR_ANCHORED if self.commit_sha else ANCHOR_PENDING


@dataclass
class AnchorResult:
    """What :func:`anchor_entry` managed to do.

    ``missing_branches`` is not a warning to be logged and dropped: every name in
    it is an entry that will be invisible the moment reads move to this
    dimension.

    ``unwritable_branches`` is kept apart from it on purpose, exactly as
    :class:`RestoreResult` keeps them apart: the branch WAS found, and the edge
    write still returned nothing. That is a graph defect (an endpoint that is not
    shaped the way every edge path expects), not a missing branch, and the two
    have different repairs.

    ``written`` counts CONFIRMED edges. Counting calls made the number a
    statement about this module's intentions rather than about the graph — and
    the one number a caller uses it for ("did my knowledge land where I said?")
    is precisely the one it could not answer.
    """

    written: int = 0
    #: The pairs the graph confirmed, in ``repo_id/branch`` form. Kept because
    #: the count alone cannot answer WHERE the entry landed, and that is the
    #: question the author asks — the MCP answer used to fill it from the
    #: request instead, which meant it never disagreed with itself.
    written_branches: list[str] = field(default_factory=list)
    #: The same anchors as BRANCH NAMES, with no repository segment — what a surface
    #: showing "where did this land" wants. Carried rather than re-derived by the reader:
    #: a branch name may itself contain slashes (`fix/…`, `feat/…`, `release/…`), so
    #: `split("/", 1)[-1]` on a value whose shape the reader has to guess removes a real
    #: segment of the name. That is AF-322, and it survived because the two write paths
    #: put DIFFERENT shapes into the same response field.
    written_branch_names: list[str] = field(default_factory=list)
    missing_branches: list[str] = field(default_factory=list)
    unwritable_branches: list[str] = field(default_factory=list)
    #: Names git itself refuses (``branches.is_git_branch_name``) — ``*`` above all, the
    #: wide-view sentinel. Kept apart from ``missing_branches``: a missing branch may appear
    #: after a push or a sweep, a refused name never will, so the repair is the caller's.
    invalid_branches: list[str] = field(default_factory=list)

    @property
    def failed_branches(self) -> list[str]:
        """Every pair that did not take the entry, whatever the reason — the one list a
        sentence about "where it did not land" should read, so that a reason added later
        cannot be left out of it (a refused name once was, and the warning named nothing)."""
        return self.missing_branches + self.unwritable_branches + self.invalid_branches

    @property
    def complete(self) -> bool:
        return not self.failed_branches


EXISTING_BRANCH_FQNS = """
// anchors:existing-branches
MATCH (b:Branch)
WHERE b.fqn IN $fqns
// The incarnation is stamped onto the anchor so a branch whose NAME is later
// reused cannot resurrect this entry (ADR-061 §12, D7). Defaults to '1' for
// every branch written before the field existed.
RETURN b.fqn AS fqn, coalesce(b.incarnation, '1') AS incarnation, coalesce(b.tip_seq, 0) AS tip_seq
"""


def written_stamp(tip_seq: int | None) -> dict[str, Any]:
    """What every writer of an anchor stamps on it about the write (ADR-233, BR-D1).

    ``written_seq`` — the observation the line was at (0: none yet); ``written_at`` — when, read by
    ``anchor_points`` to know whether a reading of the writer's tree can still arrive. The point is
    written ABSENT: ``create_edge`` merges, so an anchor written again loses the point of the text it
    held before and is settled anew; an imported anchor's point is an observation of another journal.
    """
    return {
        "written_seq": int(tip_seq or 0), "written_at": datetime.now(UTC).isoformat(),
        "point_seq": None, "point_sha": None,
    }


async def _create_unseen_branch(
    store: AnchorStore, project_id: str, anchor: BranchAnchor,
) -> bool:
    """Put a branch Council has not observed into the graph.

    Returns whether the invention was ATTEMPTED, not whether it landed: neither
    ``upsert_branch`` nor ``set_branch_parent`` reports back, so this side cannot
    honestly claim more. The caller re-reads the branch from the graph and treats
    a branch that is not there as missing (AF-125).

    Deliberately the same shape ``register_task_branch`` writes for a workspace
    task: no tip (there is no commit this side can name), ``observed=false`` so
    the next authoritative sweep does not read its own blindness as a deletion,
    and a parent so the branch is not stranded — a reader on it must still see
    what the default branch knows.

    The parent is the repository's default and is marked INFERRED, because that
    is what it is. A task knows the branch it was cut from and writes the same
    edge as a fact; nobody here knows, and claiming otherwise would put a guess
    where ADR-061 §7 requires an honest flag.

    A repository with no default in the graph creates nothing. There is nothing
    to hang the branch from, and a parentless branch would strand the entry where
    no reader reaches it — worse than leaving it unanchored, which at least lets
    the migration pass bind it after the first sweep.
    """
    if not anchor.repo_id or not anchor.branch:
        return False
    defaults = await default_branches(store, project_id)
    parent = next(
        (d.name for d in defaults if d.repo_id == anchor.repo_id), "",
    )
    if not parent or parent == anchor.branch:
        return False
    await upsert_branch(
        store,
        project_id=project_id,
        repo_id=anchor.repo_id,
        name=anchor.branch,
        tip_sha="",
        parent_inferred=True,
        observed=False,
    )
    await set_branch_parent(
        store,
        project_id=project_id,
        repo_id=anchor.repo_id,
        child=anchor.branch,
        parent=parent,
    )
    logger.info(
        "branch %s/%s was not in the graph — recorded as unobserved so the "
        "entry stays on it instead of being published to the defaults",
        anchor.repo_id, anchor.branch,
    )
    return True


async def anchor_entry(
    store: AnchorStore,
    *,
    project_id: str,
    entry_fqn: str,
    anchors: list[BranchAnchor],
    create_missing: bool = False,
) -> AnchorResult:
    """Bind one knowledge entry to a set of (repository, branch) pairs.

    Idempotent: the edge writer merges, so re-anchoring the same pair updates the
    commit and state rather than duplicating the edge. That matters because an
    entry is re-anchored on its first commit (``pending`` → ``anchored``) and
    again if a squash moves the commit.

    Branches that are not in the graph are reported, never silently skipped.

    ``create_missing`` is for the WRITE path only. An author naming a branch
    Council has not seen is the ordinary case, not an error: a task's branch
    lives in the VM stand until someone pushes, a developer may not be ready to
    push, and a branch testing a hypothesis may never be pushed at all. Binding
    such an entry to the project's defaults — what happened before — publishes to
    everyone exactly the note its author meant to keep beside their own work.

    The migration pass deliberately leaves it off. It binds pre-existing entries
    to defaults that already exist, and a name it cannot find is a fact about the
    graph; inventing a branch there would manufacture the very dimension it is
    migrating into.
    """
    result = AnchorResult()
    # A name git itself refuses is not a branch, whatever a caller sent (ADR-116). Checked
    # here, where every anchor passes — store, move, revival — and for EXISTING nodes too:
    # a write on 2026-08-24 invented a branch called `*` (the wide-view sentinel), and
    # refusing only the invention would let later writes keep hanging entries on it.
    usable: list[BranchAnchor] = []
    for anchor in anchors:
        if is_git_branch_name(anchor.branch):
            usable.append(anchor)
        else:
            result.invalid_branches.append(f"{anchor.repo_id}/{anchor.branch}")
    if result.invalid_branches:
        logger.warning(
            "entry %s was not anchored to %s — git refuses those as branch names",
            entry_fqn, ", ".join(result.invalid_branches),
        )
    if not usable:
        return result

    wanted = {
        branch_fqn(project_id, a.repo_id, a.branch): a for a in usable
    }
    rows = await store.query(EXISTING_BRANCH_FQNS, fqns=list(wanted))
    present = {row["fqn"]: row for row in rows}

    if create_missing:
        invented = [
            fqn
            for fqn, anchor in wanted.items()
            if fqn not in present
            and await _create_unseen_branch(store, project_id, anchor)
        ]
        # Re-read rather than assume. The invention is two writes deep
        # (``upsert_branch`` then ``set_branch_parent``) and neither reports
        # back, so "I called it" is not "it is there" — and the incarnation the
        # anchor must carry is the graph's, not the literal '1' this code used
        # to write on faith. A branch that did not land simply stays absent and
        # is reported as missing, which is the honest diagnosis.
        if invented:
            rows = await store.query(EXISTING_BRANCH_FQNS, fqns=invented)
            present.update({row["fqn"]: row for row in rows})

    for fqn, anchor in wanted.items():
        if fqn not in present:
            result.missing_branches.append(f"{anchor.repo_id}/{anchor.branch}")
            continue
        # The RESULT is checked, not assumed — same rule as ``restore_anchors``
        # (AF-28). ``create_edge`` matches both ends on the shared ``:Entity``
        # label and returns nothing when either is missing, so counting the call
        # reports an anchor that does not exist. Nobody notices until a reader
        # comes up empty, which is the one failure an unanchored entry cannot
        # recover from on its own.
        written = await store.create_edge(
            entry_fqn,
            fqn,
            ANCHORED_IN,
            {
                "commit_sha": anchor.commit_sha,
                "anchor_state": anchor.state,
                "task_id": anchor.task_id,
                # Which incarnation of the branch this belongs to. A branch
                # revived under a recycled name gets a new one, so this anchor
                # stops matching and the abandoned entry stays archived.
                "incarnation": str(present[fqn].get("incarnation") or "1"),
                **written_stamp(present[fqn].get("tip_seq")),
            },
        )
        if written is None:
            result.unwritable_branches.append(f"{anchor.repo_id}/{anchor.branch}")
            continue
        result.written += 1
        result.written_branches.append(f"{anchor.repo_id}/{anchor.branch}")
        result.written_branch_names.append(anchor.branch)

    if result.missing_branches:
        logger.warning(
            "entry %s could not be anchored to %s — those branches are not in "
            "the graph", entry_fqn, ", ".join(result.missing_branches),
        )
    if result.unwritable_branches:
        logger.warning(
            "entry %s could not be anchored to %s — the branches exist and the "
            "edge write was refused, which means one of the two nodes is not "
            "shaped the way every edge path expects",
            entry_fqn, ", ".join(result.unwritable_branches),
        )
    return result


BRANCHES_BY_NAME = """
// anchors:branches-by-name
MATCH (b:Branch {project_id: $project_id})
WHERE b.name IN $names
RETURN b.fqn AS fqn,
       b.name AS name,
       b.repo_id AS repo_id,
       coalesce(b.incarnation, '1') AS incarnation,
       coalesce(b.tip_seq, 0) AS tip_seq,
       b.status AS status
ORDER BY b.name, b.repo_id
"""


@dataclass(frozen=True)
class IncomingAnchor:
    """An anchor arriving in an export bundle, before it is placed.

    Shaped by what the bundle can honestly say: a branch NAME, and the
    source-side values that describe the anchor itself. ``repo_id`` is the
    source project's repository UUID — a hint for disambiguation, never an
    identity in the target.
    """

    name: str
    repo_id: str = ""
    incarnation: str = "1"
    commit_sha: str = ""
    anchor_state: str = ANCHOR_ANCHORED
    task_id: str = ""


@dataclass
class RestoreResult:
    """What :func:`restore_anchors` placed, and what it refused to guess at."""

    written: int = 0
    #: Names with no branch of that name in the target project.
    unknown_branches: list[str] = field(default_factory=list)
    #: Names carried by more than one repository, where nothing in the bundle
    #: says which. Reported rather than picked — see the docstring.
    ambiguous_branches: list[str] = field(default_factory=list)
    #: Names the edge write itself refused, which means one of the two nodes is
    #: not shaped the way every edge path expects. Separate from "unknown"
    #: because the branch WAS found: this is a graph defect, not a missing branch.
    unwritable_branches: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class PlacedAnchor:
    """Where an incoming anchor lands in the target: its branch node, the name it came by, and the
    ``ANCHORED_IN`` properties it carries there."""

    branch_fqn: str
    name: str
    properties: Mapping[str, Any]


async def place_incoming_anchors(
    store: AnchorStore,
    *,
    project_id: str,
    incoming: Sequence[IncomingAnchor],
    same_project: bool,
) -> tuple[list[PlacedAnchor], RestoreResult]:
    """Find, without writing anything, the branch each incoming anchor names in the target — by the rules
    :func:`restore_anchors` states — and what it refused to guess at (``written`` stays 0)."""
    result = RestoreResult()
    names = sorted({a.name for a in incoming if a.name})
    rows = await store.query(BRANCHES_BY_NAME, project_id=project_id, names=names) if names else []
    by_name: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        by_name.setdefault(str(row.get("name") or ""), []).append(row)

    placed: list[PlacedAnchor] = []
    for anchor in incoming:
        chosen = _chosen_branch(anchor, by_name.get(anchor.name, []), result)
        if chosen is None:
            continue
        placed.append(PlacedAnchor(
            branch_fqn=str(chosen.get("fqn") or ""),
            name=anchor.name,
            properties={
                "commit_sha": anchor.commit_sha, "incarnation": anchor.incarnation or "1",
                "anchor_state": anchor.anchor_state or ANCHOR_ANCHORED,
                "task_id": anchor.task_id if same_project else "",
                **written_stamp(chosen.get("tip_seq")),
            },
        ))
    return placed, result


def _chosen_branch(
    anchor: IncomingAnchor, candidates: list[dict[str, Any]], result: RestoreResult,
) -> dict[str, Any] | None:
    """The target's branch of the anchor's name — the one in the anchor's repository, else the only one — or
    ``None``, with the name recorded in ``result`` as unknown or ambiguous."""
    if not candidates:
        result.unknown_branches.append(anchor.name)
        return None
    chosen = next((c for c in candidates if str(c.get("repo_id") or "") == anchor.repo_id), None)
    if chosen is not None or len(candidates) == 1:
        return chosen or candidates[0]
    result.ambiguous_branches.append(anchor.name)
    return None


async def restore_anchors(
    store: AnchorStore,
    *,
    project_id: str,
    entry_fqn: str,
    incoming: list[IncomingAnchor],
    same_project: bool,
) -> RestoreResult:
    """Re-place an imported entry's anchors on branches the target ALREADY has.

    Three decisions are worth stating, because each has a wrong answer that
    looks reasonable:

    **A branch is never created here.** ``anchor_entry`` may invent one, because
    on the write path an author naming an unpushed branch is ordinary. A bundle
    is not an author: branch existence is the sweep's truth, and manufacturing a
    ``:Branch`` from a bundle would put a line of work in the graph that no
    repository has.

    **The incarnation comes from the BUNDLE, not from the target's branch.**
    ``anchor_entry`` stamps the branch's current incarnation, which is right when
    someone is writing now. Here it would be exactly wrong: a branch whose name
    was reused after deletion is a different line of work, and stamping the new
    incarnation would raise the predecessor's abandoned knowledge onto it (D7,
    found live 2026-08-02). Carrying the original value means such an anchor
    simply does not match — the entry is restored, and stays invisible on a name
    that now means something else.

    **A foreign ``task_id`` is cleared.** A task-workspace stand id from another
    project names no stand here, and an anchor private to a stand that does not
    exist is invisible to everyone including the importer. Cleared, the anchor
    belongs to its branch for every reader, which is the admissible-anchor rule's
    own treatment of a pending anchor with no stand. Preserved only for a true
    restore into the same project, where the stand may still be there.

    Ambiguity is reported, not resolved: two repositories of one project
    routinely both call a branch ``main`` (ADR-046), so picking one would anchor
    the entry to work it never described.

    Where each anchor lands is :func:`place_incoming_anchors`, which an imported
    revision's anchors take too (BR-4.3d-2).
    """
    placed, result = await place_incoming_anchors(
        store, project_id=project_id, incoming=incoming, same_project=same_project,
    )
    for anchor in placed:
        # The RESULT is checked, not assumed: ``create_edge`` returns nothing when either end is
        # missing, and counting the call would report an anchor that does not exist — the one
        # failure an unanchored entry cannot recover from, unnoticed until a reader comes up empty.
        written = await store.create_edge(entry_fqn, anchor.branch_fqn, ANCHORED_IN, dict(anchor.properties))
        if written is None:
            result.unwritable_branches.append(anchor.name)
            continue
        result.written += 1

    if (
        result.unknown_branches
        or result.ambiguous_branches
        or result.unwritable_branches
    ):
        logger.warning(
            "imported entry %s: %d anchor(s) placed, unknown branches %s, "
            "ambiguous branches %s, unwritable branches %s",
            entry_fqn, result.written,
            sorted(set(result.unknown_branches)),
            sorted(set(result.ambiguous_branches)),
            sorted(set(result.unwritable_branches)),
        )
    return result


ANCHORS_OF_ENTRY = """
// anchors:of-entry
MATCH (k:KnowledgeEntry {fqn: $entry_fqn})-[a:ANCHORED_IN]->(b:Branch)
RETURN b.repo_id AS repo_id,
       b.name AS branch,
       b.status AS branch_status,
       a.commit_sha AS commit_sha,
       a.anchor_state AS anchor_state,
       a.task_id AS task_id
ORDER BY b.repo_id, b.name
"""


async def anchors_of(
    store: AnchorStore, entry_fqn: str,
) -> list[dict[str, Any]]:
    """Where one entry is anchored, and how firmly."""
    rows = await store.query(ANCHORS_OF_ENTRY, entry_fqn=entry_fqn)
    return [
        {
            "repo_id": row.get("repo_id") or "",
            "branch": row.get("branch") or "",
            "branch_status": row.get("branch_status") or "",
            "commit_sha": row.get("commit_sha") or "",
            "anchor_state": row.get("anchor_state") or ANCHOR_PENDING,
            "task_id": row.get("task_id") or "",
        }
        for row in rows
    ]


#: Takes the entry off ``$pairs``, and the revisions it kept on those lines with it (ADR-233 BR-D4): each such
#: revision is anchored where the head stands now, with the head's anchor there (``ON CREATE`` — a revision already on
#: that line keeps its own), before its anchor on the line left is taken off. In one statement, so no reader finds the
#: line the entry left still holding its earlier text. A revision another line wrote stays on that line.
DETACH_ANCHORS = """
// anchors:detach
MATCH (k:KnowledgeEntry {fqn: $entry_fqn})
CALL (k) {
  MATCH (r:KnowledgeRevision)-[:REVISION_OF]->(k)
  MATCH (r)-[left:ANCHORED_IN]->(was:Branch)
  WHERE [was.repo_id, was.name] IN $pairs
  CALL (r, k) {
    MATCH (k)-[now:ANCHORED_IN]->(there:Branch)
    WHERE NOT [there.repo_id, there.name] IN $pairs
    MERGE (r)-[carried:ANCHORED_IN]->(there)
    ON CREATE SET carried = properties(now)
  }
  DELETE left
}
MATCH (k)-[a:ANCHORED_IN]->(b:Branch)
WHERE [b.repo_id, b.name] IN $pairs
WITH a, b.name AS name
DELETE a
RETURN name
"""


@dataclass
class MoveResult:
    """What :func:`move_entry_anchors` did, read back from the graph.

    ``before`` and ``after`` are branch NAMES as the graph holds them, not as the request
    spelled them — the author's question is "where is it now", and a value copied from the
    request can never disagree with itself (the AF-125 lesson ``AnchorResult`` carries too).
    """

    before: list[str] = field(default_factory=list)
    after: list[str] = field(default_factory=list)
    #: The anchoring of the pairs the entry was NOT on yet.
    added: AnchorResult = field(default_factory=AnchorResult)
    #: Branches the entry was taken off.
    detached: list[str] = field(default_factory=list)

    @property
    def complete(self) -> bool:
        return self.added.complete

    @property
    def unchanged(self) -> bool:
        return self.complete and not self.added.written and not self.detached


def _branch_names(rows: list[dict[str, Any]]) -> list[str]:
    # Whole names — a branch name may itself contain slashes (AF-322). One name per branch
    # even when several repositories carry it: the reader asks WHICH line, and the same line
    # in two repositories of one project is one answer (B1.5.a).
    return sorted({str(row["branch"]) for row in rows if row.get("branch")})


async def move_entry_anchors(
    store: AnchorStore,
    *,
    project_id: str,
    entry_fqn: str,
    anchors: list[BranchAnchor],
    create_missing: bool = True,
) -> MoveResult:
    """Put one entry on exactly ``anchors``, taking it off every other branch (ADR-116).

    What it does NOT do, first, because it is the reason for the order below: it never leaves
    the entry with no anchor. The pairs the entry is not on yet are written FIRST, and the old
    pairs are taken off only once every new one has landed. A failure part-way therefore
    leaves the entry visible in both places — reported, and repairable by moving it again —
    rather than in none, which is the one state an entry cannot recover from on its own: a
    reader cannot find it, so nobody can ask to move it.

    A pair the entry already sits on is not rewritten. ``anchor_entry`` MERGEs, so rewriting
    it would replace a completed anchor's commit with the request's (empty) one and turn it
    back into a pending anchor.

    The revisions the head kept on the lines it leaves go with it (``DETACH_ANCHORS``); a revision another line wrote
    stays there.

    Only this entry's edges are touched, and only the ones read at the start: the detach names
    them explicitly rather than "everything not in the target", so an anchor another writer
    adds meanwhile (a squash repair, ADR-061 §8) is not swept away with the stale ones.

    ``create_missing`` has the write path's meaning (see :func:`anchor_entry`): a branch
    Council has not observed may be recorded when a WRITER measured it, never when the target
    is the project's defaults, which exist by definition.
    """
    if not anchors:
        raise ValueError(
            "moving an entry needs somewhere to move it to — an empty target would leave it "
            "anchored nowhere, and an unanchored entry answers nobody",
        )
    current = await anchors_of(store, entry_fqn)
    result = MoveResult(before=_branch_names(current), after=_branch_names(current))
    held = {(row["repo_id"], row["branch"]) for row in current}
    wanted = {(a.repo_id, a.branch) for a in anchors}

    fresh = [a for a in anchors if (a.repo_id, a.branch) not in held]
    if fresh:
        result.added = await anchor_entry(
            store,
            project_id=project_id,
            entry_fqn=entry_fqn,
            anchors=fresh,
            create_missing=create_missing,
        )
        if not result.added.complete:
            logger.warning(
                "entry %s was not moved off %s: the target %s did not take it, so the old "
                "anchors stay rather than leave it anchored nowhere",
                entry_fqn, ", ".join(result.before) or "nothing",
                ", ".join(result.added.failed_branches),
            )
            result.after = _branch_names(await anchors_of(store, entry_fqn))
            return result

    stale = sorted(held - wanted)
    if stale:
        rows = await store.query(
            DETACH_ANCHORS, entry_fqn=entry_fqn, pairs=[list(pair) for pair in stale],
        )
        result.detached = sorted({str(row["name"]) for row in rows if row.get("name")})
    if fresh or stale:
        result.after = _branch_names(await anchors_of(store, entry_fqn))
    return result


COMPLETE_PENDING_ANCHORS = f"""
// anchors:complete-pending
MATCH (k)-[a:ANCHORED_IN]->(b:Branch {{
  project_id: $project_id, repo_id: $repo_id, name: $branch
}})
WHERE a.anchor_state = $pending AND {holds_a_text("k")}
SET a.commit_sha = $commit_sha, a.anchor_state = $anchored
RETURN count(a) AS completed
"""


async def complete_pending_anchors(
    store: AnchorStore,
    *,
    project_id: str,
    repo_id: str,
    branch: str,
    commit_sha: str,
) -> int:
    """Fill in the commit for every entry still waiting on one for this branch.

    The primitive behind the deferred anchor (ADR-061 §2). Called when the work
    on a branch is first committed; the trigger that notices that commit is B2.2.

    Deliberately batch and deliberately only ``pending``: an already-anchored
    entry describes an older commit and must keep it, or a later commit would
    quietly re-date every entry the branch ever carried.
    """
    if not commit_sha:
        raise ValueError("completing an anchor requires a commit sha")
    rows = await store.query(
        COMPLETE_PENDING_ANCHORS,
        project_id=project_id,
        repo_id=repo_id,
        branch=branch,
        commit_sha=commit_sha,
        pending=ANCHOR_PENDING,
        anchored=ANCHOR_ANCHORED,
    )
    return rows[0]["completed"] if rows else 0


# Seeks as `branches.DEFAULT_BRANCHES` says (KR-31): named no line, the plan opened on every branch of the
# installation. Every branch has a name, so asking filters nothing.
COMPLETE_ANCHORS_WITH_TIPS = f"""
// anchors:complete-with-tips
MATCH (k)-[a:ANCHORED_IN]->(b:Branch {{
  project_id: $project_id, repo_id: $repo_id
}})
USING INDEX SEEK b:Branch(project_id, name)
WHERE b.name IS NOT NULL AND a.anchor_state = $pending AND b.tip_sha <> '' AND {holds_a_text("k")}
SET a.commit_sha = b.tip_sha, a.anchor_state = $anchored
RETURN count(a) AS completed
"""


async def complete_anchors_for_repo(
    store: AnchorStore, *, project_id: str, repo_id: str,
) -> int:
    """Complete every pending anchor whose branch now has a commit (ADR-061 §2).

    Called after a branch sweep, because a sweep is how Council **observes** the
    repository rather than being told about it (ADR-061 §6).

    The commit written is the branch tip as the sweep saw it, and it need NOT hold
    the work: an entry written over uncommitted code is completed with the tip its
    work has not reached yet (defect ``knowledge/note/4993b57364274ff295ef0d2758dc1cd6``).
    Where the work is on the line is the anchor's point (``anchor_points``), which
    this completion never sets; once the point is known it becomes the commit.

    The exact commit is a repair handle for squash/rebase re-anchoring
    (ADR-061 §8), so any commit on the branch serves. What must never happen is
    completing against a commit on the PARENT branch.

    One query per repository, not one per branch: a sweep of 45 branches should
    not become 45 round trips to flip a handful of edges. A revision's pending anchor
    is completed with the entries' (ADR-233, BR-D4): while pending with a task, only
    that task reads it.
    """
    rows = await store.query(
        COMPLETE_ANCHORS_WITH_TIPS,
        project_id=project_id,
        repo_id=repo_id,
        pending=ANCHOR_PENDING,
        anchored=ANCHOR_ANCHORED,
    )
    return rows[0]["completed"] if rows else 0


UNANCHORED_ENTRIES = """
// anchors:unanchored
MATCH (k:KnowledgeEntry {project_id: $project_id})
WHERE NOT (k)-[:ANCHORED_IN]->(:Branch)
  AND (k.deleted_at IS NULL OR k.deleted_at = '')
RETURN k.fqn AS fqn
ORDER BY k.fqn
"""


async def unanchored_entry_fqns(
    store: AnchorStore, project_id: str,
) -> list[str]:
    """Entries with no branch at all.

    Every entry written before this dimension existed, plus any the write path
    failed to anchor. They are the migration's input (ADR-061 §14) and, once the
    migration has run, a standing alarm: an unanchored entry is one that will
    answer nobody.
    """
    rows = await store.query(UNANCHORED_ENTRIES, project_id=project_id)
    return [row["fqn"] for row in rows]


async def default_anchors(
    store: AnchorStore, project_id: str,
) -> list[BranchAnchor]:
    """The project's base branches, ready to anchor to.

    What a write that names no branch binds to, and what the migration binds
    legacy entries to — deliberately the same set, because they answer the same
    question: "where does knowledge live when nobody said otherwise?". Two
    implementations of that would drift, and the drift would be invisible until
    someone noticed an entry visible in one place and not the other.

    Empty when the branch sweep has not run for the project yet.
    """
    return [
        BranchAnchor(
            repo_id=default.repo_id,
            branch=default.name,
            commit_sha=default.tip_sha,
        )
        for default in await default_branches(store, project_id)
        # A row missing either half cannot be turned into an FQN, and building
        # one anyway raises — which would abandon the whole batch and leave the
        # entry unanchored over one malformed default. Skip the row, keep the
        # rest: partial binding beats none.
        if default.repo_id and default.name
    ]


@dataclass
class MigrationResult:
    """What the one-off pass did, and why it stopped if it did."""

    entries_anchored: int = 0
    anchors_written: int = 0
    #: Entries the pass found but could not bind. Never silently dropped: each
    #: one answers nobody once reads move to this dimension.
    left_unanchored: list[str] = field(default_factory=list)
    #: Set when the project has no default branch in the graph yet.
    skipped_reason: str = ""


async def migrate_unanchored_to_default(
    store: AnchorStore, project_id: str,
) -> MigrationResult:
    """Bind every pre-existing entry to the project's default branches.

    ADR-061 §14: entries written before the branch dimension existed do not need
    to be sorted onto branches retrospectively — by construction they describe
    what is merged.

    **Every repository's default branch, not one of them.** Visibility is asked
    per ``(repository, branch)`` reader, so an entry bound only to repository A's
    default is invisible to a reader working in repository B — a silent loss of
    knowledge that is visible everywhere today. Binding to all of them is what
    reproduces current behaviour exactly, which is the whole job of a migration.

    The commit is filled in with the branch's current tip. Leaving it empty would
    mean ``pending``, and ``pending`` means "visible only inside its own task
    stand" — the migration would hide all 1124 entries instead of preserving
    them. The tip is the honest value available: the commit each entry was really
    written against is recorded nowhere, and the commit is a repair handle for
    squash/rebase re-anchoring (ADR-061 §8), not the visibility filter — that is
    the branch graph's job.

    A project whose branches have not been swept yet is SKIPPED with a reason,
    not migrated to nothing. Idempotent: it only ever selects entries that have
    no anchor, so a second run finds nothing.
    """
    result = MigrationResult()
    anchors = await default_anchors(store, project_id)
    if not anchors:
        result.skipped_reason = (
            "no default branch in the graph for this project — the branch sweep "
            "has not run yet"
        )
        return result

    fqns = await unanchored_entry_fqns(store, project_id)
    if not fqns:
        return result

    for fqn in fqns:
        outcome = await anchor_entry(
            store, project_id=project_id, entry_fqn=fqn, anchors=anchors,
        )
        if outcome.written:
            result.entries_anchored += 1
            result.anchors_written += outcome.written
        else:
            result.left_unanchored.append(fqn)
    # What predates branches is merged: observation 0 of every line (ADR-233, BR-D9).
    await store.query(AT_OBSERVATION_ZERO, fqns=fqns)

    logger.info(
        "anchor migration: project=%s entries=%d anchors=%d left=%d",
        project_id, result.entries_anchored, result.anchors_written,
        len(result.left_unanchored),
    )
    return result


AT_OBSERVATION_ZERO = """
// anchors:at-observation-zero
MATCH (k:KnowledgeEntry)-[a:ANCHORED_IN]->(:Branch)
WHERE k.fqn IN $fqns AND a.point_seq IS NULL
SET a.point_seq = 0, a.point_sha = ''
"""


# One statement: the entries go with every revision of theirs, and the task's revisions of other entries with them —
# a revision left behind would stand on its line with no entry to be a text of.
DISCARD_TASK_ENTRIES = """
// anchors:discard-task
OPTIONAL MATCH (k:KnowledgeEntry)-[a:ANCHORED_IN]->(:Branch)
WHERE a.task_id = $task_id AND a.anchor_state = $pending
WITH collect(DISTINCT k) AS entries
OPTIONAL MATCH (own:KnowledgeRevision)-[ra:ANCHORED_IN]->(:Branch)
WHERE ra.task_id = $task_id AND ra.anchor_state = $pending
WITH entries, collect(DISTINCT own) AS own
WITH entries, COLLECT {
  UNWIND own + COLLECT { UNWIND entries AS e MATCH (r:KnowledgeRevision)-[:REVISION_OF]->(e) RETURN r } AS r
  RETURN DISTINCT r
} AS texts
CALL (texts) { UNWIND texts AS r DETACH DELETE r }
CALL (entries) { UNWIND entries AS k DETACH DELETE k }
RETURN size(entries) AS discarded, size(texts) AS revisions
"""


async def discard_task_knowledge(store: AnchorStore, task_id: str) -> int:
    """Drop the entries a deleted task never committed (ADR-061 §4).

    A task can be abandoned having committed nothing — three runs in a row ended
    that way during the 2026-07/08 debugging cycle. Its entries describe work
    that exists nowhere, so they leave with it and no rubbish is left behind.

    **Only ``pending`` ones.** An entry whose anchor was completed describes work
    that landed in the repository; the task row is bookkeeping, and deleting
    knowledge about merged code because the bookkeeping was tidied up would be
    losing exactly what the system is for.

    Hard delete rather than soft: a soft-deleted entry is one a human may restore,
    and this describes code no one has. Every revision goes too: the ones of the
    entries discarded, and the task's own edits of entries that stay (ADR-233,
    BR-D4) — the work they describe exists nowhere either.

    Returns how many entries went; the revisions are logged.
    """
    if not task_id:
        raise ValueError("discarding task knowledge requires a task id")
    rows = await store.query(
        DISCARD_TASK_ENTRIES, task_id=task_id, pending=ANCHOR_PENDING,
    )
    if not rows:
        return 0
    discarded, texts = int(rows[0]["discarded"]), int(rows[0]["revisions"])
    if texts:
        logger.info("discarded task %s: %d entries and %d revisions", task_id, discarded, texts)
    return discarded


REANCHOR_ONTO_MERGE = f"""
// anchors:reanchor-onto-merge
MATCH (k)-[a:ANCHORED_IN]->(src:Branch {{
  project_id: $project_id, repo_id: $repo_id, name: $source
}})
WHERE a.anchor_state = $anchored AND {holds_a_text("k")}
MATCH (tgt:Branch {{project_id: $project_id, repo_id: $repo_id, name: $target}})
MERGE (k)-[t:ANCHORED_IN]->(tgt)
  ON CREATE SET t.task_id = '', t.written_seq = coalesce(tgt.tip_seq, 0), t.written_at = $now
// The merge commit is in the tip this sweep just observed: the anchor's work is on the target from that
// observation on (ADR-233, BR-D1). A target anchor that already had a point keeps it.
SET t.point_sha = CASE WHEN t.point_seq IS NULL AND tgt.tip_seq IS NOT NULL THEN tgt.tip_sha ELSE t.point_sha END
SET t.point_seq = coalesce(t.point_seq, tgt.tip_seq)
SET t.commit_sha = $merge_commit_sha,
    t.anchor_state = $anchored,
    a.anchor_state = $dangling
RETURN count(DISTINCT k) AS moved
"""


async def reanchor_onto_merge_commit(
    store: CypherRunner,
    *,
    project_id: str,
    repo_id: str,
    source: str,
    target: str,
    merge_commit_sha: str,
) -> int:
    """Move the anchors of a squashed or rebased branch onto the merge commit.

    ADR-061 §8. A squash or a rebase replaces the source's commits with new
    ones, so every anchor on that branch names a commit that no longer resolves
    anywhere. Visibility itself survives — the ``MERGED_INTO`` edge carries it,
    and that is the whole point of recording merges in the graph — but the
    commit stops being a handle anyone can use, which is what the repair paths
    of §8 exist to restore.

    So the entry gains an anchor on the TARGET at the commit the merge actually
    produced, and its original anchor is marked ``dangling`` rather than
    deleted: the branch name outlives both operations and is the last handle
    left if the commit is ever needed again.

    Only ``anchored`` entries move. A ``pending`` one has no commit to lose and
    belongs to a task stand, not to the merge; a ``dangling`` one has already
    been through this.

    A revision on the branch is a text of its entry on that line (ADR-233, BR-D4)
    and moves the same way; the count returned is of texts moved, entries and
    revisions alike.
    """
    if not merge_commit_sha:
        raise ValueError(
            "re-anchoring after a squash requires the merge commit — without it "
            "the entry would trade a stale commit for no commit at all",
        )
    if source == target:
        raise ValueError("a branch cannot be merged into itself")
    rows = await store.query(
        REANCHOR_ONTO_MERGE,
        project_id=project_id,
        repo_id=repo_id,
        source=source,
        target=target,
        merge_commit_sha=merge_commit_sha,
        anchored=ANCHOR_ANCHORED,
        dangling=ANCHOR_DANGLING,
        now=datetime.now(UTC).isoformat(),
    )
    return rows[0]["moved"] if rows else 0


# Seeks as `branches.DEFAULT_BRANCHES` says (KR-31): 36 270 store accesses a call on the stand when it read every
# branch of the installation (2026-11-02).
STALE_ANCHORS = f"""
// anchors:stale-incarnation
MATCH (b:Branch {{project_id: $project_id, repo_id: $repo_id}})
USING INDEX SEEK b:Branch(project_id, name)
WHERE b.name IS NOT NULL AND b.status <> $deleted
MATCH (k)-[a:ANCHORED_IN]->(b)
WHERE {holds_a_text("k")} AND (k.deleted_at IS NULL OR k.deleted_at = '')
  AND coalesce(a.incarnation, '1') <> coalesce(b.incarnation, '1')
RETURN k.fqn AS entry_fqn,
       b.name AS branch,
       coalesce(a.commit_sha, '') AS commit_sha,
       coalesce(a.anchor_state, $pending) AS anchor_state,
       coalesce(a.incarnation, '1') AS anchor_incarnation,
       coalesce(b.incarnation, '1') AS branch_incarnation,
       coalesce(b.tip_sha, '') AS branch_tip_sha
ORDER BY branch, entry_fqn
"""


@dataclass(frozen=True)
class StaleAnchor:
    """An anchor written under an EARLIER incarnation of a branch that is live again (ADR-167).

    The visibility predicate requires the two incarnations to match, so while this anchor stays
    stale its entry is invisible to every read that goes through the branch — the default view,
    the branch's own, and the wide one. On production 2026-09-25 that was 20 live entries of one
    project, and every one of their branches had come back on the SAME line of work.
    """

    entry_fqn: str
    branch: str
    commit_sha: str
    anchor_state: str
    anchor_incarnation: str
    branch_incarnation: str
    branch_tip_sha: str

    @property
    def provable(self) -> bool:
        """Only a completed anchor names a commit git can be asked about.

        A ``pending`` one has no commit yet, and a ``dangling`` one names a commit a squash or a
        rebase removed (ADR-061 §8) — its knowledge already travels on the merge target's anchor.
        """
        return self.anchor_state == ANCHOR_ANCHORED and bool(self.commit_sha)


async def stale_anchors(
    store: AnchorStore, *, project_id: str, repo_id: str,
) -> list[StaleAnchor]:
    """Every anchor of this repository whose branch has moved on to a newer incarnation.

    Deleted branches are left out: an entry on a branch that is gone for good is ARCHIVED by
    design (ADR-061 §12), and nothing about its commit changes that. Deleted ENTRIES are left out
    for the reason they are everywhere else — they answer nobody.

    Lists pending and dangling anchors too, although nobody can re-admit them: the caller counts
    them, and a count of what stays hidden is the only way a reader learns it exists.

    A revision's anchor is listed as an entry's is, under the revision's address (``<entry>@<n>``) in
    ``entry_fqn``: :func:`readmit_anchors` takes either address back.
    """
    if not project_id or not repo_id:
        raise ValueError("listing stale anchors needs both the project and the repository")
    rows = await store.query(
        STALE_ANCHORS,
        project_id=project_id,
        repo_id=repo_id,
        deleted=BRANCH_STATUS_DELETED,
        pending=ANCHOR_PENDING,
    )
    return [
        StaleAnchor(
            entry_fqn=str(row.get("entry_fqn") or ""),
            branch=str(row.get("branch") or ""),
            commit_sha=str(row.get("commit_sha") or ""),
            anchor_state=str(row.get("anchor_state") or ANCHOR_PENDING),
            anchor_incarnation=str(row.get("anchor_incarnation") or "1"),
            branch_incarnation=str(row.get("branch_incarnation") or "1"),
            branch_tip_sha=str(row.get("branch_tip_sha") or ""),
        )
        for row in rows
    ]


READMIT_ANCHORS = f"""
// anchors:readmit
UNWIND $rows AS row
MATCH (b:Branch {{project_id: $project_id, repo_id: $repo_id, name: row.branch}})
WHERE b.status <> $deleted AND coalesce(b.incarnation, '1') = row.to_incarnation
{text_by_fqn("row.entry_fqn", "row")}
MATCH (k)-[a:ANCHORED_IN]->(b)
WHERE a.anchor_state = $anchored
  AND a.commit_sha = row.commit_sha
  AND coalesce(a.incarnation, '1') = row.from_incarnation
SET a.readmitted_from = row.from_incarnation,
    a.readmitted_at = datetime(),
    a.incarnation = row.to_incarnation
RETURN k.fqn AS entry_fqn, b.name AS branch
"""


@dataclass(frozen=True)
class AnchorReadmission:
    """One stale anchor the caller PROVED is on its branch's current line (ADR-167).

    Proved means git said the anchor's commit is contained in the tip the branch has NOW. Every
    field is a compare-and-set condition: an anchor re-stamped, re-committed or moved since it
    was listed, or a branch that changed incarnation again, is left as it is.
    """

    entry_fqn: str
    branch: str
    commit_sha: str
    from_incarnation: str
    to_incarnation: str


@dataclass
class ReadmitResult:
    """What :func:`readmit_anchors` wrote, read back from the graph rather than from the request."""

    readmitted: list[tuple[str, str]] = field(default_factory=list)
    requested: int = 0

    @property
    def changed_since_listed(self) -> int:
        return self.requested - len(self.readmitted)


async def readmit_anchors(
    store: AnchorStore,
    *,
    project_id: str,
    repo_id: str,
    anchors: list[AnchorReadmission],
) -> ReadmitResult:
    """Put anchors the caller proved are on the current line onto the branch's current incarnation.

    **What this does NOT do.** It does not decide anything about git: whether a commit is in a
    branch's history is a question only the holder of the clone can answer, and graph-service
    holds none. The orchestrator's sweep asks (``git_branches.commit_ancestry``) and sends only
    the anchors whose answer was yes. So it cannot, by construction, bring back knowledge of an
    unrelated line that reused a name — that is D7 (ADR-061 §12), and the old anchor's commit
    is not an ancestor of the new line's tip, so it is never sent here.

    Why the incarnation stays on the BRANCH and the repair happens per ANCHOR: the incarnation
    still guards the case it was made for, while the knowledge whose commit the branch still
    contains follows the line — measured 2026-09-25, 14 of 14 hidden anchors on production were
    of that kind.

    ``readmitted_from`` and ``readmitted_at`` stay on the edge as provenance: a reader who
    wonders why an entry reappeared can see that it was re-admitted, from which incarnation and
    when.
    """
    if not project_id or not repo_id:
        raise ValueError("re-admitting anchors needs both the project and the repository")
    result = ReadmitResult(requested=len(anchors))
    if not anchors:
        return result
    for anchor in anchors:
        if not anchor.commit_sha:
            raise ValueError(
                f"re-admitting {anchor.entry_fqn} on {anchor.branch} without a commit — "
                "an anchor is re-admitted only because git proved its commit is on the line",
            )
    rows = await store.query(
        READMIT_ANCHORS,
        project_id=project_id,
        repo_id=repo_id,
        deleted=BRANCH_STATUS_DELETED,
        anchored=ANCHOR_ANCHORED,
        rows=[
            {
                "entry_fqn": a.entry_fqn,
                "branch": a.branch,
                "commit_sha": a.commit_sha,
                "from_incarnation": a.from_incarnation or "1",
                "to_incarnation": a.to_incarnation or "1",
            }
            for a in anchors
        ],
    )
    result.readmitted = [
        (str(row.get("entry_fqn") or ""), str(row.get("branch") or "")) for row in rows
    ]
    for entry_fqn, branch in result.readmitted:
        logger.info(
            "re-admitted %s on %s: its commit is on the branch's current line",
            entry_fqn, branch,
        )
    if result.changed_since_listed:
        logger.info(
            "re-admission of %d anchor(s) in %s/%s skipped: changed since they were listed",
            result.changed_since_listed, project_id, repo_id,
        )
    return result


ARCHIVED_ENTRIES = """
// anchors:archived
MATCH (k:KnowledgeEntry {project_id: $project_id})-[a:ANCHORED_IN]->(b:Branch)
WHERE (k.deleted_at IS NULL OR k.deleted_at = '')
WITH k, collect(b.status) AS statuses, collect(DISTINCT b.name) AS names
// Every branch it lives on is gone. One surviving branch and the entry is
// ordinary knowledge, not an archived attempt.
WHERE all(s IN statuses WHERE s = $deleted)
RETURN k.fqn AS fqn, k.title AS title, names AS branches
ORDER BY k.title
"""


async def archived_entries(
    store: AnchorStore, project_id: str,
) -> list[dict[str, Any]]:
    """Entries whose every branch was deleted without ever being merged.

    ADR-061 §12. An abandoned attempt is knowledge too — "we tried it this way
    and it did not work" — and throwing it away is wasteful. So these are not
    deleted, they are simply not served by the reachability query, whose branches
    they are no longer on.

    That leaves one hazard: *archived* and *lost* look identical from outside.
    This is the query that tells them apart. Without it, "the entries are
    archived" is a claim nobody can check — and an unverifiable claim about
    knowledge disappearing is the kind this whole phase exists to remove.

    An entry that also lives on a surviving branch is not archived: one live
    anchor is enough to make it ordinary knowledge. A branch that was merged and
    then deleted counts as ``merged``, not ``deleted`` (see ``BRANCH_STATUS_*``),
    so the ordinary end of a feature branch never lands here.
    """
    rows = await store.query(
        ARCHIVED_ENTRIES, project_id=project_id, deleted=BRANCH_STATUS_DELETED,
    )
    return [
        {
            "fqn": row.get("fqn") or "",
            "title": row.get("title") or "",
            "branches": sorted(str(b) for b in (row.get("branches") or []) if b),
        }
        for row in rows
    ]


