"""An entity inside a file speaks for itself AND for what holds it — its enclosing code, its file and
the file's modules (amendment to ADR-186, 2026-10-27).

The path roads (the Read/Edit hook, a brief or `check_conventions_before_editing` by path) deliver a
file's own rules and knowledge AND those of everything it defines. The entity roads (`brief_me_on` and
`explore_entity` by name) answered for the entity alone, so the same code, asked about by its class
name, carried LESS. Measured 2026-10-27 on keycloak (`knowledge/note/8c78851ce7374f6e95e88c81f5ac2622`):
`brief_me_on("DefaultBruteForceProtector")` answered "No saved knowledge for this entity", and the same
brief by the class's file path carried tickets #52757, #53249 and five more — bound by the pattern
`…/DefaultBruteForceProtector.java` to the `:File` and its `java_file` module, the two things that HOLD
the class.

What holds an entity: the chain up its containment edges (`file_scope.CONTENT_EDGES`) to the nearest
file-level holder — a `:File`, or a module MAPPED_TO one — that file, and every module mapped to it.
Not above the file: a directory or a package is not walked into or out of (ADR-186 holds). And down,
as a file does: a class speaks for its methods too. Three of the seven keycloak tickets — #52757
first among them — are bound to the class's METHODS (`…DefaultBruteForceProtector.failure`, the
pattern `…DefaultBruteForceProtector.`), measured on the stand the same day; holders alone left them out.

And the target's OWN entries come first. A holder's entry is about the whole file; on a large module
such entries outnumber and outscore an entry about one class (a narrow file-level entry gets +2 for
breadth, a class entry bound to 100 methods −2), and the brief reads a capped candidate set before it
ranks. Tiered at the read: the target's entries, then its holders'.

Fixture: the graph `test_a_file_speaks_for_what_it_defines_neo4j.py` seeds — the shape the real
producers write for Java, TypeScript and Python — plus entries on the file itself.
"""
from __future__ import annotations

from collections.abc import AsyncGenerator
from unittest.mock import patch

import pytest
import pytest_asyncio
from graph_service.domain import conventions, entity
from graph_service.domain.knowledge import reads as knowledge_reads
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase
from testcontainers.community.neo4j import Neo4jContainer

from tests.integration.test_a_file_speaks_for_what_it_defines_neo4j import (
    DIRECTORY,
    JAVA,
    JAVA_CLASS,
    JAVA_METHOD,
    PID,
    PY_CLASS,
    TS_CLASS,
    TS_MODULE,
    TWIN_CLASS,
    _file,
    _seed,
    _titles,
)
from tests.scale_profile import ENTRIES_DOCUMENTING_ONE_ENTITY, HEADROOM


async def _entry(
    repo: Neo4jRepository, title: str, target: str, *, kind: str = "note", at: str = "2026-09-30T00:00:00",
) -> None:
    await repo.query(
        "MERGE (k:Entity:KnowledgeEntry {fqn: $k}) "
        "SET k.project_id = $pid, k.title = $title, k.type = $kind, k.content = 'body', "
        "    k.format = 'markdown', k.updated_at = $at, k.created_at = $at "
        "WITH k MATCH (n:Entity {fqn: $target}) MERGE (k)-[r:DOCUMENTS]->(n) SET r.patterns = [$title]",
        k=f"{PID}::knowledge/note/{title}", pid=PID, title=title, kind=kind, at=at, target=target,
    )


@pytest_asyncio.fixture
async def graph_repo(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
    driver = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        try:
            await _seed(repo)
            # The keycloak shape: an entry bound to the FILE the class is in, newer than the class's own
            # entry and of a kind the ranker scores higher — so only the tier can put the class first.
            await _entry(repo, "k-java-file", _file(JAVA), kind="decision", at="2026-10-20T00:00:00")
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


def _entity_rules(rows: list[dict[str, object]]) -> set[str]:
    return {str(r.get("name")) for r in rows if r.get("scope") == "entity"}


@pytest.mark.integration
@pytest.mark.asyncio
class TestWhatHoldsAnEntity:
    async def test_a_class_brief_carries_the_knowledge_of_its_file_and_its_methods(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The keycloak case: entries on the file and on the class's methods, the question about the class."""
        entries = await knowledge_reads.get_knowledge_for_briefing(graph_repo, PID, JAVA_CLASS)

        assert _titles(entries) == {"k-java-class", "k-java-method", "k-java-file"}

    @pytest.mark.parametrize(("klass", "expected"), [
        (TS_CLASS, {"k-ts-module", "k-ts-method"}), (PY_CLASS, {"k-py-module", "k-py-method"}),
    ], ids=["typescript", "python"])
    async def test_a_class_brief_carries_the_knowledge_of_its_module_in_every_language(
        self, graph_repo: Neo4jRepository, klass: str, expected: set[str],
    ) -> None:
        entries = await knowledge_reads.get_knowledge_for_briefing(graph_repo, PID, klass)

        assert _titles(entries) == expected

    async def test_a_class_brief_carries_the_rules_of_its_module_and_its_methods(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        rules = await conventions.get_conventions_for_entity(graph_repo, PID, JAVA_CLASS)

        assert _entity_rules(rules) == {"java-class-rule", "java-module-rule", "java-method-rule"}

    async def test_a_method_speaks_for_its_class_and_its_file(self, graph_repo: Neo4jRepository) -> None:
        rules = await conventions.get_conventions_for_entity(graph_repo, PID, JAVA_METHOD)
        entries = await knowledge_reads.get_knowledge_for_briefing(graph_repo, PID, JAVA_METHOD)

        assert _entity_rules(rules) == {"java-method-rule", "java-class-rule", "java-module-rule"}
        assert _titles(entries) == {"k-java-method", "k-java-class", "k-java-file"}

    async def test_explore_entity_of_a_class_carries_its_file_s_knowledge(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        explored = await entity.get_entity_context(graph_repo, PID, JAVA_CLASS)

        assert "k-java-file" in _titles(explored["knowledge"])

    async def test_the_target_s_own_entry_comes_before_its_file_s(self, graph_repo: Neo4jRepository) -> None:
        """Both reads tier: the brief's and the context read `explore_entity` takes."""
        for read in (knowledge_reads.get_knowledge_for_briefing, knowledge_reads.get_knowledge_for_entity):
            titles = [str(e["title"]) for e in await read(graph_repo, PID, JAVA_CLASS)]

            assert titles.index("k-java-class") < titles.index("k-java-file"), (read.__name__, titles)

    async def test_a_twin_file_holds_nothing_of_another(self, graph_repo: Neo4jRepository) -> None:
        """The control: the twin class in a file of the same name elsewhere gets its own rule and
        nothing of the first file's."""
        rules = await conventions.get_conventions_for_entity(graph_repo, PID, TWIN_CLASS)
        entries = await knowledge_reads.get_knowledge_for_briefing(graph_repo, PID, TWIN_CLASS)

        assert _entity_rules(rules) == {"twin-rule"}
        assert _titles(entries) == {"k-twin"}

    async def test_a_directory_still_speaks_for_itself_alone(self, graph_repo: Neo4jRepository) -> None:
        """ADR-186 holds: nothing above the file is a holder, and a directory expands into nothing."""
        rules = await conventions.get_conventions_for_entity(graph_repo, PID, DIRECTORY)

        assert _entity_rules(rules) == {"directory-rule"}


#: Entries bound to one module, at ten times the most entries measured on one entity
#: (`tests/scale_profile.ENTRIES_DOCUMENTING_ONE_ENTITY`): far past the brief's candidate cap.
HOLDER_ENTRIES = HEADROOM * ENTRIES_DOCUMENTING_ONE_ENTITY


@pytest.mark.integration
@pytest.mark.asyncio
async def test_a_class_s_own_entry_survives_ten_times_the_entries_its_module_holds(
    graph_repo: Neo4jRepository,
) -> None:
    """The capped candidate read must not drop the target's entry for its module's: every module
    entry here is newer than the class's own, so a cap taken by recency alone would cut it."""
    await graph_repo.query(
        "MATCH (m:Entity {fqn: $module}) "
        "UNWIND range(1, $n) AS i "
        "CREATE (k:Entity:KnowledgeEntry {fqn: $pid + '::knowledge/note/module-' + toString(i), "
        "  project_id: $pid, title: 'module-' + toString(i), type: 'decision', content: 'body', "
        "  format: 'markdown', created_at: '2026-10-25T00:00:00', updated_at: '2026-10-25T00:00:00'}) "
        "CREATE (k)-[:DOCUMENTS {patterns: ['module']}]->(m)",
        module=TS_MODULE, n=HOLDER_ENTRIES, pid=PID,
    )
    await _entry(graph_repo, "k-ts-class", TS_CLASS, kind="changelog", at="2026-01-01T00:00:00")

    for read in (knowledge_reads.get_knowledge_for_briefing, knowledge_reads.get_knowledge_for_entity):
        titles = [str(e["title"]) for e in await read(graph_repo, PID, TS_CLASS)]

        # The class's entry and its method's are both about the target; every module entry comes after.
        assert set(titles[:2]) == {"k-ts-class", "k-ts-method"}, (read.__name__, titles[:3])
