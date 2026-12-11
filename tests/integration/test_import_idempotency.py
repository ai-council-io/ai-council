"""Integration tests: import idempotency against a real Neo4j.

The unit tests (``test_import_node.py``) mock ``repo.query`` and so can
only pin the Python contract — they cannot exercise the import-decision
Cypher (the ``CASE`` on ``imported_source_fqn``).  These tests drive the
real ``_IMPORT_NODE_CYPHER`` against a throwaway Neo4j container to prove
the property the user actually cares about: **running the same bundle
twice does not create duplicates.**

The historical bug (pre-provenance) failed exactly here — run #2 saw its
own run #1 node occupying ``target_fqn`` and forked to the suffixed slot,
leaving a permanent duplicate.  ``test_reimport_*_is_idempotent`` would
have caught it.
"""
from __future__ import annotations

import asyncio
from collections.abc import Generator
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest
from ai_council_shared.content_hash import convention_content_hash
from graph_service.domain.conventions import (
    _compute_import_suffix,
    create_convention,
    import_convention,
)
from graph_service.domain.knowledge.entries import create_knowledge
from graph_service.domain.knowledge.imports import import_knowledge
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer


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


_CONV_ARGS = {
    "project_id": "tgt",
    "target_fqn": "tgt::convention/no-smart-gateway",
    "source_fqn": "src::convention/no-smart-gateway",
    "name": "no-smart-gateway",
    "description": "Gateway must be a thin proxy.",
    "severity": "must",
    "category": "architecture",
    "binding_conditions": None,
    # A rule with no binding conditions is a project rule: since ADR-148 the owner refuses an
    # entity rule without conditions (it would reach no one), and this fixture predates that.
    "scope": "project",
    "author_ids": [],
}

_KN_ARGS = {
    "project_id": "tgt",
    "target_fqn": "tgt::knowledge/decision/use-temporal",
    "source_fqn": "src::knowledge/decision/use-temporal",
    "entry_type": "decision",
    "title": "Use Temporal",
    "content": "We use Temporal for orchestration.",
    "fmt": "markdown",
    "tags": ["arch"],
    "affected_patterns": [],
    "author_ids": [],
}


async def _fqns(repo: Neo4jRepository, label: str) -> list[str]:
    rows = await repo.query(
        f"MATCH (n:{label} {{project_id: 'tgt'}}) RETURN n.fqn AS fqn ORDER BY n.fqn",
    )
    return [r["fqn"] for r in rows]


@pytest.mark.integration
class TestImportIdempotency:
    def test_reimport_convention_is_idempotent(
        self, graph_repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        async def scenario() -> None:
            r1 = await import_convention(graph_repo, **_CONV_ARGS)
            r2 = await import_convention(graph_repo, **_CONV_ARGS)
            r3 = await import_convention(graph_repo, **_CONV_ARGS)
            # Every run lands at the natural target FQN — none renamed.
            for r in (r1, r2, r3):
                assert r["final_fqn"] == _CONV_ARGS["target_fqn"]
                assert r["was_renamed"] is False
            # Exactly one node; no ``-imported-`` duplicate accreted.
            assert await _fqns(graph_repo, "Convention") == [_CONV_ARGS["target_fqn"]]

        event_loop.run_until_complete(scenario())

    def test_reimport_knowledge_is_idempotent(
        self, graph_repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        async def scenario() -> None:
            r1 = await import_knowledge(graph_repo, **_KN_ARGS)
            r2 = await import_knowledge(graph_repo, **_KN_ARGS)
            r3 = await import_knowledge(graph_repo, **_KN_ARGS)
            for r in (r1, r2, r3):
                assert r["final_fqn"] == _KN_ARGS["target_fqn"]
                assert r["was_renamed"] is False
            assert await _fqns(graph_repo, "KnowledgeEntry") == [
                _KN_ARGS["target_fqn"],
            ]

        event_loop.run_until_complete(scenario())

    def test_reimport_updates_content_in_place(
        self, graph_repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """Re-import with changed content updates the existing node
        (no duplicate) and preserves the original created_at."""
        async def scenario() -> None:
            await import_convention(graph_repo, **_CONV_ARGS)
            created = (await graph_repo.query(
                "MATCH (c:Convention {fqn: $fqn}) RETURN c.created_at AS ca",
                fqn=_CONV_ARGS["target_fqn"],
            ))[0]["ca"]

            await import_convention(
                graph_repo, **{**_CONV_ARGS, "description": "Updated rationale."},
            )
            rows = await graph_repo.query(
                "MATCH (c:Convention {fqn: $fqn}) "
                "RETURN c.description AS d, c.created_at AS ca",
                fqn=_CONV_ARGS["target_fqn"],
            )
            assert len(rows) == 1
            assert rows[0]["d"] == "Updated rationale."
            assert rows[0]["ca"] == created  # creation timestamp preserved
            assert await _fqns(graph_repo, "Convention") == [_CONV_ARGS["target_fqn"]]

        event_loop.run_until_complete(scenario())

    def test_collision_with_native_entry_lands_at_suffix_and_is_stable(
        self, graph_repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """An operator-created node already at target_fqn must not be
        clobbered: the import lands at the deterministic suffixed FQN,
        and re-import updates THAT node (no further growth)."""
        async def scenario() -> None:
            # Operator node — no provenance stamp.
            await graph_repo.query(
                "MERGE (c:Convention {fqn: $fqn}) SET c += $props",
                fqn=_CONV_ARGS["target_fqn"],
                props={
                    "project_id": "tgt",
                    "name": "operator-owned",
                    "enabled": "true",
                },
            )
            suffix = _compute_import_suffix(_CONV_ARGS["source_fqn"])
            suffixed = f"{_CONV_ARGS['target_fqn']}-imported-{suffix}"

            r1 = await import_convention(graph_repo, **_CONV_ARGS)
            assert r1["final_fqn"] == suffixed
            assert r1["was_renamed"] is True

            r2 = await import_convention(graph_repo, **_CONV_ARGS)
            assert r2["final_fqn"] == suffixed
            assert r2["was_renamed"] is True

            # Two nodes total: operator's + the single imported copy.
            assert await _fqns(graph_repo, "Convention") == sorted(
                [_CONV_ARGS["target_fqn"], suffixed],
            )

        event_loop.run_until_complete(scenario())


@pytest.mark.integration
class TestBodyHashIdentity:
    """The second identity key: the body hash.

    FQN alone answers "is the slot taken?".  Only the hash can answer "taken by
    the SAME entry, or by the same entry CHANGED?" — and for knowledge, whose
    FQN is a random UUID, it is the only key there is.  These drive the real
    Cypher; the unit tests can only pin which params it receives.
    """

    def test_reimport_of_unchanged_data_writes_nothing(
        self, graph_repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """A replay import must be a genuine no-op, not a rewrite with the same
        values: the caller keys the (project-sized) rebind pass and the Qdrant
        re-index off ``was_unchanged``.  Proven by ``updated_at`` standing still.
        """
        async def scenario() -> None:
            first = await import_convention(graph_repo, **_CONV_ARGS)
            assert first["was_unchanged"] is False

            stamp = (await graph_repo.query(
                "MATCH (c:Convention {fqn: $fqn}) RETURN c.updated_at AS ua",
                fqn=_CONV_ARGS["target_fqn"],
            ))[0]["ua"]

            second = await import_convention(graph_repo, **_CONV_ARGS)
            assert second["was_unchanged"] is True
            assert second["was_adopted"] is False
            assert second["final_fqn"] == _CONV_ARGS["target_fqn"]

            after = (await graph_repo.query(
                "MATCH (c:Convention {fqn: $fqn}) RETURN c.updated_at AS ua",
                fqn=_CONV_ARGS["target_fqn"],
            ))[0]["ua"]
            assert after == stamp, "unchanged re-import still wrote to the node"

        event_loop.run_until_complete(scenario())

    def test_changed_body_is_not_reported_unchanged(
        self, graph_repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """The whole point: a changed entry must be UPDATED, never skipped as a
        name-matched duplicate.
        """
        async def scenario() -> None:
            await import_convention(graph_repo, **_CONV_ARGS)
            changed = await import_convention(
                graph_repo, **{**_CONV_ARGS, "description": "Rewritten rule."},
            )
            assert changed["was_unchanged"] is False
            assert changed["final_fqn"] == _CONV_ARGS["target_fqn"]

            rows = await graph_repo.query(
                "MATCH (c:Convention {fqn: $fqn}) "
                "RETURN c.description AS d, c.content_hash AS h",
                fqn=_CONV_ARGS["target_fqn"],
            )
            assert rows[0]["d"] == "Rewritten rule."
            assert rows[0]["h"] == convention_content_hash(
                name=_CONV_ARGS["name"],
                description="Rewritten rule.",
                severity=_CONV_ARGS["severity"],
                category=_CONV_ARGS["category"],
                scope=_CONV_ARGS["scope"],
                binding_conditions=None,
            )
            assert await _fqns(graph_repo, "Convention") == [_CONV_ARGS["target_fqn"]]

        event_loop.run_until_complete(scenario())

    def test_enabled_flip_still_lands_though_the_body_hash_is_equal(
        self, graph_repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """``enabled`` is imported but deliberately NOT hashed (it is an
        operator toggle, not body).  So "unchanged" cannot be decided by the
        hash alone — it compares every property the import would write.  A
        disabled convention that silently re-enabled itself on re-import would
        be a security-relevant regression.

        It arrives inside ``carried_state`` rather than as its own keyword: that
        axis went from four members to twelve, each addition needing the same
        hand-edits along the export seam, and nothing failed when one was missed
        (AF-28, `graph_service.domain.import_state`).  This test was left passing
        `enabled=False` after the move and had been erroring on an unexpected
        keyword ever since — the standing it checks is real, the spelling was stale.
        """
        async def scenario() -> None:
            await import_convention(graph_repo, **_CONV_ARGS)
            flipped = await import_convention(
                graph_repo, **_CONV_ARGS, carried_state={"enabled": "false"},
            )
            assert flipped["was_unchanged"] is False

            rows = await graph_repo.query(
                "MATCH (c:Convention {fqn: $fqn}) RETURN c.enabled AS e",
                fqn=_CONV_ARGS["target_fqn"],
            )
            assert rows[0]["e"] == "false"

        event_loop.run_until_complete(scenario())

    def test_identical_native_convention_is_adopted_not_duplicated(
        self, graph_repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """A locally authored convention that is byte-identical to the incoming
        one IS the incoming one.  Forking it to ``-imported-<hash>`` (the old
        behaviour, which keyed only on "is the slot taken?") left two copies of
        the same rule in the graph.
        """
        async def scenario() -> None:
            await create_convention(
                graph_repo, "tgt",
                name=_CONV_ARGS["name"],
                description=_CONV_ARGS["description"],
                severity=_CONV_ARGS["severity"],
                category=_CONV_ARGS["category"],
                binding_conditions=None,
                scope=_CONV_ARGS["scope"],
            )
            result = await import_convention(graph_repo, **_CONV_ARGS)

            assert result["was_adopted"] is True
            assert result["was_renamed"] is False
            assert result["final_fqn"] == _CONV_ARGS["target_fqn"]
            assert await _fqns(graph_repo, "Convention") == [_CONV_ARGS["target_fqn"]]

            # Adoption stamps provenance, so the NEXT import of the same source
            # recognises its own copy and writes nothing at all.
            again = await import_convention(graph_repo, **_CONV_ARGS)
            assert again["was_unchanged"] is True

        event_loop.run_until_complete(scenario())

    def test_differing_native_convention_still_forks_to_the_suffix(
        self, graph_repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """Adoption must NOT swallow a real conflict: a same-name rule whose
        text differs is somebody's work, and the rename-on-conflict contract
        still protects it.
        """
        async def scenario() -> None:
            await create_convention(
                graph_repo, "tgt",
                name=_CONV_ARGS["name"],
                description="A different rule that happens to share the name.",
                severity="should",
                category=_CONV_ARGS["category"],
                binding_conditions=None,
                scope=_CONV_ARGS["scope"],
            )
            result = await import_convention(graph_repo, **_CONV_ARGS)

            assert result["was_adopted"] is False
            assert result["was_renamed"] is True
            suffix = _compute_import_suffix(_CONV_ARGS["source_fqn"])
            assert result["final_fqn"] == f"{_CONV_ARGS['target_fqn']}-imported-{suffix}"

            rows = await graph_repo.query(
                "MATCH (c:Convention {fqn: $fqn}) RETURN c.description AS d",
                fqn=_CONV_ARGS["target_fqn"],
            )
            assert rows[0]["d"] == "A different rule that happens to share the name."

        event_loop.run_until_complete(scenario())

    def test_knowledge_twin_is_adopted_across_a_different_uuid(
        self, graph_repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """A knowledge FQN carries a random UUID, so an entry re-created in the
        source project arrives under an FQN the target has never seen.  Without
        the body hash it lands as a second, duplicate node — the case name alone
        can never catch.
        """
        async def scenario() -> None:
            native = await create_knowledge(
                graph_repo, "tgt",
                entry_type=_KN_ARGS["entry_type"],
                title=_KN_ARGS["title"],
                content=_KN_ARGS["content"],
                fmt=_KN_ARGS["fmt"],
                tags=_KN_ARGS["tags"],
                affected_patterns=[],
            )
            native_fqn = native["fqn"]
            assert native_fqn != _KN_ARGS["target_fqn"]

            result = await import_knowledge(graph_repo, **_KN_ARGS)

            assert result["was_adopted"] is True
            assert result["final_fqn"] == native_fqn
            assert await _fqns(graph_repo, "KnowledgeEntry") == [native_fqn]

        event_loop.run_until_complete(scenario())

    def test_soft_deleted_twin_is_not_adopted(
        self, graph_repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """Adopting a tombstone would resurrect deleted text under a live node;
        adopting a live node FOR a tombstone would delete text the operator
        still has.  Neither may happen — the incoming entry lands on its own.
        """
        async def scenario() -> None:
            native = await create_knowledge(
                graph_repo, "tgt",
                entry_type=_KN_ARGS["entry_type"],
                title=_KN_ARGS["title"],
                content=_KN_ARGS["content"],
                fmt=_KN_ARGS["fmt"],
                tags=_KN_ARGS["tags"],
                affected_patterns=[],
            )
            await graph_repo.query(
                "MATCH (k:KnowledgeEntry {fqn: $fqn}) SET k.deleted_at = $now",
                fqn=native["fqn"], now="2026-07-01T00:00:00Z",
            )

            result = await import_knowledge(graph_repo, **_KN_ARGS)

            assert result["was_adopted"] is False
            assert result["final_fqn"] == _KN_ARGS["target_fqn"]
            assert await _fqns(graph_repo, "KnowledgeEntry") == sorted(
                [native["fqn"], _KN_ARGS["target_fqn"]],
            )

        event_loop.run_until_complete(scenario())
