"""Convention delivery across layers, against real Cypher (ADR-061 §9, B5.3.a).

The delivery queries were changed structurally: the entity's ``project_id`` moved
out of the node pattern into a ``WHERE ... IN`` so an entity may live in the
reader's overlay. A unit fake records parameters; it cannot tell a working query
from one that does not parse, and it cannot tell whether the widened end widened
the RIGHT end.

The invariant these protect: the ENTITY may sit in any layer, the CONVENTION
never does — conventions are global.
"""
from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from unittest.mock import patch

import pytest
import pytest_asyncio
from graph_service.domain.conventions import get_conventions_for_path
from graph_service.domain.file_scope import anchors_for_paths
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase
from testcontainers.community.neo4j import Neo4jContainer

PID = "11111111-1111-1111-1111-111111111111"
OTHER_PID = "99999999-9999-9999-9999-999999999999"
OVERLAY = f"{PID}::overlay/branch/r1/feat-x"


@pytest_asyncio.fixture
async def graph_repo(
    neo4j_container: Neo4jContainer,
) -> AsyncGenerator[Neo4jRepository, None]:
    uri = neo4j_container.get_connection_url()
    driver = AsyncGraphDatabase.driver(uri, auth=("neo4j", "password"))
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        try:
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


#: Stored FQNs carry the REPOSITORY between the type and the path
#: (``file/ai-council/docs/x.md``), and a caller's path never does. Until
#: 2026-09-09 this fixture wrote ``{scope}::file/{path}`` — the same shape the
#: production candidate builder assembled — so fixture and code shared one wrong
#: assumption and every test here was green over a lookup that could not hit.
#: Measured: `knowledge/decision/cae57e8010aa4e9785339126fd9c1e71`.
REPO_SEGMENT = "ai-council"


async def _entity(repo: Neo4jRepository, scope: str, path: str) -> str:
    fqn = f"{scope}::file/{REPO_SEGMENT}/{path}"
    await repo.query(
        "MERGE (n:Entity:File {fqn: $fqn}) SET n.project_id = $pid, n.path = $path",
        fqn=fqn, pid=scope, path=f"{REPO_SEGMENT}/{path}",
    )
    return fqn


async def _convention(
    repo: Neo4jRepository, name: str, target_fqn: str, project_id: str = PID,
) -> None:
    await repo.query(
        "MERGE (c:Convention {fqn: $cfqn}) "
        "SET c.project_id = $pid, c.name = $name, c.enabled = 'true', "
        "    c.scope = 'entity', c.severity = 'must', c.description = 'd', "
        "    c.is_draft = 'false' "
        "WITH c MATCH (n:Entity {fqn: $tfqn}) MERGE (c)-[:APPLIES_TO]->(n)",
        cfqn=f"{project_id}::convention/{name}", pid=project_id,
        name=name, tfqn=target_fqn,
    )


async def _names(
    repo: Neo4jRepository, path: str, scopes: list[str] | None = None,
) -> set[str]:
    rows = await get_conventions_for_path(repo, PID, path, "", scopes)
    return {r["name"] for r in rows}


@pytest.mark.integration
@pytest.mark.asyncio
class TestDeliveryAcrossLayers:
    async def test_a_base_file_is_served_as_before(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The phase invariant: no layers passed, nothing changes."""
        fqn = await _entity(graph_repo, PID, "api/x.py")
        await _convention(graph_repo, "base-rule", fqn)

        assert await _names(graph_repo, "api/x.py") == {"base-rule"}

    async def test_a_branch_only_file_is_not_found_in_the_base(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """Today's defect, stated as a test: the file exists only on the
        reader's branch, so the base FQN finds nothing."""
        fqn = await _entity(graph_repo, OVERLAY, "api/new.py")
        await _convention(graph_repo, "branch-rule", fqn)

        assert await _names(graph_repo, "api/new.py") == set()

    async def test_a_branch_only_file_is_found_through_its_layer(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        fqn = await _entity(graph_repo, OVERLAY, "api/new.py")
        await _convention(graph_repo, "branch-rule", fqn)

        assert await _names(graph_repo, "api/new.py", [PID, OVERLAY]) == {
            "branch-rule",
        }

    async def test_base_and_overlay_rules_arrive_together(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        base = await _entity(graph_repo, PID, "api/x.py")
        over = await _entity(graph_repo, OVERLAY, "api/x.py")
        await _convention(graph_repo, "base-rule", base)
        await _convention(graph_repo, "branch-rule", over)

        assert await _names(graph_repo, "api/x.py", [PID, OVERLAY]) == {
            "base-rule", "branch-rule",
        }


@pytest.mark.integration
@pytest.mark.asyncio
class TestTheConventionEndStaysPinned:
    async def test_another_project_s_convention_never_arrives(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """Widening the CONVENTION end as well as the entity end would deliver
        rules belonging to another project — conventions are global to their
        project, not to the graph (ADR-061 §9)."""
        fqn = await _entity(graph_repo, OVERLAY, "api/new.py")
        await _convention(graph_repo, "foreign", fqn, project_id=OTHER_PID)

        assert await _names(graph_repo, "api/new.py", [PID, OVERLAY]) == set()


async def _rule_with_conditions(
    repo: Neo4jRepository, name: str, pattern: str, project_id: str = PID,
) -> None:
    """An entity-scope convention that binds by pattern and has NO edges."""
    await repo.query(
        "MERGE (c:Convention {fqn: $cfqn}) "
        "SET c.project_id = $pid, c.name = $name, c.enabled = 'true', "
        "    c.scope = 'entity', c.severity = 'must', c.description = 'd', "
        "    c.is_draft = 'false', c.binding_conditions = $bc",
        cfqn=f"{project_id}::convention/{name}", pid=project_id, name=name,
        bc=json.dumps({
            "operator": "OR",
            "conditions": [{"type": "fqn_match", "pattern": pattern}],
        }),
    )


@pytest.mark.integration
@pytest.mark.asyncio
class TestLiveEvaluationInOverlays:
    """Conditions evaluated live, because an overlay cannot hold edges (§9)."""

    async def test_a_branch_only_file_matches_by_condition_without_any_edge(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        await _entity(graph_repo, OVERLAY, "api/new.py")
        await _rule_with_conditions(graph_repo, "live-rule", "api/.*\\.py")

        assert await _names(graph_repo, "api/new.py", [PID, OVERLAY]) == {
            "live-rule",
        }

    async def test_without_layers_the_live_path_does_not_run(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The phase invariant: an existing caller passes no layers and gets
        exactly what stored edges give it."""
        await _entity(graph_repo, OVERLAY, "api/new.py")
        await _rule_with_conditions(graph_repo, "live-rule", "api/.*\\.py")

        assert await _names(graph_repo, "api/new.py") == set()

    async def test_a_non_matching_condition_delivers_nothing(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        await _entity(graph_repo, OVERLAY, "api/new.py")
        await _rule_with_conditions(graph_repo, "live-rule", "web/.*\\.tsx")

        assert await _names(graph_repo, "api/new.py", [PID, OVERLAY]) == set()

    async def test_another_project_s_rule_is_not_evaluated(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        await _entity(graph_repo, OVERLAY, "api/new.py")
        await _rule_with_conditions(
            graph_repo, "foreign", "api/.*\\.py", project_id=OTHER_PID,
        )

        assert await _names(graph_repo, "api/new.py", [PID, OVERLAY]) == set()

    async def test_a_base_file_is_not_re_derived_live(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The live path is scoped to the overlay layers only, so a rule that
        matches the BASE entity is not smuggled in without its edge — the base
        keeps being served by stored bindings alone."""
        await _entity(graph_repo, PID, "api/x.py")
        await _rule_with_conditions(graph_repo, "unbound-rule", "api/.*\\.py")

        assert await _names(graph_repo, "api/x.py", [PID, OVERLAY]) == set()

    async def test_a_malformed_rule_does_not_cost_the_others(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        await _entity(graph_repo, OVERLAY, "api/new.py")
        await _rule_with_conditions(graph_repo, "good", "api/.*\\.py")
        await graph_repo.query(
            "MERGE (c:Convention {fqn: $cfqn}) "
            "SET c.project_id = $pid, c.name = 'broken', c.enabled = 'true', "
            "    c.scope = 'entity', c.severity = 'must', c.description = 'd', "
            "    c.is_draft = 'false', c.binding_conditions = 'not json'",
            cfqn=f"{PID}::convention/broken", pid=PID,
        )

        assert await _names(graph_repo, "api/new.py", [PID, OVERLAY]) == {"good"}


@pytest.mark.integration
@pytest.mark.asyncio
class TestResolutionRefusesRatherThanGuesses:
    """The property the single-query rewrite could have silently dropped.

    ``resolve_fqn``'s suffix step fetched five candidates and accepted the answer
    only when exactly one came back; folding every layer into one statement makes
    it easy to lose that and answer about whichever row sorted first — a wrong
    answer that looks exactly like a right one. Uniqueness is now required PER
    LAYER, so the two halves need separate assertions.
    """

    async def test_two_files_with_the_same_tail_in_one_layer_resolve_to_nothing(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """Asserted on the resolver AND on delivery, because since ADR-169 they are
        one road. Until then the parent chain found the file again by a regex over
        every fqn (``f.fqn =~ '.*path.*'``) with no uniqueness check, so an
        ambiguous path still received the rules of BOTH files through it; the
        chain now starts from what the resolver returned. A path two repositories
        of one project both carry therefore gets neither file's entity rules — the
        loss is named in ADR-169, and telling the two apart needs the reader's
        repository, which the path alone does not carry."""
        mine = await _entity(graph_repo, PID, "api/x.py")
        await graph_repo.query(
            "MERGE (n:Entity:File {fqn: $fqn}) SET n.project_id = $pid, n.path = $p",
            fqn=f"{PID}::file/other-repo/api/x.py", pid=PID, p="other-repo/api/x.py",
        )
        await _convention(graph_repo, "mine-rule", mine)

        resolved = await anchors_for_paths(graph_repo, ["api/x.py"], [PID])
        assert resolved.get("api/x.py", []) == []
        assert await _names(graph_repo, "api/x.py", [PID]) == set()

    async def test_one_file_with_that_tail_does_resolve(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The positive control for the refusal above: without it, an
        implementation that resolves NOTHING would pass."""
        fqn = await _entity(graph_repo, PID, "api/x.py")

        resolved = await anchors_for_paths(graph_repo, ["api/x.py"], [PID])
        assert [anchor.file_fqn for anchor in resolved.get("api/x.py", [])] == [fqn]

    async def test_the_same_path_in_two_layers_is_not_ambiguity(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The control for the test above: one file per layer is the NORMAL case
        — a file edited on a branch exists in the base and in the overlay — and
        an implementation that required uniqueness across the whole answer would
        deliver nothing for every ordinary file."""
        base = await _entity(graph_repo, PID, "api/x.py")
        over = await _entity(graph_repo, OVERLAY, "api/x.py")
        await _convention(graph_repo, "base-rule", base)
        await _convention(graph_repo, "branch-rule", over)

        assert await _names(graph_repo, "api/x.py", [PID, OVERLAY]) == {
            "base-rule", "branch-rule",
        }


@pytest.mark.integration
@pytest.mark.asyncio
class TestABranchOnlyFileIsReached:
    """Named by `ai-council-f1` as the acceptance for the LOSS half, and it is
    not the same question as speed: fixing only the addressing makes delivery
    fast and still wrong, with no observable symptom left to notice it by."""

    async def test_it_receives_a_rule_the_base_line_does_not_have(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        await _entity(graph_repo, PID, "api/old.py")
        branch_only = await _entity(graph_repo, OVERLAY, "api/brand-new.py")
        await _convention(graph_repo, "branch-rule", branch_only)

        on_branch = await _names(graph_repo, "api/brand-new.py", [PID, OVERLAY])
        on_base = await _names(graph_repo, "api/brand-new.py")

        assert on_branch == {"branch-rule"}
        assert on_base == set(), (
            "the base line must not see a rule bound to a node that exists only "
            "in an overlay — that is the leak B4.1.c forbids"
        )
