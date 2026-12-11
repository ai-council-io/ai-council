"""A review finding reaches the unified problem feed under its own name (ADR-162).

The reviewer writes a short `title` on every model finding (ADR-160). The feed used
to carry only the judgement — a paragraph — as the row's text, so a person scanning
the Quality list read three lines of prose to learn what a row was about. The title
is its own field, NOT folded into `label` or `kind`: those are per-KIND (the kinds
list takes `min(label)`, the dashboard groups Top Issues by label), so one finding's
title there would name the whole kind.

What the queries are ASKED for is pinned on the Cypher text, beside the row
mapping: a fake repository returns whatever the test puts in it, so a row carrying
`title` proves the mapping and nothing about the projection.
"""

from __future__ import annotations

from unittest.mock import AsyncMock

from ai_council_proto.ai_council.graph.v1 import FindingsRequest
from ai_council_shared.overlays import branch_overlay_id
from graph_service.domain.quality import (
    GET_FINDINGS_CYPHER,
    GET_PROBLEMS_BY_KIND_CYPHER,
    GET_RISKIEST_PROBLEMS_CYPHER,
    KindPage,
    get_findings,
    get_problems_by_kind,
    get_riskiest_problems,
)
from graph_service.servicer import GraphServiceImpl

PID = "11111111-1111-1111-1111-111111111111"
LINE = branch_overlay_id(PID, "repo-1", "review/block6")


def _repo(rows: list[dict[str, object]]) -> AsyncMock:
    repo = AsyncMock()
    repo.query = AsyncMock(return_value=rows)
    return repo


def test_every_feed_query_asks_for_the_title() -> None:
    assert "f.title" in GET_FINDINGS_CYPHER and "AS title" in GET_FINDINGS_CYPHER
    # The page row is a map, so the column is a KEY of it.
    assert "title: coalesce(n.title" in GET_PROBLEMS_BY_KIND_CYPHER
    assert "title: n.title" in GET_RISKIEST_PROBLEMS_CYPHER


async def test_a_findings_row_carries_the_title_and_an_analyzer_row_carries_none() -> None:
    repo = _repo([
        {"source": "model", "rule_id": "convention", "rule_name": None, "severity": "high",
         "category": "convention", "message": "The module sits at the root.",
         "title": "Module placed at the repository root", "origin": "branch",
         "origin_scope": LINE, "file_path": "export_report.py", "line": "1"},
        {"source": "sonarqube", "rule_id": "python:S1", "rule_name": "Unused import",
         "severity": "low", "category": "code_smell", "message": "Remove this import.",
         "title": None, "origin": "base", "origin_scope": PID,
         "file_path": "a.py", "line": "5"},
    ])

    out = await get_findings(repo, PID, scopes=[PID, LINE])

    model, analyzer = out["findings"]
    assert model["title"] == "Module placed at the repository root"
    # Empty, never None: the reader branches on "has a title", and a null that
    # travels as JSON `null` is a second spelling of the same absence.
    assert analyzer["title"] == ""


async def test_problems_of_a_kind_carry_the_title_and_which_line_they_came_from() -> None:
    repo = _repo([{"total": 1, "base_total": 0, "page": [
        {"source": "model", "severity": "high", "origin": "branch", "origin_scope": LINE,
         "message": "Shell string built from input.", "title": "Shell command built from input",
         "file_path": "export_report.py", "line": "8", "rule": "correctness",
         "entities": "[]", "package": None, "blast_radius": 0},
    ]}])

    out = await get_problems_by_kind(repo, PID, KindPage("correctness"), scopes=[PID, LINE])

    problem = out["problems"][0]
    assert problem["title"] == "Shell command built from input"
    # The query returned it all along; the row dropped it, so two repositories'
    # branches of one name arrived as one population under one word.
    assert problem["origin_scope"] == LINE


async def test_a_hotspot_problem_carries_its_title() -> None:
    repo = _repo([
        {"file": "export_report.py", "package": None, "blast": 0, "risk_score": 3,
         "problem_count": 1, "crit": 0, "high": 1, "medium": 0, "low": 0,
         "problems": [{"kind": "correctness", "origin": "branch", "origin_scope": LINE,
                       "source": "model", "severity": "high",
                       "message": "Shell string built from input.",
                       "title": "Shell command built from input", "line": "8",
                       "rule": "correctness"}]},
    ])

    out = await get_riskiest_problems(repo, PID, scopes=[PID, LINE])

    assert out["hotspots"][0]["problems"][0]["title"] == "Shell command built from input"


async def test_findings_are_read_on_the_branch_the_request_names() -> None:
    repo = _repo([])

    await GraphServiceImpl(repo).get_findings(
        FindingsRequest(project_id=PID, branch="review/block6", repo_id="repo-1"),
    )

    kwargs = repo.query.await_args.kwargs
    assert kwargs["pids"] == [PID, LINE]


async def test_findings_with_no_branch_named_read_the_base_alone() -> None:
    # The control: what every caller got before the request could name a line.
    repo = _repo([])

    await GraphServiceImpl(repo).get_findings(FindingsRequest(project_id=PID))

    assert repo.query.await_args.kwargs["pids"] == [PID]
