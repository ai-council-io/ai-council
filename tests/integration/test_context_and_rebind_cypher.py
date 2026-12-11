"""Integration tests: the path-resolution and scoped-rebind Cypher, on real Neo4j.

The unit tests for this code mock ``repo.query``, so they can only assert that
a query STRING contains a clause — they cannot tell whether Neo4j accepts it or
what it returns. That blind spot is not hypothetical: ``ENTITY_BY_PATH_CYPHER``
shipped with ``ORDER BY length(n.fqn)``, which is a type error in Neo4j 5
(``length()`` takes a PATH), so the query threw on EVERY call for months while
its exception was swallowed into a debug log and every mocked test stayed green.
A later revision then ranked File nodes by size alone, which quietly resolved
``services/graph-service/pyproject.toml`` to the ROOT ``pyproject.toml``.

Both defects are one real query away from being obvious. These tests run the
actual Cypher.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
from graph_service.domain.conventions import (
    create_convention,
    rebind_conventions_for_entities,
)
from graph_service.domain.file_scope import anchors_for_paths
from graph_service.domain.knowledge.entries import create_knowledge
from graph_service.domain.knowledge.linking import link_knowledge_for_entities, resolve_pattern_bindings
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    from testcontainers.community.neo4j import Neo4jContainer

_PID = "ctx-proj"


@pytest.fixture()
async def graph_repo(
    neo4j_container: Neo4jContainer,
) -> AsyncGenerator[Neo4jRepository, None]:
    """A repository bound to the test's own event loop.

    Deliberately NOT the older pattern of a hand-rolled ``event_loop`` fixture
    plus ``run_until_complete`` in teardown: the driver's connections belong to
    the loop the test ran on, so those teardown calls land on a different loop
    and raise — leaving the database dirty for the next test. An async fixture
    setup and torn down inside the test's loop has no such seam.
    """
    uri = neo4j_container.get_connection_url()
    driver = AsyncGraphDatabase.driver(uri, auth=("neo4j", "password"))
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        yield repo
    await repo.close()


async def _seed_files(repo: Neo4jRepository, paths: list[str]) -> None:
    """Create the :File nodes an L0 filesystem scan would."""
    for path in paths:
        await repo.upsert_node(
            "File",
            f"{_PID}::file/{path}",
            {"project_id": _PID, "path": path, "name": path.rsplit("/", 1)[-1]},
        )


async def _anchors(repo: Neo4jRepository, fqn: str) -> list[Any]:
    """The entry's anchors as a reader resolves them now: its edges first, then its stored verdicts."""
    rows = await repo.query(
        "MATCH (k:KnowledgeEntry {fqn: $fqn}) "
        "RETURN k.affected_patterns AS patterns, k.pattern_bindings AS bindings",
        fqn=fqn,
    )
    return await resolve_pattern_bindings(
        repo, _PID, fqn, json.loads(rows[0]["patterns"]), stored=rows[0]["bindings"],
    )


async def _seed_module(repo: Neo4jRepository, fqn: str, path: str) -> None:
    """A module as L1 leaves it: mapped to the ``:File`` of its path."""
    await repo.upsert_node(
        "PythonModule", fqn, {"project_id": _PID, "path": path, "name": path},
    )
    await repo.query(
        "MATCH (m:Entity {fqn: $m}), (f:File {project_id: $pid, path: $path}) MERGE (m)-[:MAPPED_TO]->(f)",
        m=fqn, pid=_PID, path=path,
    )


async def _resolve(repo: Neo4jRepository, path: str) -> tuple[list[str], str]:
    """What the path roads resolve ``path`` to: the entities, richest first, and the stored path."""
    anchors = (await anchors_for_paths(repo, [path], [_PID])).get(path, [])
    return (list(anchors[0].fqns), anchors[0].path) if anchors else ([], "")


@pytest.mark.integration
class TestFilePathResolution:
    @pytest.mark.asyncio
    async def test_exact_path_beats_a_shorter_suffix_twin(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The root pyproject.toml must not answer for a nested one.

        `ai-council/services/graph-service/pyproject.toml` ends with
        `/pyproject.toml`, so a root-level `pyproject.toml` node matches the
        suffix predicate too. Ranked by size alone, the root — being shorter —
        won, and the caller got the wrong file's rules, knowledge and problems.
        """
        nested = "ai-council/services/graph-service/pyproject.toml"
        await _seed_files(graph_repo, ["pyproject.toml", nested])

        fqns, canonical = await _resolve(graph_repo, nested)

        assert fqns == [f"{_PID}::file/{nested}"]
        assert canonical == nested

    @pytest.mark.asyncio
    async def test_repo_blind_path_finds_the_prefixed_node(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """What check_conventions_before_editing passes must still resolve."""
        stored = "ai-council/scripts/hooks/kb-gate.sh"
        await _seed_files(graph_repo, [stored])

        fqns, canonical = await _resolve(graph_repo, "scripts/hooks/kb-gate.sh")

        assert fqns == [f"{_PID}::file/{stored}"]
        # Smells and findings are keyed by the stored spelling, not ours.
        assert canonical == stored

    @pytest.mark.asyncio
    async def test_a_suffix_that_is_not_path_aligned_does_not_match(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """`banana.sh` must not answer for `a.sh` — the separator matters."""
        await _seed_files(graph_repo, ["scripts/banana.sh"])

        fqns, _ = await _resolve(graph_repo, "a.sh")

        assert fqns == []

    @pytest.mark.asyncio
    async def test_the_module_mapped_to_the_file_comes_first(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """A path speaks for its ``:File`` and for the module mapped to it — found by the edge,
        whatever the module's FQN looks like (ADR-186). Until then this road guessed the module from
        the path: an exact ``python_module`` or a regex over three dotted segments, neither of which
        can name a Java module, whose FQN is its path."""
        module_fqn = f"{_PID}::python_module/ai-council.services.api.src.api.main"
        path = "ai-council/services/api/src/api/main.py"
        await _seed_files(graph_repo, [path])
        await _seed_module(graph_repo, module_fqn, path)

        fqns, _ = await _resolve(graph_repo, "services/api/src/api/main.py")

        assert fqns == [module_fqn, f"{_PID}::file/{path}"]


@pytest.mark.integration
class TestScopedRebind:
    @staticmethod
    async def _bound_paths(repo: Neo4jRepository, conv_fqn: str) -> set[str]:
        rows = await repo.query(
            "MATCH (c:Convention {fqn: $fqn})-[:APPLIES_TO]->(n) "
            "RETURN n.path AS path",
            fqn=conv_fqn,
        )
        return {r["path"] for r in rows}

    @pytest.mark.asyncio
    async def test_binds_a_new_file_and_leaves_others_untouched(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The whole point of a SCOPED rebind: out-of-scope bindings survive.

        The unit test can only assert the Cypher mentions `n.fqn IN $scope`.
        This asserts the edges that actually exist afterwards.
        """
        await _seed_files(graph_repo, ["scripts/old.sh", "scripts/new.sh"])
        conv = await create_convention(
            graph_repo, _PID, "Shell rules", "All shell scripts obey this.",
            severity="must",
            binding_conditions={
                # No trailing "$": an anchored pattern is passed to Neo4j
                # verbatim, and `=~` is a FULL match — it could never match
                # an FQN that starts with "<project_id>::".
                "conditions": [{"type": "fqn_match", "pattern": r"file/.*\.sh"}],
            },
        )
        conv_fqn = conv["fqn"]
        # create_convention binds project-wide: both files are bound now.
        assert await self._bound_paths(graph_repo, conv_fqn) == {
            "scripts/old.sh", "scripts/new.sh",
        }

        # Simulate re-analysis of ONE file: its node is re-created, so its
        # inbound edge is severed. The other file's edge must not be.
        await graph_repo.query(
            "MATCH (:Convention {fqn: $fqn})-[r:APPLIES_TO]->"
            "(n:File {path: 'scripts/new.sh'}) DELETE r",
            fqn=conv_fqn,
        )
        assert await self._bound_paths(graph_repo, conv_fqn) == {"scripts/old.sh"}

        result = await rebind_conventions_for_entities(
            graph_repo, _PID, [f"{_PID}::file/scripts/new.sh"],
        )

        assert result["total_bindings"] == 1
        assert await self._bound_paths(graph_repo, conv_fqn) == {
            "scripts/old.sh", "scripts/new.sh",
        }

    @pytest.mark.asyncio
    async def test_or_operator_conditions_execute(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The scoped bind concatenates onto `_build_match_cypher`'s output.

        With `operator: OR` that output ends in `(a OR b)`, and the scope
        clause is appended with AND — precedence must survive the splice.
        """
        await _seed_files(graph_repo, ["docs/guide.md", "scripts/run.sh"])
        conv = await create_convention(
            graph_repo, _PID, "Docs or shell", "Applies to docs and scripts.",
            binding_conditions={
                "operator": "OR",
                "conditions": [
                    {"type": "fqn_match", "pattern": r"file/.*\.md"},
                    {"type": "node_type_match", "labels": ["File"]},
                ],
            },
        )

        result = await rebind_conventions_for_entities(
            graph_repo, _PID, [f"{_PID}::file/docs/guide.md"],
        )

        assert result["conventions_processed"] == 1
        assert result["total_bindings"] == 1
        assert await self._bound_paths(graph_repo, conv["fqn"]) == {
            "docs/guide.md", "scripts/run.sh",
        }

    @pytest.mark.asyncio
    async def test_a_disabled_convention_does_not_bleed_its_bindings(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """Unbind exactly what we re-bind, or a switched-off rule decays.

        The unbind step used to clear the scoped bindings of EVERY convention,
        while the rebind loop only re-evaluated the enabled ones — so a
        disabled convention lost one binding per edited file until its
        bound_count reached zero, and re-enabling it showed an empty rule.
        """
        await _seed_files(graph_repo, ["scripts/run.sh"])
        conv = await create_convention(
            graph_repo, _PID, "Shell rules", "All shell scripts obey this.",
            binding_conditions={
                "conditions": [{"type": "fqn_match", "pattern": r"file/.*\.sh"}],
            },
        )
        await graph_repo.query(
            "MATCH (c:Convention {fqn: $fqn}) SET c.enabled = 'false'",
            fqn=conv["fqn"],
        )

        await rebind_conventions_for_entities(
            graph_repo, _PID, [f"{_PID}::file/scripts/run.sh"],
        )

        assert await self._bound_paths(graph_repo, conv["fqn"]) == {"scripts/run.sh"}

    @pytest.mark.asyncio
    async def test_anchored_pattern_binds_against_the_fqn_body(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """An author anchors on what they SEE, not on the stored ``<uuid>::``.

        Passed through verbatim, ``^file/scripts/`` was matched against
        ``<uuid>::file/scripts/…`` by a FULL-match operator and could never
        succeed: the convention existed, showed in the UI, and bound to zero
        entities. Two live MUST conventions of this project sat that way.
        """
        await _seed_files(graph_repo, ["scripts/run.sh", "docs/run.sh"])
        conv = await create_convention(
            graph_repo, _PID, "Only scripts", "Anchored at the body start.",
            binding_conditions={
                "conditions": [{"type": "fqn_match", "pattern": r"^file/scripts/"}],
            },
        )

        assert conv["bound_count"] == 1
        assert await self._bound_paths(graph_repo, conv["fqn"]) == {"scripts/run.sh"}

    @pytest.mark.asyncio
    async def test_empty_scope_touches_nothing(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        await _seed_files(graph_repo, ["scripts/run.sh"])
        conv = await create_convention(
            graph_repo, _PID, "Shell rules", "All shell scripts obey this.",
            binding_conditions={
                # No trailing "$": an anchored pattern is passed to Neo4j
                # verbatim, and `=~` is a FULL match — it could never match
                # an FQN that starts with "<project_id>::".
                "conditions": [{"type": "fqn_match", "pattern": r"file/.*\.sh"}],
            },
        )

        await rebind_conventions_for_entities(graph_repo, _PID, [])

        assert await self._bound_paths(graph_repo, conv["fqn"]) == {"scripts/run.sh"}


@pytest.mark.integration
class TestScopedKnowledgeLinking:
    @pytest.mark.asyncio
    async def test_links_a_new_file_and_leaves_others_untouched(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        await _seed_files(graph_repo, ["scripts/old.sh", "scripts/new.sh"])
        entry: dict[str, Any] = await create_knowledge(
            graph_repo, _PID, "note", "Hook notes", "How the hooks work.",
            affected_patterns=["scripts/.*"],
        )
        k_fqn = entry["fqn"]

        await graph_repo.query(
            "MATCH (:KnowledgeEntry {fqn: $fqn})-[r:DOCUMENTS]->"
            "(n:File {path: 'scripts/new.sh'}) DELETE r",
            fqn=k_fqn,
        )

        result = await link_knowledge_for_entities(
            graph_repo, _PID, [f"{_PID}::file/scripts/new.sh"],
        )

        assert result["entries_processed"] == 1
        rows = await graph_repo.query(
            "MATCH (k:KnowledgeEntry {fqn: $fqn})-[:DOCUMENTS]->(n) "
            "RETURN n.path AS path",
            fqn=k_fqn,
        )
        # The out-of-scope link survived; the in-scope one was restored.
        assert {r["path"] for r in rows} == {"scripts/old.sh", "scripts/new.sh"}

    @pytest.mark.asyncio
    async def test_a_file_the_entry_was_waiting_for_is_reached_and_stops_being_a_repair(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        # An entry anchored on a file that does not exist yet stores `no_match` for it. When
        # the file appears (per-file reanalysis → RebindEntities), the incremental linker must
        # bind it — `no_match` is a measurement of the old graph, not the precision guard's
        # refusal — and the entry's anchors must stop reading it as a repair while the stored
        # verdict still trails the edge. Before this, the linker refused every `no_match`.
        await _seed_files(graph_repo, ["scripts/old.sh"])
        entry: dict[str, Any] = await create_knowledge(
            graph_repo, _PID, "note", "Planned hook", "Written before the file existed.",
            affected_patterns=["scripts/old.sh", "scripts/planned.sh"],
        )
        k_fqn = entry["fqn"]

        # Control: before the file exists it IS repair work.
        before = await _anchors(graph_repo, k_fqn)
        assert [b.pattern for b in before if b.is_dead] == ["scripts/planned.sh"]

        await _seed_files(graph_repo, ["scripts/planned.sh"])
        await link_knowledge_for_entities(
            graph_repo, _PID, [f"{_PID}::file/scripts/planned.sh"],
        )

        rows = await graph_repo.query(
            "MATCH (k:KnowledgeEntry {fqn: $fqn})-[:DOCUMENTS]->(n) RETURN n.path AS path",
            fqn=k_fqn,
        )
        assert {r["path"] for r in rows} == {"scripts/old.sh", "scripts/planned.sh"}

        stored = await graph_repo.query(
            "MATCH (k:KnowledgeEntry {fqn: $fqn}) RETURN k.pattern_bindings AS b", fqn=k_fqn,
        )
        assert '"no_match"' in stored[0]["b"], "the stored verdict trails until a full rebind"
        after = await _anchors(graph_repo, k_fqn)
        assert not [b.pattern for b in after if b.is_dead], "the edge outranks the trailing verdict"
