"""The rules of many paths in one read — and at ten times the largest measured volume.

Production, 2026-09-25: a review of 270 files read its rules one file at a time, ~5 s a file, 23
minutes before the first reviewer call (``knowledge/note/051d7b472a7d44108d09078435d2c47b``).
Measured on the stand's mirror of the same repository (2026-09-26, 10 files): 1.38 s a file,
86 % of it ONE query — the parent chain found the file by a regex over every entity's fqn
(``f.fqn =~ '.*path.*'``), which no index can serve. Every file also re-read the project's
project and path rules once per entity it resolved to.

`get_conventions_for_paths` answers for a batch: the files are resolved by one index-backed
query, the rules bound to them (or to anything they contain) by one more, each entity-scope rule
is evaluated live against the whole batch once, and the project and path rules are read once.
`get_conventions_for_path` is that function with one path, so the two roads cannot drift.

Real Neo4j, because the claims are about what Cypher returns and how it is planned.
"""
from __future__ import annotations

import json
import re
import time
from collections.abc import AsyncGenerator
from types import SimpleNamespace
from typing import Any, LiteralString, cast
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_proto.ai_council.graph.v1 import (
    ConventionsForPathsRequest,
    DomainJsonResponse,
)
from ai_council_shared.grpc_client import DEFAULT_GRPC_TIMEOUT_S
from graph_service.domain import conventions as conv
from graph_service.domain import file_scope
from graph_service.domain.conventions import (
    _build_match_cypher,
    get_conventions_for_path,
    get_conventions_for_paths,
)
from graph_service.domain.pattern_matching import normalize_pattern_for_match
from graph_service.repository import Neo4jRepository
from graph_service.servicer import GraphServiceImpl
from neo4j import AsyncGraphDatabase
from review_service.rules_reader import RULES_READ_CHUNK, ReviewRuleSetReader, RuleSet
from testcontainers.community.neo4j import Neo4jContainer

from tests.scale_profile import (
    BIG_CRM,
    FILE_CONTENTS_MEAN,
    HEADROOM,
    cyrillic_share,
    entity_rule_conditions,
    rule_text,
    world_path,
)

PID = "11111111-1111-1111-1111-111111111111"
OVERLAY = f"{PID}::overlay/branch/r1/feat-x"
REPO_SEGMENT = "ai-council"
REVIEW = ("authoring", "review", "both")


@pytest_asyncio.fixture
async def graph_repo(
    neo4j_container: Neo4jContainer,
) -> AsyncGenerator[Neo4jRepository, None]:
    uri = neo4j_container.get_connection_url()
    driver = AsyncGraphDatabase.driver(uri, auth=("neo4j", "password"))
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        # The schema is production's, applied once by `neo4j_container` (conftest): the
        # plan under test pins the TEXT index, and a test that made its own indexes would
        # measure a schema nobody ships.
        await repo.query("MATCH (n) DETACH DELETE n")
        try:
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


async def _file(repo: Neo4jRepository, scope: str, path: str) -> str:
    fqn = f"{scope}::file/{REPO_SEGMENT}/{path}"
    await repo.query(
        "MERGE (n:Entity:File {fqn: $fqn}) SET n.project_id = $pid, n.path = $path, "
        "n.name = $name",
        fqn=fqn, pid=scope, path=f"{REPO_SEGMENT}/{path}", name=path.rsplit("/", 1)[-1],
    )
    return fqn


async def _class_in(repo: Neo4jRepository, scope: str, file_fqn: str, name: str) -> str:
    fqn = f"{scope}::php_class/{REPO_SEGMENT}.{name}"
    await repo.query(
        "MATCH (f:Entity {fqn: $file}) "
        "MERGE (c:Entity:Class {fqn: $fqn}) SET c.project_id = $pid, c.name = $name "
        "MERGE (f)-[:DEFINES]->(c)",
        file=file_fqn, fqn=fqn, pid=scope, name=name,
    )
    return fqn


async def _rule(
    repo: Neo4jRepository,
    name: str,
    *,
    scope: str,
    bound_to: str = "",
    conditions: dict[str, Any] | None = None,
    globs: list[str] | None = None,
    audience: str = "authoring",
    draft_owner: str = "",
    text: str = "d",
) -> None:
    await repo.query(
        "MERGE (c:Convention {fqn: $cfqn}) "
        "SET c.project_id = $pid, c.name = $name, c.enabled = 'true', c.scope = $scope, "
        "    c.severity = 'must', c.category = 'code', c.description = $text, "
        "    c.content_hash = $hash, c.audience = $audience, "
        "    c.binding_conditions = $bc, c.path_globs = $globs, "
        "    c.is_draft = $draft, c.draft_owner_id = $owner",
        cfqn=f"{PID}::convention/{name}", pid=PID, name=name, scope=scope, text=text,
        hash=f"h-{name}", audience=audience,
        bc=json.dumps(conditions) if conditions else None,
        globs=json.dumps(globs) if globs else None,
        draft="true" if draft_owner else "false", owner=draft_owner or None,
    )
    if bound_to:
        await repo.query(
            "MATCH (c:Convention {fqn: $cfqn}), (n:Entity {fqn: $tfqn}) "
            "MERGE (c)-[:APPLIES_TO]->(n)",
            cfqn=f"{PID}::convention/{name}", tfqn=bound_to,
        )


def _names(rows: list[dict[str, Any]]) -> set[str]:
    return {r["name"] for r in rows}


async def _world(repo: Neo4jRepository) -> None:
    """Every road a rule takes to a file, one file per road."""
    bound = await _file(repo, PID, "src/bound.php")
    holder = await _file(repo, PID, "src/holder.php")
    klass = await _class_in(repo, PID, holder, "Holder")
    await _file(repo, PID, "src/plain.php")
    branch_only = await _file(repo, OVERLAY, "src/new.php")

    await _rule(repo, "on-the-file", scope="entity", bound_to=bound)
    await _rule(repo, "on-a-class-inside", scope="entity", bound_to=klass)
    await _rule(
        repo, "live-on-the-branch", scope="entity",
        conditions={"operator": "OR", "conditions": [
            {"type": "fqn_match", "pattern": "src/new.php"},
        ]},
    )
    await _rule(repo, "path-src", scope="path", globs=["src/**"])
    await _rule(repo, "path-elsewhere", scope="path", globs=["docs/**"])
    await _rule(repo, "project-wide", scope="project")
    await _rule(repo, "for-review-only", scope="project", audience="review")
    await _rule(repo, "someone-else-s-draft", scope="entity", bound_to=bound,
                draft_owner="another-user")
    assert branch_only


@pytest.mark.integration
@pytest.mark.asyncio
class TestEveryRoadArrivesInOneRead:
    async def test_each_path_gets_exactly_its_rules(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        await _world(graph_repo)
        paths = ["src/bound.php", "src/holder.php", "src/plain.php", "src/new.php"]
        answer = await get_conventions_for_paths(
            graph_repo, PID, paths, scopes=[PID, OVERLAY], audiences=REVIEW,
        )

        common = {"path-src", "project-wide", "for-review-only"}
        assert _names(answer["src/bound.php"]) == {"on-the-file", *common}
        assert _names(answer["src/holder.php"]) == {"on-a-class-inside", *common}
        assert _names(answer["src/plain.php"]) == common
        assert _names(answer["src/new.php"]) == {"live-on-the-branch", *common}

    async def test_each_row_says_how_it_binds(self, graph_repo: Neo4jRepository) -> None:
        await _world(graph_repo)
        answer = await get_conventions_for_paths(
            graph_repo, PID, ["src/bound.php"], scopes=[PID, OVERLAY], audiences=REVIEW,
        )
        scopes = {r["name"]: r["scope"] for r in answer["src/bound.php"]}
        assert scopes == {
            "on-the-file": "entity", "path-src": "path",
            "project-wide": "project", "for-review-only": "project",
        }

    async def test_every_row_carries_what_a_reviewer_signs_with(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        await _world(graph_repo)
        answer = await get_conventions_for_paths(
            graph_repo, PID, ["src/bound.php"], scopes=[PID, OVERLAY], audiences=REVIEW,
        )
        for row in answer["src/bound.php"]:
            assert row["fqn"] and row["content_hash"] and row["description"], row

    async def test_the_authoring_reader_does_not_get_the_review_checklist(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        await _world(graph_repo)
        answer = await get_conventions_for_paths(graph_repo, PID, ["src/plain.php"])
        assert "for-review-only" not in _names(answer["src/plain.php"])
        assert "project-wide" in _names(answer["src/plain.php"])

    async def test_a_path_the_graph_does_not_know_still_gets_place_and_project_rules(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        await _world(graph_repo)
        answer = await get_conventions_for_paths(
            graph_repo, PID, ["src/not-yet-written.php"], scopes=[PID, OVERLAY],
            audiences=REVIEW,
        )
        assert _names(answer["src/not-yet-written.php"]) == {
            "path-src", "project-wide", "for-review-only",
        }


@pytest.mark.integration
@pytest.mark.asyncio
class TestOneQuestionOneAnswer:
    async def test_the_single_path_road_is_the_batch_of_one(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        await _world(graph_repo)
        paths = ["src/bound.php", "src/holder.php", "src/plain.php", "src/new.php"]
        batch = await get_conventions_for_paths(
            graph_repo, PID, paths, scopes=[PID, OVERLAY], audiences=REVIEW,
        )
        for path in paths:
            one = await get_conventions_for_path(
                graph_repo, PID, path, scopes=[PID, OVERLAY], audiences=REVIEW,
            )
            assert one == batch[path], path

    async def test_the_number_of_queries_does_not_grow_with_the_number_of_paths(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        await _world(graph_repo)
        for i in range(40):
            await _file(graph_repo, PID, f"src/many/f{i}.php")

        async def count(paths: list[str]) -> int:
            asked: list[str] = []
            real = graph_repo.query

            async def recording(cypher: str, **params: Any) -> list[dict[str, Any]]:
                asked.append(cypher)
                return await real(cypher, **params)

            with patch.object(graph_repo, "query", recording):
                await get_conventions_for_paths(
                    graph_repo, PID, paths, scopes=[PID, OVERLAY], audiences=REVIEW,
                )
            return len(asked)

        few = await count([f"src/many/f{i}.php" for i in range(3)])
        many = await count([f"src/many/f{i}.php" for i in range(40)])
        assert many == few, (few, many)


#: Every kind of binding condition the contract accepts, in the shapes a real rulebook uses —
#: big-crm's (2026-09-26, read-only on production) are ORs of fqn_match with groups
#: (``K3(Integration|Unit)``) and classes (``[Vv]ardefs``), which leave no provable literal.
_LIVE_SHAPES: dict[str, dict[str, Any]] = {
    "grouped": {"operator": "OR", "conditions": [
        {"type": "fqn_match", "pattern": ".*/tests/K3(Integration|Unit)/.*"}]},
    "classed": {"operator": "OR", "conditions": [
        {"type": "fqn_match", "pattern": ".*[Vv]ardefs.*"}]},
    "literal-or-group": {"operator": "OR", "conditions": [
        {"type": "fqn_match", "pattern": "src/app/"},
        {"type": "fqn_match", "pattern": ".*/lib/(core|util)/.*"}]},
    "both-literals": {"operator": "AND", "conditions": [
        {"type": "fqn_match", "pattern": "src/"},
        {"type": "fqn_match", "pattern": "Controller"}]},
    "a-literal-nothing-carries": {"operator": "OR", "conditions": [
        {"type": "fqn_match", "pattern": "docs/nowhere/"}]},
    "by-label": {"operator": "OR", "conditions": [
        {"type": "node_type_match", "labels": ["Class"]}]},
    "by-property": {"operator": "OR", "conditions": [
        {"type": "has_property", "key": "language", "value": "php"}]},
    "by-name": {"operator": "OR", "conditions": [
        {"type": "name_match", "pattern": "^Vardefs$"}]},
    "by-dependency": {"operator": "OR", "conditions": [
        {"type": "dependency_match", "pattern": "vendor/", "direction": "outgoing"}]},
    "by-smell": {"operator": "OR", "conditions": [
        {"type": "has_smell", "smell_types": ["god_component"]}]},
}

_LIVE_FILES = [
    "tests/K3Unit/aTest.php", "custom/Extension/vardefs.php", "src/app/a.php",
    "lib/core/b.php", "src/AController.php", "src/plain.php", "docs/readme.md",
]


async def _live_world(repo: Neo4jRepository) -> None:
    """The files on the base AND on the branch overlay, with no stored edge anywhere: every rule
    that reaches a file below reached it through the live evaluation."""
    for path in _LIVE_FILES:
        await _file(repo, PID, path)
        overlay = await _file(repo, OVERLAY, path)
        await repo.query(
            "MATCH (n:Entity {fqn: $fqn}) SET n.language = $lang, n.name = $name",
            fqn=overlay, lang="php" if path.endswith(".php") else "md",
            name="Vardefs" if "vardefs" in path else path.rsplit("/", 1)[-1],
        )
    await repo.query(
        "MATCH (n:Entity {fqn: $fqn}) SET n:Class",
        fqn=f"{OVERLAY}::file/{REPO_SEGMENT}/src/plain.php",
    )
    await repo.query(
        "MATCH (n:Entity {fqn: $fqn}) MERGE (d:Entity {fqn: $dep}) SET d.project_id = $scope "
        "MERGE (n)-[:DEPENDS_ON]->(d)",
        fqn=f"{OVERLAY}::file/{REPO_SEGMENT}/lib/core/b.php",
        dep=f"{OVERLAY}::file/{REPO_SEGMENT}/vendor/x.php", scope=OVERLAY,
    )
    await repo.query(
        "MATCH (n:Entity {fqn: $fqn}) "
        "CREATE (:ArchSmell {smell_type: 'god_component'})-[:DETECTED_IN]->(n)",
        fqn=f"{OVERLAY}::file/{REPO_SEGMENT}/src/app/a.php",
    )
    for name, conditions in _LIVE_SHAPES.items():
        await _rule(repo, name, scope="entity", conditions=conditions)


async def _oracle(repo: Neo4jRepository) -> dict[str, set[str]]:
    """Each rule asked ON ITS OWN about each overlay file — the compiler's own single-rule query,
    the semantics the grouped evaluation must reproduce."""
    expected: dict[str, set[str]] = {path: set() for path in _LIVE_FILES}
    for name, conditions in _LIVE_SHAPES.items():
        match, params = _build_match_cypher(conditions, PID, scopes=[OVERLAY])
        for path in _LIVE_FILES:
            rows = await repo.query(
                f"{match} AND n.fqn = $target RETURN count(n) AS hits",
                target=f"{OVERLAY}::file/{REPO_SEGMENT}/{path}", **params,
            )
            if rows and rows[0]["hits"]:
                expected[path].add(name)
    return expected


@pytest.mark.integration
@pytest.mark.asyncio
class TestTheGroupedLiveEvaluationMeansWhatEachRuleMeans:
    async def test_every_shape_reaches_exactly_the_files_its_own_query_reaches(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        await _live_world(graph_repo)
        expected = await _oracle(graph_repo)

        answer = await get_conventions_for_paths(
            graph_repo, PID, _LIVE_FILES, scopes=[PID, OVERLAY], audiences=REVIEW,
        )

        assert {path: _names(rows) for path, rows in answer.items()} == expected
        # Known-answer rows: an oracle that matched nothing would make the comparison vacuous.
        assert expected["tests/K3Unit/aTest.php"] >= {"grouped", "by-property"}
        assert expected["custom/Extension/vardefs.php"] >= {"classed", "by-name"}
        assert "both-literals" in expected["src/AController.php"]
        assert "by-dependency" in expected["lib/core/b.php"]
        assert "by-smell" in expected["src/app/a.php"]
        assert "by-label" in expected["src/plain.php"]
        assert not any("a-literal-nothing-carries" in names for names in expected.values())

    async def test_one_rule_the_graph_refuses_costs_that_rule_alone(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """A grouped query fails whole; the group is then asked rule by rule, so a rule Neo4j
        cannot run (a regex Python accepted and Java does not) does not take its group along."""
        await _live_world(graph_repo)
        await _rule(repo=graph_repo, name="java-refuses", scope="entity", conditions={
            "operator": "OR", "conditions": [{"type": "fqn_match", "pattern": r".*(?P<x>src)/app.*"}]})

        answer = await get_conventions_for_paths(
            graph_repo, PID, ["src/app/a.php"], scopes=[PID, OVERLAY], audiences=REVIEW,
        )

        assert {"literal-or-group", "by-property", "by-smell"} <= _names(answer["src/app/a.php"])


def _operators(plan: Any) -> set[str]:
    """Every operator of a plan tree, as Neo4j names them (``NodeIndexSeek@neo4j`` -> the name)."""
    found = {str(plan.get("operatorType", "")).split("@", 1)[0]}
    for child in plan.get("children", []):
        found |= _operators(child)
    return found


async def _plan(repo: Neo4jRepository, cypher: str, **params: Any) -> set[str]:
    driver = repo._driver  # noqa: SLF001
    assert driver is not None, "the repository is not connected"
    async with driver.session(database="neo4j") as session:
        # The production query text, prefixed: the driver's LiteralString demand guards
        # user input, and this is the module's own constant (as in `repository.py`).
        result = await session.run(cast("LiteralString", f"EXPLAIN {cypher}"), **params)
        summary = await result.consume()
    return _operators(summary.plan)


@pytest.mark.integration
@pytest.mark.asyncio
class TestThePinnedPlansAreThePlans:
    """The hints hold only while their indexes exist and the planner honours them; a hint
    without its index is a notification, not an error (``dbms.cypher.hints_error`` is false).
    So the plan itself is read here, on the schema production bootstraps."""

    async def test_path_resolution_seeks_the_file_by_its_stored_path(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        await _world(graph_repo)
        operators = await _plan(
            graph_repo, file_scope.PATH_FILES_CYPHER,
            wanted=[{"path": "src/bound.php", "spellings": ["src/bound.php", f"{REPO_SEGMENT}/src/bound.php"]}],
            pids=[PID, OVERLAY],
        )
        assert "NodeIndexSeek" in operators, operators
        assert not operators & {"NodeByLabelScan", "AllNodesScan"}, operators

    async def test_the_suffix_fallback_is_an_ends_with_scan(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        await _world(graph_repo)
        operators = await _plan(
            graph_repo, file_scope.PATH_SUFFIX_FILES_CYPHER,
            wanted=[{"path": "src/bound.php", "suffix": "/src/bound.php"}],
            pids=[PID, OVERLAY],
        )
        assert "NodeIndexEndsWithScan" in operators, operators

    async def test_the_live_evaluation_seeks_by_fqn(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        await _world(graph_repo)
        cypher = (
            f"{conv.LIVE_QUERY_HEAD}UNWIND [CASE WHEN n.fqn =~ $p THEN $c END] AS rule "
            "WITH n, rule WHERE rule IS NOT NULL RETURN rule, n.fqn AS hit"
        )
        operators = await _plan(
            graph_repo, cypher, targets=[f"{OVERLAY}::file/{REPO_SEGMENT}/src/new.php"],
            pids=[OVERLAY], p=".*", c="rule",
        )
        assert "NodeIndexSeek" in operators, operators
        assert not operators & {"NodeByLabelScan", "AllNodesScan"}, operators


class _GraphInProcess:
    """The review reader's graph stub, answered by the REAL servicer handler in this process.

    Only two things are stood in for, both outside what is measured: the layers the reader sees
    (`visibility.read_layers`, one small query in production, answered here with the base and the
    branch overlay) and the repository roots (a state-service RPC). Everything between the reader
    and Neo4j — the batch request, `_delivery_reader`, the domain queries, the JSON answer — is
    production code. Each call is recorded: how many paths, how long, how many bytes came back.
    """

    def __init__(self, repo: Neo4jRepository) -> None:
        self._servicer = GraphServiceImpl(repository=repo)
        self.calls: list[tuple[int, float, int]] = []

    async def get_conventions_for_paths(
        self, request: ConventionsForPathsRequest,
    ) -> DomainJsonResponse:
        started = time.monotonic()
        response = await self._servicer.get_conventions_for_paths(request)
        self.calls.append((
            len(request.file_paths), time.monotonic() - started,
            len(response.json_payload.encode()),
        ))
        return response


async def _read_as_the_review_does(
    repo: Neo4jRepository, paths: list[str],
) -> tuple[dict[str, RuleSet], _GraphInProcess]:
    graph = _GraphInProcess(repo)

    async def _layers(*_a: Any, **_k: Any) -> list[SimpleNamespace]:
        return [SimpleNamespace(scope=PID), SimpleNamespace(scope=OVERLAY)]

    async def _roots(*_a: Any, **_k: Any) -> tuple[str, ...]:
        return (REPO_SEGMENT,)

    with (
        patch("graph_service.delivery_rpcs.settings") as settings,
        patch("graph_service.domain.visibility.read_layers", _layers),
        patch("graph_service.domain.repo_roots.repo_roots", _roots),
    ):
        settings.branch_scoped_reads = True
        answer = await ReviewRuleSetReader(graph).rules_for(  # type: ignore[arg-type]
            project_id=PID, repo_id="r1", branch="feat/x", paths=paths,
        )
    return answer, graph


#: An unescaped group, class, brace or alternation in a normalised regex.
_CONSTRUCT = re.compile(r"(?<!\\)[(\[{|]")


def _shape_of(rulebook: list[dict[str, Any] | None]) -> tuple[int, int, int]:
    """(conditions, AND rules, rules holding a name or a construct) — the census the profile's
    numbers came from, run on what the generator made.

    By SHAPE, not by `mandatory_literal`'s verdict: the census counted the rules that verdict
    refused on 2026-09-26, when it refused every group and class, and it has since learned to
    read past both — the rulebook did not change, the classifier did.
    """
    conditions = ands = shaped = 0
    for bc in rulebook:
        if bc is None:
            continue
        conditions += len(bc["conditions"])
        ands += bc["operator"] == "AND"
        shaped += any(
            c["type"] != "fqn_match"
            or bool(_CONSTRUCT.search(normalize_pattern_for_match(c["pattern"]) or ""))
            for c in bc["conditions"]
        )
    return conditions, ands, shaped


@pytest.mark.integration
@pytest.mark.asyncio
async def test_ten_times_the_largest_review_reads_its_rules_within_budget(
    graph_repo: Neo4jRepository,
) -> None:
    """2 700 paths and 1 420 rules — ten times big-crm's worst review and rulebook — read the way a
    review reads them: `ReviewRuleSetReader` in `RULES_READ_CHUNK`-sized calls through the real
    servicer to real Neo4j.

    The world carries the SHAPE of the profile as well as its counts: rule bodies of big-crm's
    mean length with its share of Cyrillic (`rule_text`), every entity-scope rule bound through
    stored edges on the base AND evaluated live on the branch overlay, and a tenth of the files
    changed on the branch. Built with UNWIND so the fixture itself costs seconds.

    Held here, each for its own reason:

    * the whole read fits the budget a review can spend before its first model call;
    * every CALL stays far inside the transport deadline it runs under (the stub's generic
      `DEFAULT_GRPC_TIMEOUT_S` — nothing in this path carries a budget of its own), so the
      chunk, not luck, keeps one call short;
    * every path is answered and readable — a fast read that dropped paths would pass the two
      above.

    Seen red on the road it replaces (one ``GetConventionsForPath`` per file): see ADR-169.

    Since ADR-186 each file also DEFINES what a file of the profile defines — a class and its
    methods, `FILE_CONTENTS_MEAN` entities a file — and a rule bound to a METHOD must reach its
    file: the parent chain walks every containment edge now (`file_scope.CONTENT_EDGES`), so the
    volume of what it walks is files times contents. Seen red before ADR-186: the chain walked
    ``CONTAINS|DEFINES`` and the method rule reached none of its files. The files on the branch
    carry their path too, as a real overlay's do, so the paths are resolved in both layers.

    The branch's files hold the same contents in the overlay's own layer, and every tenth holds a
    method only the branch has, which one rule names: only the LIVE evaluation can reach it, and
    it must reach exactly those files. Measured 2026-09-30: 68.6 s in all, slowest call 10.1 s.
    Seen red twice — asking only about the files (32.3 s, the rule reached 0 files), and asking
    about the contents with a prefilter that refused every group (154 s, over the budget).
    """
    files = BIG_CRM.review_files * HEADROOM
    methods = -(-int(FILE_CONTENTS_MEAN * 100) // 100) - 1  # the class, then its methods
    entity_rules = BIG_CRM.entity_rules * HEADROOM
    project_rules = BIG_CRM.project_rules * HEADROOM
    rules = entity_rules + project_rules
    chars = BIG_CRM.rule_chars // (BIG_CRM.entity_rules + BIG_CRM.project_rules)
    share = cyrillic_share(BIG_CRM)
    paths = [world_path(i, "php") for i in range(files)]

    await graph_repo.query(
        "UNWIND $rows AS r "
        "CREATE (f:Entity:File {fqn: r.ffqn, project_id: $pid, path: r.path, name: r.name}) "
        "CREATE (c:Entity:Class {fqn: r.cfqn, project_id: $pid, name: r.name}) "
        "CREATE (f)-[:DEFINES]->(c) "
        "WITH c, r UNWIND range(1, $methods) AS m "
        "CREATE (c)-[:HAS_METHOD]->(:Entity:Function {fqn: r.cfqn + '.m' + toString(m), "
        "  project_id: $pid, name: 'm' + toString(m)})",
        pid=PID, methods=methods,
        rows=[{
            "ffqn": f"{PID}::file/{REPO_SEGMENT}/{p}",
            "cfqn": f"{PID}::php_class/{REPO_SEGMENT}.C{i}",
            "path": f"{REPO_SEGMENT}/{p}", "name": f"File{i}",
        } for i, p in enumerate(paths)],
    )
    # A review's files are the branch's changes, so every one of them is on the overlay — the
    # case the live evaluation exists for, and the one that costs it the most. Each carries what a
    # file of the profile defines, in the overlay's own layer: the live evaluation asks about a
    # branch file AND its contents (`file_scope.contents_by_start`), so what it seeks is files
    # times contents. Every tenth class holds one method only the branch has.
    await graph_repo.query(
        "UNWIND $rows AS r "
        "CREATE (f:Entity:File {fqn: r.ffqn, project_id: $scope, path: r.path}) "
        "CREATE (c:Entity:Class {fqn: r.cfqn, project_id: $scope, name: r.name}) "
        "CREATE (f)-[:DEFINES]->(c) "
        "WITH c, r UNWIND range(1, $methods) AS m "
        "WITH c, r, m, CASE WHEN r.marked AND m = $methods THEN 'branchOnlyHook' "
        "  ELSE 'm' + toString(m) END AS method "
        "CREATE (c)-[:HAS_METHOD]->(:Entity:Function {fqn: r.cfqn + '.' + method, "
        "  project_id: $scope, name: method})",
        scope=OVERLAY, methods=methods,
        rows=[{
            "ffqn": f"{OVERLAY}::file/{REPO_SEGMENT}/{p}",
            "cfqn": f"{OVERLAY}::php_class/{REPO_SEGMENT}.C{i}",
            "path": f"{REPO_SEGMENT}/{p}", "name": f"File{i}", "marked": i % 10 == BRANCH_ONLY_EVERY,
        } for i, p in enumerate(paths)],
    )
    rulebook = [entity_rule_conditions(i, BIG_CRM) for i in range(entity_rules)]
    assert _shape_of(rulebook) == (
        BIG_CRM.entity_rule_conditions * HEADROOM,
        BIG_CRM.entity_rules_and * HEADROOM,
        BIG_CRM.entity_rules_without_literal * HEADROOM,
    ), "the generator no longer reproduces the profile's shape"
    await graph_repo.query(
        "UNWIND $rules AS r "
        "CREATE (c:Convention {fqn: r.fqn, project_id: $pid, name: r.name, enabled: 'true', "
        "  scope: r.scope, severity: 'should', category: 'code', description: r.text, "
        "  content_hash: r.fqn, audience: 'authoring', is_draft: 'false', "
        "  binding_conditions: r.bc})",
        pid=PID,
        rules=[
            {"fqn": f"{PID}::convention/e{i}", "name": f"e{i}", "scope": "entity",
             "text": rule_text(i, chars=chars, cyrillic=share),
             "bc": json.dumps(bc) if bc else None}
            for i, bc in enumerate(rulebook)
        ] + [
            {"fqn": f"{PID}::convention/p{i}", "name": f"p{i}", "scope": "project",
             "text": rule_text(entity_rules + i, chars=chars, cyrillic=share), "bc": None}
            for i in range(project_rules)
        ],
    )
    # A rule bound to one METHOD of every tenth file's class — reached only through HAS_METHOD.
    await graph_repo.query(
        "CREATE (:Convention {fqn: $fqn, project_id: $pid, name: 'on-a-method', enabled: 'true', "
        "  scope: 'entity', severity: 'must', category: 'code', description: 'd', "
        "  content_hash: $fqn, audience: 'authoring', is_draft: 'false'})",
        fqn=f"{PID}::convention/on-a-method", pid=PID,
    )
    await graph_repo.query(
        "MATCH (c:Convention {fqn: $fqn}) UNWIND $methods AS m "
        "MATCH (f:Entity:Function {fqn: m}) MERGE (c)-[:APPLIES_TO]->(f)",
        fqn=f"{PID}::convention/on-a-method",
        methods=[f"{PID}::php_class/{REPO_SEGMENT}.C{i}.m{methods}" for i in range(0, files, 10)],
    )
    # A rule only the LIVE evaluation can reach: its condition names the method the branch added,
    # which no base node carries, so no stored edge exists for it anywhere.
    await graph_repo.query(
        "CREATE (:Convention {fqn: $fqn, project_id: $pid, name: 'live-on-a-branch-method', "
        "  enabled: 'true', scope: 'entity', severity: 'must', category: 'code', description: 'd', "
        "  content_hash: $fqn, audience: 'authoring', is_draft: 'false', binding_conditions: $bc})",
        fqn=f"{PID}::convention/live-on-a-branch-method", pid=PID,
        bc=json.dumps({"operator": "OR", "conditions": [
            {"type": "fqn_match", "pattern": ".*\\.branchOnlyHook"},
        ]}),
    )
    # Materialised bindings on the base, the way `bind_convention` leaves them.
    await graph_repo.query(
        "MATCH (c:Convention {project_id: $pid, scope: 'entity'}) "
        "WITH c, toInteger(substring(c.name, 1)) AS i "
        "MATCH (f:Entity:File {project_id: $pid}) "
        "WHERE f.path CONTAINS ('mod' + toString(i % 97) + '/pkg' + toString(i % 13) + '/') "
        "MERGE (c)-[:APPLIES_TO]->(f)",
        pid=PID,
    )

    started = time.monotonic()
    answer, graph = await _read_as_the_review_does(graph_repo, paths)
    spent = time.monotonic() - started

    slowest = max(seconds for _n, seconds, _b in graph.calls)
    largest = max(size for _n, _s, size in graph.calls)
    print(  # noqa: T201 - the measurement ADR-169 cites
        f"\n{files} paths, {rules} rules, chunk {RULES_READ_CHUNK}: {len(graph.calls)} calls, "
        f"{spent:.1f} s in all, slowest call {slowest:.2f} s, largest answer {largest} B",
    )
    assert set(answer) == set(paths)
    unreadable = [p for p in paths if not answer[p].readable]
    assert not unreadable, answer[unreadable[0]].reason
    assert all(len(answer[p].rules or ()) >= project_rules for p in paths)
    method_rule = f"{PID}::convention/on-a-method"
    by_method = {p for p in paths if method_rule in {r.identity.fqn for r in answer[p].rules or ()}}
    assert by_method == {paths[i] for i in range(0, files, 10)}, (
        f"the rule bound to a method reached {len(by_method)} files of {len(range(0, files, 10))}"
    )
    live_rule = f"{PID}::convention/live-on-a-branch-method"
    by_live = {p for p in paths if live_rule in {r.identity.fqn for r in answer[p].rules or ()}}
    assert by_live == {p for i, p in enumerate(paths) if i % 10 == BRANCH_ONLY_EVERY}, (
        f"the rule bound live to a branch method reached {len(by_live)} files"
    )
    assert len(graph.calls) == -(-files // RULES_READ_CHUNK)
    assert spent < RULES_READ_BUDGET_AT_TEN_TIMES_S, (
        f"{files} paths took {spent:.1f}s against a budget of "
        f"{RULES_READ_BUDGET_AT_TEN_TIMES_S}s"
    )
    assert DEFAULT_GRPC_TIMEOUT_S is not None, "the stub's generic deadline is switched off"
    assert slowest < CALL_SHARE_OF_THE_DEADLINE * DEFAULT_GRPC_TIMEOUT_S, (
        f"one call of {RULES_READ_CHUNK} paths took {slowest:.1f}s; it runs under the "
        f"{DEFAULT_GRPC_TIMEOUT_S}s transport deadline and must stay far inside it"
    )


#: Which files of the ten-times world hold a method only the branch has (every tenth, offset so
#: they are not the files the method-bound base rule reaches).
BRANCH_ONLY_EVERY = 5

#: What a review may spend reading the rules of ten times its largest measured change before
#: its first model call. The per-path road it replaces did not finish 2 700 paths in 900 s.
RULES_READ_BUDGET_AT_TEN_TIMES_S = 120.0

#: The share of the transport deadline one call may take at ten times the profile: production
#: answered the same question 3.7 times slower than the stand (5.1 s against 1.38 s a file,
#: 2026-09-25/26), so a call must leave that much room and more.
CALL_SHARE_OF_THE_DEADLINE = 0.25
