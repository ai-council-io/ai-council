"""Does a copy of an entry still stand the way the original stood? (AF-28)

The unit gates check the seam hop by hop against a registry. This one asks the
database, which is the only party that knows what actually ended up on a node:

1. drive the REAL domain mutations — create, disable, soft-delete, retire,
   archive, stamp provisional, anchor to a branch;
2. read ``keys(node)`` back out of Neo4j and require a verdict for every one of
   them, so a property the static scan cannot see still forces a decision;
3. export → import into a SECOND project, and compare the target node's carried
   properties against the source's.

Step 3 is the acceptance the audit asked for. Before this block it failed in five
different ways at once: the provisional stamp vanished (promoting a machine draft
to verified truth), the deletion and retirement stamps vanished (collapsing three
reasons for inactivity into one flag), the archive stamps vanished, the
procedure's trigger vanished, and every branch collapsed onto the target's
default.

Every case has a control case that must come out differently, because a probe
where nothing can disagree proves nothing.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Generator
from dataclasses import replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
from ai_council_shared.default_conventions import (
    load_default_conventions,
    load_retired_conventions,
)
from ai_council_shared.export import (
    CONVENTION_FIELDS,
    KNOWLEDGE_FIELDS,
    NODE_FIELDS,
    Kind,
    Verdict,
    carried_properties,
    declared_properties,
)
from ai_council_shared.export.fields import state_properties
from graph_service.domain import conventions as conventions_domain
from graph_service.domain.anchors import IncomingAnchor
from graph_service.domain.branches import upsert_branch
from graph_service.domain.conventions import (
    _convention_fqn,
    create_convention,
    delete_convention,
    import_convention,
    retire_superseded_conventions,
    seed_default_conventions,
)
from graph_service.domain.held import EntryLayer
from graph_service.domain.knowledge.archive import archive_knowledge
from graph_service.domain.knowledge.entries import Citation, create_knowledge
from graph_service.domain.knowledge.imports import import_knowledge
from graph_service.domain.provisional import PROVISIONAL_UNTIL
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

SRC = "src-project"
TGT = "tgt-project"


@pytest.fixture()
def event_loop() -> Generator[asyncio.AbstractEventLoop, None, None]:
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


@pytest.fixture()
def graph_repo(
    neo4j_container: Neo4jContainer, event_loop: asyncio.AbstractEventLoop,
) -> Generator[Neo4jRepository, None, None]:
    uri = neo4j_container.get_connection_url()
    driver = AsyncGraphDatabase.driver(uri, auth=("neo4j", "password"))
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        yield repo
    event_loop.run_until_complete(repo.close())


@pytest.fixture(autouse=True)
def _clean_neo4j(
    graph_repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
) -> Generator[None, None, None]:
    yield
    event_loop.run_until_complete(graph_repo.query("MATCH (n) DETACH DELETE n"))


# ---------------------------------------------------------------------------
# Helpers that read the database, never a fixture's idea of it
# ---------------------------------------------------------------------------


async def _node_props(
    repo: Neo4jRepository, label: str, fqn: str,
) -> dict[str, Any]:
    rows = await repo.query(
        f"MATCH (n:{label} {{fqn: $fqn}}) RETURN properties(n) AS props",
        fqn=fqn,
    )
    assert rows, f"no {label} at {fqn}"
    return dict(rows[0]["props"])


async def _observed_keys(repo: Neo4jRepository, label: str) -> set[str]:
    rows = await repo.query(
        f"MATCH (n:{label}) UNWIND keys(n) AS k RETURN collect(DISTINCT k) AS keys",
    )
    return set(rows[0]["keys"]) if rows else set()


async def _make_branch(
    repo: Neo4jRepository, project_id: str, name: str, *, is_default: bool = False,
) -> None:
    """Through the domain's own writer, not hand-rolled Cypher.

    Hand-rolling it here is how this fixture first lied: a ``MERGE (b:Branch …)``
    produced a node without the ``:Entity`` label every edge write matches on, so
    no anchor could attach and the test blamed the code. The domain writer is the
    only thing that knows the full shape of a branch node.
    """
    await upsert_branch(
        repo, project_id=project_id, repo_id="repo-1", name=name,
        is_default=is_default,
    )


async def _stamp_provisional(
    repo: Neo4jRepository, fqn: str, until: str,
) -> None:
    await repo.query(
        f"MATCH (k:KnowledgeEntry {{fqn: $fqn}}) SET k.{PROVISIONAL_UNTIL} = $until",
        fqn=fqn, until=until,
    )


# ---------------------------------------------------------------------------
# Step 2 — the database decides what needs a verdict
# ---------------------------------------------------------------------------


@pytest.mark.integration
class TestEveryObservedPropertyIsDeclared:
    def test_the_real_mutations_write_nothing_undeclared(
        self, graph_repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """Neo4j is asked what landed; the registry has to know all of it.

        Stronger than the static scan in the unit gate: this sees whatever the
        code actually wrote, including through helpers and interpolations no
        source-reading pass can follow.
        """
        async def scenario() -> None:
            await _make_branch(graph_repo, SRC, "stable", is_default=True)
            await seed_default_conventions(graph_repo, SRC)
            await retire_superseded_conventions(graph_repo, SRC)
            conv = await create_convention(
                graph_repo, SRC, "hand written", "d",
                severity="must", category="architecture",
                scope="project", author_ids=["u1"],
            )
            await delete_convention(
                graph_repo, project_id=SRC, fqn=conv["fqn"], caller_user_id="u1",
            )
            entry = await create_knowledge(
                graph_repo, SRC, "note",
                title="t", content="c", author_ids=["u1"],
                provenance_source="mr", citation=Citation(["a.py"]), work_ref="mr/1",
                applies_when="when editing a.py",
            )
            await _stamp_provisional(
                graph_repo, entry["fqn"], "2026-12-01T00:00:00+00:00",
            )
            archived = await create_knowledge(
                graph_repo, SRC, "note",
                title="old", content="c", author_ids=["u1"],
            )
            await archive_knowledge(
                graph_repo, SRC, archived["fqn"], caller_user_id="u1",
                reason="superseded",
            )

            for label in ("Convention", "KnowledgeEntry"):
                observed = await _observed_keys(graph_repo, label)
                undeclared = sorted(observed - declared_properties(NODE_FIELDS[label]))
                assert not undeclared, (
                    f"{label}: Neo4j holds properties with no export verdict: "
                    f"{undeclared}"
                )

        event_loop.run_until_complete(scenario())

    def test_the_probe_actually_produced_the_interesting_properties(
        self, graph_repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """Control case: a scenario that wrote nothing would pass the test above.

        Named properties, because a count is the kind of expectation that gets
        bumped instead of investigated.
        """
        async def scenario() -> None:
            await _make_branch(graph_repo, SRC, "stable", is_default=True)
            conv = await create_convention(
                graph_repo, SRC, "hand written", "d",
                severity="must", category="architecture",
                scope="project", author_ids=["u1"],
            )
            await delete_convention(
                graph_repo, project_id=SRC, fqn=conv["fqn"], caller_user_id="u1",
            )
            entry = await create_knowledge(
                graph_repo, SRC, "note",
                title="t", content="c", author_ids=["u1"],
                provenance_source="mr", citation=Citation(["a.py"]), work_ref="mr/1",
            )
            await _stamp_provisional(
                graph_repo, entry["fqn"], "2026-12-01T00:00:00+00:00",
            )
            assert {"deleted_at", "deleted_by"} <= await _observed_keys(
                graph_repo, "Convention",
            )
            assert {
                "provisional_until", "provenance_source", "provenance_work_ref",
            } <= await _observed_keys(graph_repo, "KnowledgeEntry")

        event_loop.run_until_complete(scenario())


# ---------------------------------------------------------------------------
# Step 3 — the round trip, compared against the source node
# ---------------------------------------------------------------------------


def _carried_state_from(props: dict[str, Any], label: str) -> dict[str, str]:
    """The state map an importer would build out of a source node's properties.

    Registry-driven so it cannot quietly omit the property under test — which is
    exactly the mistake being guarded against.
    """
    return {
        f.prop: str(props[f.prop])
        for f in state_properties(NODE_FIELDS[label])
        if props.get(f.prop)
    }


@pytest.mark.integration
class TestStateSurvivesTheRoundTrip:
    @pytest.mark.parametrize("basis", [None, "", "cited", "session_window"])
    def test_import_carries_only_the_source_provenance_basis(
        self, graph_repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop, basis: str | None,
    ) -> None:
        async def scenario() -> None:
            target_fqn = f"{TGT}::knowledge/note/provenance-copy"
            files = json.dumps(["a.py"])
            carried_state = {"provenance_files": files}
            if basis is not None:
                carried_state["provenance_basis"] = basis
            await import_knowledge(
                graph_repo, project_id=TGT, target_fqn=target_fqn,
                source_fqn=f"{SRC}::knowledge/note/provenance-original",
                entry_type="note", title="provenance", content="c", fmt="markdown",
                tags=[], affected_patterns=[], author_ids=[], carried_state=carried_state,
            )
            target = await _node_props(graph_repo, "KnowledgeEntry", target_fqn)
            assert target.get("provenance_basis") == (basis or None)
            assert target["provenance_files"] == files

        event_loop.run_until_complete(scenario())

    def test_reimport_clears_a_stale_provenance_basis_once(
        self, graph_repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        target_fqn = f"{TGT}::knowledge/note/provenance-copy"
        files = json.dumps(["a.py"])

        async def copy(carried_state: dict[str, str]) -> dict[str, Any]:
            return await import_knowledge(
                graph_repo, project_id=TGT, target_fqn=target_fqn,
                source_fqn=f"{SRC}::knowledge/note/provenance-original",
                entry_type="note", title="provenance", content="c", fmt="markdown",
                tags=[], affected_patterns=[], author_ids=[], carried_state=carried_state,
            )

        async def scenario() -> None:
            await copy({"provenance_files": files, "provenance_basis": "cited"})
            poisoned = await _node_props(graph_repo, "KnowledgeEntry", target_fqn)
            assert poisoned["provenance_basis"] == "cited"

            source_state = {"provenance_files": files}
            repaired = await copy(source_state)
            assert repaired["was_unchanged"] is False
            target = await _node_props(graph_repo, "KnowledgeEntry", target_fqn)
            assert "provenance_basis" not in target
            assert target["provenance_files"] == files
            assert target["created_at"] == poisoned["created_at"]
            assert (await copy(source_state))["was_unchanged"] is True

        event_loop.run_until_complete(scenario())

    def test_a_deleted_convention_arrives_deleted_not_merely_disabled(
        self, graph_repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """The defect AF-28 named. ``enabled=false`` alone loses WHY."""
        async def scenario() -> None:
            conv = await create_convention(
                graph_repo, SRC, "thin gateway", "d",
                severity="must", category="architecture",
                scope="project", author_ids=["u1"],
            )
            await delete_convention(
                graph_repo, project_id=SRC, fqn=conv["fqn"], caller_user_id="u1",
            )
            source = await _node_props(graph_repo, "Convention", conv["fqn"])

            target_fqn = f"{TGT}::convention/thin-gateway"
            await import_convention(
                graph_repo, project_id=TGT, target_fqn=target_fqn,
                source_fqn=conv["fqn"], name="thin gateway", description="d",
                severity="must", category="architecture",
                binding_conditions=None, scope="project", author_ids=["u1"],
                carried_state=_carried_state_from(source, "Convention"),
            )
            target = await _node_props(graph_repo, "Convention", target_fqn)
            assert target["enabled"] == "false"
            assert target["deleted_at"] == source["deleted_at"]
            assert target["deleted_by"] == source["deleted_by"]

        event_loop.run_until_complete(scenario())

    def test_a_retired_convention_is_distinguishable_from_a_deleted_one(
        self, graph_repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """Control case: the second reason for being inactive must not be lost
        either, and must not read as the first."""
        async def scenario() -> None:
            # Retirement only fires on a rule that EXISTS and is enabled, so the
            # superseded one has to be created first — seeding the current default
            # set alone retires nothing and the probe would be vacuous.
            retired_names = load_retired_conventions()
            assert retired_names, "the default set names nothing as superseded"
            await create_convention(
                graph_repo, SRC, retired_names[0].name, "an older rule",
                severity="must", category="architecture", scope="project",
            )
            await seed_default_conventions(graph_repo, SRC)
            await retire_superseded_conventions(graph_repo, SRC)
            rows = await graph_repo.query(
                "MATCH (c:Convention {project_id: $pid}) WHERE c.retired_by IS NOT NULL "
                "RETURN c.fqn AS fqn, properties(c) AS props LIMIT 1",
                pid=SRC,
            )
            assert rows, "nothing was retired — the probe proves nothing"
            source = dict(rows[0]["props"])
            target_fqn = f"{TGT}::convention/retired-copy"
            await import_convention(
                graph_repo, project_id=TGT, target_fqn=target_fqn,
                source_fqn=rows[0]["fqn"], name=source["name"],
                description=source["description"], severity=source["severity"],
                category=source["category"], binding_conditions=None,
                scope=source["scope"], author_ids=[],
                carried_state=_carried_state_from(source, "Convention"),
            )
            target = await _node_props(graph_repo, "Convention", target_fqn)
            assert target["retired_by"] == source["retired_by"]
            assert target.get("deleted_by", "") == ""

        event_loop.run_until_complete(scenario())

    def test_a_provisional_entry_does_not_become_trusted(
        self, graph_repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """The most expensive case: delivery filters ``provisional_until IS NULL``,
        so an entry that loses the stamp is silently promoted to verified truth."""
        async def scenario() -> None:
            await _make_branch(graph_repo, SRC, "stable", is_default=True)
            await _make_branch(graph_repo, TGT, "stable", is_default=True)
            entry = await create_knowledge(
                graph_repo, SRC, "note", "machine draft", "c",
                author_ids=["u1"], layer=EntryLayer(provisional=True),
            )
            source = await _node_props(graph_repo, "KnowledgeEntry", entry["fqn"])

            target_fqn = f"{TGT}::knowledge/note/copied"
            await import_knowledge(
                graph_repo, project_id=TGT, target_fqn=target_fqn,
                source_fqn=entry["fqn"], entry_type="note",
                title="machine draft", content="c", fmt="markdown",
                tags=[], affected_patterns=[], author_ids=["u1"],
                carried_state=_carried_state_from(source, "KnowledgeEntry"),
            )
            target = await _node_props(graph_repo, "KnowledgeEntry", target_fqn)
            assert target["provisional_until"] == source["provisional_until"]

        event_loop.run_until_complete(scenario())

    def test_a_trusted_entry_does_not_gain_a_provisional_stamp(
        self, graph_repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """Control case for the one above, and the direction that would hide real
        knowledge rather than over-trust it."""
        async def scenario() -> None:
            await _make_branch(graph_repo, SRC, "stable", is_default=True)
            await _make_branch(graph_repo, TGT, "stable", is_default=True)
            entry = await create_knowledge(
                graph_repo, SRC, "note",
                title="trusted", content="c", author_ids=["u1"],
            )
            source = await _node_props(graph_repo, "KnowledgeEntry", entry["fqn"])
            target_fqn = f"{TGT}::knowledge/note/trusted-copy"
            await import_knowledge(
                graph_repo, project_id=TGT, target_fqn=target_fqn,
                source_fqn=entry["fqn"], entry_type="note",
                title="trusted", content="c", fmt="markdown",
                tags=[], affected_patterns=[], author_ids=["u1"],
                carried_state=_carried_state_from(source, "KnowledgeEntry"),
            )
            target = await _node_props(graph_repo, "KnowledgeEntry", target_fqn)
            assert "provisional_until" not in target

        event_loop.run_until_complete(scenario())

    def test_archive_stamps_and_the_procedure_trigger_survive(
        self, graph_repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        async def scenario() -> None:
            await _make_branch(graph_repo, SRC, "stable", is_default=True)
            await _make_branch(graph_repo, TGT, "stable", is_default=True)
            entry = await create_knowledge(
                graph_repo, SRC, "note",
                title="procedure", content="c", author_ids=["u1"],
                applies_when="when editing a.py",
                provenance_source="mr", citation=Citation(["a.py"]), work_ref="mr/1",
            )
            await archive_knowledge(
                graph_repo, SRC, entry["fqn"], caller_user_id="u1",
                reason="superseded",
            )
            source = await _node_props(graph_repo, "KnowledgeEntry", entry["fqn"])

            target_fqn = f"{TGT}::knowledge/note/procedure-copy"
            await import_knowledge(
                graph_repo, project_id=TGT, target_fqn=target_fqn,
                source_fqn=entry["fqn"], entry_type="note",
                title="procedure", content="c", fmt="markdown",
                tags=[], affected_patterns=[], author_ids=["u1"],
                carried_state=_carried_state_from(source, "KnowledgeEntry"),
            )
            target = await _node_props(graph_repo, "KnowledgeEntry", target_fqn)
            assert target["archived_at"] == source["archived_at"]
            assert target["archive_reason"] == "superseded"
            assert target["applies_when"] == "when editing a.py"
            assert target["provenance_work_ref"] == "mr/1"
            assert json.loads(target["provenance_files"]) == ["a.py"]

        event_loop.run_until_complete(scenario())

    def test_every_carried_state_property_of_a_fully_stamped_entry_survives(
        self, graph_repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """The sweep: whatever the registry says travels, compared value by value
        against the SOURCE node rather than against a literal in this file."""
        async def scenario() -> None:
            await _make_branch(graph_repo, SRC, "stable", is_default=True)
            await _make_branch(graph_repo, TGT, "stable", is_default=True)
            entry = await create_knowledge(
                graph_repo, SRC, "note",
                title="everything", content="c", author_ids=["u1"],
                applies_when="always",
                provenance_source="seed", citation=Citation(["a.py"]), work_ref="mr/2",
            )
            await _stamp_provisional(
                graph_repo, entry["fqn"], "2026-12-01T00:00:00+00:00",
            )
            await graph_repo.query(
                "MATCH (k:KnowledgeEntry {fqn: $fqn}) "
                "SET k.promoted_at = $now, k.promoted_from_hash = 'abc123'",
                fqn=entry["fqn"], now=datetime.now(UTC).isoformat(),
            )
            source = await _node_props(graph_repo, "KnowledgeEntry", entry["fqn"])
            state = _carried_state_from(source, "KnowledgeEntry")
            assert state, "the scenario stamped nothing — the sweep would be vacuous"

            target_fqn = f"{TGT}::knowledge/note/everything-copy"
            await import_knowledge(
                graph_repo, project_id=TGT, target_fqn=target_fqn,
                source_fqn=entry["fqn"], entry_type="note",
                title="everything", content="c", fmt="markdown",
                tags=[], affected_patterns=[], author_ids=["u1"],
                carried_state=state,
            )
            target = await _node_props(graph_repo, "KnowledgeEntry", target_fqn)
            for prop, value in state.items():
                assert target.get(prop) == value, (
                    f"{prop!r} did not survive the round trip: "
                    f"{target.get(prop)!r} != {value!r}"
                )

        event_loop.run_until_complete(scenario())

    def test_the_body_hash_is_recomputed_not_carried(
        self, graph_repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """The other direction: a RECOMPUTED property must NOT be replayed.

        Same body means the same hash, so the values agree — but the target has to
        arrive at it itself, or a stale hash outlives an edited body.
        """
        async def scenario() -> None:
            await _make_branch(graph_repo, SRC, "stable", is_default=True)
            await _make_branch(graph_repo, TGT, "stable", is_default=True)
            entry = await create_knowledge(
                graph_repo, SRC, "note",
                title="hashed", content="c", author_ids=["u1"],
            )
            source = await _node_props(graph_repo, "KnowledgeEntry", entry["fqn"])
            recomputed = [
                f.prop for f in NODE_FIELDS["KnowledgeEntry"]
                if f.verdict is Verdict.RECOMPUTED
            ]
            state = _carried_state_from(source, "KnowledgeEntry")
            assert not set(recomputed) & set(state), (
                "a recomputed property leaked into the state map"
            )

            target_fqn = f"{TGT}::knowledge/note/hashed-copy"
            await import_knowledge(
                graph_repo, project_id=TGT, target_fqn=target_fqn,
                source_fqn=entry["fqn"], entry_type="note",
                title="hashed", content="c", fmt="markdown",
                tags=[], affected_patterns=[], author_ids=["u1"],
                carried_state=state,
            )
            target = await _node_props(graph_repo, "KnowledgeEntry", target_fqn)
            assert target["content_hash"] == source["content_hash"]
            assert target["project_id"] == TGT

        event_loop.run_until_complete(scenario())


# ---------------------------------------------------------------------------
# Branch anchors
# ---------------------------------------------------------------------------


async def _anchor_names(repo: Neo4jRepository, entry_fqn: str) -> list[str]:
    rows = await repo.query(
        "MATCH (k:KnowledgeEntry {fqn: $fqn})-[:ANCHORED_IN]->(b:Branch) "
        "RETURN b.name AS name ORDER BY b.name",
        fqn=entry_fqn,
    )
    return [r["name"] for r in rows]


@pytest.mark.integration
class TestBranchAnchorsSurvive:
    def test_an_entry_lands_on_the_branch_it_came_from(
        self, graph_repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """Before this, every branch collapsed onto the target's default."""
        async def scenario() -> None:
            await _make_branch(graph_repo, TGT, "stable", is_default=True)
            await _make_branch(graph_repo, TGT, "feat/x")
            target_fqn = f"{TGT}::knowledge/note/on-feature"
            await import_knowledge(
                graph_repo, project_id=TGT, target_fqn=target_fqn,
                source_fqn=f"{SRC}::knowledge/note/on-feature", entry_type="note",
                title="t", content="c", fmt="markdown",
                tags=[], affected_patterns=[], author_ids=[],
                branches=[IncomingAnchor(name="feat/x", commit_sha="abc")],
            )
            assert await _anchor_names(graph_repo, target_fqn) == ["feat/x"]

        event_loop.run_until_complete(scenario())

    def test_a_bundle_naming_no_branch_falls_back_to_the_default(
        self, graph_repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """Control case, and the behaviour every format-1.0 bundle relies on."""
        async def scenario() -> None:
            await _make_branch(graph_repo, TGT, "stable", is_default=True)
            await _make_branch(graph_repo, TGT, "feat/x")
            target_fqn = f"{TGT}::knowledge/note/no-branch"
            await import_knowledge(
                graph_repo, project_id=TGT, target_fqn=target_fqn,
                source_fqn=f"{SRC}::knowledge/note/no-branch", entry_type="note",
                title="t", content="c", fmt="markdown",
                tags=[], affected_patterns=[], author_ids=[],
            )
            assert await _anchor_names(graph_repo, target_fqn) == ["stable"]

        event_loop.run_until_complete(scenario())

    def test_a_branch_the_target_lacks_is_not_created(
        self, graph_repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """Branch existence is the sweep's truth. The entry still lands, on the
        default — refusing to invent a branch must not leave it anchored nowhere.
        """
        async def scenario() -> None:
            await _make_branch(graph_repo, TGT, "stable", is_default=True)
            target_fqn = f"{TGT}::knowledge/note/unknown-branch"
            await import_knowledge(
                graph_repo, project_id=TGT, target_fqn=target_fqn,
                source_fqn=f"{SRC}::knowledge/note/unknown-branch",
                entry_type="note", title="t", content="c", fmt="markdown",
                tags=[], affected_patterns=[], author_ids=[],
                branches=[IncomingAnchor(name="feat/never-pushed")],
            )
            assert await _anchor_names(graph_repo, target_fqn) == ["stable"]
            rows = await graph_repo.query(
                "MATCH (b:Branch {project_id: $pid}) RETURN b.name AS name",
                pid=TGT,
            )
            assert [r["name"] for r in rows] == ["stable"]

        event_loop.run_until_complete(scenario())

    def test_the_bundles_incarnation_is_replayed(
        self, graph_repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """A name reused after deletion is a different line of work (D7).

        The target branch is on incarnation 2; an anchor restored from a bundle
        written against incarnation 1 must stay on 1, which is what keeps the
        predecessor's knowledge from surfacing on the new work.
        """
        async def scenario() -> None:
            await _make_branch(graph_repo, TGT, "stable", is_default=True)
            await _make_branch(graph_repo, TGT, "feat/recycled")
            await graph_repo.query(
                "MATCH (b:Branch {fqn: $fqn}) SET b.incarnation = '2'",
                fqn=f"{TGT}::branch/repo-1/feat/recycled",
            )
            target_fqn = f"{TGT}::knowledge/note/old-incarnation"
            await import_knowledge(
                graph_repo, project_id=TGT, target_fqn=target_fqn,
                source_fqn=f"{SRC}::knowledge/note/old-incarnation",
                entry_type="note", title="t", content="c", fmt="markdown",
                tags=[], affected_patterns=[], author_ids=[],
                branches=[IncomingAnchor(name="feat/recycled", incarnation="1")],
            )
            rows = await graph_repo.query(
                "MATCH (k:KnowledgeEntry {fqn: $fqn})-[a:ANCHORED_IN]->(b:Branch) "
                "RETURN a.incarnation AS anchor, b.incarnation AS branch",
                fqn=target_fqn,
            )
            assert rows[0]["anchor"] == "1"
            assert rows[0]["branch"] == "2"

        event_loop.run_until_complete(scenario())

    def test_a_foreign_task_stand_is_cleared_on_a_cross_project_copy(
        self, graph_repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        async def scenario() -> None:
            await _make_branch(graph_repo, TGT, "stable", is_default=True)
            await _make_branch(graph_repo, TGT, "feat/x")
            target_fqn = f"{TGT}::knowledge/note/foreign-stand"
            await import_knowledge(
                graph_repo, project_id=TGT, target_fqn=target_fqn,
                source_fqn=f"{SRC}::knowledge/note/foreign-stand",
                entry_type="note", title="t", content="c", fmt="markdown",
                tags=[], affected_patterns=[], author_ids=[],
                branches=[IncomingAnchor(name="feat/x", task_id="task-src")],
            )
            rows = await graph_repo.query(
                "MATCH (k:KnowledgeEntry {fqn: $fqn})-[a:ANCHORED_IN]->() "
                "RETURN a.task_id AS task_id",
                fqn=target_fqn,
            )
            assert rows[0]["task_id"] == ""

        event_loop.run_until_complete(scenario())


# ---------------------------------------------------------------------------
# The registry itself, checked against the shape the domain produces
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_the_carried_property_set_is_not_empty_for_either_label() -> None:
    """Cheap guard on a mistake that would make everything above vacuous."""
    for label, fields in (
        ("Convention", CONVENTION_FIELDS), ("KnowledgeEntry", KNOWLEDGE_FIELDS),
    ):
        props = carried_properties(fields)
        assert props, f"{label}: nothing declared carried"
        assert any(f.kind is Kind.TIMESTAMP for f in props), (
            f"{label}: no timestamp carried, which cannot be right"
        )


@pytest.mark.integration
class TestARestoredDefaultIsStillRefreshable:
    """The arm that justifies the `CARRIED` verdict on the two seed stamps (AF-121).

    The registry's reason for carrying them is a CHAIN, and until this class the
    chain was argued rather than run: *without the stamps a restored default
    arrives looking hand-authored, so the seed loop reports it `user_edited`
    forever and policy text stops being refreshable from YAML.*

    Two arms of the seed mechanism itself — an untouched copy refreshes, an
    operator-reworded one does not — already run against a real Neo4j in
    `test_seed_idempotency.py`. Neither of them crosses export/import, so neither
    can say anything about the verdict. This one does, and it carries its own
    control: the same scenario with `seeded_content_hash` withheld — exactly what
    a verdict other than `CARRIED` would produce at this hop.

    Without that control the first arm proves nothing: a freshly imported default
    would refresh for several reasons, and only the pair separates "the stamp did
    it" from "it would have happened anyway".
    """

    @staticmethod
    async def _restore_then_reword(
        graph_repo: Neo4jRepository,
        monkeypatch: pytest.MonkeyPatch,
        *,
        carry_seeded_hash: bool,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Seed SRC, restore its first default into TGT, then move the YAML on.

        Returns `(seed_result, target_node_props)` for TGT. The target FQN is the
        default's OWN name-derived FQN, because that is the node a restore lands
        on and the only one the seed loop will ever look at.
        """
        defaults = load_default_conventions()
        target = defaults[0]
        await seed_default_conventions(graph_repo, SRC)

        src_fqn = _convention_fqn(SRC, target.name)
        source = await _node_props(graph_repo, "Convention", src_fqn)
        assert source.get("seeded_content_hash"), (
            "the source default carries no seed stamp — the probe would compare "
            "two absences and pass for the wrong reason"
        )

        carried = _carried_state_from(source, "Convention")
        if not carry_seeded_hash:
            carried.pop("seeded_content_hash", None)

        tgt_fqn = _convention_fqn(TGT, target.name)
        await import_convention(
            graph_repo, project_id=TGT, target_fqn=tgt_fqn, source_fqn=src_fqn,
            name=target.name, description=target.description,
            severity=target.severity, category=target.category,
            binding_conditions=None, scope=target.scope, author_ids=[],
            carried_state=carried,
        )

        # The release that changes the wording. The YAML is packaged, so the
        # loader is pointed at a modified copy — the same stand-in the seed
        # tests use.
        reworded = list(defaults)
        reworded[0] = replace(target, description="The rule, said better.")
        monkeypatch.setattr(
            conventions_domain, "load_default_conventions", lambda: reworded,
        )
        result = await seed_default_conventions(graph_repo, TGT)
        return result, await _node_props(graph_repo, "Convention", tgt_fqn)

    def test_a_restored_default_still_picks_up_a_new_wording(
        self, graph_repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        async def scenario() -> None:
            defaults = load_default_conventions()
            tgt_fqn = _convention_fqn(TGT, defaults[0].name)

            result, node = await TestARestoredDefaultIsStillRefreshable._restore_then_reword(
                graph_repo, monkeypatch, carry_seeded_hash=True,
            )

            assert {"fqn": tgt_fqn, "name": defaults[0].name} in result["updated"], (
                "a restored default did not refresh from YAML — the stamps are "
                "carried but the seed loop did not act on them"
            )
            assert result["user_edited"] == 0
            assert node["description"] == "The rule, said better."
            # Both stamps move together, so the next pass sees a current copy.
            assert node["content_hash"] == node["seeded_content_hash"]

        event_loop.run_until_complete(scenario())

    def test_without_the_carried_stamp_it_is_user_edited_forever(
        self, graph_repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The control, and the whole evidence for the verdict.

        This is what the export produced before the stamps were declared, and
        what any verdict other than `CARRIED` produces today. The body is
        byte-identical to the arm above; only the stamp is withheld.
        """
        async def scenario() -> None:
            defaults = load_default_conventions()

            result, node = await TestARestoredDefaultIsStillRefreshable._restore_then_reword(
                graph_repo, monkeypatch, carry_seeded_hash=False,
            )

            assert result["updated"] == [], (
                "the seed refreshed a node it could not prove was its own"
            )
            assert result["user_edited"] == 1
            assert node["description"] == defaults[0].description, (
                "the old wording must survive: the seed has no evidence this "
                "copy is un-edited, so it must not touch it"
            )
            # And it is not a one-pass sulk — the state is permanent, which is
            # the "forever" the registry's reason claims.
            steady = await seed_default_conventions(graph_repo, TGT)
            assert steady["updated"] == []
            assert steady["user_edited"] == 1

        event_loop.run_until_complete(scenario())
