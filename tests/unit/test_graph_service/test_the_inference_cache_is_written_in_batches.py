"""Where the sweep's inferred parents are kept, and what a killed pass leaves behind.

The cache exists for the pass that does NOT finish. On the largest repository in production the
inference does not fit the activity's budget, and a cache written only on success would be empty
exactly when it is needed — so answers travel in batches.

## Two facts, kept apart

Every batch says under which conditions its answers were computed — the ranking, the default
branch, the clone depth — and the state node carries them from the first batch on. Only the LAST
batch, sent after the graph write, says ``landed``. They used to be one stamp written at the end,
and a repository too large for one pass therefore never got it: every pass discarded its
predecessor's answers, and huge-crm inferred all 2 597 branches every hour (production log,
2026-09-22: "0 reused … no previous pass recorded for this repository").

What made the single stamp look necessary is still true, and it is held differently now: stored
conditions must describe EVERY stored record. So a batch computed under other conditions — or
arriving at records nothing vouches for — first drops those records, inside the same transaction.

## Two things a batch must still never do, and both are silent

* **drop the rest of its own pass.** The stale-record drop removes branches this pass did not
  name — which, mid-pass, is every branch it has not reached yet. Only the last batch runs it.
* **claim the graph.** A mid-pass batch says ``landed`` false, whatever it says about the
  conditions: the sweep skips its merge passes on "nothing moved since the graph was written",
  and a killed pass wrote no graph.
"""

from __future__ import annotations

import contextlib
import re
from collections.abc import AsyncIterator
from typing import Any

import pytest
from graph_service.domain import branch_inference
from graph_service.domain.branch_inference import (
    INFERENCE_LABEL,
    SWEEP_STATE_LABEL,
    inference_fqn,
    read_inference,
    record_inference,
    sweep_state_fqn,
)

PID = "11111111-1111-1111-1111-111111111111"
REPO = "22222222-2222-2222-2222-222222222222"


class _Store:
    """Records the statements, and answers the two reads from canned rows."""

    def __init__(
        self,
        records: list[dict[str, Any]] | None = None,
        state: list[dict[str, Any]] | None = None,
    ) -> None:
        self.records = records or []
        self.state = state or []
        self.queries: list[tuple[str, dict[str, Any]]] = []
        self.indexed: list[str] = []
        self.transactions = 0

    @contextlib.asynccontextmanager
    async def write_transaction(self, *labels: str) -> AsyncIterator[_Store]:
        self.transactions += 1
        self.indexed.extend(labels)
        yield self

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        self.queries.append((cypher, params))
        if "branch-inference:drop-foreign" in cypher:
            return [{"dropped": len(self.records)}]
        if "branch-inference:read" in cypher:
            return self.records
        if "branch-inference:state" in cypher:
            return self.state
        if "branch-inference:write" in cypher:
            return [{"written": len(params.get("rows", []))}]
        if "branch-inference:drop-stale" in cypher:
            return [{"dropped": 1}]
        return []

    def ran(self, sentinel: str) -> bool:
        # The WHOLE line, not a prefix: `branch-inference:write` is a prefix of
        # `branch-inference:write-state`, so a substring test answers yes about the wrong
        # statement — and the assertion it would satisfy is "the conditions were not written".
        return any(
            any(line.strip() == f"// {sentinel}" for line in cypher.splitlines())
            for cypher, _ in self.queries
        )


class TestTheAddress:
    def test_a_cache_entry_has_its_own_namespace(self) -> None:
        """Not the branch's. They are different objects with different lifetimes, and sharing an
        address would make a stale cache entry indistinguishable from the branch itself to
        anything that looks up by FQN."""
        assert inference_fqn(PID, REPO, "feat/x") == f"{PID}::branch-inference/{REPO}/feat/x"
        assert sweep_state_fqn(PID, REPO) == f"{PID}::branch-sweep-state/{REPO}"


class TestItIsNotPartOfTheGraphReadersWalk:
    def test_both_writers_give_the_entity_label_at_birth(self) -> None:
        """The cache was once kept off ``:Entity`` so readers walking it would not meet a node
        that is not code. That never held: graph-service's start labels every node
        (``MATCH (n) WHERE NOT n:Entity SET n:Entity``), and on the stand 4 787 of 4 834
        ``:BranchInference`` and 44 of 46 ``:BranchSweepState`` carried it (2026-09-28) — the
        exception lasted only until the next restart. In that window the node was invisible to
        every read through ``Entity(project_id)`` (ADR-117) and to the project purge (ADR-180),
        so a deleted project's cache could outlive it. A reader that must not see the cache
        filters by label; the label itself protects nothing."""
        for cypher in (branch_inference.WRITE_INFERENCE, branch_inference.WRITE_SWEEP_STATE):
            assert re.search(r"SET [rs]:Entity\b", cypher), cypher

    def test_it_never_touches_the_branch_label(self) -> None:
        """A pass that dies mid-way must leave the branch graph exactly as it was; only the
        cache carries partial work. Writing a parent onto ``:Branch`` as it is inferred would
        put a half-repaired map — chains not yet checked for loops — in front of readers."""
        for cypher in (
            branch_inference.WRITE_INFERENCE,
            branch_inference.WRITE_SWEEP_STATE,
            branch_inference.DROP_STALE_INFERENCE,
            branch_inference.DROP_FOREIGN_INFERENCE,
            branch_inference.READ_INFERENCE,
            branch_inference.READ_SWEEP_STATE,
        ):
            assert ":Branch " not in cypher
            assert ":Branch)" not in cypher
            assert ":Branch {" not in cypher


#: The conditions every batch in these tests is computed under, unless a test says otherwise.
CONDITIONS: dict[str, Any] = {"default_branch": "main", "shallow": False, "recipe": "r-1"}
#: The same conditions as the state node stores them — booleans travel as strings on this graph.
STORED = {"default_branch": "main", "shallow": "false", "recipe": "r-1", "landed": "false"}


def _sentinels(store: _Store) -> list[str]:
    """The statements a store was asked to run, in order, by their sentinel line."""
    prefix = "// branch-inference:"
    return [
        line.strip()[len(prefix):]
        for cypher, _ in store.queries
        for line in cypher.splitlines()
        if line.strip().startswith(prefix)
    ]


def _state_written(store: _Store) -> dict[str, Any]:
    return next(p for c, p in store.queries if "// branch-inference:write-state" in c)


class TestAMidPassBatch:
    async def test_it_writes_its_answers_and_the_conditions_they_were_computed_under(self) -> None:
        store = _Store(state=[STORED])
        written, dropped = await record_inference(
            store, project_id=PID, repo_id=REPO,
            records=[{"name": "feat/x", "branch_tip": "t1", "parent": "main", "hops": 2}],
            finished=False, **CONDITIONS,
        )

        assert (written, dropped) == (1, 0)
        state = _state_written(store)
        assert (state["default_branch"], state["shallow"], state["recipe"]) == (
            "main", "false", "r-1",
        )

    async def test_it_does_not_claim_the_graph(self) -> None:
        """The sweep skips its merge passes on "nothing moved since the graph was written". A
        mid-pass batch comes BEFORE the graph write, and a pass killed after it wrote none."""
        store = _Store(state=[{**STORED, "landed": "true"}])
        await record_inference(
            store, project_id=PID, repo_id=REPO,
            records=[{"name": "feat/x", "branch_tip": "t1", "parent": "main", "hops": 2}],
            finished=False, **CONDITIONS,
        )

        assert _state_written(store)["landed"] == "false"

    async def test_it_never_drops_the_rest_of_its_own_pass(self) -> None:
        """Mid-pass, "the branches this pass did not name" is every branch it has not reached
        yet — a killed run would delete its own remaining work."""
        store = _Store(state=[STORED])
        await record_inference(
            store, project_id=PID, repo_id=REPO,
            records=[{"name": "feat/x", "branch_tip": "t1", "parent": "main", "hops": 2}],
            finished=False, **CONDITIONS,
        )

        assert not store.ran("branch-inference:drop-stale")
        assert not store.ran("branch-inference:drop-foreign")

    async def test_the_labels_are_indexed_before_the_transaction(self) -> None:
        store = _Store(state=[STORED])
        await record_inference(
            store, project_id=PID, repo_id=REPO,
            records=[{"name": "feat/x", "branch_tip": "t1", "parent": "", "hops": 0}],
            finished=False, **CONDITIONS,
        )
        assert store.indexed == [INFERENCE_LABEL, SWEEP_STATE_LABEL]

    async def test_the_whole_batch_is_one_transaction(self) -> None:
        store = _Store()
        await record_inference(
            store, project_id=PID, repo_id=REPO,
            records=[{"name": f"f{i}", "branch_tip": "t", "parent": "main", "hops": 1}
                     for i in range(5)],
            finished=True, **CONDITIONS,
        )
        assert store.transactions == 1


class TestAnswersComputedUnderOtherConditions:
    """Stored conditions must describe EVERY stored record, or the next pass reuses an answer
    computed under a ranking, a default branch or a clone depth that no longer holds — exactly
    what the single end-of-pass stamp used to prevent, now held where it is decided."""

    @pytest.mark.parametrize(
        ("field", "stored"),
        [("recipe", "r-0"), ("default_branch", "master"), ("shallow", "true")],
    )
    async def test_they_are_dropped_before_the_batch_is_written(
        self, field: str, stored: str,
    ) -> None:
        store = _Store(
            records=[{"name": "old", "branch_tip": "t0", "parent": "main", "hops": 1}],
            state=[{**STORED, field: stored}],
        )
        await record_inference(
            store, project_id=PID, repo_id=REPO,
            records=[{"name": "feat/x", "branch_tip": "t1", "parent": "main", "hops": 2}],
            finished=False, **CONDITIONS,
        )

        order = [name for name in _sentinels(store) if name in ("drop-foreign", "write")]
        assert order == ["drop-foreign", "write"], (
            f"the foreign answers must go before this batch lands, or the drop deletes it: {order}"
        )
        drop = next(p for c, p in store.queries if "branch-inference:drop-foreign" in c)
        assert (drop["project_id"], drop["repo_id"]) == (PID, REPO)

    async def test_answers_nothing_vouches_for_are_dropped_too(self) -> None:
        """Records with no state at all — what every mid-pass batch left before the conditions
        travelled with it. Computed under something nobody recorded, so not reusable."""
        store = _Store(records=[{"name": "old", "branch_tip": "t0", "parent": "main", "hops": 1}])
        await record_inference(
            store, project_id=PID, repo_id=REPO,
            records=[{"name": "feat/x", "branch_tip": "t1", "parent": "main", "hops": 2}],
            finished=False, **CONDITIONS,
        )

        assert store.ran("branch-inference:drop-foreign")

    async def test_the_same_conditions_drop_nothing(self) -> None:
        """The control: without it, a writer that dropped the cache on every batch would pass
        the two tests above and quietly make every pass a cold one."""
        store = _Store(
            records=[{"name": "old", "branch_tip": "t0", "parent": "main", "hops": 1}],
            state=[STORED],
        )
        await record_inference(
            store, project_id=PID, repo_id=REPO,
            records=[{"name": "feat/x", "branch_tip": "t1", "parent": "main", "hops": 2}],
            finished=False, **CONDITIONS,
        )

        assert not store.ran("branch-inference:drop-foreign")


class TestTheLastBatch:
    async def test_it_says_the_graph_landed_and_drops_what_this_pass_did_not_name(self) -> None:
        store = _Store(state=[{**STORED, "shallow": "true"}])
        written, dropped = await record_inference(
            store, project_id=PID, repo_id=REPO,
            records=[{"name": "feat/x", "branch_tip": "t1", "parent": "main", "hops": 2}],
            finished=True, default_branch="main", shallow=True, recipe="r-1",
        )

        assert (written, dropped) == (1, 1)
        state = _state_written(store)
        assert state["default_branch"] == "main"
        assert state["shallow"] == "true"
        assert state["recipe"] == "r-1"
        assert state["landed"] == "true"

    async def test_the_drop_is_scoped_to_the_names_this_pass_produced(self) -> None:
        store = _Store(state=[STORED])
        await record_inference(
            store, project_id=PID, repo_id=REPO,
            records=[{"name": "a", "branch_tip": "t", "parent": "", "hops": 0},
                     {"name": "b", "branch_tip": "t", "parent": "", "hops": 0}],
            finished=True, **CONDITIONS,
        )
        drop = next(p for c, p in store.queries if "branch-inference:drop-stale" in c)
        assert drop["names"] == ["a", "b"]
        assert drop["project_id"] == PID
        assert drop["repo_id"] == REPO

    async def test_a_finished_pass_with_no_records_still_closes(self) -> None:
        """A repository whose branches all had facts, or one with no branches at all. The state
        must still land, or the next pass reads "the graph never received a write" forever."""
        store = _Store(state=[STORED])
        await record_inference(
            store, project_id=PID, repo_id=REPO, records=[], finished=True, **CONDITIONS,
        )
        assert _state_written(store)["landed"] == "true"
        assert not store.ran("branch-inference:write")


class TestReading:
    async def test_no_state_means_nothing_vouches_for_the_records(self) -> None:
        """Records with no conditions are real answers to SOME question, but nothing says which
        — so the reader must not reuse them, and the next batch drops them."""
        store = _Store(records=[{"name": "a", "branch_tip": "t", "parent": "main", "hops": 1}])
        cache = await read_inference(store, project_id=PID, repo_id=REPO)

        assert cache.recorded is False
        assert cache.landed is False
        assert len(cache.records) == 1

    async def test_the_conditions_come_back_as_they_were_written(self) -> None:
        store = _Store(
            records=[],
            state=[{"default_branch": "main", "shallow": "true", "recipe": "r-1", "landed": "true"}],
        )
        cache = await read_inference(store, project_id=PID, repo_id=REPO)

        assert cache.recorded is True
        assert cache.default_branch == "main"
        assert cache.shallow is True
        assert cache.recipe == "r-1"
        assert cache.landed is True

    async def test_a_state_from_before_the_landed_flag_reads_as_not_landed(self) -> None:
        """Every state written before the flag existed. Such a state DID come from a landed
        pass, but mid-pass batches have rewritten records under it since, so "nothing moved since
        the records" no longer means "nothing moved since the graph". Absence reads as not
        landed: the cost is one pass that runs its merge passes, the alternative is a skipped
        merge nobody would ever notice."""
        store = _Store(state=[{"default_branch": "main", "shallow": "false", "recipe": "r-1"}])
        cache = await read_inference(store, project_id=PID, repo_id=REPO)

        assert cache.recorded is True
        assert cache.landed is False

    async def test_a_missing_shallow_flag_reads_as_a_full_clone(self) -> None:
        """Booleans travel as strings on this graph. An absent one must not read as ``True`` —
        that would re-infer every branch of every repository written before the flag existed."""
        store = _Store(state=[{"default_branch": "main", "recipe": "r-1"}])
        cache = await read_inference(store, project_id=PID, repo_id=REPO)
        assert cache.shallow is False
