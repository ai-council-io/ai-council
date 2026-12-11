"""Knowledge written on a branch Council has never seen must stay on it.

The branch dimension exists for RELEVANCE: knowledge lives next to the code it
describes. That has to hold for code Council cannot see yet, because the cases
where it cannot are the ordinary ones — a task's branch lives in the VM stand
until somebody pushes; a developer may not be ready to push; a branch testing a
hypothesis may never be pushed at all and should not be.

Until this existed, naming such a branch bound the entry to the project's
DEFAULT branches instead — the exact opposite of the author's intent. They meant
to write something provisional against their own line of work and published it to
everyone, with a warning saying that nothing would ever re-bind it.

``register_task_branch`` already solved this for workspace tasks: an additive
write puts the branch in the graph the moment it is created, before any sweep
could see it. This gives the ordinary write path the same right.
"""
from __future__ import annotations

import contextlib
from collections.abc import AsyncIterator
from typing import Any

import pytest
from graph_service.domain.anchors import BranchAnchor, anchor_entry
from graph_service.domain.branches import branch_fqn

PID = "11111111-1111-1111-1111-111111111111"
REPO = "22222222-2222-2222-2222-222222222222"
OTHER_REPO = "33333333-3333-3333-3333-333333333333"
ENTRY = f"{PID}::knowledge/note/abc"


class _Store:
    """Answers the branch-existence probe from a set of known FQNs.

    A branch write travels as ``$rows`` of one UNWIND statement now, so the fake unpacks those
    rows into ``nodes`` — the shape every assertion below is written in. That unpacking is
    mechanical (it reads the producer's own rows, it does not interpret Cypher); what the
    statement then DOES with a row is pinned against a real Neo4j, not here.
    """

    def __init__(self, existing: dict[str, str] | None = None) -> None:
        self.existing = dict(existing or {})
        self.nodes: list[tuple[str, str, dict[str, Any]]] = []
        self.edges: list[tuple[str, str, str, dict[str, Any] | None]] = []
        self.queries: list[tuple[str, dict[str, Any]]] = []
        self.indexed: list[str] = []

    @contextlib.asynccontextmanager
    async def write_transaction(self, *labels: str) -> AsyncIterator[_Store]:
        self.indexed.extend(labels)
        yield self

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:
        self.queries.append((cypher, params))
        if "branches:upsert" in cypher:
            for row in params.get("rows") or []:
                props = dict(row["props"])
                props["observed"] = row["observed"]
                if row["tip_sha"]:
                    props["tip_sha"] = row["tip_sha"]
                await self.upsert_node("Branch", row["fqn"], props)
            return [{"upserted": len(params.get("rows") or [])}]
        if "branches:write-parents" in cypher:
            for row in params.get("rows") or []:
                self.edges.append((row["child"], row["parent"], "BRANCHED_FROM", None))
            return [{"written": len(params.get("rows") or [])}]
        if "branches:record-merges" in cypher:
            for row in params.get("rows") or []:
                self.edges.append((row["source"], row["target"], "MERGED_INTO", row["props"]))
            return [{"written": len(params.get("rows") or [])}]
        if "branches:existing-fqns" in cypher or "fqns" in params:
            return [
                {"fqn": f, "incarnation": inc}
                for f, inc in self.existing.items()
                if f in set(params.get("fqns") or [])
            ]
        if "branches:defaults" in cypher:
            return [{"repo_id": REPO, "name": "main", "tip_sha": "deadbeef"}]
        return []

    async def upsert_node(
        self, label: str, fqn: str, properties: dict[str, Any],
    ) -> dict[str, Any] | None:
        self.nodes.append((label, fqn, properties))
        # A created branch becomes visible to the probe that follows.
        self.existing[fqn] = properties.get("incarnation", "1")
        return properties

    async def create_edge(
        self,
        source_fqn: str,
        target_fqn: str,
        rel_type: str,
        properties: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        self.edges.append((source_fqn, target_fqn, rel_type, properties))
        return properties


@pytest.mark.asyncio
class TestAnUnseenBranchIsCreatedRatherThanIgnored:
    async def test_the_entry_anchors_to_the_named_branch(self) -> None:
        store = _Store()

        result = await anchor_entry(
            store,
            project_id=PID,
            entry_fqn=ENTRY,
            anchors=[BranchAnchor(repo_id=REPO, branch="hypothesis/fast-path")],
            create_missing=True,
        )

        assert result.written == 1
        assert result.missing_branches == []
        # The parent edge is written too; this is about where the ENTRY landed.
        anchored = [
            target for src, target, rel, _p in store.edges
            if rel == "ANCHORED_IN" and src == ENTRY
        ]
        assert anchored == [branch_fqn(PID, REPO, "hypothesis/fast-path")]

    async def test_the_created_branch_is_marked_unobserved(self) -> None:
        """Or the next authoritative sweep marks it deleted, the branch comes
        back as a new incarnation when it is finally pushed, and the entry is
        invisible for good."""
        store = _Store()

        await anchor_entry(
            store,
            project_id=PID,
            entry_fqn=ENTRY,
            anchors=[BranchAnchor(repo_id=REPO, branch="hypothesis/x")],
            create_missing=True,
        )

        written = [props for _label, _fqn, props in store.nodes]
        assert written, "the branch must be created"
        assert written[0]["observed"] == "false"

    async def test_its_parent_is_the_repository_default_and_says_it_is_a_guess(
        self,
    ) -> None:
        """Without a parent the branch is stranded: its reader would see nothing
        the default branch knows. The default is the honest guess available, and
        `parent_inferred` is what stops it being read as a fact — a workspace
        task, which really does know, writes the same edge with the flag off."""
        store = _Store()

        await anchor_entry(
            store,
            project_id=PID,
            entry_fqn=ENTRY,
            anchors=[BranchAnchor(repo_id=REPO, branch="hypothesis/x")],
            create_missing=True,
        )

        written = [props for _label, _fqn, props in store.nodes][0]
        assert written["parent_inferred"] == "true"
        parents = [
            (src, target) for src, target, rel, _p in store.edges
            if rel == "BRANCHED_FROM"
        ]
        assert parents == [(
            branch_fqn(PID, REPO, "hypothesis/x"),
            branch_fqn(PID, REPO, "main"),
        )]

    async def test_a_repository_with_no_default_creates_nothing(self) -> None:
        """A project whose branches have never been swept has no default to hang
        the new branch from. Creating a parentless one would strand the entry
        where nothing reaches it — worse than the existing fallback, which at
        least leaves the migration pass able to bind it later."""
        store = _Store()
        store.existing.clear()

        async def _no_defaults(cypher: str, **params: Any) -> list[dict[str, Any]]:
            store.queries.append((cypher, params))
            if "branches:defaults" in cypher:
                return []
            return []

        store.query = _no_defaults  # type: ignore[method-assign]

        result = await anchor_entry(
            store,
            project_id=PID,
            entry_fqn=ENTRY,
            anchors=[BranchAnchor(repo_id=OTHER_REPO, branch="hypothesis/x")],
            create_missing=True,
        )

        assert result.written == 0
        assert result.missing_branches == [f"{OTHER_REPO}/hypothesis/x"]
        assert store.nodes == []


@pytest.mark.asyncio
class TestTheOldBehaviourIsUnchangedWhereItShouldBe:
    async def test_without_the_flag_a_missing_branch_is_still_reported(
        self,
    ) -> None:
        """The migration pass binds pre-existing entries to defaults that already
        exist. It must never invent a branch — a name it cannot find is a fact
        about the graph, and inventing one would manufacture the very branch
        dimension it is migrating INTO."""
        store = _Store()

        result = await anchor_entry(
            store,
            project_id=PID,
            entry_fqn=ENTRY,
            anchors=[BranchAnchor(repo_id=REPO, branch="does/not/exist")],
        )

        assert result.written == 0
        assert result.missing_branches == [f"{REPO}/does/not/exist"]
        assert store.nodes == []

    async def test_an_existing_branch_is_never_recreated(self) -> None:
        """Re-creating it would reset properties the sweep owns — the tip, the
        status, and `observed` itself, which would re-arm the very defect this
        flag exists to prevent."""
        fqn = branch_fqn(PID, REPO, "feat/real")
        store = _Store({fqn: "2"})

        result = await anchor_entry(
            store,
            project_id=PID,
            entry_fqn=ENTRY,
            anchors=[BranchAnchor(repo_id=REPO, branch="feat/real")],
            create_missing=True,
        )

        assert result.written == 1
        assert store.nodes == []
        assert store.edges[0][3] is not None
        assert store.edges[0][3]["incarnation"] == "2"


class _StoreWhereWritesVanish(_Store):
    """A store whose node writes do not land — a graph that refuses, silently.

    Neither `upsert_branch` nor `set_branch_parent` reports back, so the writer
    cannot tell this apart from success by looking at its own calls. That is
    exactly why the presence of the branch has to be RE-READ (AF-125): the code
    used to stamp `present[fqn] = "1"` on the strength of having called, and an
    entry then counted an anchor to a branch that was never created.
    """

    async def upsert_node(
        self, label: str, fqn: str, properties: dict[str, Any],
    ) -> dict[str, Any] | None:
        self.nodes.append((label, fqn, properties))
        return None


@pytest.mark.asyncio
class TestAnInventedBranchIsVerifiedNotAssumed:
    async def test_a_branch_that_did_not_land_is_reported_missing(self) -> None:
        store = _StoreWhereWritesVanish()

        result = await anchor_entry(
            store,
            project_id=PID,
            entry_fqn=ENTRY,
            anchors=[BranchAnchor(repo_id=REPO, branch="hypothesis/x")],
            create_missing=True,
        )

        assert result.written == 0
        assert result.missing_branches == [f"{REPO}/hypothesis/x"]
        assert [
            target for src, target, rel, _p in store.edges
            if rel == "ANCHORED_IN" and src == ENTRY
        ] == [], "no anchor may be written to a branch that is not in the graph"

    async def test_the_incarnation_comes_from_the_graph(self) -> None:
        """The control: a branch that DOES land is anchored with the graph's own
        incarnation, not the literal '1' the old code assumed."""
        store = _Store()

        result = await anchor_entry(
            store,
            project_id=PID,
            entry_fqn=ENTRY,
            anchors=[BranchAnchor(repo_id=REPO, branch="hypothesis/x")],
            create_missing=True,
        )

        assert result.written == 1
        props = next(
            p for src, _t, rel, p in store.edges
            if rel == "ANCHORED_IN" and src == ENTRY
        )
        assert (props or {})["incarnation"] == store.existing[
            branch_fqn(PID, REPO, "hypothesis/x")
        ]
