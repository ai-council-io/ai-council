"""A "not an issue" mark, decided by a real Neo4j: every reader sees it, and only it (ADR-162).

The unit tests pin what each query ASKS for; whether the Cypher joins the right nodes
is a claim only a database can refuse. Three controls are built into the graph, and
each is a way a wrong query would still look right on a fake:

* **An analyzer's finding with no `source_kind` and no fingerprint**, in the base. The
  exclusion must leave every row that is not a model finding alone. (It was first
  written here as a three-valued-logic trap for an uncoalesced guard; mutation M1
  refuted that: the row survives either way, because its `EXISTS` is false and
  `null AND false` is false. It stays as the control for the guard's direction.)
* **The same fingerprint on another line.** A mark is for ONE change; a finding with
  the same hash on another branch must stay open.
* **The graph the defect leaves behind, not a fresh one.** The unmatched mark is made
  by retiring a marked finding the way a new run does — a clean graph holds nothing
  unmatched and every version of that query would pass on it.

Mutations seen red here, 2026-09-24: the feed exclusion removed; the queue grading a
marked finding; a mark written without the finding check; a vanished branch keeping
its marks; the findings read ignoring the mark; the unmatched read inverted.

Every review-service query travels through graph-service's REAL `Query` handler —
parameter parsing, the project binding check, the plan-based label guard and the
declared access mode — so a query the guard would refuse on the stand fails here.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from unittest.mock import patch

import pytest_asyncio
from ai_council_shared.overlays import branch_overlay_id
from ai_council_shared.severity import Severity
from graph_service.domain import quality
from graph_service.repository import Neo4jRepository
from graph_service.servicer import GraphServiceImpl
from neo4j import AsyncGraphDatabase
from review_service.dismissals import GraphReviewDismissals
from review_service.graph_reader import GraphReviewStateReader
from testcontainers.community.neo4j import Neo4jContainer

PID = "22222222-2222-2222-2222-222222222222"
LINE = branch_overlay_id(PID, "repo-1", "feat/x")
OTHER = branch_overlay_id(PID, "repo-1", "feat/y")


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


async def _line(repo: Neo4jRepository, branch: str, scope: str) -> None:
    await repo.query(
        "CREATE (:Branch:Entity {project_id: $pid, repo_id: 'repo-1', name: $branch, "
        "incarnation: '1', fqn: $pid + '::branch/' + $branch}) "
        "CREATE (:ReviewState:Entity {project_id: $scope, repo_id: 'repo-1', "
        "branch: $branch, incarnation: '1', selected: '2', reused: '0', checked: '2', "
        "failed: '0', waived: '0', verdict: 'covered', updated_at: datetime(), "
        "fqn: $scope + '::review/state/1'})",
        pid=PID, branch=branch, scope=scope,
    )


async def _model_finding(
    repo: Neo4jRepository, scope: str, fingerprint: str, *, rule: str, severity: str,
    judgement: str, title: str,
) -> None:
    await repo.query(
        "CREATE (:Finding:Entity {fqn: $scope + '::finding/model/' + $fp, "
        "project_id: $scope, source_kind: 'model', fingerprint: $fp, rule: $rule, "
        "category: $rule, severity: $severity, judgement: $judgement, title: $title, "
        "file_path: 'export_report.py', line: '8'})",
        scope=scope, fp=fingerprint, rule=rule, severity=severity,
        judgement=judgement, title=title,
    )


async def _seed(repo: Neo4jRepository) -> None:
    await _line(repo, "feat/x", LINE)
    await _line(repo, "feat/y", OTHER)
    await _model_finding(
        repo, LINE, "fp-shell", rule="correctness", severity="high",
        judgement="x: the command is built from input", title="Shell command built from input",
    )
    await _model_finding(
        repo, LINE, "fp-root", rule="convention", severity="medium",
        judgement="x: the module sits at the root", title="Module at the repository root",
    )
    # The same finding on ANOTHER change: a mark on feat/x must not reach it.
    await _model_finding(
        repo, OTHER, "fp-shell", rule="correctness", severity="high",
        judgement="y: the command is built from input", title="Shell command built from input",
    )
    # An analyzer's finding in the base, with no source_kind and no fingerprint: the
    # control for the guard's direction. It must survive every feed query.
    await repo.query(
        "CREATE (:Finding:Entity {fqn: $pid + '::finding/sonar/1', project_id: $pid, "
        "source: 'sonarqube', rule_id: 'python:S1', rule_name: 'Unused import', "
        "severity: 'low', category: 'code_smell', message: 'base: remove this import', "
        "file_path: 'export_report.py', line: 5})",
        pid=PID,
    )


def _messages(rows: list[dict[str, object]]) -> set[str]:
    return {str(r.get("message")) for r in rows}


async def test_a_mark_reaches_every_reader_and_only_its_own_change(
    graph_repo: Neo4jRepository,
) -> None:
    await _seed(graph_repo)
    graph = GraphServiceImpl(graph_repo)
    marks = GraphReviewDismissals(graph)  # type: ignore[arg-type]
    reader = GraphReviewStateReader(graph)  # type: ignore[arg-type]
    line = {"project_id": PID, "repo_id": "repo-1", "branch": "feat/x"}

    stored = await marks.dismiss(
        **line, fingerprint="fp-shell", user_id="u-7", user_name="dev@example.com",
    )
    again = await marks.dismiss(
        **line, fingerprint="fp-shell", user_id="u-9", user_name="late@example.com",
    )
    nothing = await marks.dismiss(
        **line, fingerprint="fp-never-raised", user_id="u-7", user_name="dev@example.com",
    )

    assert stored is not None
    assert (stored.dismissed_by, stored.title, stored.severity, stored.line) == (
        "u-7", "Shell command built from input", Severity.HIGH, 8,
    )
    assert stored.dismissed_at, "the time the mark was made is recorded"
    assert again == stored, "a second mark answers with the first, author and time"
    assert nothing is None, "a finding the review does not raise cannot be marked"

    # The review state: the marked finding carries its mark, the other none.
    answer = await reader.read(**line)
    assert answer.state is not None, answer.unavailable_reason
    by_fp = {f.fingerprint: f for f in answer.state.findings}
    assert by_fp["fp-shell"].dismissal is not None
    assert by_fp["fp-shell"].dismissal.dismissed_by == "u-7"
    assert by_fp["fp-root"].dismissal is None
    assert len(answer.state.findings) == 2, "the join must not multiply a finding"
    assert answer.state.unmatched_dismissals == ()

    # The queue: the marked finding grades nothing and is counted apart; the other
    # change, holding the same hash, is untouched.
    queue = await reader.list_reviewed_lines(PID)
    rows = {row.branch: row for row in queue.lines}
    assert (rows["feat/x"].finding_count, dict(rows["feat/x"].by_severity),
            rows["feat/x"].dismissed_count) == (1, {"medium": 1}, 1)
    assert (rows["feat/y"].finding_count, dict(rows["feat/y"].by_severity),
            rows["feat/y"].dismissed_count) == (1, {"high": 1}, 0)

    scopes = [PID, LINE, OTHER]
    findings = await quality.get_findings(graph_repo, PID, scopes=scopes)
    assert _messages(findings["findings"]) == {
        "base: remove this import",
        "x: the module sits at the root",
        "y: the command is built from input",
    }

    kinds = await quality.get_problem_kinds(graph_repo, PID, scopes=scopes)
    assert {(k["kind"], k["origin_scope"]) for k in kinds["kinds"]} == {
        ("python:S1", PID), ("convention", LINE), ("correctness", OTHER),
    }

    of_kind = await quality.get_problems_by_kind(graph_repo, PID, quality.KindPage("correctness"), scopes=scopes)
    assert _messages(of_kind["problems"]) == {"y: the command is built from input"}

    hotspots = await quality.get_riskiest_problems(graph_repo, PID, scopes=scopes)
    (hotspot,) = hotspots["hotspots"]
    assert _messages(hotspot["problems"]) == {
        "base: remove this import",
        "x: the module sits at the root",
        "y: the command is built from input",
    }
    assert hotspot["problem_count"] == 3


async def test_a_mark_whose_finding_is_retired_is_reported_and_can_be_let_go(
    graph_repo: Neo4jRepository,
) -> None:
    await _seed(graph_repo)
    graph = GraphServiceImpl(graph_repo)
    marks = GraphReviewDismissals(graph)  # type: ignore[arg-type]
    reader = GraphReviewStateReader(graph)  # type: ignore[arg-type]
    line = {"project_id": PID, "repo_id": "repo-1", "branch": "feat/x"}
    await marks.dismiss(
        **line, fingerprint="fp-shell", user_id="u-7", user_name="dev@example.com",
    )

    # A new run re-judged the unit and the reviewer did not raise it again — the way
    # RETIRE_SUPERSEDED_FINDINGS removes a finding.
    await graph_repo.query(
        "MATCH (f:Finding {project_id: $scope, fingerprint: 'fp-shell'}) DETACH DELETE f",
        scope=LINE,
    )

    answer = await reader.read(**line)
    assert answer.state is not None, answer.unavailable_reason
    (unmatched,) = answer.state.unmatched_dismissals
    assert (unmatched.fingerprint, unmatched.title, unmatched.severity,
            unmatched.file_path, unmatched.line) == (
        "fp-shell", "Shell command built from input", Severity.HIGH, "export_report.py", 8,
    )
    queue = await reader.list_reviewed_lines(PID)
    assert {r.branch: r.dismissed_count for r in queue.lines}["feat/x"] == 0, (
        "a mark whose finding is gone marks nothing on the line"
    )

    assert await marks.restore(**line, fingerprint="fp-shell") == 1
    assert await marks.restore(**line, fingerprint="fp-shell") == 0
    answer = await reader.read(**line)
    assert answer.state is not None
    assert answer.state.unmatched_dismissals == ()


async def test_a_vanished_branch_takes_its_marks_and_leaves_the_others(
    graph_repo: Neo4jRepository,
) -> None:
    await _seed(graph_repo)
    graph = GraphServiceImpl(graph_repo)
    marks = GraphReviewDismissals(graph)  # type: ignore[arg-type]
    for branch in ("feat/x", "feat/y"):
        await marks.dismiss(
            project_id=PID, repo_id="repo-1", branch=branch, fingerprint="fp-shell",
            user_id="u-7", user_name="dev@example.com",
        )

    await graph._drop_overlays_of_vanished(PID, "repo-1", ["feat/x"])  # noqa: SLF001

    rows = await graph_repo.query(
        "MATCH (d:ReviewDismissal) RETURN d.line_scope AS line ORDER BY line",
    )
    assert [r["line"] for r in rows] == [OTHER]
