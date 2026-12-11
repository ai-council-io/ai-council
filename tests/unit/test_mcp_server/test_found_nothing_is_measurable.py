"""A tool that can ASK must be able to say it found nothing (AF-77).

The "Found nothing" column counts result fingerprints whose `entries` is 0. Only five tool
names ever produced that key, so for every other tool the numerator was zero BY
CONSTRUCTION and the panel printed `0/N` — which reads as "never came back empty", the
healthiest possible cell, for exactly the tools nothing was known about. `search_code`, the
most-called search in the product, was one of them.

Two rules, and this file is the mechanism for both:

1. **Every tool that can ask a question reports `entries`.** The roster is taken from
   `followup._QUERY_TOOLS` — telemetry-service's own answer to "which tools ASK", already
   used to decide what a follow-up is. Deriving it from there rather than restating it here
   means the two halves cannot come to disagree about what a search is. (A cross-service
   import, in a test, on purpose: binding the two definitions is the whole point.)
2. **The count is checked against the REAL formatter**, empty and non-empty, so the pair
   can only break by changing one side and leaving the other. A fixture string would be a
   third copy of the markup that drifts with both and agrees with neither — the lesson of
   `test_brief_fingerprint_matches_the_formatter.py`, where a wrong tag made healthy briefs
   report zero entries.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from ai_council_telemetry.storage.followup import _QUERY_TOOLS  # noqa: PLC2701
from mcp_server.telemetry.fingerprints import result_extractor_for
from mcp_server.tools.enforcement import (  # noqa: PLC2701
    _fmt_brief,
    _fmt_check,
    _fmt_similar,
)
from mcp_server.tools.formatters import format_code_search, format_search
from mcp_server.tools.knowledge_tool import list_knowledge
from mcp_server.tools.task_workspace import (  # noqa: PLC2701
    _fmt_check_diff_conventions,
)

# ---------------------------------------------------------------------------
# One renderer per query tool, driven with a known number of hits.
# ---------------------------------------------------------------------------
from tests.unit.gateway_double import gateway_double


def _search(n: int) -> str:
    return format_search({
        "query": "retry",
        "total": n,
        "results": [
            {"fqn": f"p::function/f{i}", "name": f"f{i}", "file_path": "a.py", "score": 0.9}
            for i in range(n)
        ],
    })


def _grep(n: int) -> str:
    return format_code_search({
        "query": "retry",
        "total": n,
        "matches": [
            {"file_path": "a.py", "line_number": i + 1, "content": "retry()"}
            for i in range(n)
        ],
    })


def _list_knowledge(n: int) -> str:
    """`list_knowledge` renders inline rather than through a named formatter, so the whole
    tool is driven with a stubbed gateway — same principle, one layer out."""
    client = gateway_double(get_session_branch={"branch": ""}, list_knowledge={
        "entries": [
            {
                "fqn": f"p::knowledge/decision/{i}",
                "type": "decision",
                "format": "markdown",
                "title": f"Decision {i}",
                "linked_count": 0,
                "created_at": "2026-08-01T00:00:00+00:00",
            }
            for i in range(n)
        ],
        "total": n,
        "has_more": False,
    })
    with (
        patch("mcp_server.tools.knowledge_tool.get_client", return_value=client),
        patch(
            "mcp_server.tools.knowledge_tool.resolve_project",
            AsyncMock(return_value="pid"),
        ),
        patch("mcp_server.tools.knowledge_tool.resolve_repo", AsyncMock(return_value="")),
        patch("mcp_server.tools.knowledge_tool.current_task_id", return_value=""),
    ):
        return asyncio.run(list_knowledge(project="p"))


def _brief(n: int) -> str:
    return _fmt_brief({
        "target_fqn": "p::python_module/x.y",
        "target_type": "PythonModule",
        "summary": "",
        "knowledge": [
            {"type": "decision", "title": f"D{i}", "fqn": f"p::knowledge/decision/{i}"}
            for i in range(n)
        ],
        "conventions": [], "dependencies": [], "problems": [], "findings": [], "similar": [],
    })


def _check(n: int) -> str:
    return _fmt_check({
        "results": [{
            "path": "a.py",
            "resolved_fqn": "p::python_module/a",
            "conventions": [
                {
                    "fqn": f"p::convention/{i}", "name": f"R{i}",
                    "description": "do it", "severity": "must",
                }
                for i in range(n)
            ],
            "recent_violations": [], "positive_examples": [], "findings": [],
        }],
        "project_conventions": [], "warnings": [], "procedures": [],
    })


def _check_diff(n: int) -> str:
    return _fmt_check_diff_conventions(
        task_id="t", head_sha="h", working_tree_hash="w",
        file_to_fqn=[{"path": "a.py", "fqns": ["p::module/a"], "provisional": False}],
        applicable_conventions=[
            {
                "convention_fqn": f"p::convention/{i}", "name": f"R{i}", "severity": "must",
                "description": "do it", "files": ["a.py"], "any_provisional": False,
            }
            for i in range(n)
        ],
    )


def _similar(n: int) -> str:
    return _fmt_similar({
        "total_searched": n,
        "results": [
            {
                "fqn": f"p::function/f{i}", "node_type": "Function",
                "file_path": "a.py", "score": 0.8, "snippet": "x", "knowledge": [],
            }
            for i in range(n)
        ],
    })


#: Renderer per query tool. Named explicitly BECAUSE the roster is derived: the test below
#: fails when `_QUERY_TOOLS` gains a name this map has no renderer for, which is the moment
#: someone must decide what "found nothing" means for it — rather than the silent default of
#: never being able to say it.
_RENDERERS: dict[str, Callable[[int], str]] = {
    "search_code": _search,
    "grep_code": _grep,
    "list_knowledge": _list_knowledge,
    "brief_me_on": _brief,
    "brief_me_on_diff": _brief,
    "check_conventions_before_editing": _check,
    "check_diff_conventions": _check_diff,
    "find_similar_implementations": _similar,
    # `ask_question` renders evidence through `format_answer` and is covered by the
    # baseline only — it is listed here so the completeness check below is honest about
    # what is NOT driven, instead of the roster quietly shrinking.
}

_NOT_DRIVEN = {"ask_question"}


def test_every_query_tool_has_a_renderer_here() -> None:
    """The derivation is the mechanism; an unlisted tool must break the build."""
    missing = set(_QUERY_TOOLS) - set(_RENDERERS) - _NOT_DRIVEN
    assert not missing, (
        f"telemetry-service counts {sorted(missing)} as tools that ASK, and this gate "
        "cannot check whether they can report finding nothing. Add a renderer, or say "
        "in `_NOT_DRIVEN` why the tool is exempt."
    )


@pytest.mark.parametrize("tool", sorted(_RENDERERS))
def test_an_empty_answer_reports_zero_entries(tool: str) -> None:
    fingerprint: dict[str, Any] = dict(result_extractor_for(tool)(_RENDERERS[tool](0)))

    assert fingerprint.get("entries") == 0, (
        f"{tool} answered with nothing and its fingerprint does not say so, so the "
        "'Found nothing' column can never count it — and prints 0/N, which reads as a "
        "perfect score"
    )


@pytest.mark.parametrize("tool", sorted(_RENDERERS))
def test_a_full_answer_reports_what_it_carried(tool: str) -> None:
    """The control case: without it, a hard-coded `entries: 0` would pass the test above."""
    fingerprint: dict[str, Any] = dict(result_extractor_for(tool)(_RENDERERS[tool](3)))

    assert fingerprint.get("entries", 0) > 0, (
        f"{tool} carried three items and reported none"
    )


def test_a_write_reports_no_count_at_all() -> None:
    """The other side of the tri-state, and it must stay absent rather than become 0.

    A write has no results to find. Reporting 0 would file every successful save under
    "found nothing"; reporting 1 would claim a search succeeded. Saying nothing is the
    honest answer, and the panel renders an em dash for it.
    """
    saved = '<task_note_saved chars="12" updated_at="x" cleared="false" />'

    assert "entries" not in result_extractor_for("write_task_note")(saved)
