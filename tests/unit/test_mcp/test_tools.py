from __future__ import annotations

import json
import logging
from contextlib import AbstractContextManager
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from tests.unit.gateway_double import gateway_double

PROJECT_ID = "11111111-1111-1111-1111-111111111111"
PROJECT_NAME = "my-project"

PROJECTS_LIST = {
    "projects": [
        {"id": PROJECT_ID, "name": PROJECT_NAME, "language": "python", "status": "ready"},
    ]
}


def _make_mock_client(**method_returns: object) -> AsyncMock:
    """A gateway that answers what the road asks and refuses everything else.

    The three defaults are the honest answers for a fake project nobody gave
    anything to, and the two branch ones are not interchangeable: a bare mock
    claimed the project HAS a branch graph, so a knowledge write with no branch
    was refused rather than bound to the defaults (AF-345), and it claimed the
    working tree had REPORTED one, so `_observed_branch` handed the road a branch
    named `<coroutine object …>`. A comment about the first sat above the first
    stub here for weeks while the second stayed bare — which is why the refusal
    now comes from the double rather than from anybody remembering.
    """
    defaults: dict[str, object] = {
        "list_projects": PROJECTS_LIST,
        "list_branches": {"branches": []},
        "get_session_branch": {"branch": ""},
        # The write road looks for near-duplicates. A project nobody gave entries
        # to has none; a test that is ABOUT duplicates says so by overriding it.
        "find_similar_knowledge": {"results": []},
    }
    return gateway_double(**{**defaults, **method_returns})


def _patch_client(tool_module: str, **method_returns: object) -> AbstractContextManager[AsyncMock]:
    """Patch get_client in both client.py and the tool module."""
    mock = _make_mock_client(**method_returns)
    return _MultiPatch(mock, tool_module)


class _MultiPatch:
    """Context manager that patches get_client in multiple modules."""

    def __init__(self, mock: AsyncMock, tool_module: str) -> None:
        self._mock = mock
        self._patches = [
            patch("mcp_server.client.get_client", return_value=mock),
            patch(f"mcp_server.tools.{tool_module}.get_client", return_value=mock),
        ]

    def __enter__(self) -> AsyncMock:
        for p in self._patches:
            p.__enter__()
        return self._mock

    def __exit__(self, *args: object) -> None:
        for p in reversed(self._patches):
            p.__exit__(None, None, None)


def _parse_json(result: str) -> Any:
    return json.loads(result)


# --- Projects ---


@pytest.mark.asyncio()
async def test_list_projects() -> None:
    from mcp_server.tools.projects import list_projects

    mock = _make_mock_client(list_projects=PROJECTS_LIST)
    with patch("mcp_server.tools.projects.get_client", return_value=mock):
        result = await list_projects()
    assert "<projects" in result
    assert f'name="{PROJECT_NAME}"' in result
    assert f'id="{PROJECT_ID}"' in result


@pytest.mark.asyncio()
async def test_list_projects_spans_every_company_the_caller_can_reach() -> None:
    """The listing must agree with what ``resolve_project`` will accept.

    Resolution has always spanned companies; the listing showed only the active
    one. A project that resolved fine was therefore absent from the "call this
    FIRST" tool, and absent read as nonexistent — on 2026-07-31 that sent
    knowledge into a different tenant's project. The two must ask for the same
    scope, or the tool meant to prevent the mistake causes it.
    """
    from mcp_server.tools.projects import list_projects

    mock = _make_mock_client(list_projects=PROJECTS_LIST)
    with patch("mcp_server.tools.projects.get_client", return_value=mock):
        await list_projects()
    assert mock.list_projects.await_args.kwargs.get("all_companies") is True


@pytest.mark.asyncio()
async def test_get_project_overview_by_name() -> None:
    from mcp_server.tools.projects import get_project_overview

    with _patch_client(
        "projects",
        get_project={"id": PROJECT_ID, "name": PROJECT_NAME, "language": "python", "repository_url": "/proj"},
        get_project_stats={"node_counts": [{"label": "Class", "count": 50}], "edge_counts": []},
    ):
        result = await get_project_overview(PROJECT_NAME)
    assert f'id="{PROJECT_ID}"' in result
    assert "<project" in result
    assert 'count="50"' in result


@pytest.mark.asyncio()
async def test_get_project_overview_by_uuid() -> None:
    from mcp_server.tools.projects import get_project_overview

    with _patch_client(
        "projects",
        get_project={"id": PROJECT_ID, "name": PROJECT_NAME, "language": "python"},
        get_project_stats={},
    ):
        result = await get_project_overview(PROJECT_ID)
    assert f'id="{PROJECT_ID}"' in result
    assert "<project" in result


# --- Analysis ---


@pytest.mark.asyncio()
async def test_start_analysis() -> None:
    from mcp_server.tools.analysis import start_analysis

    with _patch_client("analysis", start_analysis={"job_id": "j1", "status": "started"}):
        result = _parse_json(await start_analysis(PROJECT_NAME))
    assert result["job_id"] == "j1"


@pytest.mark.asyncio()
async def test_get_analysis_progress() -> None:
    from mcp_server.tools.analysis import get_analysis_progress

    mock = _make_mock_client(get_progress={"job_id": "j1", "status": "running", "progress_percent": 50})
    with patch("mcp_server.tools.analysis.get_client", return_value=mock):
        result = _parse_json(await get_analysis_progress("j1"))
    assert result["status"] == "running"


@pytest.mark.asyncio()
async def test_get_analysis_progress_keeps_notices_apart_from_errors() -> None:
    """An agent polling a job must see what a person sees: a notice that is not a failure.

    The tool passes the gateway's answer through whole today; this pins it, so a future
    projection of that answer cannot drop the field in silence.
    """
    from mcp_server.tools.analysis import get_analysis_progress

    said = ["Knowledge bindings refreshed for 184 of 1949 entries this run"]
    mock = _make_mock_client(get_progress={
        "job_id": "j1", "status": "COMPLETED", "progress_percent": 100,
        "error_message": None, "notices": said,
    })
    with patch("mcp_server.tools.analysis.get_client", return_value=mock):
        result = _parse_json(await get_analysis_progress("j1"))
    assert result["notices"] == said
    assert result["error_message"] is None


# --- Graph ---


@pytest.mark.asyncio()
async def test_explore_entity() -> None:
    from mcp_server.tools.graph import explore_entity

    with _patch_client("graph", get_entity_context={
        "entity": {
            "fqn": "a.b.C", "name": "C", "node_type": "Class",
            "file_path": "src/a/b.py", "start_line": 10,
        },
        "breadcrumb": [{"name": "a"}, {"name": "b"}],
        "dependents": [
            {"fqn": "x.Y", "name": "Y", "edge_type": "IMPORTS",
             "file_path": "src/x.py", "start_line": 3},
            {"fqn": "tests.unit.test_c.TestC", "name": "TestC",
             "edge_type": "IMPORTS"},
        ],
        "children": [
            {"fqn": "a.b.C.run", "name": "run", "node_type": "Function", "start_line": 15},
        ],
    }):
        result = await explore_entity("a.b.C", PROJECT_NAME)
    assert '<entity fqn="a.b.C"' in result
    assert '<location path="src/a/b.py" line="10"' in result
    assert "<breadcrumb>a &gt; b</breadcrumb>" in result
    assert '<dependents count="1">' in result  # test dependent filtered
    assert 'name="Y"' in result
    assert 'path="src/x.py"' in result
    assert "TestC" not in result
    assert "<children" in result
    assert 'name="run"' in result


@pytest.mark.asyncio()
async def test_explore_entity_not_found_with_suggestions() -> None:
    from mcp_server.tools.graph import explore_entity

    with _patch_client(
        "graph",
        get_entity_context={"entity": None, "breadcrumb": []},
        search_entities={"results": [
            {"fqn": "a.b.RealCls", "name": "RealCls", "type": "Class"},
        ]},
    ):
        result = await explore_entity("nonexistent.Cls", PROJECT_NAME)
    assert "<error>" in result
    assert "not found" in result.lower()
    assert "<suggestion" in result
    assert "RealCls" in result


@pytest.mark.asyncio()
async def test_explore_entity_not_found_no_suggestions() -> None:
    from mcp_server.tools.graph import explore_entity

    with _patch_client(
        "graph",
        get_entity_context={"entity": None, "breadcrumb": []},
        search_entities={"results": []},
    ):
        result = await explore_entity("nonexistent.Xyz", PROJECT_NAME)
    assert "<error>" in result
    assert "no similar entities" in result.lower()


@pytest.mark.asyncio()
async def test_get_dependency_graph() -> None:
    from mcp_server.tools.graph import get_dependency_graph

    graph = {"nodes": [{"fqn": "m", "name": "m", "node_type": "Module"}], "edges": []}
    with _patch_client("graph", get_project_graph=graph):
        result = await get_dependency_graph(PROJECT_NAME, level="package")
    assert '<dependency_graph level="package"' in result
    assert '<nodes count="1">' in result


# --- Metrics ---


@pytest.mark.asyncio()
async def test_get_quality_dashboard() -> None:
    from mcp_server.tools.metrics import get_quality_dashboard

    with _patch_client("metrics", get_quality_scores={
        "scores": [{"attribute": "reliability", "score": 0.8, "sub_attributes": []}],
        "fitness": [
            {"name": "no_cycles", "status": "pass"},
            {
                "name": "No long methods", "status": "fail", "current_value": "12",
                "offenders": [{
                    "fqn": "x::python_function/bar.foo", "name": "foo",
                    "file_path": "src/bar.py", "start_line": 10,
                    "detail": "Long method: foo (loc=50)",
                }],
                "offender_kind": "long_method",
            },
        ],
    }, get_problem_kinds={
        # Best-effort on this road: the dashboard renders without it. It was NOT
        # unasserted before — a bare mock made `kinds_data.get("kinds")` truthy,
        # so the section was appended and built out of a coroutine. Answering it
        # for real is what turns that accident into coverage.
        "kinds": [
            {"kind": "long_method", "source": "native", "category": "smell",
             "total": 1, "by_severity": {"medium": 1}},
        ],
        "total": 1,
        "by_source": {"native": 1},
    }) as client:
        result = await get_quality_dashboard(PROJECT_NAME)
    assert "<quality_dashboard>" in result
    assert '<attribute name="reliability"' in result
    # A failed fitness function lists the offenders its analysis named, and how many it left out
    assert "<violation" in result
    assert 'path="src/bar.py"' in result
    assert '<truncated remaining="11" />' in result
    client.get_smells.assert_not_called()
    assert '<kind id="long_method" source="native"' in result
    # The control for the test below: a dashboard that read everything declares nothing.
    assert "<degraded" not in result


@pytest.mark.asyncio()
async def test_get_quality_dashboard_says_which_part_it_could_not_read(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A failed side read is not "no problems": the page names the part it could not read.

    The read is best-effort — the scores still render without it — and used to end in a bare
    `except Exception`, so a dead graph-service produced the page a clean project produces: no
    problem-kinds section, nothing in the log.
    """
    from mcp_server.tools.metrics import get_quality_dashboard

    with _patch_client(
        "metrics",
        get_quality_scores={
            "scores": [{"attribute": "reliability", "score": 0.8, "sub_attributes": []}],
            "fitness": [{"name": "No long methods", "status": "fail"}],
        },
        get_problem_kinds=RuntimeError("graph-service unreachable: kinds"),
    ), caplog.at_level(logging.WARNING, logger="mcp_server.tools.metrics"):
        result = await get_quality_dashboard(PROJECT_NAME)

    assert '<attribute name="reliability"' in result, "the scores must still render"
    assert "INCOMPLETE" in result
    assert 'kind="problem_kinds"' in result and "graph-service unreachable: kinds" in result
    assert result.index("<degraded") < result.index("</quality_dashboard>")
    logged = [r for r in caplog.records if r.exc_info]
    assert len(logged) == 1, "the degraded read must leave its cause in the log"


@pytest.mark.asyncio()
async def test_get_architecture_overview() -> None:
    from mcp_server.tools.metrics import get_architecture_overview

    with _patch_client("metrics", get_architecture={
        "architecture_style": "microservices",
        "groups": [{"name": "api", "group_type": "module", "members": []}],
        "violations": [],
        "patterns": [],
    }):
        result = await get_architecture_overview(PROJECT_NAME)
    assert '<architecture_overview style="microservices">' in result
    assert 'name="api"' in result


# --- Search ---


@pytest.mark.asyncio()
async def test_search_code_text() -> None:
    from mcp_server.tools.search import search_code

    with _patch_client("search", search_entities={
        "results": [
            {"fqn": "x.Ctrl", "name": "Ctrl", "node_type": "Class", "file_path": "src/ctrl.py", "start_line": 5},
        ],
        "total": 1,
        "query": "Controller",
    }, token_search={"results": []}):
        # `token_search` is asked twice on this road — for the written-knowledge
        # addition and for the token-index backoff — and both are additions, never
        # dependencies. Empty is the honest answer for a project with no index.
        result = await search_code("Controller", PROJECT_NAME)
    assert '<search_results query="Controller"' in result
    assert 'source="neo4j"' in result
    assert 'total="1"' in result
    assert 'path="src/ctrl.py"' in result
    assert 'line="5"' in result


@pytest.mark.asyncio()
async def test_search_code_semantic() -> None:
    from mcp_server.tools.search import search_code

    with _patch_client("search", semantic_search={
        "results": [
            {"fqn": "a", "score": 0.9, "collection": "code_elements", "text": "desc", "file_path": "src/auth.py"},
        ],
        "total": 1,
        "query": "auth",
    }):
        result = await search_code("how does auth work", PROJECT_NAME, semantic=True)
    assert 'source="qdrant"' in result
    assert 'score="0.9"' in result
    assert 'path="src/auth.py"' in result


@pytest.mark.asyncio()
async def test_ask_question() -> None:
    from mcp_server.tools.search import ask_question

    with _patch_client("search", query={"answer": "It uses JWT", "sources": []}):
        result = await ask_question("How does auth work?", PROJECT_NAME)
    assert "<answer>" in result
    assert "It uses JWT" in result


@pytest.mark.asyncio()
async def test_grep_code() -> None:
    from mcp_server.tools.search import grep_code

    with _patch_client("search", code_search={
        "matches": [
            {"file_path": "src/main.py", "line_number": 42, "line_content": "# TODO: fix this"},
            {"file_path": "src/utils.py", "line_number": 10, "line_content": "# TODO: refactor"},
        ],
        "query": "TODO",
        "total": 2,
        "truncated": False,
    }):
        result = await grep_code("TODO", PROJECT_NAME)
    assert '<code_search query="TODO"' in result
    assert 'total="2"' in result
    assert 'path="src/main.py"' in result
    assert 'line="42"' in result
    assert "TODO: fix this</match>" in result


@pytest.mark.asyncio()
async def test_grep_code_forwards_match_mode_args() -> None:
    from mcp_server.tools.search import grep_code

    with _patch_client("search", code_search={
        "matches": [], "query": "x", "total": 0, "truncated": False,
    }) as mock:
        await grep_code(
            r"def \w+", PROJECT_NAME,
            regex=True, case="sensitive", max_matches_per_file=5, context_lines=3,
        )

    kwargs = mock.code_search.await_args.kwargs
    assert kwargs["regex"] is True
    assert kwargs["case"] == "sensitive"
    assert kwargs["max_matches_per_file"] == 5
    assert kwargs["context_lines"] == 3


@pytest.mark.asyncio()
async def test_grep_code_normalizes_sloppy_args() -> None:
    """LLM callers capitalize enums and overshoot ranges — normalize, don't 422."""
    from mcp_server.tools.search import grep_code

    with _patch_client("search", code_search={
        "matches": [], "query": "x", "total": 0, "truncated": False,
    }) as mock:
        await grep_code(
            "x", PROJECT_NAME,
            case="Smart", limit=0, context_lines=-1, max_matches_per_file=9999,
        )

    kwargs = mock.code_search.await_args.kwargs
    assert kwargs["case"] == "smart"
    assert kwargs["limit"] == 1
    assert kwargs["context_lines"] == 0
    assert kwargs["max_matches_per_file"] == 200


@pytest.mark.asyncio()
async def test_grep_code_surfaces_invalid_regex_as_readable_error() -> None:
    import httpx
    from mcp_server.tools.search import grep_code

    request = httpx.Request("GET", "http://gw/api/v1/projects/x/code-search")
    response = httpx.Response(
        400,
        json={"detail": {"error": "bad_request", "message": "invalid regex: missing )"}},
        request=request,
    )
    error = httpx.HTTPStatusError("400", request=request, response=response)

    with _patch_client("search") as mock:
        mock.code_search.side_effect = error
        result = await grep_code("(unclosed", PROJECT_NAME, regex=True)

    assert "<error>" in result
    assert "invalid regex" in result


# --- Usages ---


@pytest.mark.asyncio()
async def test_find_usages() -> None:
    from mcp_server.tools.graph import find_usages

    with _patch_client("graph", find_usages={
        "target_fqn": "pkg.MyClass",
        "usages": [
            {"fqn": "pkg.Handler", "name": "Handler", "node_type": "Class",
             "edge_type": "IMPORTS", "file_path": "src/handler.py", "start_line": 3},
            {"fqn": "tests.unit.test_handler.TestHandler", "name": "TestHandler",
             "node_type": "Class", "edge_type": "IMPORTS",
             "file_path": "tests/test_handler.py", "start_line": 10},
        ],
        "total": 2,
    }):
        result = await find_usages("pkg.MyClass", PROJECT_NAME)
    assert '<usages target="pkg.MyClass"' in result
    assert 'total="1"' in result  # test usage filtered
    assert 'name="Handler"' in result
    assert 'type="IMPORTS"' in result
    assert 'path="src/handler.py"' in result
    assert "TestHandler" not in result


# --- Project resolution ---


@pytest.mark.asyncio()
async def test_resolve_project_none_raises_when_there_is_something_to_choose() -> None:
    """Refusing needs a CHOICE to refuse between.

    This asserted the refusal against the default one-project roster until the
    in-stack job case landed: a job token is minted for one project, so the only
    project it can reach IS its project, and nine impediment reports had arrived
    with an empty `project_id` because nothing derived it. With two visible
    projects there is a second candidate to be wrong about, and the refusal is
    the right answer again — which is the case this test now names.
    """
    from mcp_server.tools.projects import get_project_overview

    two_projects = {"projects": [
        {"id": PROJECT_ID, "name": PROJECT_NAME, "language": "python", "status": "ready"},
        {"id": "22222222-2222-2222-2222-222222222222", "name": "other", "status": "ready"},
    ]}
    with (
        _patch_client("projects", list_projects=two_projects),
        pytest.raises(ValueError, match="No project specified"),
    ):
        await get_project_overview(None)


@pytest.mark.asyncio()
async def test_the_only_visible_project_is_derived_rather_than_refused() -> None:
    """The other half, pinned where the refusal is, so the two cannot drift apart.

    An in-stack job has no session and no working tree, so nothing can be derived
    from the caller — and exactly one visible project is not a guess, it is the
    only answer there is.
    """
    from mcp_server.tools.projects import get_project_overview

    with _patch_client(
        "projects",
        get_project={"id": PROJECT_ID, "name": PROJECT_NAME, "status": "ready"},
        get_project_stats={},
    ):
        result = await get_project_overview(None)

    assert PROJECT_NAME in result


@pytest.mark.asyncio()
async def test_resolve_project_not_found_raises() -> None:
    from mcp_server.tools.projects import get_project_overview

    with _patch_client("projects"), pytest.raises(ValueError, match="not found"):
        await get_project_overview("nonexistent-project")


# --- Synthesis ---


@pytest.mark.asyncio()
async def test_explore_entity_basic() -> None:
    from mcp_server.tools.graph import explore_entity

    with _patch_client("graph", get_entity_context={
        "entity": {
            "fqn": "a.b.C", "name": "C", "node_type": "Class",
            "file_path": "src/a/b.py", "start_line": 10,
        },
        "breadcrumb": [{"name": "a"}, {"name": "b"}],
    }):
        result = await explore_entity("a.b.C", PROJECT_NAME)
    assert 'fqn="a.b.C"' in result
    assert 'type="Class"' in result


# --- Batch store_knowledge ---


@pytest.mark.asyncio()
async def test_batch_store_knowledge_success() -> None:
    from mcp_server.tools.knowledge_tool import batch_store_knowledge

    mock = _make_mock_client(
        create_knowledge={"fqn": "k::note/test", "linked_count": 3, "title": "Test"},
    )
    with _MultiPatch(mock, "knowledge_tool"):
        entries = json.dumps([
            {"title": "A", "content": "aaa", "type": "note"},
            {"title": "B", "content": "bbb", "type": "decision"},
        ])
        result = await batch_store_knowledge(entries, PROJECT_NAME)
    assert 'succeeded="2"' in result
    assert 'failed="0"' in result
    assert mock.create_knowledge.call_count == 2


@pytest.mark.asyncio()
async def test_batch_store_knowledge_partial_failure() -> None:
    from mcp_server.tools.knowledge_tool import batch_store_knowledge

    call_count = 0

    async def _side_effect(pid: str, data: dict[str, object], *, line: object) -> dict[str, object]:
        nonlocal call_count
        call_count += 1
        if call_count == 2:
            raise RuntimeError("db down")
        return {"fqn": "k::note/ok", "linked_count": 1, "title": str(data["title"])}

    mock = _make_mock_client()
    mock.create_knowledge.side_effect = _side_effect
    with _MultiPatch(mock, "knowledge_tool"):
        entries = json.dumps([
            {"title": "OK", "content": "c", "type": "note"},
            {"title": "Fail", "content": "c", "type": "note"},
        ])
        result = await batch_store_knowledge(entries, PROJECT_NAME)
    assert 'succeeded="1"' in result
    assert 'failed="1"' in result
    assert "db down" in result


@pytest.mark.asyncio()
async def test_batch_store_knowledge_invalid_json() -> None:
    from mcp_server.tools.knowledge_tool import batch_store_knowledge

    mock = _make_mock_client()
    with _MultiPatch(mock, "knowledge_tool"):
        result = await batch_store_knowledge("not json", PROJECT_NAME)
    assert "knowledge_error" in result
    assert "Invalid JSON" in result


@pytest.mark.asyncio()
async def test_batch_store_knowledge_empty_array() -> None:
    from mcp_server.tools.knowledge_tool import batch_store_knowledge

    mock = _make_mock_client()
    with _MultiPatch(mock, "knowledge_tool"):
        result = await batch_store_knowledge("[]", PROJECT_NAME)
    assert "knowledge_error" in result
    assert "non-empty" in result


# --- Auto-detect affected_patterns ---


def test_infer_patterns_from_content() -> None:
    from ai_council_shared.pattern_inference import (
        infer_patterns_from_text as _infer_patterns_from_content,
    )

    # Dotted paths
    patterns = _infer_patterns_from_content(
        "Graph domain refactor",
        "Refactored graph_service.domain.knowledge and graph_service.storage.neo4j modules.",
    )
    assert any("graph_service\\.domain\\.knowledge" in p for p in patterns)
    assert any("graph_service\\.storage\\.neo4j" in p for p in patterns)

    # Class names with known suffixes
    patterns = _infer_patterns_from_content(
        "RagServiceImpl changes",
        "Updated RagServiceHandler and TelemetryClient for new protocol.",
    )
    assert any("RagServiceHandler" in p for p in patterns)
    assert any("TelemetryClient" in p for p in patterns)

    # Mixed
    patterns = _infer_patterns_from_content(
        "Orchestrator workflows",
        "Changed orchestrator_service.workflows. Also updated AnalysisWorker.",
    )
    assert any("orchestrator_service\\.workflows" in p for p in patterns)
    assert any("AnalysisWorker" in p for p in patterns)

    # No matches — returns empty list
    patterns = _infer_patterns_from_content("Simple note", "Nothing special here.")
    assert patterns == []

    # Deduplication — same identifier mentioned twice
    patterns = _infer_patterns_from_content(
        "graph_service.domain",
        "The graph_service.domain module is important.",
    )
    assert len([p for p in patterns if "graph_service\\.domain" in p]) == 1

    # Max 10 limit
    content = " ".join(f"mod_{i}.sub_{i}" for i in range(20))
    patterns = _infer_patterns_from_content("Many modules", content)
    assert len(patterns) <= 10


@pytest.mark.asyncio()
async def test_store_knowledge_reports_the_servers_inference_and_does_not_repeat_it() -> None:
    """Guessing anchors belongs to the write operation, not to this tool.

    It used to happen here, which meant it happened for agents and for nobody else: a person
    creating an entry through the UI got no guess and no warning. It now lives in
    `create_knowledge`, so every surface inherits it — and this tool must therefore NOT do it
    again. Inferring here would hand the domain a non-empty list, its `patterns_inferred`
    flag would say False for a guess that did happen, and this surface would be the only one
    able to contradict the others.
    """
    from mcp_server.tools.knowledge_tool import store_knowledge

    mock = _make_mock_client(
        create_knowledge={
            "fqn": "k::note/test", "linked_count": 2, "title": "Test",
            "patterns_inferred": True, "delivery_reach": "deliverable",
        },
        find_similar_knowledge={"results": []},
    )
    with _MultiPatch(mock, "knowledge_tool"):
        result = await store_knowledge(
            title="Graph domain refactor",
            content="Refactored graph_service.domain.knowledge module.",
            project=PROJECT_NAME,
            type="note",
            # affected_patterns intentionally omitted
        )

    # The request must carry what the AUTHOR wrote — nothing, here — so the domain is the one
    # that guesses. A non-empty list at this point is the duplicate creeping back.
    #
    # "Nothing" is the ABSENCE of the key, not an empty list: the two became different
    # instructions in ADR-108, where `[]` came to mean "deliberately no patterns" and
    # switches the guess OFF. This read `== []` when both meant the same thing; keeping it
    # would have demanded the tool send the one value that disables the very guess this
    # test exists to protect.
    data = mock.create_knowledge.call_args[0][1]
    assert "affected_patterns" not in data

    # And the report is the server's answer, not this side's.
    assert "auto_detected_patterns" in result
    assert "inferred from the title and body" in result


@pytest.mark.asyncio()
async def test_store_knowledge_sends_upsert_by_title() -> None:
    # The idempotency contract ("same title+type updates, not duplicates")
    # depends entirely on this flag reaching the gateway.
    from mcp_server.tools.knowledge_tool import store_knowledge

    mock = _make_mock_client(
        create_knowledge={"fqn": "k::note/test", "linked_count": 0, "title": "T"},
        find_similar_knowledge={"results": []},
    )
    with _MultiPatch(mock, "knowledge_tool"):
        await store_knowledge(title="T", content="c", project=PROJECT_NAME, type="note")
    data = mock.create_knowledge.call_args[0][1]
    assert data["upsert_by_title"] is True


@pytest.mark.asyncio()
async def test_batch_store_knowledge_sends_upsert_by_title() -> None:
    from mcp_server.tools.knowledge_tool import batch_store_knowledge

    mock = _make_mock_client(
        create_knowledge={"fqn": "k::note/test", "linked_count": 0, "title": "T"},
    )
    with _MultiPatch(mock, "knowledge_tool"):
        await batch_store_knowledge(
            json.dumps([{"title": "A", "content": "a", "type": "note"}]),
            PROJECT_NAME,
        )
    data = mock.create_knowledge.call_args[0][1]
    assert data["upsert_by_title"] is True


@pytest.mark.asyncio()
async def test_store_knowledge_no_auto_detect_when_patterns_provided() -> None:
    from mcp_server.tools.knowledge_tool import store_knowledge

    mock = _make_mock_client(
        create_knowledge={"fqn": "k::note/test", "linked_count": 1, "title": "Test"},
        find_similar_knowledge={"results": []},
    )
    with _MultiPatch(mock, "knowledge_tool"):
        result = await store_knowledge(
            title="Graph domain refactor",
            content="Refactored graph_service.domain.knowledge module.",
            project=PROJECT_NAME,
            type="note",
            affected_patterns=[".*custom_pattern.*"],
        )

    call_args = mock.create_knowledge.call_args
    data = call_args[0][1]
    patterns = data["affected_patterns"]
    assert patterns == [".*custom_pattern.*"]
    assert "auto_detected_patterns" not in result
    # An entry that HAS anchors must not be told it has none.
    assert "no_anchors" not in result


@pytest.mark.asyncio()
async def test_store_knowledge_says_so_when_it_ends_up_with_no_anchors() -> None:
    """An entry with no patterns reaches no code, and used to be told nothing at all.

    The write path rescues a missing `affected_patterns` by inferring from title and body,
    and reports the rescue when it works. When inference ALSO finds nothing, every reporting
    branch stayed quiet: `auto_detected` is False, and `fmt_dead_anchors` reads
    `pattern_bindings`, which is empty — "renders nothing when every anchor is live", and at
    zero anchors they are all live vacuously. The author saw a clean success for an entry no
    hook can ever deliver.

    Measured 2026-08-23: 27 of 994 live entries in this project are in that state, all with
    zero DOCUMENTS edges, among them three `decision` and two `procedure` — the types
    written precisely so they arrive at the right moment.
    """
    from ai_council_shared.pattern_inference import infer_patterns_from_text
    from mcp_server.tools.knowledge_tool import store_knowledge

    prose = "We agreed to keep the weekly review short and to end it on time."
    # The premise of the test, asserted rather than assumed: if inference ever learns to
    # find an anchor in this sentence, the test must say so instead of passing vacuously.
    assert infer_patterns_from_text("A short agreement", prose) == []

    mock = _make_mock_client(
        create_knowledge={
            "fqn": "k::note/test", "linked_count": 0, "title": "T",
            # The server's verdict: no anchors given, and its own guess found none either.
            "patterns_inferred": False, "delivery_reach": "unanchored",
        },
        find_similar_knowledge={"results": []},
    )
    with _MultiPatch(mock, "knowledge_tool"):
        result = await store_knowledge(
            title="A short agreement",
            content=prose,
            project=PROJECT_NAME,
            type="note",
        )

    assert "no_anchors" in result
    assert "no hook will deliver it" in result
    assert "auto_detected_patterns" not in result


# --- Duplicate detection in store_knowledge ---


@pytest.mark.asyncio()
async def test_store_knowledge_shows_likely_duplicates() -> None:
    from mcp_server.tools.knowledge_tool import store_knowledge

    mock = _make_mock_client(
        create_knowledge={"fqn": "k::note/new-entry", "linked_count": 1, "title": "New Entry"},
        find_similar_knowledge={"results": [
            {
                "fqn": "k::note/old-entry",
                "title": "Old Entry",
                "type": "note",
                "score": 0.92,
            },
        ]},
        # The neighbour's body, as `GET /knowledge/{fqn}` returns it: the same text, so the bodies
        # agree — a title alone no longer makes a duplicate (defect 7a99f9e4).
        get_knowledge={"fqn": "k::note/old-entry", "content": "Some content about the system."},
    )
    with _MultiPatch(mock, "knowledge_tool"):
        result = await store_knowledge(
            title="New Entry",
            content="Some content about the system.",
            project=PROJECT_NAME,
            type="note",
            affected_patterns=[".*something.*"],
        )

    assert "<likely_duplicates" in result
    assert 'count="1"' in result
    assert 'fqn="k::note/old-entry"' in result
    assert 'score="0.92"' in result
    assert "<action>Consider merging" in result
    assert 'target_fqn="k::note/new-entry"' in result
    assert 'source_fqns="k::note/old-entry"' in result

    # The suggestion must say what running it DESTROYS, and name both sides by title.
    #
    # A bare pair of fqns is not an address — it is two hash tails, and their order is the
    # difference between merging and deleting the wrong entry. That is not hypothetical: on
    # 2026-08-23 exactly this command was sent to a peer session with the arguments
    # transposed, and it was caught only because the recipient recognised the identifier.
    assert "RETIRES the sources" in result, (
        "the merge suggestion must say it retires the sources before someone runs it"
    )
    assert 'keep   "New Entry"' in result
    assert 'retire "Old Entry"' in result
    # No similar_entries section for entries above threshold
    assert "<similar_entries" not in result


@pytest.mark.asyncio()
async def test_store_knowledge_shows_similar_entries() -> None:
    from mcp_server.tools.knowledge_tool import store_knowledge

    mock = _make_mock_client(
        create_knowledge={"fqn": "k::note/new-entry", "linked_count": 1, "title": "New Entry"},
        find_similar_knowledge={"results": [
            {
                "fqn": "k::note/related-entry",
                "title": "Related Entry",
                "type": "note",
                "score": 0.78,
            },
        ]},
    )
    with _MultiPatch(mock, "knowledge_tool"):
        result = await store_knowledge(
            title="New Entry",
            content="Some content about the system.",
            project=PROJECT_NAME,
            type="note",
            affected_patterns=[".*something.*"],
        )

    assert "<similar_entries" in result
    assert 'fqn="k::note/related-entry"' in result
    assert 'score="0.78"' in result
    # No likely_duplicates section for entries below threshold
    assert "<likely_duplicates" not in result


# ---------------------------------------------------------------------------
# The searchable terms of a stored entry reach the author who can still act on them.
#
# The signal is produced by the WRITE (graph-service returns `search_terms` and
# `title_carries_subject`), for the reason its neighbours give: only the write knows what was
# finally stored. These tests are the other half — that the surface an agent reads renders it.
# A key that reaches the payload and never reaches the reader is dead code reporting itself as
# a feature.
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_store_knowledge_names_the_terms_a_searcher_would_type() -> None:
    """The case this exists for: a title that states its conclusion and not its subject.

    Measured on this project's own base, 1553 entries: a title carries one of its body's
    commonest identifiers about 15% of the time.
    """
    from mcp_server.tools.knowledge_tool import store_knowledge

    mock = _make_mock_client(
        create_knowledge={
            "fqn": "k::note/e",
            "linked_count": 1,
            "title": "Absence is collapsed at the last hop",
            "search_terms": [
                {"term": "avg_lcom", "count": 7, "tied": False, "tie_width": 1},
                {"term": "expert_review", "count": 1, "tied": True, "tie_width": 2},
            ],
            "title_carries_subject": False,
        },
    )
    with _MultiPatch(mock, "knowledge_tool"):
        result = await store_knowledge(
            title="Absence is collapsed at the last hop",
            content="avg_lcom and expert_review.",
            project=PROJECT_NAME,
            type="note",
            affected_patterns=[".*x.*"],
        )

    assert 'carried_by_title="no"' in result
    assert "avg_lcom" in result
    assert "expert_review" in result
    assert "update_knowledge(title=" in result
    # The terms are EVIDENCE, not an instruction to copy. Session 0d was told by the first
    # version of this line to put two words from an example into their title; following it
    # would have made the entry worse. The sentence must ask for the subject, not supply it.
    assert "name the subject in the title yourself" in result
    assert "often not the subject" in result
    # A term used once and tied must not read like one used seven times: measured, the two
    # separate by 20.1 against 5.2. Printing them alike invites acting on the weak one.
    # The count rides along, and a tie says the order means nothing. The strong/weak SPLIT was
    # retracted the same hour it shipped: rare terms turned out to be the better handles
    # (corpus frequency 0.6 % against 1.4 %, distinctive 71.3 % against 59.8 %), and the number
    # that justified calling them weak was a fact about titles, not about terms.
    assert "avg_lcom (7)" in result
    assert "tied" in result, "an alphabetically decided order must not read as a ranking"
    assert "Weak" not in result


@pytest.mark.asyncio
async def test_store_knowledge_says_so_when_the_title_already_names_the_subject() -> None:
    """The control. Without it, "always warn" passes the test above and the signal is noise."""
    from mcp_server.tools.knowledge_tool import store_knowledge

    mock = _make_mock_client(
        create_knowledge={
            "fqn": "k::note/e",
            "linked_count": 1,
            "title": "avg_lcom is never reported as zero",
            "search_terms": [
                {"term": "avg_lcom", "count": 5, "tied": False, "tie_width": 1},
            ],
            "title_carries_subject": True,
        },
    )
    with _MultiPatch(mock, "knowledge_tool"):
        result = await store_knowledge(
            title="avg_lcom is never reported as zero",
            content="avg_lcom.",
            project=PROJECT_NAME,
            type="note",
            affected_patterns=[".*x.*"],
        )

    assert 'carried_by_title="yes"' in result
    assert "update_knowledge(title=" not in result


@pytest.mark.asyncio
async def test_a_body_with_no_identifiers_still_renders_the_axis() -> None:
    """An empty signal renders and says it is empty.

    With no header carrying a count, a section that appears only sometimes leaves "the title
    names its subject" indistinguishable from "nobody looked".
    """
    from mcp_server.tools.knowledge_tool import store_knowledge

    mock = _make_mock_client(
        create_knowledge={
            "fqn": "k::note/e",
            "linked_count": 1,
            "title": "Ordinary prose",
            "search_terms": [],
            "title_carries_subject": False,
        },
    )
    with _MultiPatch(mock, "knowledge_tool"):
        result = await store_knowledge(
            title="Ordinary prose",
            content="no identifiers here at all",
            project=PROJECT_NAME,
            type="note",
            affected_patterns=[".*x.*"],
        )

    assert 'carried_by_title="n/a"' in result
    assert "no identifiers" in result


def test_the_write_produces_every_key_the_renderer_reads() -> None:
    """Derived from the OPPOSITE side of the seam, so the two cannot drift apart.

    A test that lists the renderer's keys is written by whoever forgot one. This reads the
    producer — graph-service's store result — and requires the renderer to mention each key it
    actually emits for this signal.
    """
    import inspect

    from mcp_server.tools import knowledge_tool as render

    from tests.knowledge_modules import knowledge_source

    produced = {
        key for key in ("search_terms", "title_carries_subject")
        if f'"{key}":' in knowledge_source()
    }
    assert produced == {"search_terms", "title_carries_subject"}, (
        "the write stopped producing one of these keys; the renderer below now reads a key "
        "nobody sets, and will silently render the empty form for every entry"
    )
    rendered = inspect.getsource(render)
    for key in produced:
        assert f'"{key}"' in rendered or f"'{key}'" in rendered, (
            f"graph-service emits {key!r} on every knowledge write and no MCP surface reads it"
        )


@pytest.mark.asyncio
async def test_a_body_with_no_pronounced_subject_says_so() -> None:
    """A tie wider than what is shown is a fact about the ENTRY, not about the hint.

    Measured by session f2: ties longer than three terms are 10.4 % of the corpus and score 6.9
    separation against 14.2 for the rest. Printing three of twelve equals as though they were
    the answer hides that; the width is computed from the same single entry as the terms.
    """
    from mcp_server.tools.knowledge_tool import store_knowledge

    mock = _make_mock_client(
        create_knowledge={
            "fqn": "k::note/e",
            "linked_count": 1,
            "title": "Something about many things",
            "search_terms": [
                {"term": "aa_bb", "count": 2, "tied": True, "tie_width": 12},
                {"term": "cc_dd", "count": 2, "tied": True, "tie_width": 12},
                {"term": "ee_ff", "count": 2, "tied": True, "tie_width": 12},
            ],
            "title_carries_subject": False,
        },
    )
    with _MultiPatch(mock, "knowledge_tool"):
        result = await store_knowledge(
            title="Something about many things", content="…", project=PROJECT_NAME,
            type="note", affected_patterns=[".*x.*"],
        )

    assert "12 identifiers equally often" in result
    assert "no single subject" in result


@pytest.mark.asyncio
async def test_a_clear_subject_does_not_get_the_crowded_note() -> None:
    """The control: without it, "always say the entry is unfocused" passes the test above."""
    from mcp_server.tools.knowledge_tool import store_knowledge

    mock = _make_mock_client(
        create_knowledge={
            "fqn": "k::note/e",
            "linked_count": 1,
            "title": "A conclusion",
            "search_terms": [
                {"term": "aa_bb", "count": 9, "tied": False, "tie_width": 1},
            ],
            "title_carries_subject": False,
        },
    )
    with _MultiPatch(mock, "knowledge_tool"):
        result = await store_knowledge(
            title="A conclusion", content="…", project=PROJECT_NAME,
            type="note", affected_patterns=[".*x.*"],
        )

    assert "leans on none of them" not in result


@pytest.mark.asyncio
async def test_a_listing_says_it_is_ordered_by_recency_not_relevance() -> None:
    """The busiest surface in the product does not rank, and now says so.

    Measured by session f2 across 225 transcripts: 410 calls to
    `list_knowledge(name_match=...)` against 31 to `ask_question`, and 75 % of those filters
    are ONE ordinary word. `list_knowledge` orders by `k.updated_at DESC` — a reader taking the
    top of the list as the best match is reading a recency list as a relevance list, and until
    this line nothing on the surface said otherwise.
    """
    from mcp_server.tools.knowledge_tool import list_knowledge

    mock = _make_mock_client(
        list_knowledge={
            "entries": [
                {"fqn": "k::note/a", "title": "One", "type": "note"},
                {"fqn": "k::note/b", "title": "Two", "type": "note"},
            ],
            "total": 2,
        },
    )
    with _MultiPatch(mock, "knowledge_tool"):
        result = await list_knowledge(project=PROJECT_NAME, name_match="budget")

    assert 'order="updated_at desc"' in result
    assert "NOT by how well an entry matches" in result


@pytest.mark.asyncio
async def test_a_single_row_gets_no_ordering_lecture() -> None:
    """The control: one row has no order, and saying so on every call is noise."""
    from mcp_server.tools.knowledge_tool import list_knowledge

    mock = _make_mock_client(
        list_knowledge={
            "entries": [{"fqn": "k::note/a", "title": "One", "type": "note"}],
            "total": 1,
        },
    )
    with _MultiPatch(mock, "knowledge_tool"):
        result = await list_knowledge(project=PROJECT_NAME, name_match="budget")

    assert "NOT by how well an entry matches" not in result
    assert 'order="updated_at desc"' in result, (
        "the attribute is a fact and stays; only the sentence is conditional"
    )


@pytest.mark.asyncio
async def test_an_empty_title_filter_says_where_the_word_does_live() -> None:
    """The commonest thing this surface does badly, and the commonest thing it does.

    `list_knowledge(name_match=...)` carries 410 of 451 knowledge reads across 225 transcripts
    against 31 for `ask_question`, 75 % of the filters are ONE ordinary word, and **120 of 415
    real listings returned nothing at all**. The most-typed word in this project's history is
    `agentmemory` — 37 filters, 0 titles carrying it, 27 bodies and 10 tag sets that do. The
    answer was four words and a full stop, on top of a full shelf.
    """
    from mcp_server.tools.knowledge_tool import list_knowledge

    mock = _make_mock_client(
        list_knowledge={
            "entries": [], "total": 0, "word_in_bodies": 27,
            "word_in_tags": [
                {"tag": "agentmemory-adoption", "entries": 5},
                {"tag": "agentmemory-audit", "entries": 3},
            ],
        },
    )
    with _MultiPatch(mock, "knowledge_tool"):
        result = await list_knowledge(project=PROJECT_NAME, name_match="agentmemory")

    assert "reads TITLES only" in result
    assert "27 entries contain it in their BODY" in result
    # NAMED, never counted. A count makes the reader invent a value, and the value they invent
    # is the word they typed — the one that just matched nothing. f2 found that by following
    # this line's own advice into a second empty page.
    assert "agentmemory-adoption (5)" in result
    assert "agentmemory-audit (3)" in result
    assert 'tags="agentmemory"' not in result, (
        "offering the bare typed word back is exactly the defect: it matched nothing"
    )
    # And no advice at all any more — see `test_the_tagged_entries_are_handed_over…`. A hint to
    # a searcher is taken one time in six on this surface, so the entries travel instead.
    assert "list_knowledge(tags=" not in result, (
        "the advice came back; on this surface advice is taken 4 times in 25 and the reader "
        "spends another turn to act on it"
    )


@pytest.mark.asyncio
async def test_a_genuinely_empty_base_still_says_nothing_is_there() -> None:
    """The control, and it is the load-bearing half.

    "We have nothing about this" and "you asked the wrong surface" are different answers, and a
    line that appears on every empty page turns them into one. Without this test, "always print
    the signpost" passes the case above and quietly removes the honest zero.
    """
    from mcp_server.tools.knowledge_tool import list_knowledge

    mock = _make_mock_client(
        list_knowledge={"entries": [], "total": 0, "word_in_bodies": 0, "word_in_tags": []},
    )
    with _MultiPatch(mock, "knowledge_tool"):
        result = await list_knowledge(project=PROJECT_NAME, name_match="flurbix")

    assert "No matching entries." in result
    assert "reads TITLES only" not in result


@pytest.mark.asyncio
async def test_a_word_only_in_bodies_does_not_invent_a_tag_filter() -> None:
    """Offering `tags=` when nothing is tagged sends the reader to a second dead end."""
    from mcp_server.tools.knowledge_tool import list_knowledge

    mock = _make_mock_client(
        list_knowledge={"entries": [], "total": 0, "word_in_bodies": 4, "word_in_tags": []},
    )
    with _MultiPatch(mock, "knowledge_tool"):
        result = await list_knowledge(project=PROJECT_NAME, name_match="whatever")

    assert "4 entries contain it in their BODY" in result
    assert "carry it as a TAG" not in result
    assert 'list_knowledge(tags=' not in result
    assert "ask_question reads bodies" in result


def test_a_handed_over_entry_is_not_counted_as_a_result() -> None:
    """Telemetry counts `<entry` to record how many a call returned — the handover must not.

    An empty title filter that hands back five tagged entries returned ZERO. If the handover
    reused `<entry>`, the "came back empty" column would stop counting the exact case the
    handover exists for, and the surface would look healthy precisely where it is not.

    That confusion is already recorded two functions below `_knowledge_list_result`: `empty`
    versus `entries` on `read_task_note` once showed a confident 0/N for a tool that answers
    empty on every fresh task.
    """
    from mcp_server.telemetry.fingerprints import _knowledge_list_result

    handover = (
        '<knowledge count="0" total="0">No matching entries. …'
        '<by_tag count="2">These did NOT match the title filter…</by_tag>'
        '<by_tag_entry type="note"><title>One</title><fqn>p::a</fqn></by_tag_entry>'
        '<by_tag_entry type="note"><title>Two</title><fqn>p::b</fqn></by_tag_entry>'
        "</knowledge>"
    )

    assert _knowledge_list_result(handover)["entries"] == 0, (
        "the handover was counted as a result; an empty listing now reports as a full one and "
        "the 'came back empty' column loses the case it exists to watch"
    )


def test_a_real_listing_is_still_counted() -> None:
    """The control: without it, "count nothing" passes the test above."""
    from mcp_server.telemetry.fingerprints import _knowledge_list_result

    real = (
        '<knowledge shown="2" total="2">'
        '<entry type="note"><title>One</title></entry>'
        '<entry type="note"><title>Two</title></entry></knowledge>'
    )

    assert _knowledge_list_result(real)["entries"] == 2


@pytest.mark.asyncio
async def test_a_multi_word_filter_says_the_count_is_for_the_whole_phrase() -> None:
    """Two true numbers about two different questions must not sit side by side unlabelled.

    On a multi-word filter this line stands beside `partial_total`, which counts entries
    matching ANY of the words: for `response budget` that is 14 there and 10 here. A reader
    handed two numbers and no questions will assume they answer one — the same producer /
    consumer mismatch this surface produced twice already tonight, now between two lines of a
    single answer.
    """
    from mcp_server.tools.knowledge_tool import list_knowledge

    mock = _make_mock_client(
        list_knowledge={
            "entries": [], "total": 0, "word_in_bodies": 10, "word_in_tags": [],
            "name_match": "response budget",
        },
    )
    with _MultiPatch(mock, "knowledge_tool"):
        result = await list_knowledge(project=PROJECT_NAME, name_match="response budget")

    assert "that whole phrase" in result
    assert "10 entries contain it in their BODY" in result


@pytest.mark.asyncio
async def test_a_single_word_filter_still_says_word() -> None:
    """The control: the qualifier must not appear where there is only one word to qualify."""
    from mcp_server.tools.knowledge_tool import list_knowledge

    mock = _make_mock_client(
        list_knowledge={
            "entries": [], "total": 0, "word_in_bodies": 3, "word_in_tags": [],
            "name_match": "agentmemory",
        },
    )
    with _MultiPatch(mock, "knowledge_tool"):
        result = await list_knowledge(project=PROJECT_NAME, name_match="agentmemory")

    assert "that word" in result
    assert "phrase" not in result


class TestTheHintNamesTheWordWithTheHit:
    """`partial_total` says how big the union is; the union's size comes from the COMMONEST word.

    So the number and the word worth searching are usually different words, and the old line
    ("N entries match at least one of them — search a single word") left the choice to the
    reader. Session f2 measured what readers choose, across 35 real retries after an empty
    listing, scored on whether the search ENDED IN AN OPENED ENTRY:

        narrowed to their OWN words (n=14)   opened an entry  7 %   second zero 36 %
        picked a DIFFERENT word     (n=21)   opened an entry 10 %   second zero 19 %

    Narrowing is worse on both scorings, and the hint advised narrowing. An earlier form of
    this number (46 % against 23 %) scored a non-empty page as success and was retracted by
    its author — rows coming back is not the searcher finding what they came for. The
    ordering held; the magnitude did not. The mechanism, from the case
    taken apart by hand: `Short-FQN canonicalisation`, partial_total=1, agent narrowed to
    `Short-FQN` — the rarer-LOOKING word — and got zero, because the one entry matched
    `canonicalisation`.
    """

    def test_it_names_the_hit_and_the_miss(self) -> None:
        from mcp_server.tools.knowledge_tool import _word_hits_hint

        out = _word_hits_hint({"word_hits": [
            {"word": "short-fqn", "entries": 0},
            {"word": "canonicalisation", "entries": 1},
        ]})

        assert "`canonicalisation` (1)" in out
        assert "`short-fqn` matches none" in out, (
            "naming the MISS is half the value: the agent learns their main word is unknown "
            "here, which today they cannot learn at all"
        )

    def test_a_single_word_query_gets_nothing(self) -> None:
        """The control. With one word there is no choice to inform, and a line saying so on
        every empty page is the noise this project keeps measuring the cost of."""
        from mcp_server.tools.knowledge_tool import _word_hits_hint

        assert _word_hits_hint({"word_hits": [{"word": "agentmemory", "entries": 0}]}) == ""
        assert _word_hits_hint({}) == ""

    def test_when_no_word_hits_it_says_so_rather_than_going_quiet(self) -> None:
        """An empty union is a fact the reader can act on — it means the base is the wrong
        place, not that they picked the wrong word."""
        from mcp_server.tools.knowledge_tool import _word_hits_hint

        out = _word_hits_hint({"word_hits": [
            {"word": "flurbix", "entries": 0}, {"word": "zonto", "entries": 0},
        ]})

        assert "None of your words" in out

    def test_every_word_hitting_names_them_all(self) -> None:
        """No miss clause when there is no miss — a sentence that always ends the same way
        stops being read."""
        from mcp_server.tools.knowledge_tool import _word_hits_hint

        out = _word_hits_hint({"word_hits": [
            {"word": "agent", "entries": 119}, {"word": "login", "entries": 13},
        ]})

        assert "`agent` (119)" in out and "`login` (13)" in out
        assert "matches none" not in out


@pytest.mark.asyncio
async def test_the_no_branch_says_which_vocabulary_it_checked() -> None:
    """The sentence must claim only what the shape rule can support.

    Reported by session `ai-council-4f`, 2026-09-08: an entry titled with
    `typescript:S3735`, `tsc` and `eslint` — all three occurring in the body —
    was told "the title carries no identifier this body uses" and advised to
    rename. The advice was wrong; the title already named the subject.

    None of the three is an identifier under `_IDENTIFIER`, and that is by
    design: bare lowercase words cannot match, which is the whole reason the
    measure separates from chance. Measured while writing this — the colon is
    NOT the cause, a bare ``S3735`` is equally unmatched, being one capital
    short of the acronym branch::

        S3735 -> []      typescript:S3735 -> []      TS6133 -> ['TS6133']
        tsc   -> []      eslint           -> []      SonarQube -> ['SonarQube']

    So the defect is not the extraction. It is that a verdict about ONE
    vocabulary was rendered as a verdict about the title, and the author who
    believes it makes their title worse. The fixture is built by running the
    real producer, so it cannot assert a shape the producer does not emit.
    """
    from ai_council_shared.subject_terms import subject_terms_ranked, title_carries_subject
    from mcp_server.tools.knowledge_tool import store_knowledge

    body = (
        "SonarQube raised typescript:S3735 on a void operator, and tsc raised "
        "TS6133 beside it. eslint had nothing to say. The typescript:S3735 rule "
        "and tsc disagree about void; eslint stays quiet."
    )
    title = "typescript:S3735, tsc and eslint disagree about void"
    ranked = subject_terms_ranked(body)
    assert ranked, "control: the body must have terms, or this is the n/a branch"
    assert not title_carries_subject(title, body), (
        "control: this title must fail the shape rule while repeating body words"
    )

    mock = _make_mock_client(
        create_knowledge={
            "fqn": "k::note/e",
            "linked_count": 1,
            "title": title,
            "search_terms": [
                {"term": t.term, "count": t.count, "tied": t.tied, "tie_width": t.tie_width}
                for t in ranked
            ],
            "title_carries_subject": False,
        },
    )
    with _MultiPatch(mock, "knowledge_tool"):
        result = await store_knowledge(
            title=title, content=body, project=PROJECT_NAME, type="note",
            affected_patterns=[".*x.*"],
        )

    assert 'carried_by_title="no"' in result
    assert "The title carries no identifier this body uses." not in result, (
        "an unqualified claim the check cannot support"
    )
    assert "snake_case" in result and "camelCase" in result, (
        "the sentence must name the vocabulary it searched, so an author whose "
        "title names the subject in plain words can see why it was not counted"
    )


@pytest.mark.asyncio
async def test_a_title_the_rule_cannot_read_is_not_told_it_omitted_the_subject() -> None:
    """The third door out of the same defect, found by `ai-council-4f` on 2026-09-08.

    The `no` branch was scoped to name the vocabularies it cannot see — bare and dotted
    lowercase (`tsc`, `context.sh`) and single-capital codes (`S3735`). It missed the case
    where the title carries no ASCII letter at all: every branch of the shape rule needs one,
    so `title_carries_subject` can only ever answer `False`, and rendering that as "the title
    carries none of the terms this body uses" reports a verdict nobody reached — then tells
    the author to rename.

    Measured on the live base 2026-09-09: 115 of 3 122 titles (3.68 %) carry no ASCII letter,
    and 109 of those have bodies that DO yield identifiers, so 109 authors were in that branch.

    The class is NOT "a Russian title" — the second control below is what settles that, and it
    matters: an identifier does not translate, and 16.7 % of Russian-titled entries already
    carry a top-3 identifier (`knowledge/decision/b0eca9996ed04284aa739ed7f0b523f6`).
    """
    from ai_council_shared.subject_terms import (
        subject_terms_ranked,
        title_carries_subject,
        title_is_judgeable,
    )
    from mcp_server.tools.knowledge_tool import store_knowledge

    body = (
        "The delivery_budget is read by format_context and by hook_delivery alike. "
        "delivery_budget is not the same number as hook_delivery, and format_context "
        "min-es them. delivery_budget again, format_context again."
    )
    title = "Бюджет доставки читается двумя потребителями и означает разное"

    ranked = subject_terms_ranked(body)
    assert ranked, "control: the body must offer terms, or this is the existing n/a branch"
    assert not title_carries_subject(title, body), (
        "control: this title fails the rule, which is exactly what must NOT be reported "
        "as an editorial verdict"
    )
    assert not title_is_judgeable(title), "control: it fails for the structural reason"

    def _stored(t: str) -> dict[str, object]:
        return {
            "fqn": "k::note/e",
            "linked_count": 1,
            "title": t,
            "search_terms": [
                {"term": x.term, "count": x.count, "tied": x.tied, "tie_width": x.tie_width}
                for x in ranked
            ],
            "title_carries_subject": title_carries_subject(t, body),
        }

    mock = _make_mock_client(create_knowledge=_stored(title))
    with _MultiPatch(mock, "knowledge_tool"):
        result = await store_knowledge(
            title=title, content=body, project=PROJECT_NAME, type="note",
            affected_patterns=[".*x.*"],
        )

    assert 'carried_by_title="no"' not in result, (
        "a verdict the rule could not reach must not be rendered as one it did"
    )
    assert "name the subject in the title yourself" not in result, (
        "the prescription must not reach a title that could never have satisfied it"
    )
    assert 'carried_by_title="n/a"' in result, (
        "unmeasurable is its own state — the project's own rule for a signal that cannot "
        "be computed, applied to a verdict rather than a rate"
    )
    assert "ASCII" in result or "Latin" in result, (
        "it must say WHY it could not judge, where the author reads it"
    )

    # The control that decides this is about the vocabulary, not the language. The same
    # Cyrillic title carrying one Latin handle must be judged normally.
    carried = "Бюджет доставки: format_context и hook_delivery означают разное"
    assert title_is_judgeable(carried)
    assert title_carries_subject(carried, body), "control: it really does carry a term"
    mock2 = _make_mock_client(create_knowledge=_stored(carried))
    with _MultiPatch(mock2, "knowledge_tool"):
        result2 = await store_knowledge(
            title=carried, content=body, project=PROJECT_NAME, type="note",
            affected_patterns=[".*x.*"],
        )
    assert 'carried_by_title="yes"' in result2, (
        "a Cyrillic title is not exempt — it is judged the moment it carries a handle"
    )
