"""A branch has ONE parent, and re-inference replaces it (E2E 2026-08-02, D2).

Found live on `git_test`. `set_branch_parent` used `create_edge`, which adds.
Every sweep that infers a different parent left the previous edge in place, so
`e2e/alice` ended up `BRANCHED_FROM` both `master` and `e2e/bob`.

That is not cosmetic bookkeeping. Visibility walks `BRANCHED_FROM` upward, so a
stale parent permanently widens what a branch can see: alice could read bob's
knowledge although bob was never merged into alice — the "merging one branch
must not open the others" invariant, broken in production data.

Re-inference is ROUTINE, not exceptional: the heuristic picks the candidate whose
history joins latest, and a merge changes that answer. The write must therefore
be a replacement, never an addition.
"""
from __future__ import annotations

import contextlib
from collections.abc import AsyncIterator
from typing import Any, cast

import pytest
from graph_service.domain.branches import branch_fqn, set_branch_parent

PID = "11111111-1111-1111-1111-111111111111"
REPO = "22222222-2222-2222-2222-222222222222"


class _Store:
    """Records the statements the parent write sends."""

    def __init__(self) -> None:
        self.queries: list[tuple[str, dict[str, Any]]] = []

    @contextlib.asynccontextmanager
    async def write_transaction(self, *_labels: str) -> AsyncIterator[_Store]:
        yield self

    async def upsert_node(self, *_a: Any, **_k: Any) -> None:
        return None

    async def create_edge(self, src: str, dst: str, kind: str) -> None:
        raise AssertionError(
            f"the parent write went through the per-edge path ({src} -> {dst} {kind}); "
            f"the detach and the attach must be ONE statement, or a crash between them "
            f"leaves the branch with no parent at all"
        )

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:
        self.queries.append((cypher, params))
        return []

    def rows(self) -> list[dict[str, Any]]:
        for cypher, params in self.queries:
            if "// branches:write-parents" in cypher:
                return list(params.get("rows") or [])
        return []


async def _set(store: _Store, child: str, parent: str) -> None:
    # The domain takes the narrow BranchStore Protocol; this fake satisfies it
    # structurally, but the two write methods are monkeypatched per test, which
    # pyright cannot follow.
    await set_branch_parent(
        cast("Any", store), project_id=PID, repo_id=REPO,
        child=child, parent=parent,
    )


@pytest.mark.asyncio
class TestTheParentIsReplaced:
    async def test_the_old_parent_edge_is_detached_first(self) -> None:
        await _set(_s := _Store(), "feat/x", "main")

        detaches = [
            q for q, _p in _s.queries
            if "BRANCHED_FROM" in q and "DELETE" in q.upper()
        ]
        assert detaches, (
            "the parent write only added an edge; a second inference would "
            "leave the branch with two parents and widen what it can see"
        )

    async def test_the_detach_is_scoped_to_this_child(self) -> None:
        """Deleting by parent, or across the project, would take out other
        branches' lineage — a far worse failure than the one being fixed."""
        store = _Store()
        await _set(store, "feat/x", "main")

        detach = next(
            q for q, _p in store.queries
            if "BRANCHED_FROM" in q and "DELETE" in q.upper()
        )
        assert "(c)-[old:BRANCHED_FROM]->(:Branch)" in detach, (
            "the detach must start from the CHILD; by parent or project-wide it would take "
            "out other branches' lineage"
        )
        assert store.rows() == [{
            "child": branch_fqn(PID, REPO, "feat/x"),
            "parent": branch_fqn(PID, REPO, "main"),
        }]

    async def test_the_new_parent_is_written(self) -> None:
        store = _Store()
        await _set(store, "feat/x", "main")

        assert store.rows() == [{
            "child": branch_fqn(PID, REPO, "feat/x"),
            "parent": branch_fqn(PID, REPO, "main"),
        }]

    async def test_detach_happens_before_the_write(self) -> None:
        """The other order would delete the edge just written and leave the
        branch with no parent at all.

        Both halves are now ONE statement, so the order is a property of the Cypher rather
        than of two calls — which is strictly stronger: two calls could also be interrupted
        between them, and a branch with no parent sees nothing above it."""
        store = _Store()
        await _set(store, "feat/x", "main")

        cypher = next(q for q, _p in store.queries if "// branches:write-parents" in q)
        assert cypher.index("DELETE old") < cypher.index("MERGE (c)-[r:BRANCHED_FROM]->(p)")


@pytest.mark.asyncio
class TestWhatIsStillRefused:
    async def test_a_branch_cannot_parent_itself(self) -> None:
        with pytest.raises(ValueError, match="own parent"):
            await _set(_Store(), "feat/x", "feat/x")

    async def test_nothing_is_touched_when_it_is_refused(self) -> None:
        store = _Store()
        with pytest.raises(ValueError):
            await _set(store, "feat/x", "feat/x")

        assert store.queries == []
