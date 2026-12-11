"""A file path reaches the rules and the knowledge bound to what the file defines, in every language (ADR-186).

Measured 2026-09-30 on the stand: an entity rule bound to a Keycloak Java class reached neither
``check_conventions_before_editing`` nor ``brief_me_on`` by the file's path, and both said the file
had nothing — while ``explore_entity`` on the class showed the rule. Every test of the delivery roads
was green, because every fixture was Python: a Python module's FQN is its path with dots, so the
candidate the review road built for it matched by coincidence. In Java the module is named by the
PATH (``java_file/<repo>/<path>``), the review road's ``/<path>`` suffix matched the file AND its
module, and "exactly one per layer" then answered nothing; the hook's road looked for a
``python_module`` and never below what it found; ``brief_me_on`` read the one entity it resolved.

So the graph here is the shape the real producers write — read off a real L0 + L1 + L3 run of each
language (`tests/unit/test_plugins/test_every_code_entity_is_reachable_from_its_file.py` holds that
shape for every language, which is what keeps this fixture honest):

    File     -[:DEFINES]->    Class     -[:HAS_METHOD]-> Function
    <module> -[:MAPPED_TO]->  File      (java_file, ts_module, python_module — three FQN shapes)
    <module> -[:DEFINES]->    Class     (Java; Python and TypeScript modules define nothing)

Python is the positive control: its module-bound rule reached the file before the fix and must
still. Its method-bound rule did not — ``HAS_METHOD`` was walked by no delivery road.
"""
from __future__ import annotations

import json
import re
import time
from collections.abc import AsyncGenerator
from pathlib import Path
from unittest.mock import patch

import pytest
import pytest_asyncio
from graph_service.domain import context, conventions, entity
from graph_service.domain.knowledge import reads as knowledge_reads
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase
from testcontainers.community.neo4j import Neo4jContainer

from tests.scale_profile import FILE_CONTENTS_LARGEST, HEADROOM

PID = "11111111-1111-1111-1111-111111111111"
OTHER_PID = "99999999-9999-9999-9999-999999999999"
REPO = "ai-council"
ROOTS = (REPO,)

JAVA = "services/auth/src/main/java/org/acme/Gzip.java"
JAVA_TWIN = "services/other/src/main/java/org/acme/Gzip.java"
TS = "ui/src/app/Widget.tsx"
PY = "services/api/routes.py"


@pytest_asyncio.fixture
async def graph_repo(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
    driver = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        try:
            await _seed(repo)
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


def _file(path: str) -> str:
    return f"{PID}::file/{REPO}/{path}"


async def _node(repo: Neo4jRepository, labels: str, fqn: str, **props: str) -> None:
    await repo.query(
        f"MERGE (n:Entity:{labels} {{fqn: $fqn}}) SET n.project_id = $pid, n += $props",
        fqn=fqn, pid=PID, props=props,
    )


async def _edge(repo: Neo4jRepository, source: str, edge: str, target: str) -> None:
    await repo.query(
        f"MATCH (a:Entity {{fqn: $a}}), (b:Entity {{fqn: $b}}) MERGE (a)-[:{edge}]->(b)",
        a=source, b=target,
    )


async def _a_file(repo: Neo4jRepository, path: str, module: str, labels: str, klass: str, method: str) -> None:
    """One source file as L0 + L1 + L3 leave it."""
    stored = f"{REPO}/{path}"
    await _node(repo, "File", _file(path), path=stored, name=path.rsplit("/", 1)[-1])
    await _node(repo, f"CodeModule:{labels}", module, path=stored)
    await _node(repo, "Class", klass, file_path=stored)
    await _node(repo, "Function", method, file_path=stored)
    await _edge(repo, module, "MAPPED_TO", _file(path))
    await _edge(repo, _file(path), "DEFINES", klass)
    await _edge(repo, klass, "HAS_METHOD", method)


async def _rule(repo: Neo4jRepository, name: str, target: str, project_id: str = PID) -> None:
    await repo.query(
        "MERGE (c:Convention {fqn: $cfqn}) "
        "SET c.project_id = $pid, c.name = $name, c.enabled = 'true', c.scope = 'entity', "
        "    c.severity = 'must', c.description = 'body of ' + $name, c.category = 'code', "
        "    c.content_hash = 'h' "
        "WITH c MATCH (n:Entity {fqn: $target}) MERGE (c)-[:APPLIES_TO]->(n)",
        cfqn=f"{project_id}::convention/{name}", pid=project_id, name=name, target=target,
    )


async def _entry(repo: Neo4jRepository, title: str, target: str) -> None:
    await repo.query(
        "MERGE (k:Entity:KnowledgeEntry {fqn: $k}) "
        "SET k.project_id = $pid, k.title = $title, k.type = 'note', k.content = 'body', "
        "    k.format = 'markdown', k.updated_at = '2026-09-30T00:00:00', "
        "    k.created_at = '2026-09-30T00:00:00' "
        "WITH k MATCH (n:Entity {fqn: $target}) MERGE (k)-[r:DOCUMENTS]->(n) SET r.patterns = [$title]",
        k=f"{PID}::knowledge/note/{title}", pid=PID, title=title, target=target,
    )


JAVA_MODULE = f"{PID}::java_file/{REPO}/{JAVA}"
JAVA_CLASS = f"{PID}::java_class/org.acme.Gzip"
JAVA_METHOD = f"{PID}::java_function/org.acme.Gzip.encode"
TS_MODULE = f"{PID}::ts_module/{REPO}.ui.src.app.Widget"
TS_CLASS = f"{PID}::ts_class/{REPO}.ui.src.app.Widget.Widget"
TS_METHOD = f"{PID}::ts_function/{REPO}.ui.src.app.Widget.Widget.render"
PY_MODULE = f"{PID}::python_module/{REPO}.services.api.routes"
PY_CLASS = f"{PID}::python_class/{REPO}.services.api.routes.Router"
PY_METHOD = f"{PID}::python_function/{REPO}.services.api.routes.Router.get"
TWIN_CLASS = f"{PID}::java_class/org.acme.other.Gzip"
DIRECTORY = f"{PID}::directory/{REPO}/services/auth"

JAVA_RULES = {"java-module-rule", "java-class-rule", "java-method-rule"}
TS_RULES = {"ts-module-rule", "ts-class-rule", "ts-method-rule"}
PY_RULES = {"py-module-rule", "py-method-rule"}
JAVA_KNOWLEDGE = {"k-java-class", "k-java-method"}
TS_KNOWLEDGE = {"k-ts-module", "k-ts-method"}
PY_KNOWLEDGE = {"k-py-module", "k-py-method"}


async def _seed(repo: Neo4jRepository) -> None:
    await _a_file(repo, JAVA, JAVA_MODULE, "JavaFile", JAVA_CLASS, JAVA_METHOD)
    await _edge(repo, JAVA_MODULE, "DEFINES", JAVA_CLASS)  # a Java module defines its classes too
    await _a_file(repo, TS, TS_MODULE, "TSModule", TS_CLASS, TS_METHOD)
    await _a_file(repo, PY, PY_MODULE, "PythonModule", PY_CLASS, PY_METHOD)
    await _a_file(
        repo, JAVA_TWIN, f"{PID}::java_file/{REPO}/{JAVA_TWIN}", "JavaFile",
        TWIN_CLASS, f"{PID}::java_function/org.acme.other.Gzip.encode",
    )
    await _node(repo, "Directory", DIRECTORY, path=f"{REPO}/services/auth")
    await _edge(repo, DIRECTORY, "CONTAINS", _file(JAVA))

    for name, target in (
        ("java-module-rule", JAVA_MODULE), ("java-class-rule", JAVA_CLASS),
        ("java-method-rule", JAVA_METHOD),
        ("ts-module-rule", TS_MODULE), ("ts-class-rule", TS_CLASS), ("ts-method-rule", TS_METHOD),
        ("py-module-rule", PY_MODULE), ("py-method-rule", PY_METHOD),
        ("twin-rule", TWIN_CLASS), ("directory-rule", DIRECTORY),
    ):
        await _rule(repo, name, target)
    # Another project's rule on this project's class: the CONVENTION end never widens (§9).
    await _rule(repo, "foreign-rule", JAVA_CLASS, project_id=OTHER_PID)

    for title, target in (
        ("k-java-class", JAVA_CLASS), ("k-java-method", JAVA_METHOD),
        ("k-ts-module", TS_MODULE), ("k-ts-method", TS_METHOD),
        ("k-py-module", PY_MODULE), ("k-py-method", PY_METHOD),
        ("k-twin", TWIN_CLASS),
    ):
        await _entry(repo, title, target)


def _names(rows: list[dict[str, object]]) -> set[str]:
    return {str(r.get("name")) for r in rows}


def _titles(rows: list[dict[str, object]]) -> set[str]:
    return {str(r.get("title")) for r in rows}


@pytest.mark.integration
@pytest.mark.asyncio
class TestThePathRoadOfTheReviewRunner:
    """``GetConventionsForPath(s)`` — review, task workspace, a brief of a place."""

    @pytest.mark.parametrize("roots", [(), ROOTS], ids=["no-roots", "roots"])
    async def test_each_language_gets_what_its_file_defines(
        self, graph_repo: Neo4jRepository, roots: tuple[str, ...],
    ) -> None:
        answer = await conventions.get_conventions_for_paths(
            graph_repo, PID, [JAVA, TS, PY], repo_roots=roots,
        )

        assert _names(answer[JAVA]) == JAVA_RULES
        assert _names(answer[TS]) == TS_RULES
        assert _names(answer[PY]) == PY_RULES

    async def test_a_tail_two_files_share_answers_nothing(self, graph_repo: Neo4jRepository) -> None:
        """``org/acme/Gzip.java`` names two files; neither one's rules may arrive for it."""
        answer = await conventions.get_conventions_for_paths(
            graph_repo, PID, ["org/acme/Gzip.java"], repo_roots=ROOTS,
        )

        assert _names(answer["org/acme/Gzip.java"]) == set()


@pytest.mark.integration
@pytest.mark.asyncio
class TestTheContextRoadOfTheHookAndCheckConventions:
    """``GetContextForPath`` — the Read/Edit hook and ``check_conventions_before_editing``."""

    @pytest.mark.parametrize(
        ("spelling", "roots"),
        [
            pytest.param(f"{REPO}/{{path}}", (), id="repo-prefixed-as-the-hook-sends"),
            pytest.param("{path}", ROOTS, id="repo-relative-with-roots"),
            pytest.param("{path}", (), id="repo-relative-without-roots"),
        ],
    )
    @pytest.mark.parametrize(
        ("path", "rules", "entries"),
        [
            pytest.param(JAVA, JAVA_RULES, JAVA_KNOWLEDGE, id="java"),
            pytest.param(TS, TS_RULES, TS_KNOWLEDGE, id="typescript"),
            pytest.param(PY, PY_RULES, PY_KNOWLEDGE, id="python-control"),
        ],
    )
    async def test_rules_and_knowledge_of_what_the_file_defines_arrive(
        self, graph_repo: Neo4jRepository, spelling: str, roots: tuple[str, ...],
        path: str, rules: set[str], entries: set[str],
    ) -> None:
        result = await context.get_context_for_path(
            graph_repo, PID, spelling.format(path=path), repo_roots=roots,
        )

        assert _names(result["conventions"]) == rules
        assert _titles(result["knowledge"]) == entries
        # Smells and findings are keyed by the project's own spelling of the path.
        assert result["entity_fqn"] in {JAVA_MODULE, TS_MODULE, PY_MODULE}

    @pytest.mark.parametrize("path", [JAVA, TS, PY])
    async def test_an_absolute_path_gets_nothing_by_what_its_end_looks_like(
        self, graph_repo: Neo4jRepository, path: str,
    ) -> None:
        """The hook and `mcp_server.caller_paths` ask git and send a path from a repository's root."""
        result = await context.get_context_for_path(graph_repo, PID, f"/work/{REPO}/{path}", repo_roots=ROOTS)

        assert _names(result["conventions"]) == set()
        assert _titles(result["knowledge"]) == set()

    async def test_an_entry_on_two_things_the_file_defines_is_one_candidate(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """`knowledge_candidates` counts ENTRIES, and it counted (entry, entity) pairs. A file speaks
        for its class and methods too since ADR-186, so one entry documenting both counted twice —
        measured 2026-09-30 on the stand's keycloak file: 10 counted, 2 entries. The count is what
        "N of M delivered" and check_conventions' bound set are read against."""
        await graph_repo.query(
            "MATCH (k:KnowledgeEntry {fqn: $k}), (m:Entity {fqn: $method}) MERGE (k)-[:DOCUMENTS]->(m)",
            k=f"{PID}::knowledge/note/k-java-class", method=JAVA_METHOD,
        )

        result = await context.get_context_for_path(graph_repo, PID, f"{REPO}/{JAVA}")

        assert _titles(result["knowledge"]) == JAVA_KNOWLEDGE
        assert result["knowledge_candidates"] == len(JAVA_KNOWLEDGE)

    async def test_the_python_module_rule_arrives_as_it_always_did(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The known-answer row: green on the code before ADR-186 and after it. Were it red, the
        fixture — not the delivery — would be what the other tests here measure."""
        result = await context.get_context_for_path(graph_repo, PID, f"{REPO}/{PY}")

        assert "py-module-rule" in _names(result["conventions"])
        assert "k-py-module" in _titles(result["knowledge"])

    async def test_a_twin_file_does_not_answer_for_its_neighbour(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        result = await context.get_context_for_path(graph_repo, PID, f"{REPO}/{JAVA}")

        assert "twin-rule" not in _names(result["conventions"])
        assert "k-twin" not in _titles(result["knowledge"])


@pytest.mark.integration
@pytest.mark.asyncio
class TestTheEntityRoadsOfBriefAndExplore:
    """``brief_me_on`` resolves a path to the ``:File`` and asks by its FQN; ``explore_entity``
    asks by any FQN. A file — its node or its module — speaks for what it defines."""

    @pytest.mark.parametrize("anchor", [_file(JAVA), JAVA_MODULE], ids=["file-node", "module"])
    async def test_a_brief_of_a_java_file_carries_its_class_and_method(
        self, graph_repo: Neo4jRepository, anchor: str,
    ) -> None:
        rules = await conventions.get_conventions_for_entity(graph_repo, PID, anchor)
        entries = await knowledge_reads.get_knowledge_for_briefing(graph_repo, PID, anchor)

        assert {r["name"] for r in rules if r.get("scope") == "entity"} == JAVA_RULES
        assert _titles(entries) == JAVA_KNOWLEDGE

    async def test_explore_entity_of_a_file_carries_what_it_defines(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        explored = await entity.get_entity_context(graph_repo, PID, _file(TS))

        assert _names(explored["conventions"]) == TS_RULES
        assert _titles(explored["knowledge"]) == TS_KNOWLEDGE

    async def test_a_class_speaks_for_its_methods_and_what_holds_it(self, graph_repo: Neo4jRepository) -> None:
        """A class expands into what it defines, as a file does, and reaches what holds it — its module
        here (amendment of 2026-10-27, `test_an_entity_in_a_file_speaks_for_what_holds_it_neo4j.py`).
        Until then a class spoke for itself alone, and its method's rule stayed out."""
        rules = await conventions.get_conventions_for_entity(graph_repo, PID, JAVA_CLASS)

        assert {r["name"] for r in rules if r.get("scope") == "entity"} == {
            "java-class-rule", "java-module-rule", "java-method-rule",
        }

    async def test_a_directory_is_not_expanded_into_its_subtree(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        rules = await conventions.get_conventions_for_entity(graph_repo, PID, DIRECTORY)
        entries = await knowledge_reads.get_knowledge_for_briefing(graph_repo, PID, DIRECTORY)

        assert {r["name"] for r in rules if r.get("scope") == "entity"} == {"directory-rule"}
        assert _titles(entries) == set()


def _hook_attempt_seconds() -> float:
    """How long the Read hook waits for one answer — read from where the hook program takes it, so the
    budget below is the one production gives, not a number picked here: the `timeout` of the `config.json`
    the hook package ships, else the program's own default for ``AI_COUNCIL_TIMEOUT``
    (`council-hooks/src/config.rs`)."""
    root = Path(__file__).resolve().parents[2]
    source = (root / "council-hooks/src/config.rs").read_text(encoding="utf-8")
    match = re.search(r'setting\("AI_COUNCIL_TIMEOUT", "timeout", "(\d+(?:\.\d+)?)"\)', source)
    assert match, "the hook's per-attempt timeout moved — re-read it where the program defines it"
    shipped = json.loads((root / "scripts/hooks/ai-council-conventions/config.json").read_text(encoding="utf-8"))
    return float(shipped.get("timeout") or match.group(1))


#: The share of the hook's per-attempt timeout one delivery may take on the stand at ten times the
#: profile: production answered 3.7 times slower than the stand (ADR-169, 5.1 s against 1.38 s a
#: file), so the stand must leave that much room and more.
HOOK_SHARE = 0.25
#: Warm calls timed; the fastest is the road's own cost. Noise — the neighbours on a shared machine,
#: a garbage collection — only ever adds time, so the minimum is the honest estimate.
TIMED_CALLS = 3


async def _a_populated_file(repo: Neo4jRepository, name: str, population: int) -> tuple[str, str]:
    """One PHP file defining ``population`` entities, classes and their methods, with a rule and an
    entry on the last method of the last class. Returns the stored path and the file's FQN."""
    classes = 79 if population >= 7_900 else 10
    methods = population // classes - 1
    assert classes * (methods + 1) == population
    stored = f"{REPO}/services/big/src/{name}.php"
    file_fqn = f"{PID}::file/{stored}"
    module = f"{PID}::php_file/Big.{name}"
    await _node(repo, "File", file_fqn, path=stored, name=f"{name}.php")
    await _node(repo, "CodeModule:PHPFile", module, path=stored)
    await _edge(repo, module, "MAPPED_TO", file_fqn)
    await repo.query(
        "MATCH (f:Entity {fqn: $file}) UNWIND range(0, $classes - 1) AS c "
        "CREATE (f)-[:DEFINES]->(k:Entity:Class {fqn: $pid + '::php_class/' + $name + '.C' + toString(c), "
        "  project_id: $pid, name: 'C' + toString(c)}) "
        "WITH k UNWIND range(1, $methods) AS m "
        "CREATE (k)-[:HAS_METHOD]->(:Entity:Function {fqn: k.fqn + '.m' + toString(m), "
        "  project_id: $pid, name: 'm' + toString(m)})",
        file=file_fqn, classes=classes, methods=methods, pid=PID, name=name,
    )
    deepest = f"{PID}::php_class/{name}.C{classes - 1}.m{methods}"
    await _rule(repo, f"{name}-method-rule", deepest)
    await _entry(repo, f"k-{name}-method", deepest)
    return stored, file_fqn


async def _statements(repo: Neo4jRepository, stored: str) -> int:
    """How many statements the hook's road sends the store for one file."""
    real = repo.query
    sent = 0

    async def counting(cypher: str, **params: object) -> list[dict[str, object]]:
        nonlocal sent
        sent += 1
        return await real(cypher, **params)

    with patch.object(repo, "query", counting):
        await context.get_context_for_path(repo, PID, stored)
    return sent


@pytest.mark.integration
@pytest.mark.asyncio
async def test_a_file_ten_times_the_most_populated_one_is_delivered_within_the_hooks_budget(
    graph_repo: Neo4jRepository,
) -> None:
    """Every road now reads rules and knowledge for everything a file defines, so a road's volume
    is the file's population. Ten times the most populated file on the stand
    (`FILE_CONTENTS_LARGEST`: 790, an HTMLPurifier bundle): 7 900 entities, a rule and an entry on
    the last method of the last class. Both arrive on the hook's road and on the brief's, and the
    hook's road answers inside the share of its own timeout that production can afford.

    What it does not measure: the FIRST call on a fresh store. That one compiles every plan of the
    road and warms the page cache — 1.75 s here against 0.1 s warm (2026-10-06) — and production's
    hook never meets it, because graph-service answers every Read. Timed cold, this test went red
    on every loaded shared machine whatever the code did (1.97-2.46 s at load 7-10, with and
    without the change under test; `knowledge/note/8d20e2466561412db91bd8b18b7d7175`). So the road
    is warmed on a file a tenth the size, and the deadline holds the fastest of three warm calls.

    The deadline alone cannot tell a slow machine from a road that grew: the second assertion is
    structural. The road sends the store as many statements for 7 900 entities as for 790 — a
    round trip per entity (the shape that read rules one file at a time for 23 minutes, ADR-169)
    fails it on any machine. Seen red 2026-10-06 on a copy of graph-service whose road asked for
    knowledge one entity at a time: 802 statements for the tenth, 7 912 here, 44 s a warm call. The
    real road: 11 and 11, 0.14 s.

    Seen red before ADR-186: neither road walked ``HAS_METHOD``, so the method's rule and entry
    reached neither, at any size.
    """
    population = FILE_CONTENTS_LARGEST * HEADROOM
    stored, file_fqn = await _a_populated_file(graph_repo, "Bundle", population)
    control, _ = await _a_populated_file(graph_repo, "Tenth", population // HEADROOM)

    await context.get_context_for_path(graph_repo, PID, control)  # the plans, compiled once
    asked_for_a_tenth = await _statements(graph_repo, control)
    asked = await _statements(graph_repo, stored)
    result = await context.get_context_for_path(graph_repo, PID, stored)
    spent = []
    for _ in range(TIMED_CALLS):
        started = time.monotonic()
        await context.get_context_for_path(graph_repo, PID, stored)
        spent.append(time.monotonic() - started)
    brief_rules = await conventions.get_conventions_for_entity(graph_repo, PID, file_fqn)
    brief_entries = await knowledge_reads.get_knowledge_for_briefing(graph_repo, PID, file_fqn)

    print(  # noqa: T201
        f"\n{population} entities in one file: {asked} statements ({asked_for_a_tenth} for a tenth), "
        f"warm answers in {', '.join(f'{x:.2f}' for x in spent)} s",
    )
    assert "Bundle-method-rule" in _names(result["conventions"])
    assert "k-Bundle-method" in _titles(result["knowledge"])
    assert "Bundle-method-rule" in {r["name"] for r in brief_rules}
    assert "k-Bundle-method" in _titles(brief_entries)
    assert asked == asked_for_a_tenth, (
        f"the road sent {asked} statements for {population} entities and {asked_for_a_tenth} for "
        f"{population // HEADROOM}: its round trips grow with the file"
    )
    budget = HOOK_SHARE * _hook_attempt_seconds()
    assert min(spent) < budget, f"{population} entities took {min(spent):.2f} s at best against {budget:.2f} s"
