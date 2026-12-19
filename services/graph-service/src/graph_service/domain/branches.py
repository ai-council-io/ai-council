"""The branch dimension of the graph (ADR-061, B1.1).

Schema: ``knowledge/note/1149a495468347efa78da9a106d06e8a``, section «Branch dimension (ADR-061)».

This module owns the model only — nodes, edges and the reachability question.
Nothing feeds it yet (that is B1.2) and nothing reads through it yet: while the
phase is open the product must behave exactly as it does today. A half-enabled
visibility rule is worse than none, because it lies selectively.

Two things here are easy to get wrong, and both have been paid for once already
in the design:

**The two edges carry knowledge in OPPOSITE directions.** They look symmetrical
and are not::

    (Branch)-[:BRANCHED_FROM]->(Branch)   child  -> parent
    (Branch)-[:MERGED_INTO]->(Branch)     source -> target

Along ``BRANCHED_FROM`` knowledge flows *against* the edge: a child sees its
parent, and the parent must not see the child until a merge happens. Along
``MERGED_INTO`` knowledge flows *with* the edge: the target sees everything
merged into it. Implement them symmetrically and you get a system that compiles,
passes shallow tests, and leaks exactly what it was built to contain.

**``MERGED_INTO`` is not a redundant record of something git already knows.**
ADR-061 §3 says a merge needs no separate step — merged commits become ancestors
and knowledge appears by reachability. That is true of *git*; but reachability
here is answered by Cypher over this graph, not by asking git. The merge fact has
to enter the graph or the query cannot see it. What must never appear is a
separate "now copy the knowledge across" step: the edge appearing *is* the flow.
"""

from __future__ import annotations

import logging
import re
from collections.abc import AsyncIterator, Awaitable, Collection, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from ai_council_shared.branch_vocabulary import (
    BRANCH_STATUS_ACTIVE,
    BRANCH_STATUS_DELETED,
    BRANCH_STATUS_MERGED,
    MERGE_KIND_MERGE,
    MERGE_KIND_REBASE,
    MERGE_KIND_SQUASH,
    MERGE_PROOF_SETTLED,
    MERGE_PROOF_UNPROVEN,
)
from ai_council_shared.git_branches.refs import deletions_to_defer
from ai_council_shared.graph_labels import base_entity_mark
from ai_council_shared.merge_request_lines import merge_request_number
from ai_council_shared.overlay_recipe import OVERLAY_RECIPE

from graph_service.domain import reachability_cache
from graph_service.domain.branch_specs import BranchSpec, MergeSpec, SyncStats
from graph_service.domain.line_journal import (
    JOURNAL_PARAMS,
    LINE_TIP_LABEL,
    NUMBER_THE_TIP,
    RECORD_THE_OBSERVATION,
    unnumbered,
)
from graph_service.domain.parent_cycles import count_parent_cycles
from graph_service.domain.vanished_branches import is_gone, report_vanished

logger = logging.getLogger(__name__)

BRANCH_LABEL = "Branch"

#: One shape for every moment this module writes or compares. The activity
#: window compares these as STRINGS in Cypher-free Python, and a mixed set of
#: offsets would sort by text rather than by time — the same trap
#: ``edge_versioning.normalise_instant`` closes for the history axis.
_INSTANT_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def _now_iso() -> str:
    return datetime.now(UTC).strftime(_INSTANT_FORMAT)

# The vocabulary itself lives in ``ai_council_shared.branch_vocabulary``: the
# orchestrator writes these same words and reads them back, so a definition
# private to this service left the other one spelling literals by hand.
# Re-exported here because this module is where the rest of the domain looks.

#: Merges that REPLACE the source's commits rather than keeping them. Only
#: these strand an anchor; a plain merge leaves the original commits in place
#: as ancestors of the target.
_REWRITING_MERGES = frozenset({MERGE_KIND_SQUASH, MERGE_KIND_REBASE})

#: A git branch name, minus the refs/heads or remote prefix. Deliberately
#: permissive — git itself allows slashes, dots and unicode — but it must not be
#: empty and must not contain the FQN separator, which would make the identifier
#: ambiguous.
_INVALID_NAME = re.compile(r"^$|::")

#: Characters git refuses anywhere in a ref name (``git check-ref-format``): ASCII control
#: characters, space, DEL, and ``~ ^ : ? * [ \``.
_GIT_REFUSED_CHARS = re.compile(r"[\x00-\x20\x7f~^:?*\[\\]")


def is_git_branch_name(name: str) -> bool:
    """Whether git itself could have a branch called ``name`` (``git check-ref-format --branch``).

    What it does NOT do: ask a repository whether the branch EXISTS. It answers only "could git
    ever produce this name", which is what a writer needs before recording a branch — above all
    for ``*``, the wide-view sentinel (``BRANCH_ALL``), which is safe as a sentinel only because
    git refuses it (ADR-116: a write once invented a branch called ``*``). Deliberately NOT used
    by :func:`branch_fqn`: readers must still be able to address a node an older write left
    under such a name, or it could never be cleaned up.

    The rules are git's, and ``tests/unit/test_graph_service/test_a_name_git_refuses_is_never_a_branch.py``
    compares this function against git itself rather than against a list.
    """
    if (
        not name
        or name == "HEAD"
        or name.startswith(("-", "/"))
        or name.endswith(("/", "."))
        or ".." in name
        or "@{" in name
        or "//" in name
        or _GIT_REFUSED_CHARS.search(name)
    ):
        return False
    return not any(
        part.startswith(".") or part.endswith(".lock") for part in name.split("/")
    )


class CypherRunner(Protocol):
    """Anything that can run one Cypher statement: the repository, or a transaction of it.

    One verb for both is what lets a domain function be called inside a transaction without a
    transactional twin of itself. Twins drift, and the drift is invisible — the non-transactional
    copy keeps working, on its own commit.
    """

    def query(
        self, cypher: str, **params: Any,  # noqa: ANN401 — Cypher params are dynamic
    ) -> Awaitable[list[dict[str, Any]]]: ...


class BranchReader(CypherRunner, Protocol):
    """Read-only surface: everything the query-side functions here need.

    Split out from :class:`BranchStore` so a caller that only reads — the anchor
    module asking which branch is the default — is not forced to declare a write
    surface it never uses, or to widen its own Protocol to match.
    """


class BranchStore(BranchReader, Protocol):
    """The write+read surface this module needs.

    Narrow Protocol rather than the concrete ``Neo4jRepository`` — the same
    idiom as :class:`graph_service.repository.GraphQuery`, so a test double or a
    future caching wrapper is a valid argument without typing it ``Any``.

    ``write_transaction`` is the ONLY write surface, and ``upsert_node`` / ``create_edge`` are
    deliberately absent. Two reasons, both paid for once:

    * the opener ensures ``:Branch(fqn)`` is indexed on its very first node (ADR-060 §1);
      writing branches through plain ``query`` silently regresses the label into a full scan;
    * a whole repository's reconciliation is one thing that either happened or did not — the
      deletion pass archives knowledge, and a crash after it, with the report that justified
      it rolled back, is worse than a sweep that did nothing.

    Narrowing the Protocol is what makes the second enforceable rather than remembered: a
    per-node write is not something this module can reach for and forget to wrap.
    """

    def write_transaction(
        self, *labels: str,
    ) -> AbstractAsyncContextManager[CypherRunner]: ...


@asynccontextmanager
async def _writing_branch_graph(
    store: BranchStore, project_id: str, *labels: str,
) -> AsyncIterator[CypherRunner]:
    """The one way this module writes the branch graph: a transaction, then the project's
    cached reachability sets dropped (ADR-116).

    Every write here changes which branches exist, their status, or the ``BRANCHED_FROM`` /
    ``MERGED_INTO`` edges — so it changes what some reader can see, and the sets readers draw
    from are cached (:mod:`reachability_cache`). Dropping them is therefore part of the write,
    not something each caller remembers. Until 2026-09-21 only the sweep's servicer did it, and a
    branch recorded by a WRITE — an entry stored or moved onto a branch nobody has pushed — left
    its own reader on "no such branch" for up to the cache's TTL, without the entry just written.

    Dropped AFTER the transaction, never before: dropped first, a read landing between the drop
    and the commit would cache the graph as it was. And dropped in ``finally``: a commit that
    raised may still have committed, and a spurious drop costs one traversal where a missed one
    costs a TTL of wrong answers.
    """
    try:
        async with store.write_transaction(*labels) as tx:
            yield tx
    finally:
        reachability_cache.invalidate_project(project_id)


def branch_fqn(project_id: str, repo_id: str, name: str) -> str:
    """``<project_id>::branch/<repo_id>/<name>``.

    ``repo_id`` (the ``repositories`` row UUID), not the repository *name*:
    same-named branches in different repositories of a multi-repo project are
    normal (ADR-046), and a rename must not orphan the branch's knowledge.
    """
    if _INVALID_NAME.search(name):
        raise ValueError(f"invalid branch name {name!r}")
    if not project_id or not repo_id:
        raise ValueError("branch_fqn requires both project_id and repo_id")
    return f"{project_id}::branch/{repo_id}/{name}"


#: The one statement that writes ``:Branch`` nodes — the sweep sends hundreds of rows through
#: it, an additive caller sends one, and both get the same rules because there is one copy.
#:
#: Four of those rules are ``CASE`` expressions rather than plain assignments, and each closes
#: a way an honest caller would otherwise destroy something it never meant to touch:
#:
#: * **incarnation.** A branch that comes back from ``deleted`` is a NEW incarnation: the name
#:   was recycled and the previous line of work shares nothing with it (ADR-061 §12). Anchors
#:   carry the incarnation they were written under, so the old ones stop matching and stay
#:   archived. A force-push does NOT bump it — the branch never passed through ``deleted``, and
#:   a rewritten history is the same work, not someone else's. The bump must READ the previous
#:   status, so ``reborn`` is read before the ``SET`` that overwrites it; that ordering is the whole
#:   reason this used to be two statements, and two statements in two transactions is how a
#:   crash between them left an incarnation bumped with the status still ``deleted`` — which
#:   the next sweep bumped again.
#: * **tip_sha / tip_committed_at.** Written only when the caller KNOWS them. An empty value
#:   means the caller could not read it, and ``SET b += props`` would ERASE what an earlier
#:   sweep did read — dropping the branch out of the activity window it belongs in.
#: * **observed.** It bounds what the sweep is entitled to conclude: a branch it has never seen
#:   lives somewhere it cannot read (a task's VM stand, a developer's machine), so "this branch
#:   is gone" would be a statement about its own ignorance. An additive caller has read nothing
#:   and says so — but it must never write that ``false`` over a sweep's ``true``. ``ON CREATE``
#:   is what separates "the node has no flag" (a pre-existing branch, and absence means SEEN)
#:   from "the node is new" (nobody has seen it): assigning ``b.observed`` to itself leaves an
#:   absent property absent, which is exactly what every reader's default expects.
#: * **tip_first_recorded.** The tip the line was born at (KR-19): ``branches.worked_on`` reads a line
#:   still at it as nobody's work — a release line is ``stable`` plus one machine commit, and that commit
#:   is its birth. Recorded from a tip the caller KNOWS, when the node has none: a new node, and a node
#:   written before the field existed, at its first write after it. Recorded anew by a new incarnation,
#:   whose birth is not the old line's — and dropped there when the reviving caller knows no tip, so the
#:   next tip read is recorded. Never touched otherwise: a commit or a force-push moves ``tip_sha`` off it,
#:   and that move is the work it exists to show. This statement is the only writer of a tip, so it is the
#:   only writer of this field. ``reborn`` is read once, before ``SET b += row.props`` overwrites the
#:   status it is read from, and every incarnation rule takes it from there.
#: * **reader_seen_at.** When a reader last asked on the line through the read path (KR-20). Its writer is
#:   the read path (:func:`mark_reader_seen`), never this statement: a row carries no such field, so a sweep
#:   leaves it as it is. Dropped by a new incarnation only — a reader of the old line is not one of this.
#: * **own_work_sha / own_work_seen_at.** A tip the sweep saw strictly ahead of the default (ADR-061
#:   amendment 2026-10-28, ``orchestrator_service.branch_witness``). Written only by a row that saw one;
#:   every other row — the pass after the branch was fast-forwarded into the default above all — keeps
#:   the stored one, because that pass is the one that needs it and git can no longer say. The time moves
#:   only with the sha, so a branch standing ahead on one tip is not rewritten every pass; it is read
#:   before the sha is overwritten. Dropped by a new incarnation: another line's work proves nothing here.
#: * **merge_unproven.** The sweep's verdict (`merge_proof`): ``'true'`` when the default holds the tip on its
#:   first-parent chain and no own work of the branch was ever seen. A row the sweep did not judge (it
#:   did not read the default's chain this pass) leaves it as it is; a new incarnation drops it.
#: * **tip_seq / tip_epoch.** The line's journal of observations (:mod:`line_journal`, ADR-233 BR-D2):
#:   every tip the node does not already hold is numbered, beside the branch, in this statement.
UPSERT_BRANCHES = """
// branches:upsert
UNWIND $rows AS row
MERGE (b:Branch {fqn: row.fqn})
ON CREATE SET b.observed = row.observed
WITH b, row, coalesce(b.status = $deleted AND row.props.status <> $deleted, false) AS reborn
""" + NUMBER_THE_TIP + """
SET b.incarnation = CASE
      WHEN reborn THEN toString(toInteger(coalesce(b.incarnation, '1')) + 1)
      ELSE b.incarnation END
SET b.tip_first_recorded = CASE
      WHEN reborn OR b.tip_first_recorded IS NULL
      THEN CASE WHEN row.tip_sha <> '' THEN row.tip_sha END
      ELSE b.tip_first_recorded END
SET b.reader_seen_at = CASE WHEN reborn THEN null ELSE b.reader_seen_at END
SET b.own_work_seen_at = CASE
      WHEN coalesce(row.own_work_sha, '') <> '' AND row.own_work_sha <> coalesce(b.own_work_sha, '')
      THEN row.own_work_seen_at
      WHEN reborn THEN null ELSE b.own_work_seen_at END
SET b.own_work_sha = CASE
      WHEN coalesce(row.own_work_sha, '') <> '' THEN row.own_work_sha
      WHEN reborn THEN null ELSE b.own_work_sha END
SET b.merge_unproven = CASE
      WHEN row.merge_proof = $unproven THEN 'true'
      WHEN row.merge_proof = $settled OR reborn THEN null
      ELSE b.merge_unproven END
SET b += row.props
REMOVE b.gone
SET b.tip_sha = CASE WHEN row.tip_sha <> '' THEN row.tip_sha ELSE b.tip_sha END
SET b.tip_committed_at = CASE WHEN row.tip_committed_at <> ''
      THEN row.tip_committed_at ELSE b.tip_committed_at END
SET b.observed = CASE WHEN row.observed = 'true' THEN 'true' ELSE b.observed END
SET b.updated_at = datetime()
SET b:Entity
""" + base_entity_mark("b") + RECORD_THE_OBSERVATION + """
// DISTINCT: two rows carrying one fqn MERGE onto ONE node, so a row count would report both
// as written while the second SET silently overwrote the first.
RETURN count(DISTINCT b) AS upserted
"""

#: Every parameter :data:`UPSERT_BRANCHES` reads besides ``rows``. The vocabulary travels as parameters,
#: not spliced into the text: a splice cuts the statement into pieces, and the readers that judge it
#: statically (``test_every_created_node_carries_entity``) would see a ``MERGE`` with no ``SET b:Entity``.
UPSERT_BRANCHES_PARAMS = {
    "deleted": BRANCH_STATUS_DELETED,
    "unproven": MERGE_PROOF_UNPROVEN,
    "settled": MERGE_PROOF_SETTLED,
    **JOURNAL_PARAMS,
}

#: What the sweep compares to decide whether a branch needs writing at all.
#:
#: ``branches:existing`` must project every one of these. A field it stops asking for arrives as
#: ``None`` for every branch, and the comparison then reads as "changed" for all of them — or,
#: when the desired value is empty too, as "unchanged" for all of them, which is a sweep that
#: writes nothing for ever and reports a clean pass. Derived rather than restated: the gate
#: reads the query's own RETURN aliases.
COMPARED_BRANCH_FIELDS = (
    "status", "observed", "tip_sha", "tip_committed_at",
    "parent_inferred", "is_default", "is_base", "merge_request", "tip_first_recorded", "own_work_sha",
    "merge_unproven", "tip_seq", "gone", "parent_unknown",
)


def branch_row(
    *,
    project_id: str,
    repo_id: str,
    name: str,
    tip_sha: str = "",
    tip_committed_at: str = "",
    status: str = BRANCH_STATUS_ACTIVE,
    parent_inferred: bool = False,
    is_default: bool = False,
    is_base: bool = False,
    observed: bool = True,
    merge_request: int = 0,
) -> dict[str, Any]:
    """One row of :data:`UPSERT_BRANCHES`.

    The three fields the statement guards with a ``CASE`` sit OUTSIDE ``props``: everything in
    ``props`` lands unconditionally through ``SET b += row.props``, so a guarded field left in
    there would be written twice and the guard would lose.

    ``is_default`` marks the repository's base branch, stored rather than asked of state-service
    on demand: the default is what everything else is measured against — the migration of
    pre-existing entries (ADR-061 §14), a write that names no branch, the base layer of the
    three-layer read (§5) — and a graph that cannot name its own base cannot answer any of
    those without leaving the service.

    ``is_base`` marks the branch the BASE GRAPH actually describes — whatever was checked out
    when analysis ran. Usually that is the default, and for a Council-side clone it always is;
    for a ``local`` project it need not be (B4.5), and assuming the default there makes two
    things silently wrong at once.

    ``parent_inferred`` is not decoration. Git does not record which branch a branch was cut
    from — it is a merge-base inference, and an ambiguous one — so a workspace task that knows
    its ``base_branch`` exactly and a branch observed from outside must be distinguishable
    (§7).

    ``merge_request`` is the number of the merge request whose head this line carries — a
    merge request opened from a fork, kept under the forge's own ref (ADR-181) — and empty for
    an ordinary branch. Empty rather than ``"0"``: a branch written before the field has no such
    property, and an empty value compares equal to that absence, so the release that adds it
    does not rewrite every branch once.
    """
    return {
        "fqn": branch_fqn(project_id, repo_id, name),
        "tip_sha": tip_sha,
        "tip_committed_at": tip_committed_at,
        "observed": "true" if observed else "false",
        "props": {
            "project_id": project_id,
            "repo_id": repo_id,
            "name": name,
            "status": status,
            # Node properties are map<string,string> on the wire — booleans are
            # carried as strings, the same convention as ``is_repository``
            # (ADR-046), whose boolean-vs-string mismatch shipped a live bug.
            "parent_inferred": "true" if parent_inferred else "false",
            "is_default": "true" if is_default else "false",
            "is_base": "true" if is_base else "false",
            "merge_request": str(merge_request) if merge_request > 0 else "",
        },
    }


def branch_is_settled(existing: Mapping[str, Any] | None, row: Mapping[str, Any]) -> bool:
    """Would :data:`UPSERT_BRANCHES` change nothing for this branch?

    Mirrors the statement's keep-rules, so "nothing to do" here means exactly "nothing
    would move" there — including the one write nothing else in the row asks for: a line with no first
    tip on record is written when the row knows its tip, or a line written before KR-19 that nothing
    else moves would never get one (``tip_first_recorded``, see :data:`UPSERT_BRANCHES`).

    The correspondence is not asserted — it is pinned against a real Neo4j
    (``tests/integration/test_branch_sweep_is_atomic.py``): a second sweep of an unchanged
    repository must write zero branches AND leave every property where it was. A fake cannot
    tell those two apart, because it is the Cypher that decides the second.

    A missing ``observed`` reads as ``true`` here, matching the rule every reader applies:
    every branch in an already-deployed graph predates the flag, and treating absence as "never
    observed" would switch pruning off for every existing project.
    """
    if existing is None:
        return False
    return (
        _props_settled(existing, row["props"])
        and _kept_values_settled(existing, row)
        and not (row["observed"] == "true" and str(existing.get("observed") or "true") != "true")
        # A branch reported again after it left the clone: the write clears its `gone`.
        and not is_gone(existing)
    )


def _props_settled(existing: Mapping[str, Any], props: Mapping[str, str]) -> bool:
    """Every property the row overwrites already holds the row's value."""
    return all(
        str(existing.get(key) or "") == value
        for key, value in props.items()
        if key not in {"project_id", "repo_id", "name"}
    )


def _kept_values_settled(existing: Mapping[str, Any], row: Mapping[str, Any]) -> bool:
    """The values the statement keeps when the row brings none — the tip, its time, the own-work
    witness, the merge verdict — are already what the row would leave, and the first tip and the first
    observation are on record."""
    if any(row.get(key) and str(existing.get(key) or "") != row[key]
           for key in ("tip_sha", "tip_committed_at", "own_work_sha")):
        return False
    if row["tip_sha"] and not str(existing.get("tip_first_recorded") or ""):
        return False
    if unnumbered(existing, row):
        return False
    proof = row.get("merge_proof") or ""
    return not proof or (proof == MERGE_PROOF_UNPROVEN) == (str(existing.get("merge_unproven") or "") == "true")


async def upsert_branch(
    store: BranchStore,
    *,
    project_id: str,
    repo_id: str,
    name: str,
    tip_sha: str = "",
    tip_committed_at: str = "",
    status: str = BRANCH_STATUS_ACTIVE,
    parent_inferred: bool = False,
    is_default: bool = False,
    is_base: bool = False,
    observed: bool = True,
) -> str:
    """Create or update ONE branch node. Returns its FQN.

    For a caller that knows about a single branch — a workspace task registering the branch it
    just created, which lives in the VM stand and is not in Council's clone at all. The
    repository sweep sends the same rows through the same statement in one transaction; see
    :data:`UPSERT_BRANCHES` for the rules both inherit.
    """
    row = branch_row(
        project_id=project_id, repo_id=repo_id, name=name, tip_sha=tip_sha,
        tip_committed_at=tip_committed_at, status=status,
        parent_inferred=parent_inferred, is_default=is_default, is_base=is_base,
        observed=observed,
    )
    async with _writing_branch_graph(store, project_id, BRANCH_LABEL, LINE_TIP_LABEL) as tx:
        await tx.query(UPSERT_BRANCHES, rows=[row], **UPSERT_BRANCHES_PARAMS)
    return str(row["fqn"])


#: Replacement, never addition. A branch has exactly ONE parent, and re-inference is routine
#: rather than exceptional: the heuristic picks the candidate whose history joins latest, and a
#: merge changes that answer. An additive write leaves the old edge in place, and because
#: visibility walks ``BRANCHED_FROM`` upward, every stale parent permanently widens what the
#: branch can see. Found live on 2026-08-02: after ``e2e/alice`` was merged into ``e2e/bob``,
#: alice carried edges to BOTH ``master`` and ``bob``, and could read bob's knowledge although
#: bob was never merged into alice — merging one branch silently opened another.
#:
#: The delete comes FIRST: the other order deletes the edge just written and leaves the branch
#: with no parent at all. It is scoped to this child — deleting by parent, or project-wide,
#: would take out other branches' lineage, a worse failure than the one this prevents.
CLEAR_PARENTS = """
// branches:clear-parents
// A parent the sweep WITHDREW. `WRITE_PARENTS` can only redraw an edge, so before this
// existed "this branch has no parent I can name" was inexpressible: the stale edge stayed,
// and a cycle the repair had just broken closed again on the next read. Measured on the
// stand 2026-09-18 — a seventeen-branch loop survived every hourly pass while the sweep
// logged that it had repaired it.
UNWIND $rows AS row
MATCH (c:Branch {fqn: row.child})-[old:BRANCHED_FROM]->(:Branch)
DELETE old
RETURN count(old) AS cleared
"""

WRITE_PARENTS = """
// branches:write-parents
UNWIND $rows AS row
MATCH (c:Branch {fqn: row.child})
MATCH (p:Branch {fqn: row.parent})
OPTIONAL MATCH (c)-[old:BRANCHED_FROM]->(:Branch)
DELETE old
WITH DISTINCT c, p
MERGE (c)-[r:BRANCHED_FROM]->(p)
SET r.updated_at = datetime()
RETURN count(DISTINCT r) AS written
"""

#: Direction is source -> target, and knowledge flows WITH it: the target sees the source's
#: entries. ``merge_commit_sha`` matters for ``squash`` and ``rebase``, where the source's
#: original commits no longer exist and the anchor has to be moved onto this commit
#: (ADR-061 §8); for a plain merge it is informational, the commits already being ancestors.
RECORD_MERGES = """
// branches:record-merges
UNWIND $rows AS row
MATCH (s:Branch {fqn: row.source})
MATCH (t:Branch {fqn: row.target})
MERGE (s)-[r:MERGED_INTO]->(t)
SET r += row.props
SET r.updated_at = datetime()
RETURN count(DISTINCT r) AS written
"""


async def set_branch_parent(
    store: BranchStore,
    *,
    project_id: str,
    repo_id: str,
    child: str,
    parent: str,
) -> None:
    """Record ``child`` as branched from ``parent``, REPLACING any previous one.

    Direction is child -> parent, and knowledge flows AGAINST it: the child sees the parent's
    entries, the parent sees nothing of the child until a merge. See :data:`WRITE_PARENTS` for
    why the replacement is not optional.
    """
    if child == parent:
        raise ValueError(f"branch {child!r} cannot be its own parent")
    row = {
        "child": branch_fqn(project_id, repo_id, child),
        "parent": branch_fqn(project_id, repo_id, parent),
    }
    async with _writing_branch_graph(store, project_id) as tx:
        await tx.query(WRITE_PARENTS, rows=[row])


def merge_row(
    *,
    project_id: str,
    repo_id: str,
    source: str,
    target: str,
    merge_commit_sha: str = "",
    kind: str = MERGE_KIND_MERGE,
) -> dict[str, Any]:
    """One row of :data:`RECORD_MERGES`."""
    return {
        "source": branch_fqn(project_id, repo_id, source),
        "target": branch_fqn(project_id, repo_id, target),
        "props": {"merge_commit_sha": merge_commit_sha, "kind": kind},
    }


async def record_merge(
    store: BranchStore,
    *,
    project_id: str,
    repo_id: str,
    source: str,
    target: str,
    merge_commit_sha: str = "",
    kind: str = MERGE_KIND_MERGE,
) -> None:
    """Record that ``source`` was merged into ``target``. See :data:`RECORD_MERGES`."""
    if source == target:
        raise ValueError(f"branch {source!r} cannot be merged into itself")
    async with _writing_branch_graph(store, project_id) as tx:
        await tx.query(RECORD_MERGES, rows=[merge_row(
            project_id=project_id, repo_id=repo_id, source=source, target=target,
            merge_commit_sha=merge_commit_sha, kind=kind,
        )])


# Sentinel comment lets a fake repository dispatch on the query string, the same
# convention as domain/purge.py.
#
# The seek is pinned (KR-26). With nothing to serve the lookup, the plan opened by reading every branch of
# every project to find one: 26 445 store accesses a call for 3 rows on the stand (2026-10-29), 13 170 of
# them the scan of 13 169 branches, for a project holding 86 — a cost set by the installation rather than
# the reader's project, paid on every read past the reachability cache's 30 seconds and on every project's
# pass of the review sweep. `idx_branch_project_name` comes from `Neo4jRepository._ensure_indexes`; SEEK and
# not a plain USING INDEX, which a planner may honour by scanning the whole index (ADR-117 amendment
# 2026-10-24). A repository named by the reader stays a filter after the seek: an empty one means every
# repository holding a branch of this name.
VISIBLE_BRANCHES = """
// branches:visible
// An EMPTY repo_id means "every repository that has a branch by this name",
// mirroring the write path: a task branch is created with the same name in each
// repository it touches (ADR-046, B1.5.a), and `resolve_anchors` binds a bare
// name to all of them. Pinning repo_id here matched nothing instead, so a
// reader who named a branch but not a repository was silently served the base
// and could not tell that from the documented "unknown branch" degradation
// (found live 2026-08-02).
MATCH (me:Branch {project_id: $project_id, name: $name})
USING INDEX SEEK me:Branch(project_id, name)
WHERE $repo_id = '' OR me.repo_id = $repo_id
MATCH path = (me)-[:BRANCHED_FROM*0..]->(anc:Branch)
// How far up the chain. Layered reads stack overlays in this order and a
// NEARER ancestor must win a collision — two ancestors can have changed the
// same file, and without a distance the winner would be whichever row the
// database happened to return.
WITH anc, min(length(path)) AS hops
OPTIONAL MATCH (src:Branch)-[:MERGED_INTO*1..]->(anc)
WITH anc, hops, collect(DISTINCT src) AS merged
// A branch merged INTO an ancestor sits at that ancestor's distance: its work
// arrived there, and it cannot be nearer than the branch that received it.
// `merged` says it arrived ONLY that way — not on the reader's own line of
// BRANCHED_FROM. Its knowledge is the reader's; its code is not a layer of the
// reader's code (`visibility.read_layers`): the line that took it holds it.
UNWIND ([{n: anc, h: hops, chain: 1}] + [m IN merged | {n: m, h: hops, chain: 0}]) AS entry
WITH entry.n AS b, entry.h AS hops, entry.chain AS chain
WITH b, min(hops) AS hops, max(chain) AS chain
WHERE b IS NOT NULL AND b.status <> $deleted
RETURN b.fqn AS fqn, b.name AS name, b.repo_id AS repo_id, hops, chain = 0 AS merged,
       b.is_default = 'true' AS is_default, b.parent_unknown AS parent_unknown
ORDER BY hops DESC, name
"""


async def visible_branches_by_distance(
    store: BranchReader,
    *,
    project_id: str,
    repo_id: str,
    name: str,
) -> list[dict[str, Any]]:
    """Branches whose knowledge a reader on ``name`` may see, FARTHEST ancestor first, each
    with its name, repository and distance, and whether it is its repository's default branch.

    That is: the branch itself, every ancestor reached by following ``BRANCHED_FROM``
    **outgoing**, and everything that reaches those by ``MERGED_INTO`` **incoming**. One
    traversal outgoing, one incoming — see the module docstring.

    Branches that died without ever being merged are excluded: their entries are archived,
    not served (ADR-061 §12). A branch that was merged and *then* deleted is ``merged``, not
    ``deleted``, and stays visible on its target — that is the ordinary end of a feature
    branch, not a special case.

    Layered reads stack overlays in exactly this order, so the reader's own branch is applied
    last and a nearer ancestor overrides a farther one (ADR-061 §5). Two ancestors changing
    the same file is ordinary; without a distance the winner would be whichever row the
    database happened to return, and the same read would answer differently on different days.

    Uncached: readers ask :func:`graph_service.domain.visibility.reachable_lines`, which keeps
    this answer until the branch graph is written.
    """
    rows = await store.query(
        VISIBLE_BRANCHES,
        project_id=project_id,
        repo_id=repo_id,
        name=name,
        deleted=BRANCH_STATUS_DELETED,
    )
    return [
        {
            "fqn": row.get("fqn") or "",
            "name": row.get("name") or "",
            "repo_id": row.get("repo_id") or "",
            "hops": int(row.get("hops") or 0),
            "parent_unknown": str(row.get("parent_unknown") or ""),
            "merged": row.get("merged") is True,
            "is_default": row.get("is_default") is True,
        }
        for row in rows
    ]


# ---------------------------------------------------------------------------
# Authoritative sweep (B1.2.b) — one repository's whole branch set at once
# ---------------------------------------------------------------------------

# Seeks as `DEFAULT_BRANCHES` says; the repository stays a filter: 27 602 store accesses a call on the stand for
# 87 rows when it read the installation (2026-11-02).
EXISTING_BRANCHES = """
// branches:existing
MATCH (b:Branch {project_id: $project_id, repo_id: $repo_id})
USING INDEX SEEK b:Branch(project_id, name)
WHERE b.name IS NOT NULL
RETURN b.name AS name, b.status AS status, b.observed AS observed,
       b.tip_sha AS tip_sha, b.tip_committed_at AS tip_committed_at,
       b.parent_inferred AS parent_inferred, b.is_default AS is_default,
       b.is_base AS is_base, b.merge_request AS merge_request,
       b.tip_first_recorded AS tip_first_recorded, b.own_work_sha AS own_work_sha,
       b.merge_unproven AS merge_unproven, b.tip_seq AS tip_seq, b.gone AS gone, b.parent_unknown AS parent_unknown
"""

#: Every parent edge of one repository, by branch NAME.
#:
#: Read twice inside the sweep's transaction, for two different questions: before the write, to
#: see which parents actually need redrawing; after it, to count the loops the graph is left
#: holding. The second is not a repeat of the first — the repair (ADR-104) works over a map in
#: memory, and "the map has no cycle" is not "the graph has no cycle".
#:
#: Seeks as `DEFAULT_BRANCHES` says: 27 150 store accesses a call on the stand when it read the installation.
PARENT_EDGES = """
// branches:parent-edges
MATCH (c:Branch {project_id: $project_id, repo_id: $repo_id})-[:BRANCHED_FROM]->(p:Branch)
USING INDEX SEEK c:Branch(project_id, name)
WHERE c.name IS NOT NULL
RETURN c.name AS child, p.name AS parent
"""

def _sweep_row(spec: BranchSpec, project_id: str, repo_id: str, *, additive: bool) -> dict[str, Any]:
    """The :data:`UPSERT_BRANCHES` row for one branch the caller reported."""
    row = branch_row(
        project_id=project_id,
        repo_id=repo_id,
        name=spec.name,
        tip_sha=spec.tip_sha,
        tip_committed_at=spec.tip_committed_at,
        status=spec.status,
        parent_inferred=spec.parent_inferred,
        is_default=spec.is_default,
        is_base=spec.is_base,
        merge_request=spec.merge_request,
        # An authoritative sweep read the repository, so everything it names is observed —
        # including a branch registered as unobserved earlier and pushed since, which is how the
        # flag clears itself. An additive caller has read nothing and says so.
        observed=not additive,
    )
    if not additive:
        row["props"]["parent_unknown"] = spec.parent_unknown
    # Guarded like the tip, outside ``props`` (see ``branch_row``): empty keeps the stored one.
    return {
        **row, "own_work_sha": spec.own_work_sha, "own_work_seen_at": spec.own_work_seen_at,
        "merge_proof": spec.merge_proof, "tip_move": spec.tip_move,
    }


def _rows_to_write(
    branches: Sequence[BranchSpec],
    existing: Mapping[str, Mapping[str, Any]],
    project_id: str,
    repo_id: str,
    *,
    additive: bool,
) -> list[dict[str, Any]]:
    """The rows of the branches that MOVED — only the difference is written (ADR-105)."""
    rows = [_sweep_row(spec, project_id, repo_id, additive=additive) for spec in branches]
    return [row for row in rows if not branch_is_settled(existing.get(row["props"]["name"]), row)]


async def sync_branches(
    store: BranchStore,
    *,
    project_id: str,
    repo_id: str,
    branches: list[BranchSpec],
    merges: list[MergeSpec] | None = None,
    additive: bool = False,
    unmirrored: Collection[str] = (),
    deletions_deferred: str = "",
    merge_request_lines_unvouched: str = "",
) -> SyncStats:
    """Reconcile one repository's branches with what git reported, in ONE transaction.

    Authoritative for the repository it names: a branch the graph knows and the
    sweep did not report has disappeared upstream, and is marked ``deleted`` so
    its entries are archived (ADR-061 §12).

    **One transaction, and only the difference.** Every statement below either commits with the
    rest or does not happen. That is not tidiness: the deletion pass archives knowledge, and a
    crash after it — with the branches it was reconciling against never written — leaves a
    repository whose knowledge is gone and whose reason is not in the graph. Only branches and
    edges that actually MOVED are sent, so the hourly sweep of a quiet repository writes
    nothing at all instead of rewriting every node.

    **An empty report never deletes anything.** A caller that failed to read the
    repository — an unreadable clone, a git that would not run, a bug in the
    walk — offers an empty list, and treating that as "the repository has no
    branches" would archive the knowledge of every branch it has. This is the
    same failure that ``purge_orphaned_nodes`` refuses (ADR-046 purge invariant:
    an empty path set is not a statement that the project is empty), and it is
    refused here for the same reason, with the reason reported rather than
    logged and swallowed. A refusal is an ANSWER: the transaction commits, having
    written nothing.

    ``merged`` is never downgraded to ``deleted``. Deleting a branch after
    merging it is the ordinary end of a feature branch — both things happened,
    and the merge is what decides visibility.

    ``additive=True`` drops the authority: write what is named, mark nothing
    deleted. That is what a caller who knows about ONE branch needs — a workspace
    task registering the branch it just created, which lives in the VM stand and
    is not in Council's clone at all, so the repository sweep cannot see it yet.

    **Absent from the clone is not gone from the forge (ADR-167).** The report is what the
    caller's CLONE holds, and the branch mirror fills a clone in batches, carrying what did not
    fit to the next pass (ADR-115): a cold mirror trails its forge for several passes. Reading
    every branch the clone lacks as deleted archived knowledge on production and brought it back
    under a new incarnation that no longer admitted its anchors. So the caller also says what it
    cannot vouch for: ``unmirrored`` names branches the forge lists and the clone has not fetched
    — never marked deleted — and a non-empty ``deletions_deferred`` says the caller cannot tell
    which branches the forge has at all, so nothing is marked deleted this pass. Either way the
    deferral is COUNTED (``SyncStats.deletions_deferred``) rather than read as nothing to do.

    **A merge request's line is called closed only by its own mirror (ADR-181).** Lines carrying a
    ``merge_request`` number are the heads of merge requests opened from forks, kept by a mirror
    of their own; a non-empty ``merge_request_lines_unvouched`` says that mirror has not listed the
    forge's merge requests for this clone, and then no such line is marked deleted this pass.
    What makes a line one is the NUMBER the graph holds, not its name — a repository may have a
    real branch called ``pull/9``, and it is judged as a branch.
    """
    stats = SyncStats()
    async with _writing_branch_graph(store, project_id, BRANCH_LABEL, LINE_TIP_LABEL) as tx:
        existing: dict[str, Mapping[str, Any]] = {}
        known: set[str] = set()
        if not additive:
            # The comparison and the write take the same view: read outside the transaction
            # and a concurrent sweep could move a branch between the two, so this one would
            # decide "unchanged" about a state that no longer exists.
            rows = await tx.query(
                EXISTING_BRANCHES, project_id=project_id, repo_id=repo_id,
            )
            existing = {str(row["name"]): row for row in rows}
            # Only branches this sweep could have SEEN are candidates for "gone".
            # One it has never observed lives somewhere it cannot read — a task's VM
            # stand, a developer's machine, a hypothesis nobody pushed — and its
            # absence here is a fact about the clone, not about the branch.
            #
            # A missing property means seen: every branch in an already-deployed
            # graph predates this flag, and treating absence as "never observed"
            # would switch pruning off for every existing project.
            known = {
                name for name, row in existing.items()
                if str(row.get("observed") or "true") != "false"
            }

        if not additive and not branches and known:
            stats.refused = (
                f"empty branch report for repo {repo_id} while the graph knows "
                f"{len(known)} branches — refusing to mark them all deleted"
            )
            logger.warning("sync_branches refused: %s", stats.refused)
            return stats

        rows_to_write = _rows_to_write(branches, existing, project_id, repo_id, additive=additive)
        stats.branches_unchanged = len(branches) - len(rows_to_write)
        if rows_to_write:
            await tx.query(
                UPSERT_BRANCHES, rows=rows_to_write, **UPSERT_BRANCHES_PARAMS,
            )
            stats.branches_upserted = len(rows_to_write)
        # Orders placed for merge-request lines before any pass had them land on the lines this
        # write just made, in the same transaction and before the pass plans its overlays — so
        # the pass that brings a fresh pull request in also builds it (see `order_overlay`).
        await tx.query(
            APPLY_OVERLAY_DEMANDS,
            project_id=project_id,
            repo_id=repo_id,
            expired_before=(datetime.now(UTC) - OVERLAY_DEMAND_TTL).strftime(_INSTANT_FORMAT),
        )

        wanted_parents = {
            spec.name: spec.parent for spec in branches
            if spec.parent and spec.parent != spec.name
        }
        # ONE read for both halves of the parent question — which edges must move, and
        # which must go. Asking twice inside one transaction would be two answers to one
        # question, and a later edit could take the second for the authority.
        current: dict[str, str] = {}
        if wanted_parents or not additive:
            current = {
                str(row["child"]): str(row["parent"])
                for row in await tx.query(
                    PARENT_EDGES, project_id=project_id, repo_id=repo_id,
                )
            }
        if wanted_parents:
            # Parents after all nodes exist: an edge to a branch not yet upserted
            # would be dropped by the MATCH-based edge writer.
            parent_rows = [
                {
                    "child": branch_fqn(project_id, repo_id, child),
                    "parent": branch_fqn(project_id, repo_id, parent),
                }
                for child, parent in wanted_parents.items()
                if current.get(child) != parent
            ]
            if parent_rows:
                await tx.query(WRITE_PARENTS, rows=parent_rows)
                stats.edges_written += len(parent_rows)

        if not additive:
            # A branch this sweep names with no parent, and the graph holds one for it.
            # An AUTHORITATIVE sweep read the repository, so it may say so — the same
            # standing that lets it mark a vanished branch deleted. An additive caller
            # read nothing, and its empty parent means "I did not look": clearing there
            # would cost a branch its lineage on every task-side write.
            withdrawn = sorted(
                name for name, spec_parent in (
                    (spec.name, spec.parent) for spec in branches
                )
                if not spec_parent or spec_parent == name
            )
            if withdrawn:
                clear_rows = [
                    {"child": branch_fqn(project_id, repo_id, name)}
                    for name in withdrawn if name in current
                ]
                if clear_rows:
                    rows = await tx.query(CLEAR_PARENTS, rows=clear_rows)
                    stats.parent_edges_cleared = (
                        int(rows[0]["cleared"]) if rows else len(clear_rows)
                    )

        merge_rows = [
            merge_row(
                project_id=project_id, repo_id=repo_id, source=merge.source,
                target=merge.target, merge_commit_sha=merge.merge_commit_sha,
                kind=merge.kind,
            )
            for merge in merges or [] if merge.source != merge.target
        ]
        if merge_rows:
            recorded = await tx.query(RECORD_MERGES, rows=merge_rows)
            # What the statement WROTE, not what was sent: it MATCHes both ends, and a merge whose
            # source the graph never held is no edge — the forge reports every merged request,
            # including those from forks merged before their line was mirrored (ADR-181).
            stats.edges_written += int(recorded[0]["written"]) if recorded else 0
        for merge in merges or []:
            # A squash or a rebase left every anchor on the source naming a commit
            # that no longer resolves (ADR-061 §8). Visibility is unaffected — the
            # edge just written carries it — but the commit stops being a handle,
            # and this is the one moment the replacement is known. An ordinary merge
            # needs nothing: the source's commits are still there, as ancestors.
            if (
                merge.source != merge.target
                and merge.kind in _REWRITING_MERGES
                and merge.merge_commit_sha
            ):
                from graph_service.domain.anchors import (  # noqa: PLC0415 — anchors imports this module
                    reanchor_onto_merge_commit,
                )

                stats.reanchored += await reanchor_onto_merge_commit(
                    tx,
                    project_id=project_id,
                    repo_id=repo_id,
                    source=merge.source,
                    target=merge.target,
                    merge_commit_sha=merge.merge_commit_sha,
                )

        unreported = known - {spec.name for spec in branches}
        # The same rule the sweep's vanished-branch rescue applies before it asks git anything.
        deferred = deletions_to_defer(
            unreported, unmirrored=unmirrored, deletions_deferred=deletions_deferred,
            merge_request_lines={
                name for name, row in existing.items() if str(row.get("merge_request") or "")
            },
            merge_request_lines_unvouched=merge_request_lines_unvouched,
        )
        vanished = sorted(unreported - deferred)
        if deferred and not additive:
            stats.deletions_deferred = len(deferred)
            logger.info(
                "sync_branches %s/%s: %d branch(es) not in the clone were not marked deleted — %s",
                project_id, repo_id, len(deferred),
                deletions_deferred
                or merge_request_lines_unvouched
                or "the forge still lists them; the mirror has not fetched them yet",
            )
        if vanished and not additive:
            stats.vanished, stats.marked_deleted = await report_vanished(
                tx, project_id=project_id, repo_id=repo_id, unreported=vanished, existing=existing,
            )

        stats.cycles_after_write = count_parent_cycles([
            (str(row["child"]), str(row["parent"]))
            for row in await tx.query(
                PARENT_EDGES, project_id=project_id, repo_id=repo_id,
            )
        ])

    return stats


# A read of a project's lines names no line, and the index of KR-26 has its second property to be asked about
# (KR-31): with nothing on `name` the plan read every branch of the installation — 26 590 store accesses a call
# on the stand for one row (2026-11-02), 13 236 of them the scan. Every branch has a name (its one writer,
# `UPSERT_BRANCHES`, sets it), so saying so filters nothing and is what lets the index seek the project's
# branches; a hint with no predicate on the name is refused as a syntax error. The same form on every read in this
# module that names a project and no line.
DEFAULT_BRANCHES = """
// branches:defaults
MATCH (b:Branch {project_id: $project_id})
USING INDEX SEEK b:Branch(project_id, name)
WHERE b.name IS NOT NULL AND b.is_default = 'true' AND b.status <> $deleted
RETURN b.repo_id AS repo_id, b.name AS name, b.tip_sha AS tip_sha
ORDER BY b.repo_id
"""


@dataclass(frozen=True)
class DefaultBranch:
    """One repository's base branch."""

    repo_id: str
    name: str
    tip_sha: str = ""


async def default_branches(
    store: BranchReader, project_id: str,
) -> list[DefaultBranch]:
    """Each repository's base branch.

    A project has one per repository, and multi-repo means several. Carries the
    repository id, not just the name: two repositories of one project routinely
    both call it ``main`` (ADR-046), so a name alone is not an identity.

    Empty until the branch sweep has run for the project. Callers must treat that
    as "not known yet" rather than "there is no default" — the difference decides
    whether they wait or write something wrong.
    """
    rows = await store.query(
        DEFAULT_BRANCHES, project_id=project_id, deleted=BRANCH_STATUS_DELETED,
    )
    return [
        DefaultBranch(
            repo_id=row.get("repo_id") or "",
            name=row.get("name") or "",
            tip_sha=row.get("tip_sha") or "",
        )
        for row in rows
    ]


# Read once for the project, handed to each line by its repository (KR-31). The base looked up per line read every
# branch of the installation per line: 2 354 096 store accesses a call on the stand for 87 rows, 1 151 706 of them
# that second scan (2026-11-02) — the project's lines times the installation's, about 34 million for huge-crm's 2 599
# lines by calculation. A repository holds one base (the sweep writes it; none holds two on the stand, 2026-11-03);
# the head seeks as `DEFAULT_BRANCHES` says.
LIST_BRANCHES = """
// branches:list
MATCH (base:Branch {project_id: $project_id})
USING INDEX SEEK base:Branch(project_id, name)
WHERE base.name IS NOT NULL AND coalesce(base.is_base, 'false') = 'true'
WITH collect(base) AS bases
MATCH (b:Branch {project_id: $project_id})
USING INDEX SEEK b:Branch(project_id, name)
WHERE b.name IS NOT NULL
OPTIONAL MATCH (b)-[:BRANCHED_FROM]->(parent:Branch)
WITH b, parent, [x IN bases WHERE x.repo_id = b.repo_id][0] AS base
RETURN b.repo_id AS repo_id,
       b.name AS name,
       b.tip_sha AS tip_sha,
       coalesce(b.tip_committed_at, '') AS tip_committed_at,
       b.status AS status,
       b.parent_inferred AS parent_inferred,
       coalesce(b.is_default, 'false') AS is_default,
       coalesce(b.is_base, 'false') AS is_base,
       coalesce(b.overlay_sha, '') AS overlay_sha,
       coalesce(b.overlay_base_sha, '') AS overlay_base_sha,
       coalesce(b.overlay_base_branch, '') AS overlay_base_branch,
       coalesce(b.overlay_recipe, '') AS overlay_recipe,
       coalesce(b.overlay_computed_at, '') AS overlay_computed_at,
       coalesce(b.merge_request, '') AS merge_request,
       coalesce(b.own_work_sha, '') AS own_work_sha,
       COLLECT {
         MATCH (k:KnowledgeEntry)-[:ANCHORED_IN]->(b)
         WHERE k.written_ahead_of_default IS NOT NULL AND k.deleted_at IS NULL
         RETURN DISTINCT k.written_ahead_of_default LIMIT 20
       } AS written_ahead,
       coalesce(b.merge_unproven, '') = 'true'
         AND NOT EXISTS { MATCH (b)-[:MERGED_INTO]->(t:Branch) WHERE t.is_default = 'true' } AS merge_unproven,
       base.name AS live_base_branch,
       base.tip_sha AS live_base_tip,
       parent.name AS parent
ORDER BY b.repo_id, b.name
"""


async def list_project_branches(
    store: BranchReader, project_id: str,
) -> list[dict[str, Any]]:
    """Every branch of a project, with its recorded parent.

    A read for humans, not for visibility: it deliberately shows branches the
    reachability query would hide — ``deleted`` ones included — because someone
    looking at this screen is asking "what does Council think happened", and a
    filtered answer cannot be checked against the repository.

    ``is_base`` is surfaced next to ``is_default`` for the same reason: they are
    usually the same branch and, when they are not, everything else on the screen
    is measured from one the reader never chose.

    ``parent_inferred`` is surfaced verbatim so the screen can say which parents
    are guesses. Git does not record where a branch was cut from (ADR-061 §7),
    and presenting an inference as a fact is exactly the kind of quiet lie this
    whole phase exists to remove.
    """
    rows = await store.query(LIST_BRANCHES, project_id=project_id)
    return [
        {
            "repo_id": row.get("repo_id") or "",
            "name": row.get("name") or "",
            "tip_sha": row.get("tip_sha") or "",
            "status": row.get("status") or BRANCH_STATUS_ACTIVE,
            "parent": row.get("parent") or "",
            # Stored as a string (node properties are map<string,string>); the
            # API surface is a real boolean so the UI does not re-learn that.
            "parent_inferred": str(row.get("parent_inferred") or "") == "true",
            "is_default": str(row.get("is_default") or "") == "true",
            "tip_committed_at": row.get("tip_committed_at") or "",
            # The overlay's own state, on BOTH axes. Surfaced because everything
            # a branch reader is shown is measured through the overlay, and an
            # overlay that lags is the difference between "your branch depends
            # on X" and "your branch depended on X at some commit we no longer
            # name" (AF-66/AF-67).
            "overlay": _overlay_view(row),
            # Which branch the BASE GRAPH describes. Surfaced because it can
            # differ from the default for a local project (ADR-061 B4.5), and
            # when it does, everything on this screen is measured from a branch
            # the reader did not choose. An admin has no other way to find out.
            "is_base": str(row.get("is_base") or "") == "true",
            # The merge request this line carries the head of (ADR-181), 0 for an ordinary
            # branch — so a screen can say "PR !53258" instead of reading it off the name.
            "merge_request": _merge_request_number(row.get("merge_request")),
            # Commits the branch was seen carrying ahead of the default (ADR-061 amendment
            # 2026-10-28): what tells a later fast-forward into the default from descent. The branch
            # sweep reads them back from here (`_known_branches`).
            # Knowledge written while the writer's tree was ahead of the default carries its HEAD
            # (`uncommitted.record_written_ahead`): a branch no pass saw ahead still has a witness.
            "own_work": _own_work(row),
            # The default holds the tip and no own work of the branch was ever seen: git cannot tell a
            # fast-forward from a branch with no work yet, so its knowledge stays where it was written.
            "merge_unproven": row.get("merge_unproven") is True,
        }
        for row in rows
    ]


def _own_work(row: Mapping[str, Any]) -> list[str]:
    """The branch's own-work witnesses: its sweep sighting first, then its knowledge's HEADs."""
    seen = [str(row.get("own_work_sha") or ""), *(str(h) for h in row.get("written_ahead") or [])]
    return list(dict.fromkeys(sha for sha in seen if sha))


def _merge_request_number(stored: object) -> int:
    """The stored ``merge_request`` property as a number; anything unreadable is "none"."""
    try:
        return max(int(str(stored or "0")), 0)
    except ValueError:
        return 0


SET_OVERLAY_SHA = """
// branches:set-overlay-sha
MATCH (b:Branch {project_id: $project_id, repo_id: $repo_id, name: $name})
SET b.overlay_sha = $sha,
    b.overlay_recipe = $recipe,
    b.overlay_base_sha = $base_sha,
    b.overlay_base_branch = $base_branch,
    b.overlay_computed_at = $at,
    b.overlay_described_at = datetime(),
    b.overlay_demanded_at = null,
    b.overlay_attempted_at = null
RETURN b.overlay_sha AS sha
"""

# One line, so its base is one read; it seeks as `DEFAULT_BRANCHES` says: 26 657 store accesses a call on the stand
# when that read scanned the installation (2026-11-02).
GET_OVERLAY_SHA = """
// branches:get-overlay-sha
MATCH (b:Branch {project_id: $project_id, repo_id: $repo_id, name: $name})
OPTIONAL MATCH (base:Branch {project_id: $project_id, repo_id: b.repo_id})
  USING INDEX SEEK base:Branch(project_id, name)
  WHERE base.name IS NOT NULL AND coalesce(base.is_base, 'false') = 'true'
RETURN coalesce(b.overlay_sha, '') AS overlay_sha,
       b.tip_sha AS tip_sha,
       coalesce(b.overlay_base_sha, '') AS overlay_base_sha,
       coalesce(b.overlay_base_branch, '') AS overlay_base_branch,
       coalesce(b.overlay_recipe, '') AS overlay_recipe,
       coalesce(b.overlay_computed_at, '') AS overlay_computed_at,
       coalesce(b.is_base, 'false') AS is_base,
       base.name AS live_base_branch,
       base.tip_sha AS live_base_tip
"""

MARK_OVERLAY_DEMANDED = """
// branches:mark-overlay-demanded
MATCH (b:Branch {project_id: $project_id, repo_id: $repo_id, name: $name})
SET b.overlay_demanded_at = $at
RETURN b.name AS name
"""

#: The reader's stamp (KR-20): a `MATCH`, so a line the graph does not hold gets nothing — the next read
#: after the pass that brings it in stamps it. Nothing else writes the field but a new incarnation, which
#: drops it (:data:`UPSERT_BRANCHES`); a build leaves it (:data:`SET_OVERLAY_SHA` clears the order only).
MARK_READER_SEEN = """
// branches:mark-reader-seen
MATCH (b:Branch {project_id: $project_id, repo_id: $repo_id, name: $name})
SET b.reader_seen_at = $at
RETURN b.name AS name
"""

#: How long an order for a merge-request line the graph does not have yet waits for a pass to
#: bring the line in. A pass runs every hour, so a day is two dozen chances; a merge request
#: still unlisted after that was closed or never existed, and its order is dropped.
OVERLAY_DEMAND_TTL = timedelta(days=1)


def overlay_demand_fqn(project_id: str, repo_id: str, name: str) -> str:
    """The identity of an order kept aside for a line the graph does not have (ADR-181)."""
    return f"{project_id}::pending-overlay-demand/{repo_id}/{name}"


#: The label of an order kept aside: the statements below and the transaction that writes it read one name.
OVERLAY_DEMAND_LABEL = "OverlayDemand"

#: An order for a merge-request line no pass has brought in yet. ``:Entity`` and ``project_id``
#: are what ADR-180's project deletion reads, so a kept-aside order goes with its project.
PLACE_OVERLAY_DEMAND = f"""
// branches:place-overlay-demand
MERGE (d:{OVERLAY_DEMAND_LABEL} {{fqn: $fqn}})
SET d.project_id = $project_id,
    d.repo_id = $repo_id,
    d.name = $name,
    d.demanded_at = $at
SET d:Entity
""" + base_entity_mark("d") + """
RETURN d.name AS name
"""

#: Moves every kept-aside order of one repository onto the line a pass has now written, keeping
#: the later of the two demands, and drops orders older than :data:`OVERLAY_DEMAND_TTL` that no
#: pass met. Instants share ``_INSTANT_FORMAT``, so string order is time order.
APPLY_OVERLAY_DEMANDS = f"""
// branches:apply-overlay-demands
MATCH (d:{OVERLAY_DEMAND_LABEL} {{project_id: $project_id, repo_id: $repo_id}})
OPTIONAL MATCH (b:Branch {{project_id: $project_id, repo_id: $repo_id, name: d.name}})
WITH d, b
WHERE b IS NOT NULL OR d.demanded_at < $expired_before
FOREACH (line IN CASE WHEN b IS NULL THEN [] ELSE [b] END |
  SET line.overlay_demanded_at = CASE
        WHEN coalesce(line.overlay_demanded_at, '') >= d.demanded_at THEN line.overlay_demanded_at
        ELSE d.demanded_at END)
WITH d, b IS NOT NULL AS landed
DETACH DELETE d
RETURN count(CASE WHEN landed THEN 1 END) AS applied,
       count(CASE WHEN NOT landed THEN 1 END) AS expired
"""

#: What an order has to know before it is placed: exactly the fields
#: :func:`why_no_pass_builds` judges, read off the branch the order is for.
READ_OVERLAY_ORDER_SUBJECT = """
// branches:overlay-order-subject
MATCH (b:Branch {project_id: $project_id, repo_id: $repo_id, name: $name})
RETURN b.name AS name,
       coalesce(b.is_base, 'false') AS is_base,
       coalesce(b.status, $active) AS status,
       coalesce(b.observed, 'true') AS observed,
       coalesce(b.tip_sha, '') AS tip_sha
"""

#: Where a reader who named only a branch is resolved to a repository. Only one
#: match is an answer: the same branch name in two repositories of a multi-repo
#: project (ADR-046) is normal, and picking one of them would attribute somebody
#: else's work to the reader.
FIND_BRANCH_REPOS = """
// branches:find-repos-by-name
MATCH (b:Branch {project_id: $project_id, name: $name})
WHERE b.status <> $deleted
RETURN b.repo_id AS repo_id
"""


async def set_overlay_watermark(
    store: BranchStore,
    *,
    project_id: str,
    repo_id: str,
    name: str,
    sha: str,
    base_sha: str = "",
    base_branch: str = "",
    recipe: str = "",
    at: str = "",
) -> None:
    """Record which commit a branch's overlay was computed from (B4.4).

    Without it "what changed since the overlay was built" has no answer, and the
    only honest fallback is recomputing everything — which is the cost
    incremental analysis exists to avoid.

    Kept on the ``:Branch`` node rather than inside the overlay: the overlay is
    wiped and rebuilt, and a watermark that disappears with the thing it
    describes cannot say the rebuild is needed. It also has to be readable when
    the overlay does not exist yet.
    """
    if not sha:
        raise ValueError(
            "an overlay watermark needs a commit — an empty one would read as "
            "'never computed' and force a full rebuild every time",
        )
    await store.query(
        SET_OVERLAY_SHA,
        project_id=project_id,
        repo_id=repo_id,
        name=name,
        sha=sha,
        base_sha=base_sha,
        base_branch=base_branch,
        # Whatever the BUILDER said, never this process's own constant. The
        # worker and this server are separate images: a server one release ahead
        # would stamp its newer recipe on an overlay the older worker built, and
        # that overlay would then never be recomputed — the one direction of this
        # axis that fails silently. An empty value means an older worker and
        # reads as "recompute", which is the safe direction and self-corrects.
        recipe=recipe,
        at=at or _now_iso(),
    )


#: Why no branch-overlay pass will build a branch's overlay, whoever orders it.
NOT_BUILT_BASE_LINE = "base_line"
NOT_BUILT_NOT_A_LIVE_LINE = "not_a_live_line"
#: Why no pass builds it YET: Council's clone has not had the branch. The pass that first finds
#: it there marks it observed before it plans, so that pass can — an order for it is placed.
NOT_BUILT_NOT_IN_THE_CLONE_YET = "not_in_the_clone_yet"
#: An order for a branch the graph does not have.
NOT_IN_GRAPH = "not_in_graph"


@dataclass(frozen=True)
class PassExclusion:
    """Why no branch-overlay pass takes a branch now — or nothing, when one does.

    ``why`` is a clause for a person ("it is merged"), set exactly when ``kind`` is.
    """

    kind: str = ""
    why: str = ""

    @property
    def refuses_an_order(self) -> bool:
        """No pass will EVER take the branch, so an order for it would be a promise nobody keeps.

        False for a branch the clone has not had yet: the pass that finds it there takes it.
        """
        return bool(self.kind) and self.kind != NOT_BUILT_NOT_IN_THE_CLONE_YET


def why_no_pass_builds(row: Mapping[str, Any]) -> PassExclusion:
    """The ONE answer to "will a branch-overlay pass build this branch's overlay now, and if not, ever?".

    **What it does not decide.** It says nothing about WHEN for a live line: one outside
    the activity window waits until somebody asks about it, and one inside may
    wait behind the per-pass budget — an order lifts the first and puts the branch
    ahead in the second. It separates the branches a pass takes from the ones
    no pass ever will, which is the difference between "ordered" and a promise
    nobody keeps (ADR-146) — and, between them, a branch the clone has not had yet
    (:data:`NOT_BUILT_NOT_IN_THE_CLONE_YET`), which no pass takes now and the pass
    that finds it does (:attr:`PassExclusion.refuses_an_order`).

    Two callers, and they must agree: :func:`stale_overlays` filters the pass by
    it, and :func:`order_overlay` refuses an order by it. Two copies of this rule
    would drift in silence — each would still return an answer.

    ``observed`` absent means observed: every branch written before the flag
    existed was, and reading absence as "never seen" would retire every overlay of
    a deployed graph. The status is judged first: a branch that was seen and ended
    is refused whatever the flag says.
    """
    if str(row.get("is_base") or "false") == "true":
        return PassExclusion(
            NOT_BUILT_BASE_LINE,
            "it is its repository's base line, which the base graph itself describes",
        )
    status = str(row.get("status") or BRANCH_STATUS_ACTIVE)
    if status == BRANCH_STATUS_DELETED:
        return PassExclusion(NOT_BUILT_NOT_A_LIVE_LINE, "it was deleted")
    if status == BRANCH_STATUS_MERGED:
        return PassExclusion(
            NOT_BUILT_NOT_A_LIVE_LINE, "it is merged, so it is no longer a line anyone works on",
        )
    if status != BRANCH_STATUS_ACTIVE:
        return PassExclusion(NOT_BUILT_NOT_A_LIVE_LINE, f"its status is {status!r}")
    if str(row.get("observed") or "true") == "false":
        return PassExclusion(
            NOT_BUILT_NOT_IN_THE_CLONE_YET,
            "no branch pass has found it in Council's clone of the repository yet",
        )
    if not str(row.get("tip_sha") or ""):
        return PassExclusion(NOT_BUILT_NOT_A_LIVE_LINE, "it has no commits on record")
    return PassExclusion()


@dataclass(frozen=True)
class OverlayOrder:
    """What an order for a branch's overlay came to.

    ``refused`` is one of ``NOT_IN_GRAPH``, ``NOT_BUILT_BASE_LINE`` and
    ``NOT_BUILT_NOT_A_LIVE_LINE``, set exactly when ``placed`` is false; ``why``
    carries the exclusion's clause for a person.
    """

    placed: bool
    refused: str = ""
    why: str = ""


@dataclass(frozen=True)
class OrderSubject:
    """The line an order or a reader's stamp is for, as :data:`READ_OVERLAY_ORDER_SUBJECT` read it.

    ``rows`` is empty for a line the graph does not hold. One read serves both writes of a read path
    (:func:`mark_reader_seen`): the stamp and the order are judged by the same rule, and two reads of
    one line would let them judge two states of it.
    """

    project_id: str
    repo_id: str
    name: str
    rows: Sequence[Mapping[str, Any]]


async def _read_order_subject(store: BranchStore, project_id: str, repo_id: str, name: str) -> OrderSubject:
    rows = await store.query(
        READ_OVERLAY_ORDER_SUBJECT,
        project_id=project_id, repo_id=repo_id, name=name, active=BRANCH_STATUS_ACTIVE,
    )
    return OrderSubject(project_id, repo_id, name, rows)


async def order_overlay(
    store: BranchStore,
    *,
    project_id: str,
    repo_id: str,
    name: str,
    at: str = "",
) -> OverlayOrder:
    """Place the demand mark on a branch a pass will take, and refuse the rest.

    A mark on a branch no pass ever builds is a write with no reader: the pass filters
    by :func:`why_no_pass_builds` whatever the mark says. So the order is judged by
    the same rule BEFORE anything is written, and a caller that reports it to a
    person can tell "ordered" from "no pass will ever analyse this".

    **A branch Council's clone has not had yet is ordered on its line.** It is in the graph
    by name only — knowledge was written on it (`anchors._create_unseen_branch`) or a task
    registered it — and no pass builds it while the clone lacks it. The pass that finds it
    there writes it observed before it plans and leaves the mark standing, so that pass builds
    it first: the promise every order makes, kept by the pass that brings the branch in.
    Refused as "never pushed" until 2026-11-16, the review that asked about a branch pushed
    after the last pass answered "push it" with nothing to press, and the pass that then
    brought it in left it dormant.

    Two statements, read then write, and the gap between them is harmless: a
    branch that stops being live after the read carries a mark the pass ignores,
    which is the state the old unconditional mark left on every such branch.

    **A merge-request line the graph does not have yet is ordered ASIDE (ADR-181).** Its name
    is the forge's own (``pull/53273``), so "not in the graph" means "opened since the last
    branch pass", not a typo: the order is kept as an ``:OverlayDemand``, and the pass that
    writes the line moves it onto the line before it plans its overlays
    (:data:`APPLY_OVERLAY_DEMANDS`) — so the pass that brings a fresh pull request in also
    builds it. Without this the review that asked needed a second pass, measured on keycloak
    2026-09-28. An ordinary branch the graph does not know is still refused: that is most often
    a typo, and a demand no pass ever meets is a mark with no reader. A number the forge never
    had is ordered all the same and dropped after :data:`OVERLAY_DEMAND_TTL`.
    """
    return await _order_judged(await _read_order_subject(store, project_id, repo_id, name), store, at=at)


async def _order_judged(subject: OrderSubject, store: BranchStore, *, at: str) -> OverlayOrder:
    """:func:`order_overlay` on a subject already read — the order's whole judgement, one copy of it.

    The order kept aside is written straight through ``write_transaction``, not `_writing_branch_graph`:
    it changes no line anyone can see, so there is no reachability set to drop. The transaction is what
    puts ``idx_fqn_overlaydemand`` in place on a store that never had an order (KR-29).
    """
    if not subject.rows:
        if merge_request_number(subject.name) > 0:
            async with store.write_transaction(OVERLAY_DEMAND_LABEL) as tx:
                await tx.query(
                    PLACE_OVERLAY_DEMAND,
                    fqn=overlay_demand_fqn(subject.project_id, subject.repo_id, subject.name),
                    project_id=subject.project_id, repo_id=subject.repo_id, name=subject.name,
                    at=at or _now_iso(),
                )
            return OverlayOrder(placed=True)
        return OverlayOrder(placed=False, refused=NOT_IN_GRAPH)
    exclusion = why_no_pass_builds(subject.rows[0])
    if exclusion.refuses_an_order:
        return OverlayOrder(placed=False, refused=exclusion.kind, why=exclusion.why)
    marked = await mark_overlay_demanded(
        store, project_id=subject.project_id, repo_id=subject.repo_id, name=subject.name, at=at,
    )
    if not marked:
        # Gone between the read and the write.
        return OverlayOrder(placed=False, refused=NOT_IN_GRAPH)
    return OverlayOrder(placed=True)


@dataclass(frozen=True)
class ReaderVisit:
    """What one reader's visit to a line wrote (KR-20): ``seen`` — the stamp landed on the line;
    ``order`` — what the order came to, ``None`` when the overlay did not lag and nothing was ordered."""

    seen: bool
    order: OverlayOrder | None = None


async def mark_reader_seen(
    store: BranchStore, *, project_id: str, repo_id: str, name: str, overlay_lags: bool,
) -> ReaderVisit:
    """Record that a reader just asked on this line through the read path — and order its overlay when
    it lags. A write on the read path, on purpose: its reader is :func:`worked_on`.

    **The stamp is not the order** (KR-20). The order (``overlay_demanded_at``) has a life of its own —
    placed, carried out, cleared by the build (:data:`SET_OVERLAY_SHA`) — and its reader is the overlay
    queue. The stamp (``reader_seen_at``) is an observation, "a reader asked at T", written on EVERY
    visit, the overlay fresh or not, and judged by the activity window as a commit is. Read as one, the
    review served a line read on only between the read and the build: a developer who pushed once with
    their work on it was left unserved from the moment the overlay they asked for was built.

    One read of the line serves both writes (:class:`OrderSubject`), judged by the rule an order is judged
    by (:func:`why_no_pass_builds`): the base line is not stamped (it is worked on always), nor is a line
    no pass builds now (merged, deleted, not in a clone yet — it is not worked on), nor a line the graph
    does not hold — the next read after the pass that brings it in stamps it. The order is judged exactly
    as :func:`order_overlay` judges it — a merge request's line ordered aside, and a line not in a clone
    yet ordered for the pass that finds it there.

    Called once per `servicer.READER_DEMAND_REFRESH_S` per branch per process, so the stamp is up to ten
    minutes old on the line a reader is on, and a restart or a second replica writes one more.
    """
    subject = await _read_order_subject(store, project_id, repo_id, name)
    at = _now_iso()
    seen = False
    if subject.rows and not why_no_pass_builds(subject.rows[0]).kind:
        seen = bool(await store.query(
            MARK_READER_SEEN, project_id=project_id, repo_id=repo_id, name=name, at=at,
        ))
    order = await _order_judged(subject, store, at=at) if overlay_lags else None
    return ReaderVisit(seen=seen, order=order)


async def mark_overlay_demanded(
    store: BranchStore,
    *,
    project_id: str,
    repo_id: str,
    name: str,
    at: str = "",
) -> bool:
    """Record that somebody just asked about this branch and found the overlay lagging.

    Called through :func:`order_overlay`, which first asks whether any pass would
    take the branch; on its own it marks whatever it matches.

    Demand is what makes an automatic refresh affordable. The activity window
    below keeps the sweep off branches nobody has touched in months, but recency
    is a proxy: the branch a reader is standing on right now matters even when
    its last commit is old, and the branch pushed an hour ago by a bot does not.
    A read that hit a stale or missing overlay is the only direct evidence of
    who wants it, so it is written down where the sweep will look.

    Best-effort by construction — the caller never waits on it and never fails
    for it. Losing a demand mark costs one sweep of latency; failing a read
    because the mark could not be written costs the answer.

    Returns whether a branch was MARKED: the write is a `MATCH`, so a branch the
    graph does not have writes nothing, and a caller that reports the order to a
    person needs to know which of the two happened.
    """
    rows = await store.query(
        MARK_OVERLAY_DEMANDED,
        project_id=project_id, repo_id=repo_id, name=name, at=at or _now_iso(),
    )
    return bool(rows)


async def resolve_branch_repo(
    store: BranchReader, *, project_id: str, name: str,
) -> str:
    """The repository a bare branch name belongs to, or ``""`` if that is ambiguous.

    Same-named branches in two repositories of a multi-repo project are normal
    (ADR-046), so two matches is not a tie to break — it is a question the caller
    has to answer. Guessing would attribute one repository's work to another.
    """
    rows = await store.query(
        FIND_BRANCH_REPOS,
        project_id=project_id, name=name, deleted=BRANCH_STATUS_DELETED,
    )
    repo_ids = {str(row.get("repo_id") or "") for row in rows}
    repo_ids.discard("")
    return repo_ids.pop() if len(repo_ids) == 1 else ""


#: An overlay was never computed at all. Needs a FULL pass, not a diff.
OVERLAY_NEVER_COMPUTED = "never_computed"
#: The branch moved since the overlay was built.
OVERLAY_BRANCH_MOVED = "branch_moved"
#: The BASE moved. The branch may not have moved at all, and its difference from
#: the base has still changed — the defect ADR-064 named as open (B4.4).
OVERLAY_BASE_MOVED = "base_moved"
#: Both ends moved.
OVERLAY_BOTH_MOVED = "both_moved"
#: The overlay was built by code that would not build the same thing today — a
#: changed root, keep-rule or layer fold. Needs a FULL pass: an incremental
#: rescan would rewrite only the changed paths under the new recipe and leave
#: every unchanged path on the old one, putting two coordinate systems inside
#: one overlay. See `ai_council_shared.overlay_recipe` for the bump rule.
OVERLAY_RECIPE_CHANGED = "recipe_changed"


def _staleness_reason(
    *,
    computed_from: str,
    tip: str,
    base_computed_from: str,
    base_branch: str,
    live_base_branch: str,
    live_base_tip: str,
    recipe_computed_under: str,
    current_recipe: str,
) -> str:
    """Which side (or sides) moved, or ``""`` when the overlay is current.

    An overlay is a difference between TWO commits, so it survives only while
    both stand still. Comparing the branch alone — which is what shipped — hands
    a reader a difference measured against a base that moved months ago, with
    nothing saying so.

    A base we cannot name (no ``is_base`` branch in the repository yet) does NOT
    make an overlay stale: that is ignorance about the base, not evidence that it
    moved, and treating it as movement would order a recompute on every sweep
    forever.
    """
    if not computed_from:
        return OVERLAY_NEVER_COMPUTED
    # Third axis, and it outranks both commit axes. They answer WHERE the line
    # stands; this one answers whether today's code would build the same overlay
    # from the same two commits. A recipe change moves no sha, so without this
    # the pair reports "fresh" for an overlay nothing would produce again — and
    # the fix that changed the recipe never reaches the data.
    #
    # Absence reads as CHANGED, never as a match: every overlay written before
    # the stamp carries none, and vouching for coordinates nobody can check is
    # the claim this axis exists to prevent. Over-invalidating costs a recompute
    # the sweep already paces; under-invalidating is undetectable.
    if recipe_computed_under != current_recipe:
        return OVERLAY_RECIPE_CHANGED
    branch_moved = bool(tip) and computed_from != tip
    base_moved = bool(live_base_tip) and (
        base_computed_from != live_base_tip
        # A base that is a DIFFERENT BRANCH now is a moved base even when both
        # tips stand still: a local project's base is whatever is checked out
        # (ADR-061 B4.5), and the overlay describes a difference from the old one.
        or (bool(base_branch) and bool(live_base_branch) and base_branch != live_base_branch)
    )
    if branch_moved and base_moved:
        return OVERLAY_BOTH_MOVED
    if branch_moved:
        return OVERLAY_BRANCH_MOVED
    if base_moved:
        return OVERLAY_BASE_MOVED
    return ""


def _overlay_view(row: dict[str, Any]) -> dict[str, str]:
    """One overlay's freshness, from a row of either query that reads one.

    Both the single-branch read and the whole-project listing go through here,
    so "fresh" has exactly one definition. Two definitions is how the branch axis
    ended up compared and the base axis forgotten in the first place.
    """
    computed = str(row.get("overlay_sha") or "")
    tip = str(row.get("tip_sha") or "")
    base_computed = str(row.get("overlay_base_sha") or "")
    base_branch = str(row.get("overlay_base_branch") or "")
    live_base_branch = str(row.get("live_base_branch") or "")
    live_base_tip = str(row.get("live_base_tip") or "")
    is_base = str(row.get("is_base") or "false") == "true"
    recipe = str(row.get("overlay_recipe") or "")
    reason = _staleness_reason(
        computed_from=computed,
        tip=tip,
        base_computed_from=base_computed,
        base_branch=base_branch,
        live_base_branch=live_base_branch,
        live_base_tip=live_base_tip,
        recipe_computed_under=recipe,
        current_recipe=OVERLAY_RECIPE,
    )
    # The base branch IS the base graph. It has no overlay and never needs one,
    # so "no overlay" is not staleness there — reported as stale it would put a
    # permanent no-op in every sweep's work list, which is what it used to do.
    if is_base:
        reason = ""
    return {
        "computed_from": computed,
        "tip": tip,
        "base_computed_from": base_computed,
        "base_branch": base_branch or live_base_branch,
        "base_tip": live_base_tip,
        "computed_at": str(row.get("overlay_computed_at") or ""),
        "is_base": "true" if is_base else "false",
        "reason": reason,
        "stale": "true" if reason else "false",
    }


async def overlay_staleness(
    store: BranchReader,
    *,
    project_id: str,
    repo_id: str,
    name: str,
) -> dict[str, str]:
    """``{computed_from, tip, base_computed_from, base_tip, reason, stale}`` for one overlay.

    Both axes, because an overlay is a difference between TWO commits (see
    :func:`_staleness_reason`). ``reason`` travels rather than a bare verdict: it
    decides the WORK — a first pass is full, a moved branch rescans what the
    branch changed, a moved base rescans what the base changed — and it is what
    a reader is told when the answer they just got may lag.

    An unknown branch answers ``never_computed`` rather than raising: a reader
    naming a branch Council has not swept is early, not wrong.
    """
    rows = await store.query(
        GET_OVERLAY_SHA, project_id=project_id, repo_id=repo_id, name=name,
    )
    if not rows:
        return {
            "computed_from": "", "tip": "", "base_computed_from": "",
            "base_branch": "", "base_tip": "", "is_base": "false",
            "computed_at": "", "reason": OVERLAY_NEVER_COMPUTED, "stale": "true",
        }
    return _overlay_view(rows[0])


# The base read once for the project, as in `LIST_BRANCHES` and for its reason: 2 026 306 store accesses a call on
# the stand for 75 rows (2026-11-02), read at the end of each repository's branch sweep.
STALE_OVERLAYS = """
// branches:stale-overlays
MATCH (base:Branch {project_id: $project_id})
USING INDEX SEEK base:Branch(project_id, name)
WHERE base.name IS NOT NULL AND coalesce(base.is_base, 'false') = 'true'
WITH collect(base) AS bases
MATCH (b:Branch {project_id: $project_id})
USING INDEX SEEK b:Branch(project_id, name)
WHERE b.name IS NOT NULL
  AND b.status <> $deleted
  AND b.tip_sha <> ''
  AND coalesce(b.is_base, 'false') <> 'true'
  AND ($repo_id = '' OR b.repo_id = $repo_id)
WITH b, [x IN bases WHERE x.repo_id = b.repo_id][0] AS base
RETURN b.repo_id AS repo_id,
       b.name AS name,
       coalesce(b.overlay_sha, '') AS overlay_sha,
       b.tip_sha AS tip_sha,
       coalesce(b.overlay_base_sha, '') AS overlay_base_sha,
       coalesce(b.overlay_base_branch, '') AS overlay_base_branch,
       coalesce(b.overlay_recipe, '') AS overlay_recipe,
       coalesce(b.overlay_computed_at, '') AS overlay_computed_at,
       coalesce(b.is_base, 'false') AS is_base,
       coalesce(b.tip_committed_at, '') AS tip_committed_at,
       coalesce(b.overlay_demanded_at, '') AS demanded_at,
       coalesce(b.overlay_attempted_at, '') AS attempted_at,
       coalesce(b.status, $active) AS status,
       coalesce(b.observed, 'true') AS observed,
       coalesce(b.merge_request, '') AS merge_request,
       coalesce(b.tip_first_recorded, '') AS tip_first_recorded,
       coalesce(b.reader_seen_at, '') AS reader_seen_at,
       base.name AS live_base_branch,
       base.tip_sha AS live_base_tip
ORDER BY b.repo_id, b.name
"""

#: Stamp the overlays one sweep ORDERED, so a rebuild that fails or is skipped moves to the
#: back of the queue instead of heading it again on the next pass (see :func:`stale_overlays`).
MARK_OVERLAYS_ORDERED = """
// branches:mark-overlays-ordered
UNWIND $rows AS row
MATCH (b:Branch {project_id: $project_id, repo_id: row.repo_id, name: row.name})
SET b.overlay_attempted_at = $at
"""


@dataclass
class StaleOverlayReport:
    """What needs recomputing, and what was held back rather than dropped.

    The two counters are not decoration. A capped list of five branches out of
    ninety reads as "five branches lag" unless the other eighty-five are counted
    somewhere the caller can see — the same silent-cap failure this project has
    now paid for twice.
    """

    entries: list[dict[str, str]] = field(default_factory=list)
    #: Stale, inside the activity window, and cut by the per-sweep budget. The
    #: next sweep takes them: nothing is lost, only deferred.
    deferred: int = 0
    #: Stale, and nobody asked about it or read on it inside the activity window (KR-20): the branch
    #: is still at the tip it was first recorded at (a release line, a branch just cut — KR-19), its
    #: last commit is older than the window, or the line carries a merge request opened from a fork
    #: (ADR-181), which is built only on demand. Not work — a mirrored repository is mostly this, and
    #: every release adds one: 2026-10-27, 71 of ai_council's 86 live lines were release snapshots.
    dormant: int = 0
    #: Stale, but no pass builds the branch now: merged, or not seen in a clone yet
    #: (``observed = 'false'``, a branch known only from knowledge written on it — an order for
    #: it stands until the pass that finds it there). Not work either — a merged branch's ref
    #: usually left the clone with the merge, and an unseen one has no tree to export — and
    #: counted, because ordering them is what held a project's queue at "0 of 5 rebuilt" for days
    #: (northwind, prod 2026-09-17).
    inactive: int = 0


def _older_than(instant: str, *, days: int, now: str) -> bool:
    """True when *instant* is a readable moment further back than *days*.

    An UNREADABLE or missing moment is never old: it means the sweep could not
    read the date, and excluding a branch on the strength of a fact we do not
    have is how a silent cap starts.
    """
    if not instant or days <= 0:
        return False
    try:
        parsed = datetime.fromisoformat(instant.replace("Z", "+00:00"))
    except ValueError:
        return False
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    try:
        reference = datetime.fromisoformat(now.replace("Z", "+00:00"))
    except ValueError:
        reference = datetime.now(UTC)
    if reference.tzinfo is None:
        reference = reference.replace(tzinfo=UTC)
    return parsed < reference - timedelta(days=days)


def _asked_or_read(row: Mapping[str, Any], *, active_days: int, now: str) -> bool:
    """Somebody is on the line (part of :func:`worked_on`): an order for its overlay stands
    (``demanded_at``), or a reader asked on it inside ``active_days`` (``reader_seen_at``, KR-20) —
    judged by the window a commit is judged by, an unreadable moment counting as inside it."""
    if str(row.get("demanded_at") or ""):
        return True
    seen = str(row.get("reader_seen_at") or "")
    return bool(seen) and not _older_than(seen, days=active_days, now=now)


def worked_on(row: Mapping[str, Any], *, active_days: int, now: str) -> bool:
    """The ONE answer to "does anybody work on this line?" — for the overlay refresh
    (:func:`stale_overlays`) and the knowledge review, which serves only such lines (KR-16).

    A repository's base line always: the base graph describes it and the poller reads its commits.
    Any other line only while a pass builds it at all (:func:`why_no_pass_builds`), and then while an
    order for its overlay stands (``demanded_at``), or a reader asked on it inside ``active_days``
    (``reader_seen_at``, KR-20), or — unless it is a merge request's line, which waits for an ask or a
    reader (ADR-181) — its tip has moved off the one the branch writer first recorded
    (``tip_first_recorded``) and its last commit is inside ``active_days``. An unreadable moment is
    ignorance, not dormancy, and never makes a line idle; ``active_days`` 0 judges no age of either.

    The birth of a line is not work on it (KR-19). A release line is ``stable`` plus one machine
    commit, and a branch just cut has the tip it was cut at: either stays at the tip it appeared with
    until somebody commits there. Judged by recency alone, a release line was worked on for the whole
    window after its release — 2026-10-27: three release lines inside 30 days, 47 standing tasks, 20 of
    144 slots a day — and every release put a new one there. The rule reads only what it already sees,
    no branch name and no flag.

    A reader on the line is the evidence that outranks both (KR-20): work on a line is a person, or an
    agent, on it. The read path stamps every visit (:func:`mark_reader_seen`) — the hook's Read and Edit,
    `check_conventions_before_editing` — and the stamp is judged by the same window a commit is. It is
    NOT the order: an order is placed only when the overlay lags, and the build clears it
    (``SET_OVERLAY_SHA``); a rule that read the order alone served a line read on only between the read
    and the build — a developer who pushed once with their work on it lost the review the moment the
    overlay they asked for was built.

    No first tip on record is ignorance, not "never moved": only a node the writer has not touched since
    the field existed lacks it, and such a line is judged by its age, as before KR-19, until the branch
    sweep — which writes a line for the missing field alone — records it.

    **Blind spot.** "First recorded" is when the sweep first SAW the line, not when it was cut, so a line
    pushed with its work on it and never moved again is served only while somebody reads on it: a line
    pushed and not read on, that never moved, is nobody's work, and is not served.
    """
    if str(row.get("is_base") or "false").lower() == "true":
        return True
    if why_no_pass_builds(row).kind:
        return False
    if _asked_or_read(row, active_days=active_days, now=now):
        return True
    if str(row.get("merge_request") or ""):
        return False
    first_tip = str(row.get("tip_first_recorded") or "")
    if first_tip and first_tip == str(row.get("tip_sha") or ""):
        return False
    return not _older_than(str(row.get("tip_committed_at") or ""), days=active_days, now=now)


async def stale_overlays(
    store: BranchReader,
    project_id: str,
    *,
    repo_id: str = "",
    active_days: int = 0,
    budget: int = 0,
    now: str = "",
) -> StaleOverlayReport:
    """Branches whose overlay no longer describes them, bounded by what a refresh costs.

    What this does NOT do: remember what happened to an overlay it handed out. A rebuild that
    fails or is skipped leaves the overlay exactly as stale as before, so this function alone
    would order it again, first, forever. The sweep that ORDERS the list stamps it
    (:func:`mark_overlays_ordered`), and the stamp is what moves those entries behind the ones
    never tried; a reader that only surveys must not stamp.

    The input a recompute trigger needs, and it carries ``computed_from`` and
    ``reason`` rather than a bare "stale" flag: an overlay that was never built
    needs a full pass, one whose branch moved needs the diff since its watermark,
    one whose BASE moved needs the diff the base introduced. Collapsing them into
    one verdict forces the expensive answer on every branch that merely moved.

    **Why this is filtered at all.** Recomputing an overlay is a full analysis of
    a branch tree on the first pass. Measured on this install before the filter
    existed: 1 947 branches, 19 overlays — an unfiltered automatic refresh would
    have ordered ~1 900 full analyses on its first fire, and most of them for
    branches of a mirrored repository that nobody has opened in years. So three
    bounds, and all are REPORTED rather than applied silently:

    * only a live line is work — ``status = active`` and seen in a clone. A merged or never
      observed branch is counted as ``inactive`` (see :class:`StaleOverlayReport`);
    * ``active_days`` — the branch's last commit must be inside the window, and its tip must
      have moved off the one it was first recorded at (``tip_first_recorded``, KR-19: a
      release line or a branch just cut is a snapshot nobody has worked on yet), unless
      somebody asked about it (``overlay_demanded_at``) or read on it inside the window
      (``reader_seen_at``, KR-20). A branch with no readable date, or no first tip on record,
      is never excluded for it: that is ignorance, not dormancy.
    * a merge request's line (``merge_request`` set, ADR-181) is work ONLY when somebody asked:
      the heads of every open merge request from a fork are mirrored — ~510 on keycloak alone —
      and recency would hand them the whole budget, ahead of every branch anybody works on. An
      order (Review, the merge-request sweep) is what brings one in, exactly as for a branch
      outside the window; without one it is counted ``dormant``. These two are :func:`worked_on`,
      which the knowledge review asks too (KR-16).
    * ``budget`` — at most this many per CALL. Per call, not per project: the sweep asks once
      per repository, so a project with three repositories may take three times the budget in
      one fire. A backlog drains across sweeps instead of arriving as one storm.

    The order inside the budget: a branch somebody asked about SINCE its last attempt, newest
    demand first; then branches never ordered, freshest commit first; then the ones ordered
    before and still stale, longest-waiting first. The last group is what makes the queue
    round-robin instead of a wall: without it the freshest failing rebuild heads every pass.

    ``repo_id`` narrows the answer to one repository, and the caller that sweeps per repository
    must pass it: the sweep runs once per repository, so a project-wide answer arrives once per
    repository and the recompute is ordered twice for every branch. Measured live on a
    two-repository project — ten recomputes for five branches, and a deferred count of 50 where
    25 was the truth. Empty means the whole project, which is what a reader surveying a project
    wants.

    Deleted branches are left out (their overlays are torn down, ADR-061 §12),
    so are branches with no commits, and so is each repository's BASE branch —
    it is what the base graph already describes, and it was previously reported
    as permanently stale, which put a permanent no-op in every sweep's work list.
    """
    reference = now or _now_iso()
    rows = await store.query(
        STALE_OVERLAYS,
        project_id=project_id,
        repo_id=repo_id,
        deleted=BRANCH_STATUS_DELETED,
        active=BRANCH_STATUS_ACTIVE,
    )

    report = StaleOverlayReport()
    asked: list[tuple[str, dict[str, str]]] = []
    waiting: list[tuple[str, str, dict[str, str]]] = []
    for row in rows:
        view = _overlay_view(row)
        if not view["reason"]:
            continue
        # The query already leaves out the base line, deleted branches and empty ones;
        # what the rule still excludes here is a line nobody works on any more, or one
        # the clone has not had yet, and it is counted rather than dropped. The same rule
        # judges an order for it (`order_overlay`).
        if why_no_pass_builds(row).kind:
            report.inactive += 1
            continue
        if not worked_on(row, active_days=active_days, now=reference):
            report.dormant += 1
            continue
        demanded = str(row.get("demanded_at") or "")
        attempted = str(row.get("attempted_at") or "")
        committed = str(row.get("tip_committed_at") or "")
        entry = {
            "repo_id": str(row.get("repo_id") or ""),
            "name": str(row.get("name") or ""),
            "computed_from": view["computed_from"],
            "tip": view["tip"],
            "base_computed_from": view["base_computed_from"],
            "base_branch": view["base_branch"],
            "base_tip": view["base_tip"],
            "reason": view["reason"],
        }
        # Instants share one format (`_INSTANT_FORMAT`), so string order is time order. A demand
        # the last attempt already answered is not a new one: that attempt was ordered after it.
        if demanded and demanded > attempted:
            asked.append((demanded, entry))
        else:
            waiting.append((attempted, committed, entry))

    asked.sort(key=lambda item: item[0], reverse=True)
    # Two stable passes: freshest commit first, then never-attempted ("") ahead of the oldest
    # attempt. A single reversed tuple sort cannot express "commit descending inside attempt
    # ascending".
    waiting.sort(key=lambda item: item[1], reverse=True)
    waiting.sort(key=lambda item: item[0])
    ordered = [entry for _, entry in asked] + [entry for _, _, entry in waiting]
    if budget > 0 and len(ordered) > budget:
        report.deferred = len(ordered) - budget
        ordered = ordered[:budget]
    report.entries = ordered
    return report


async def mark_overlays_ordered(
    store: BranchReader,
    project_id: str,
    entries: Sequence[Mapping[str, str]],
    *,
    now: str = "",
) -> None:
    """Record that a sweep ORDERED these overlays, so an unsuccessful one waits its turn next time.

    Written by the orderer, never by :func:`stale_overlays` itself: a reader surveying a project
    asks the same question and must not reshuffle the queue by asking it. A successful rebuild
    clears the stamp (``SET_OVERLAY_SHA``), so a branch that goes stale again later competes as a
    fresh case rather than as a past failure.
    """
    rows = [
        {"repo_id": str(entry.get("repo_id") or ""), "name": str(entry.get("name") or "")}
        for entry in entries
        if entry.get("name")
    ]
    if not rows:
        return
    await store.query(
        MARK_OVERLAYS_ORDERED, project_id=project_id, rows=rows, at=now or _now_iso(),
    )
