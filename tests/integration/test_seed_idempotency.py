"""Integration tests: default-convention seeding against a real Neo4j (ADR-048).

The unit tests (``test_seed_conventions.py``) mock ``repo.query`` and so can
only pin the Python accounting — they cannot exercise the Cypher that provides
the two guarantees the ADR sells:

  * **re-seeding never duplicates and never overwrites a convention the user
    has edited**, and
  * **a re-worded default DOES reach an existing project** — the gap that made
    this pass name-keyed-and-frozen: the FQN is a slug of the name, so a
    re-worded default matched its own old node and was skipped forever.

Both hang on the body hash being maintained by the real writers, so the "user
edit" here goes through ``update_convention`` exactly as the UI and MCP do —
editing the node behind the domain's back would prove nothing.
"""
from __future__ import annotations

import asyncio
from collections.abc import Generator
from dataclasses import replace
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest
from ai_council_shared.content_hash import convention_content_hash
from ai_council_shared.default_conventions import (
    DEFAULT_CONVENTION_MARKER,
    DefaultConvention,
    load_default_conventions,
    load_retired_conventions,
)
from graph_service.domain import conventions as conventions_domain
from graph_service.domain.conventions import (
    _convention_fqn,
    create_convention,
    get_project_conventions,
    seed_default_conventions,
    update_convention,
)
from graph_service.domain.hash_backfill import backfill_content_hashes
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

_PID = "seed-proj"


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


async def _convention_count(repo: Neo4jRepository) -> int:
    rows = await repo.query(
        "MATCH (c:Convention {project_id: $pid}) RETURN count(c) AS n",
        pid=_PID,
    )
    return rows[0]["n"]


def _reworded_defaults(new_description: str) -> list[DefaultConvention]:
    """The packaged default set with its FIRST rule re-worded.

    Stands in for a release that changes a default's text: the YAML itself is
    packaged, so the seed loop is pointed at a modified copy instead.
    """
    defaults = list(load_default_conventions())
    defaults[0] = replace(defaults[0], description=new_description)
    return defaults


@pytest.mark.integration
class TestSeedIdempotency:
    def test_first_seed_creates_all_then_reseed_is_noop(
        self, graph_repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        async def scenario() -> None:
            total = len(load_default_conventions())

            r1 = await seed_default_conventions(graph_repo, _PID)
            # Nothing to retire in a virgin project — the superseded rules never existed.
            assert r1 == {
                "created": total, "updated": [], "skipped": 0, "user_edited": 0,
                "total": total, "retired": [],
            }
            assert await _convention_count(graph_repo) == total

            # Second run: every MERGE matches and every body already carries this
            # text → nothing created, nothing rewritten, no duplicates.
            r2 = await seed_default_conventions(graph_repo, _PID)
            assert r2 == {
                "created": 0, "updated": [], "skipped": total, "user_edited": 0,
                "total": total, "retired": [],
            }
            assert await _convention_count(graph_repo) == total

        event_loop.run_until_complete(scenario())

    def test_reworded_default_refreshes_an_untouched_copy(
        self, graph_repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The bug this closes: a wording fix shipped in the default set never
        reached an existing project, because the name-derived FQN matched the old
        node and ON CREATE simply skipped it.
        """
        async def scenario() -> None:
            defaults = load_default_conventions()
            await seed_default_conventions(graph_repo, _PID)

            target = defaults[0]
            fqn = _convention_fqn(_PID, target.name)
            monkeypatch.setattr(
                conventions_domain, "load_default_conventions",
                lambda: _reworded_defaults("The rule, said better."),
            )
            result = await seed_default_conventions(graph_repo, _PID)

            assert result["updated"] == [{"fqn": fqn, "name": target.name}]
            assert result["created"] == 0
            assert result["user_edited"] == 0
            assert await _convention_count(graph_repo) == len(defaults)

            rows = await graph_repo.query(
                "MATCH (c:Convention {fqn: $fqn}) "
                "RETURN c.description AS d, c.enabled AS e, c.content_hash AS h, "
                "c.seeded_content_hash AS sh",
                fqn=fqn,
            )
            assert rows[0]["d"] == "The rule, said better."
            assert rows[0]["e"] == "true"
            # Both stamps move together, so the NEXT seed sees an un-edited copy
            # carrying the current text and does nothing at all.
            assert rows[0]["h"] == rows[0]["sh"]

            steady = await seed_default_conventions(graph_repo, _PID)
            assert steady["updated"] == []
            assert steady["skipped"] == len(defaults)

        event_loop.run_until_complete(scenario())

    def test_reworded_default_never_clobbers_a_user_edit(
        self, graph_repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The other half of the contract: the operator's wording wins.  Their
        edit moves ``content_hash`` away from ``seeded_content_hash``, which is
        exactly how the seed knows this copy is no longer ours to refresh.
        """
        async def scenario() -> None:
            defaults = load_default_conventions()
            await seed_default_conventions(graph_repo, _PID)

            target = defaults[0]
            fqn = _convention_fqn(_PID, target.name)
            # Edit through the real writer, as the UI and MCP do — that is what
            # keeps content_hash true of the node.
            await update_convention(
                graph_repo, _PID, fqn,
                description="OUR OWN WORDING", severity="note",
            )

            monkeypatch.setattr(
                conventions_domain, "load_default_conventions",
                lambda: _reworded_defaults("The rule, said better."),
            )
            result = await seed_default_conventions(graph_repo, _PID)

            assert result["updated"] == []
            assert result["user_edited"] == 1
            assert result["created"] == 0
            assert await _convention_count(graph_repo) == len(defaults)

            rows = await graph_repo.query(
                "MATCH (c:Convention {fqn: $fqn}) "
                "RETURN c.description AS d, c.severity AS s, "
                "c.seeded_default AS m, 'Entity' IN labels(c) AS e",
                fqn=fqn,
            )
            assert rows[0]["d"] == "OUR OWN WORDING", "user edit must survive re-seed"
            assert rows[0]["s"] == "note", "user severity edit must survive"
            # Original create still stamped the marker + Entity label.
            assert rows[0]["m"] == DEFAULT_CONVENTION_MARKER
            assert rows[0]["e"] is True

        event_loop.run_until_complete(scenario())

    def test_refresh_leaves_a_disabled_default_disabled(
        self, graph_repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """``enabled`` is the operator's switch, not policy text.  Refreshing the
        wording of a rule they turned off must not turn it back on — so it is
        excluded both from the body hash and from the re-sync write.
        """
        async def scenario() -> None:
            defaults = load_default_conventions()
            await seed_default_conventions(graph_repo, _PID)
            fqn = _convention_fqn(_PID, defaults[0].name)
            await update_convention(graph_repo, _PID, fqn, enabled=False)

            monkeypatch.setattr(
                conventions_domain, "load_default_conventions",
                lambda: _reworded_defaults("The rule, said better."),
            )
            result = await seed_default_conventions(graph_repo, _PID)

            # Toggling `enabled` is not a body edit, so the text still refreshes…
            assert result["updated"] == [{"fqn": fqn, "name": defaults[0].name}]
            rows = await graph_repo.query(
                "MATCH (c:Convention {fqn: $fqn}) "
                "RETURN c.description AS d, c.enabled AS e",
                fqn=fqn,
            )
            assert rows[0]["d"] == "The rule, said better."
            # …but the rule stays off.
            assert rows[0]["e"] == "false"

        event_loop.run_until_complete(scenario())

    def test_hand_authored_convention_sharing_a_default_name_is_never_touched(
        self, graph_repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """It carries no ``seeded_content_hash``, so it was never ours — the seed
        must not adopt it just because the names collide.
        """
        async def scenario() -> None:
            target = load_default_conventions()[0]
            await create_convention(
                graph_repo, _PID,
                name=target.name,
                description="A rule this project wrote itself.",
                severity="note", scope="project",
            )

            monkeypatch.setattr(
                conventions_domain, "load_default_conventions",
                lambda: _reworded_defaults("The rule, said better."),
            )
            result = await seed_default_conventions(graph_repo, _PID)

            assert result["user_edited"] == 1
            assert result["updated"] == []
            rows = await graph_repo.query(
                "MATCH (c:Convention {fqn: $fqn}) RETURN c.description AS d",
                fqn=_convention_fqn(_PID, target.name),
            )
            assert rows[0]["d"] == "A rule this project wrote itself."

        event_loop.run_until_complete(scenario())

    def test_seeded_conventions_are_project_scoped_and_delivered(
        self, graph_repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """Seeded defaults are scope=project and enabled, so the project-level
        delivery query (used by check_conventions/list) returns them all."""
        async def scenario() -> None:
            defaults = load_default_conventions()
            await seed_default_conventions(graph_repo, _PID)
            rows = await graph_repo.query(
                "MATCH (c:Convention {project_id: $pid, enabled: 'true'}) "
                "WHERE c.scope = 'project' RETURN count(c) AS n",
                pid=_PID,
            )
            assert rows[0]["n"] == len(defaults)

        event_loop.run_until_complete(scenario())

    def test_project_conventions_are_delivered_strongest_first(
        self, graph_repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """The UserPromptSubmit hook renders this list verbatim, so `must` rules
        must precede `should` and `note` ones regardless of insertion order."""
        async def scenario() -> None:
            await seed_default_conventions(graph_repo, _PID)
            await create_convention(
                graph_repo, _PID,
                name="A note that must not outrank a must",
                description="Sorts first alphabetically; must still land last by severity.",
                severity="note", scope="project",
            )

            delivered = await get_project_conventions(graph_repo, _PID)
            rank = {"must": 0, "should": 1, "note": 2}
            ranks = [rank[c["severity"]] for c in delivered]
            assert ranks == sorted(ranks), "conventions must be delivered strongest-first"
            assert delivered[-1]["name"] == "A note that must not outrank a must"

        event_loop.run_until_complete(scenario())


@pytest.mark.integration
class TestRetireSuperseded:
    """The prod path for replacing a rule: the seed pass disables what the
    default set superseded, without deleting a node a human authored."""

    async def _plant_old_rule(self, repo: Neo4jRepository) -> str:
        """Hand-create the superseded rule as an operator would have."""
        rc = load_retired_conventions()[0]
        await create_convention(
            repo, _PID,
            name=rc.name,
            description="The weaker phrasing this default set replaced.",
            severity="should", scope="project",
            author_ids=["user-7"],
        )
        return rc.name

    def test_seed_disables_superseded_rule_and_keeps_the_node(
        self, graph_repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        async def scenario() -> None:
            rc = load_retired_conventions()[0]
            await self._plant_old_rule(graph_repo)

            result = await seed_default_conventions(graph_repo, _PID)

            assert [r["name"] for r in result["retired"]] == [rc.name]
            rows = await graph_repo.query(
                "MATCH (c:Convention {fqn: $fqn}) RETURN c.enabled AS enabled, "
                "c.retired_by AS rb, c.superseded_by_fqn AS sup, "
                "c.author_ids AS authors, c.description AS d",
                fqn=_convention_fqn(_PID, rc.name),
            )
            assert rows, "retirement must disable the node, never delete it"
            assert rows[0]["enabled"] == "false"
            assert rows[0]["rb"] == DEFAULT_CONVENTION_MARKER
            assert rows[0]["sup"] == _convention_fqn(_PID, rc.superseded_by)
            # Authorship and text survive: an operator can re-enable and inspect.
            assert "user-7" in rows[0]["authors"]
            assert "weaker phrasing" in rows[0]["d"]

        event_loop.run_until_complete(scenario())

    def test_retired_rule_stops_being_delivered_and_successor_takes_over(
        self, graph_repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        async def scenario() -> None:
            rc = load_retired_conventions()[0]
            await self._plant_old_rule(graph_repo)
            await seed_default_conventions(graph_repo, _PID)

            names = {c["name"] for c in await get_project_conventions(graph_repo, _PID)}
            assert rc.name not in names, "a retired rule must stop reaching the agent"
            assert rc.superseded_by in names, "its successor must be delivered instead"

        event_loop.run_until_complete(scenario())

    def test_reseed_is_a_noop_once_retired(
        self, graph_repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        # Only an enabled node matches, so a re-run reports nothing and the
        # caller emits no duplicate audit entry.
        async def scenario() -> None:
            await self._plant_old_rule(graph_repo)
            first = await seed_default_conventions(graph_repo, _PID)
            second = await seed_default_conventions(graph_repo, _PID)

            assert len(first["retired"]) == 1
            assert second["retired"] == []

        event_loop.run_until_complete(scenario())

    def test_operator_reenable_is_undone_on_the_next_seed(
        self, graph_repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """The default set is policy: a rule switched back on goes off again."""
        async def scenario() -> None:
            rc = load_retired_conventions()[0]
            fqn = _convention_fqn(_PID, rc.name)
            await self._plant_old_rule(graph_repo)
            await seed_default_conventions(graph_repo, _PID)

            await graph_repo.query(
                "MATCH (c:Convention {fqn: $fqn}) SET c.enabled = 'true'", fqn=fqn,
            )
            result = await seed_default_conventions(graph_repo, _PID)

            assert [r["name"] for r in result["retired"]] == [rc.name]
            rows = await graph_repo.query(
                "MATCH (c:Convention {fqn: $fqn}) RETURN c.enabled AS enabled", fqn=fqn,
            )
            assert rows[0]["enabled"] == "false"

        event_loop.run_until_complete(scenario())

    def test_conventions_outside_the_retire_list_are_untouched(
        self, graph_repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        async def scenario() -> None:
            await create_convention(
                graph_repo, _PID,
                name="A rule this project invented",
                description="Nothing to do with the default set.",
                severity="should", scope="project",
            )
            await seed_default_conventions(graph_repo, _PID)

            names = {c["name"] for c in await get_project_conventions(graph_repo, _PID)}
            assert "A rule this project invented" in names

        event_loop.run_until_complete(scenario())

    def test_successor_is_seeded_before_predecessor_is_switched_off(
        self, graph_repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        # A single pass must never leave the project with neither rule in force.
        async def scenario() -> None:
            for rc in load_retired_conventions():
                await create_convention(
                    graph_repo, _PID, name=rc.name,
                    description="superseded", severity="should", scope="project",
                )
            await seed_default_conventions(graph_repo, _PID)

            delivered = {c["name"] for c in await get_project_conventions(graph_repo, _PID)}
            for rc in load_retired_conventions():
                assert rc.name not in delivered
                assert rc.superseded_by in delivered

        event_loop.run_until_complete(scenario())


@pytest.mark.integration
class TestContentHashBackfill:
    """The upgrade path: nodes written before the stamp existed.

    Without a ``content_hash`` a node can only answer "is the slot taken?", so it
    falls back to the old name-only behaviour — duplicates on import, and a
    default frozen at its original wording.  The backfill gives the existing
    graph the second identity key; the hard part is ``seeded_content_hash``,
    which is simply gone for a legacy node and must never be guessed.
    """

    def test_backfill_stamps_bodies_and_is_idempotent(
        self, graph_repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        async def scenario() -> None:
            await graph_repo.query(
                "CREATE (c:Convention:Entity {fqn: $fqn, project_id: $pid, "
                "name: 'Legacy rule', description: 'Written before the stamp.', "
                "severity: 'should', category: 'architecture', scope: 'project', "
                "binding_conditions: '', enabled: 'true'})",
                fqn=f"{_PID}::convention/legacy-rule", pid=_PID,
            )
            await graph_repo.query(
                "CREATE (k:KnowledgeEntry:Entity {fqn: $fqn, project_id: $pid, "
                "type: 'note', title: 'Legacy note', content: 'Body.', "
                "format: 'markdown', tags: '[\"a\"]', affected_patterns: '[]'})",
                fqn=f"{_PID}::knowledge/note/legacy", pid=_PID,
            )

            first = await backfill_content_hashes(graph_repo)
            assert first["conventions"] == 1
            assert first["knowledge"] == 1

            rows = await graph_repo.query(
                "MATCH (n {project_id: $pid}) "
                "RETURN n.fqn AS fqn, n.content_hash AS h ORDER BY n.fqn", pid=_PID,
            )
            assert all(r["h"] for r in rows)
            conv = next(r for r in rows if "convention" in r["fqn"])
            assert conv["h"] == convention_content_hash(
                name="Legacy rule", description="Written before the stamp.",
                severity="should", category="architecture", scope="project",
                binding_conditions=None,
            )

            # Second run selects nothing — the pass is keyed on content_hash IS NULL.
            second = await backfill_content_hashes(graph_repo)
            assert second == {"conventions": 0, "knowledge": 0, "seeded_proven": 0}

        event_loop.run_until_complete(scenario())

    def test_unedited_legacy_default_becomes_refreshable(
        self, graph_repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A legacy default whose body still matches the shipped text is PROVEN
        un-edited, so it may be stamped — and from then on it picks up wording
        changes like any freshly seeded node.
        """
        async def scenario() -> None:
            target = load_default_conventions()[0]
            await seed_default_conventions(graph_repo, _PID)
            fqn = _convention_fqn(_PID, target.name)
            # Strip both stamps: this is what a node seeded by the old code looks like.
            await graph_repo.query(
                "MATCH (c:Convention {fqn: $fqn}) "
                "REMOVE c.content_hash, c.seeded_content_hash", fqn=fqn,
            )

            result = await backfill_content_hashes(graph_repo)
            assert result["seeded_proven"] == 1

            monkeypatch.setattr(
                conventions_domain, "load_default_conventions",
                lambda: _reworded_defaults("The rule, said better."),
            )
            seeded = await seed_default_conventions(graph_repo, _PID)
            assert seeded["updated"] == [{"fqn": fqn, "name": target.name}]

        event_loop.run_until_complete(scenario())

    def test_drifted_legacy_default_is_never_stamped_or_overwritten(
        self, graph_repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A legacy default whose body does NOT match the shipped text is
        ambiguous — the operator may have reworded it, or it may have been seeded
        from an older YAML.  We cannot tell, so we refuse to stamp it, and the
        seed leaves it alone forever.  Losing a wording update is recoverable;
        silently destroying an operator's rule is not.
        """
        async def scenario() -> None:
            target = load_default_conventions()[0]
            await seed_default_conventions(graph_repo, _PID)
            fqn = _convention_fqn(_PID, target.name)
            await graph_repo.query(
                "MATCH (c:Convention {fqn: $fqn}) "
                "SET c.description = 'Reworded long ago, stamp lost.' "
                "REMOVE c.content_hash, c.seeded_content_hash", fqn=fqn,
            )

            result = await backfill_content_hashes(graph_repo)
            assert result["seeded_proven"] == 0

            rows = await graph_repo.query(
                "MATCH (c:Convention {fqn: $fqn}) "
                "RETURN c.content_hash AS h, c.seeded_content_hash AS sh", fqn=fqn,
            )
            assert rows[0]["h"], "the body hash is always stamped"
            assert rows[0]["sh"] is None, "an unprovable node must not claim to be ours"

            monkeypatch.setattr(
                conventions_domain, "load_default_conventions",
                lambda: _reworded_defaults("The rule, said better."),
            )
            seeded = await seed_default_conventions(graph_repo, _PID)
            assert seeded["updated"] == []
            assert seeded["user_edited"] == 1

            rows = await graph_repo.query(
                "MATCH (c:Convention {fqn: $fqn}) RETURN c.description AS d", fqn=fqn,
            )
            assert rows[0]["d"] == "Reworded long ago, stamp lost."

        event_loop.run_until_complete(scenario())
