"""Where a branch sweep's inferred parents are remembered between passes (ADR-106).

## What lives here, and what deliberately does not

These nodes are a CACHE of an answer git can always re-derive. They are not the branch dimension:
``:Branch`` carries what the product reads, and nothing here is on a read path. Two consequences
are load-bearing rather than tidy:

* **They are not ``:Entity``.** Every governed reader — knowledge visibility, the conventions
  binding engine, the purge sweep, the export — walks ``:Entity``. A cache joining that label
  would appear in answers about the project's code, and the guard over managed labels (ADR-078)
  would have to grow a case for a node that is not knowledge.
* **They never touch ``:Branch``.** A pass that dies mid-way must leave the branch graph exactly
  as it was; only the cache carries partial work. Writing a parent onto ``:Branch`` as soon as it
  is inferred would put a half-repaired map — chains not yet checked for loops (ADR-104) — in
  front of readers.

## Why the cache can be trusted to decide a parent

Because the reuse condition is "nothing that the answer was computed from has moved", and the
decision of what counts as moved is made by :mod:`ai_council_shared.branch_inference`, not here.
This module stores and returns; it holds no rule about staleness. A record that never lands, or
one this module fails to return, costs a full inference — never a wrong parent.

## Two facts on the state node, written by different batches

The conditions — ranking recipe, default branch, clone depth — travel with EVERY batch, and they
describe every record the repository holds: a batch arriving under other conditions, or at records
nothing vouches for, first drops those records. ``landed`` is written by every batch too, and only
the last one, sent after the graph write, sets it. One stamp written at the end used to carry both,
and a repository too large for one pass never got it — so every pass discarded the answers of the
one before, and huge-crm re-inferred 2 597 branches every hour (production log, 2026-09-22).

## The refs snapshot is the records themselves

There is no separate list of "the branches the last pass saw": a record is written for EVERY
branch, including the default (with an empty parent), so the previous refs are exactly
``{record.name: record.branch_tip}``. Two copies of that set would be two things to keep in step,
and the one that drifts is the one nobody reads until a sweep decides nothing moved.
"""

from __future__ import annotations

from collections.abc import Awaitable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol

from ai_council_shared.graph_labels import base_entity_mark

from graph_service.domain.branches import CypherRunner

INFERENCE_LABEL = "BranchInference"
SWEEP_STATE_LABEL = "BranchSweepState"


class InferenceStore(Protocol):
    """The narrow surface this module needs — the same idiom as ``BranchStore``."""

    def query(
        self, cypher: str, **params: Any,  # noqa: ANN401 — Cypher params are dynamic
    ) -> Awaitable[list[dict[str, Any]]]: ...

    def write_transaction(
        self, *labels: str,
    ) -> AbstractAsyncContextManager[CypherRunner]: ...


def inference_fqn(project_id: str, repo_id: str, name: str) -> str:
    """``<project_id>::branch-inference/<repo_id>/<name>``.

    Its own namespace rather than the branch's: a cache entry and the branch it describes are
    different objects with different lifetimes, and sharing an address would make a stale cache
    entry indistinguishable from the branch itself to anything that looks up by FQN.
    """
    return f"{project_id}::branch-inference/{repo_id}/{name}"


def sweep_state_fqn(project_id: str, repo_id: str) -> str:
    return f"{project_id}::branch-sweep-state/{repo_id}"


@dataclass(frozen=True)
class InferenceCache:
    """What one repository's last pass left behind."""

    records: list[dict[str, Any]] = field(default_factory=list)
    #: False = nothing vouches for the records: no batch has stated the conditions they were
    #: computed under. The conditions below are then defaults rather than facts, and the reader
    #: must infer everything.
    recorded: bool = False
    default_branch: str = ""
    shallow: bool = False
    recipe: str = ""
    #: True = the pass that wrote the records also wrote the graph. Absent on a state written
    #: before the flag existed, and read as False: mid-pass batches have rewritten records under
    #: such a state since, so it no longer says which refs the graph received.
    landed: bool = False


READ_INFERENCE = """
// branch-inference:read
MATCH (r:BranchInference {project_id: $project_id, repo_id: $repo_id})
RETURN r.name AS name, r.branch_tip AS branch_tip, r.parent AS parent, r.hops AS hops,
       r.answered_at AS answered_at, r.tip_since AS tip_since
ORDER BY r.name
"""

READ_SWEEP_STATE = """
// branch-inference:state
MATCH (s:BranchSweepState {fqn: $fqn})
RETURN s.default_branch AS default_branch, s.shallow AS shallow, s.recipe AS recipe,
       s.landed AS landed
"""

WRITE_INFERENCE = """
// branch-inference:write
UNWIND $rows AS row
MERGE (r:BranchInference {fqn: row.fqn})
SET r += row.props
SET r.updated_at = datetime()
// Born with :Entity, not labelled at the next restart: project reads and the purge reach nodes
// through Entity(project_id) (ADR-117, ADR-180).
SET r:Entity
""" + base_entity_mark("r") + """
// DISTINCT for the same reason as every other batch writer here: two rows carrying one fqn
// MERGE onto ONE node, and a row count would report both as written.
RETURN count(DISTINCT r) AS written
"""

DROP_STALE_INFERENCE = """
// branch-inference:drop-stale
MATCH (r:BranchInference {project_id: $project_id, repo_id: $repo_id})
WHERE NOT r.name IN $names
DELETE r
RETURN count(r) AS dropped
"""

DROP_FOREIGN_INFERENCE = """
// branch-inference:drop-foreign
MATCH (r:BranchInference {project_id: $project_id, repo_id: $repo_id})
DELETE r
RETURN count(r) AS dropped
"""

WRITE_SWEEP_STATE = """
// branch-inference:write-state
MERGE (s:BranchSweepState {fqn: $fqn})
SET s.project_id = $project_id,
    s.repo_id = $repo_id,
    s.default_branch = $default_branch,
    s.shallow = $shallow,
    s.recipe = $recipe,
    s.landed = $landed,
    s.updated_at = datetime(),
    s.at = $at
SET s:Entity
""" + base_entity_mark("s") + """
RETURN s.fqn AS fqn
"""


async def read_inference(
    store: InferenceStore, *, project_id: str, repo_id: str,
) -> InferenceCache:
    """Everything one repository's last pass recorded, or an empty cache.

    An empty cache and a cache whose conditions no longer hold produce the same behaviour in the
    reader — a full inference — but they are reported apart on purpose: ``recorded`` false says
    no pass has finished here, which is a fact about the repository rather than about the
    answers.
    """
    records = await store.query(
        READ_INFERENCE, project_id=project_id, repo_id=repo_id,
    )
    state = await store.query(
        READ_SWEEP_STATE, fqn=sweep_state_fqn(project_id, repo_id),
    )
    if not state:
        return InferenceCache(records=list(records))
    row = state[0]
    return InferenceCache(
        records=list(records),
        recorded=True,
        default_branch=str(row.get("default_branch") or ""),
        # Booleans travel as strings on this graph, the same convention as `is_repository`
        # (ADR-046) and every flag on `:Branch`.
        shallow=_flag(row.get("shallow")),
        recipe=str(row.get("recipe") or ""),
        landed=_flag(row.get("landed")),
    )


def _flag(value: object) -> bool:
    """A boolean as this graph stores it; absent reads as false."""
    return str(value or "false") == "true"


async def record_inference(
    store: InferenceStore,
    *,
    project_id: str,
    repo_id: str,
    records: Sequence[Mapping[str, Any]],
    finished: bool,
    default_branch: str,
    shallow: bool,
    recipe: str,
) -> tuple[int, int]:
    """Write a batch of answers. Returns ``(written, dropped)``.

    Batches, not one write at the end: the pass this cache exists for is the one that runs out
    of budget, and a cache written only on success would be empty exactly when it is needed.

    Every batch states the conditions its answers were computed under, and the state node keeps
    them from the first batch on — which is what lets the NEXT pass reuse a killed pass's work.
    For that to be safe the stored conditions must describe every stored record, so a batch that
    finds other conditions stored, or none at all over existing records, drops those records
    first, in the same transaction and before its own rows land. Every batch also writes
    ``landed``, and only ``finished=True`` — the last batch, which the sweep sends after the graph
    write — sets it: a killed pass wrote no graph, whatever its answers are worth.

    Only ``finished=True`` drops records for branches this pass did not name. Mid-pass that is
    every branch the pass has not reached yet, and dropping them would delete a killed run's
    remaining work, the opposite of what the batching is for.

    Every keyword is required. A batch that could leave its conditions out would be answers
    nobody can vouch for, and that is the state the next batch has to drop.
    """
    named = [rec for rec in records if rec.get("name")]
    rows = [
        {
            "fqn": inference_fqn(project_id, repo_id, str(rec["name"])),
            "props": {
                "project_id": project_id,
                "repo_id": repo_id,
                "name": str(rec["name"]),
                "branch_tip": str(rec.get("branch_tip") or ""),
                "parent": str(rec.get("parent") or ""),
                "hops": str(int(rec.get("hops") or 0)),
                # Pass numbers — the sweep's own clock, stored like `hops`. Absent on a record
                # written before they existed, and read as 0: no answer anyone can place.
                "answered_at": str(int(rec.get("answered_at") or 0)),
                "tip_since": str(int(rec.get("tip_since") or 0)),
            },
        }
        for rec in named
    ]
    conditions = {
        "default_branch": default_branch,
        "shallow": "true" if shallow else "false",
        "recipe": recipe,
    }
    written = 0
    dropped = 0
    async with store.write_transaction(INFERENCE_LABEL, SWEEP_STATE_LABEL) as tx:
        stored = await tx.query(READ_SWEEP_STATE, fqn=sweep_state_fqn(project_id, repo_id))
        if not stored or any(
            str(stored[0].get(key) or "") != value for key, value in conditions.items()
        ):
            result = await tx.query(
                DROP_FOREIGN_INFERENCE, project_id=project_id, repo_id=repo_id,
            )
            dropped += int(result[0]["dropped"]) if result else 0
        if rows:
            result = await tx.query(WRITE_INFERENCE, rows=rows)
            written = int(result[0]["written"]) if result else 0
        if finished:
            result = await tx.query(
                DROP_STALE_INFERENCE,
                project_id=project_id,
                repo_id=repo_id,
                names=[str(rec["name"]) for rec in named],
            )
            dropped += int(result[0]["dropped"]) if result else 0
        await tx.query(
            WRITE_SWEEP_STATE,
            fqn=sweep_state_fqn(project_id, repo_id),
            project_id=project_id,
            repo_id=repo_id,
            **conditions,
            landed="true" if finished else "false",
            at=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        )
    return written, dropped
