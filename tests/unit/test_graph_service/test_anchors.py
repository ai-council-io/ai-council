"""Anchoring entries to branches — the model's own rules (ADR-061, B2.1).

Traversal semantics belong in the Neo4j integration tests; what a fake can prove
is what this module decides on its own: that a missing branch is reported rather
than swallowed, that an anchor starts without a commit, and that completing one
never re-dates an entry that already had a commit.
"""
from __future__ import annotations

import contextlib
from collections.abc import AsyncIterator
from typing import Any

import pytest
from graph_service.domain.anchors import (
    ANCHOR_ANCHORED,
    ANCHOR_PENDING,
    ANCHORED_IN,
    BranchAnchor,
    anchor_entry,
    anchors_of,
    complete_pending_anchors,
    default_anchors,
    migrate_unanchored_to_default,
    unanchored_entry_fqns,
)

PID = "11111111-1111-1111-1111-111111111111"
REPO_A = "22222222-2222-2222-2222-222222222222"
REPO_B = "33333333-3333-3333-3333-333333333333"
ENTRY = f"{PID}::knowledge/note/abc"


class _Store:
    """Dispatches on the sentinel comment, like the branch-domain double.

    ``write_transaction`` yields the store itself: a statement run inside a transaction lands
    in the same ``queries`` list as one run outside it. The transaction BOUNDARY is not this
    file's subject — it has its own, ``test_the_branch_sweep_writes_once_and_atomically.py``.
    """

    @contextlib.asynccontextmanager
    async def write_transaction(self, *_labels: str) -> AsyncIterator[_Store]:
        yield self

    def __init__(
        self,
        *,
        existing: list[str] | None = None,
        anchors: list[dict[str, Any]] | None = None,
        completed: int = 0,
        unanchored: list[str] | None = None,
        defaults: list[dict[str, Any]] | None = None,
        edge_writes: bool = True,
    ) -> None:
        self.edges: list[tuple[str, str, str, dict[str, Any] | None]] = []
        self.queries: list[tuple[str, dict[str, Any]]] = []
        self._existing = existing if existing is not None else []
        self._anchors = anchors or []
        self._completed = completed
        self._unanchored = unanchored or []
        self._defaults = defaults or []
        #: Whether the edge writer accepts. A fake that always returns the
        #: properties cannot tell "written" from "refused", which is how the
        #: AF-125 miscount survived every test in this file: the domain counted
        #: its own calls, and so did the double.
        self._edge_writes = edge_writes
        self.nodes: list[tuple[str, str, dict[str, Any]]] = []

    async def upsert_node(
        self, label: str, fqn: str, properties: dict[str, Any],
    ) -> dict[str, Any] | None:
        """Recorded so a test can assert nothing was CREATED.

        The migration must never invent a branch — see
        ``anchor_entry(create_missing=...)`` — so "this list stayed empty" is a
        real assertion here, not bookkeeping.
        """
        self.nodes.append((label, fqn, properties))
        return properties

    async def create_edge(
        self,
        source_fqn: str,
        target_fqn: str,
        rel_type: str,
        properties: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        self.edges.append((source_fqn, target_fqn, rel_type, properties))
        # `None` is what the real writer returns when either endpoint does not
        # resolve to an `:Entity` — no edge, no exception, no signal.
        return properties if self._edge_writes else None

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:
        self.queries.append((cypher, params))
        if "anchors:existing-branches" in cypher:
            wanted = set(params["fqns"])
            return [{"fqn": f} for f in self._existing if f in wanted]
        if "anchors:of-entry" in cypher:
            return self._anchors
        if "anchors:complete-pending" in cypher:
            return [{"completed": self._completed}]
        if "anchors:unanchored" in cypher:
            return [{"fqn": f} for f in self._unanchored]
        if "branches:defaults" in cypher:
            return self._defaults
        if "anchors:at-observation-zero" in cypher:
            return []
        raise AssertionError(f"unexpected query: {cypher[:60]}")


def _branch(repo: str, name: str) -> str:
    return f"{PID}::branch/{repo}/{name}"


@pytest.mark.asyncio
class TestAnchoring:
    async def test_one_entry_binds_to_every_repository_it_touched(self) -> None:
        """The unit of binding is a SET of pairs (ADR-061 §1). One agent turn
        routinely edits several repositories of a multi-repo project, and binding
        the entry to a "main" repository would be wrong exactly where multi-repo
        stops being an edge case."""
        store = _Store(existing=[_branch(REPO_A, "feat/x"), _branch(REPO_B, "feat/x")])

        result = await anchor_entry(
            store,
            project_id=PID,
            entry_fqn=ENTRY,
            anchors=[
                BranchAnchor(repo_id=REPO_A, branch="feat/x"),
                BranchAnchor(repo_id=REPO_B, branch="feat/x"),
            ],
        )

        assert result.written == 2
        assert result.complete
        assert {e[1] for e in store.edges} == {
            _branch(REPO_A, "feat/x"), _branch(REPO_B, "feat/x"),
        }
        assert {e[2] for e in store.edges} == {ANCHORED_IN}

    async def test_a_fresh_anchor_carries_no_commit(self) -> None:
        """The agent writes at the end of its turn, with the work still
        uncommitted. Anchoring to HEAD would anchor to the PARENT branch's commit
        and publish the entry there at once, describing code nobody has."""
        store = _Store(existing=[_branch(REPO_A, "feat/x")])

        await anchor_entry(
            store,
            project_id=PID,
            entry_fqn=ENTRY,
            anchors=[BranchAnchor(repo_id=REPO_A, branch="feat/x")],
        )

        props = store.edges[0][3] or {}
        assert props["commit_sha"] == ""
        assert props["anchor_state"] == ANCHOR_PENDING

    async def test_an_anchor_with_a_commit_is_already_anchored(self) -> None:
        store = _Store(existing=[_branch(REPO_A, "main")])

        await anchor_entry(
            store,
            project_id=PID,
            entry_fqn=ENTRY,
            anchors=[BranchAnchor(repo_id=REPO_A, branch="main", commit_sha="abc123")],
        )

        props = dict(store.edges[0][3] or {})
        assert props.pop("written_at")
        assert props == {
            "written_seq": 0,
            "point_seq": None,
            "point_sha": None,
            "commit_sha": "abc123",
            "anchor_state": ANCHOR_ANCHORED,
            "task_id": "",
            # Which incarnation of the branch this anchor belongs to. A branch
            # revived under a recycled name gets a new one, and this anchor then
            # stops matching — so an abandoned entry cannot resurrect on
            # somebody else's work (D7).
            "incarnation": "1",
        }

    async def test_a_branch_the_graph_does_not_have_is_reported(self) -> None:
        """The edge writer MATCHes both ends, so a missing branch node produces no
        edge, no error, and an entry that quietly answers nobody. Counting that as
        a successful write is how a knowledge base loses entries in silence."""
        store = _Store(existing=[_branch(REPO_A, "main")])

        result = await anchor_entry(
            store,
            project_id=PID,
            entry_fqn=ENTRY,
            anchors=[
                BranchAnchor(repo_id=REPO_A, branch="main"),
                BranchAnchor(repo_id=REPO_B, branch="never-synced"),
            ],
        )

        assert result.written == 1
        assert result.complete is False
        assert result.missing_branches == [f"{REPO_B}/never-synced"]
        # And nothing was written for the missing one.
        assert [e[1] for e in store.edges] == [_branch(REPO_A, "main")]

    async def test_anchoring_nothing_asks_the_graph_nothing(self) -> None:
        store = _Store()
        result = await anchor_entry(
            store, project_id=PID, entry_fqn=ENTRY, anchors=[],
        )
        assert result.written == 0
        assert result.complete
        assert store.queries == []


@pytest.mark.asyncio
class TestCompletingAnchors:
    async def test_it_only_touches_entries_still_waiting(self) -> None:
        """An entry already anchored describes an older commit and must keep it.
        Re-stamping every entry on each commit would silently re-date the whole
        history of a branch."""
        store = _Store(completed=3)

        completed = await complete_pending_anchors(
            store, project_id=PID, repo_id=REPO_A, branch="feat/x",
            commit_sha="deadbee",
        )

        assert completed == 3
        _cypher, params = store.queries[0]
        assert params["pending"] == ANCHOR_PENDING
        assert params["anchored"] == ANCHOR_ANCHORED
        assert params["commit_sha"] == "deadbee"

    async def test_an_empty_commit_is_refused(self) -> None:
        """Writing an empty sha would flip the state to `anchored` while leaving
        the entry with nothing to be reachable from — invisible, and no longer
        marked as waiting."""
        with pytest.raises(ValueError, match="commit sha"):
            await complete_pending_anchors(
                _Store(), project_id=PID, repo_id=REPO_A, branch="feat/x",
                commit_sha="",
            )


@pytest.mark.asyncio
class TestReadingBack:
    async def test_it_reports_where_an_entry_lives_and_how_firmly(self) -> None:
        store = _Store(
            anchors=[
                {
                    "repo_id": REPO_A, "branch": "feat/x", "branch_status": "active",
                    "commit_sha": "", "anchor_state": ANCHOR_PENDING,
                },
            ],
        )
        assert await anchors_of(store, ENTRY) == [
            {
                "repo_id": REPO_A, "branch": "feat/x", "branch_status": "active",
                "commit_sha": "", "anchor_state": ANCHOR_PENDING, "task_id": "",
            },
        ]

    async def test_a_row_with_no_state_reads_as_pending(self) -> None:
        """Defaulting the other way would treat an entry whose state was never
        written as fully anchored, and publish it."""
        store = _Store(
            anchors=[{"repo_id": REPO_A, "branch": "x", "branch_status": "active"}],
        )
        assert (await anchors_of(store, ENTRY))[0]["anchor_state"] == ANCHOR_PENDING

    async def test_unanchored_entries_are_listable(self) -> None:
        """The migration's input, and afterwards a standing alarm: an unanchored
        entry answers nobody once reads move to this dimension."""
        store = _Store(unanchored=[ENTRY])
        assert await unanchored_entry_fqns(store, PID) == [ENTRY]


@pytest.mark.asyncio
class TestMigration:
    """ADR-061 §14: everything that exists is bound to the default branch. Its job
    is to preserve today's visibility exactly, not to guess at history."""

    def _store(
        self,
        *,
        defaults: list[dict[str, Any]],
        unanchored: list[str],
        existing: list[str] | None = None,
    ) -> _Store:
        return _Store(
            existing=existing or [],
            unanchored=unanchored,
            defaults=defaults,
        )

    async def test_an_entry_binds_to_every_repository_s_default(self) -> None:
        """Visibility is asked per (repository, branch) reader. Bound to only one
        repository's default, an entry that everyone can see today becomes
        invisible to anyone working in the other repository."""
        store = self._store(
            defaults=[
                {"repo_id": REPO_A, "name": "main", "tip_sha": "aaa"},
                {"repo_id": REPO_B, "name": "stable", "tip_sha": "bbb"},
            ],
            unanchored=[ENTRY],
            existing=[_branch(REPO_A, "main"), _branch(REPO_B, "stable")],
        )

        result = await migrate_unanchored_to_default(store, PID)

        assert result.entries_anchored == 1
        assert result.anchors_written == 2
        assert result.left_unanchored == []

    async def test_migrated_entries_are_anchored_not_pending(self) -> None:
        """`pending` means "visible only inside its own task stand". Migrating
        1124 entries into that state would hide every one of them."""
        store = self._store(
            defaults=[{"repo_id": REPO_A, "name": "main", "tip_sha": "tip1"}],
            unanchored=[ENTRY],
            existing=[_branch(REPO_A, "main")],
        )

        await migrate_unanchored_to_default(store, PID)

        props = store.edges[0][3] or {}
        assert props["anchor_state"] == ANCHOR_ANCHORED
        assert props["commit_sha"] == "tip1"

    async def test_a_project_without_branches_is_skipped_with_a_reason(
        self,
    ) -> None:
        """Not "migrated zero entries": the sweep simply has not run. Reporting
        success here would mark the migration done for a project it never
        touched."""
        store = self._store(defaults=[], unanchored=[ENTRY])

        result = await migrate_unanchored_to_default(store, PID)

        assert result.entries_anchored == 0
        assert result.skipped_reason
        assert store.edges == []

    async def test_it_finds_nothing_on_a_second_run(self) -> None:
        """Idempotent by construction — it only ever selects entries that have no
        anchor at all."""
        store = self._store(
            defaults=[{"repo_id": REPO_A, "name": "main", "tip_sha": "aaa"}],
            unanchored=[],
            existing=[_branch(REPO_A, "main")],
        )

        result = await migrate_unanchored_to_default(store, PID)

        assert result.entries_anchored == 0
        assert result.skipped_reason == ""
        assert store.edges == []

    async def test_an_entry_that_could_not_be_bound_is_named(self) -> None:
        """The default branch is in the graph but its node vanished between the
        two queries. Counting it as migrated would leave an entry that answers
        nobody and no record that it happened."""
        store = self._store(
            defaults=[{"repo_id": REPO_A, "name": "main", "tip_sha": "aaa"}],
            unanchored=[ENTRY],
            existing=[],
        )

        result = await migrate_unanchored_to_default(store, PID)

        assert result.entries_anchored == 0
        assert result.left_unanchored == [ENTRY]


@pytest.mark.asyncio
class TestDefaultAnchors:
    """The write path and the migration must bind to the SAME set. Two
    implementations of "where does knowledge live when nobody said otherwise"
    would drift, and the drift stays invisible until an entry turns up in one
    place and not the other."""

    async def test_it_offers_every_default_branch_with_its_tip(self) -> None:
        store = _Store(
            defaults=[
                {"repo_id": REPO_A, "name": "main", "tip_sha": "aaa"},
                {"repo_id": REPO_B, "name": "stable", "tip_sha": "bbb"},
            ],
        )
        assert await default_anchors(store, PID) == [
            BranchAnchor(repo_id=REPO_A, branch="main", commit_sha="aaa"),
            BranchAnchor(repo_id=REPO_B, branch="stable", commit_sha="bbb"),
        ]

    async def test_a_project_without_a_sweep_offers_nothing(self) -> None:
        assert await default_anchors(_Store(defaults=[]), PID) == []


@pytest.mark.asyncio
class TestAnchorsAreCountedFromTheGraph:
    """`written` describes edges the graph confirmed, not calls this side made.

    `create_edge` matches both ends on the shared `:Entity` label and returns
    nothing when either is missing — no edge, no exception. Counting the call
    therefore reported an anchor that does not exist, and nobody finds out until
    a reader comes up empty, which is the one failure an unanchored entry cannot
    recover from on its own (AF-125). `restore_anchors` has checked since AF-28;
    this is the ordinary write path finally doing the same.
    """

    async def test_a_refused_edge_write_is_not_counted(self) -> None:
        store = _Store(
            existing=[_branch(REPO_A, "main")],
            edge_writes=False,
        )

        result = await anchor_entry(
            store, project_id=PID, entry_fqn=ENTRY,
            anchors=[BranchAnchor(repo_id=REPO_A, branch="main")],
        )

        assert result.written == 0
        assert result.written_branches == []
        assert result.unwritable_branches == [f"{REPO_A}/main"]
        assert result.missing_branches == [], (
            "the branch WAS in the graph — calling this 'missing' would send the "
            "reader looking for a branch that is right there"
        )
        assert result.complete is False

    async def test_a_written_anchor_names_where_it_landed(self) -> None:
        """The control case: the same code path must still report placement.

        This is what the answer to the author is built from — a fix that made
        the count honest by never reporting one would lose the information the
        field exists for.
        """
        store = _Store(existing=[_branch(REPO_A, "main")])

        result = await anchor_entry(
            store, project_id=PID, entry_fqn=ENTRY,
            anchors=[BranchAnchor(repo_id=REPO_A, branch="main")],
        )

        assert result.written == 1
        assert result.written_branches == [f"{REPO_A}/main"]
        assert result.unwritable_branches == []
        assert result.complete is True

    async def test_the_two_refusals_are_reported_apart(self) -> None:
        """One branch absent, one present but unwritable, in a single call."""
        store = _Store(existing=[_branch(REPO_A, "main")], edge_writes=False)

        result = await anchor_entry(
            store, project_id=PID, entry_fqn=ENTRY,
            anchors=[
                BranchAnchor(repo_id=REPO_A, branch="main"),
                BranchAnchor(repo_id=REPO_B, branch="main"),
            ],
        )

        assert result.written == 0
        assert result.unwritable_branches == [f"{REPO_A}/main"]
        assert result.missing_branches == [f"{REPO_B}/main"]
