"""Every broad `except` in an MCP tool module is accounted for (ADR-204).

2026-10-13: `get_project_overview` caught every failure of the statistics read with
`except Exception: stats = {}` — no log line — and the formatter left the `<stats>` block out, so
"this project has no graph data" and "the gateway did not answer" read the same. The project
already had the mechanism for this (`ai_council_shared.degradation.degraded_marker`, rendered by
`formatters.fmt_degraded`); five more handlers swallowed the same way. A rule in a convention did
not reach them; this gate does.

Every handler of `Exception`, `BaseException` or no type, in every module under
`mcp_server/tools/`, is in `_ACCOUNTED` with one of four categories:

* ``declares`` — the reader is told the part was not read. CHECKED here: the handler builds a
  marker — calls `degraded_marker` or writes a dict with ``kind`` and ``detail`` — that the
  tool's answer renders through `fmt_degraded`.
* ``reports`` — the failure goes back to the caller as the answer, in words.
* ``refuses`` — the call is refused, with the cause.
* ``exempt`` — a decision not to tell, with its reason.

A new handler fails until it is classified; a classified handler that no longer exists fails
too. What it does NOT see: a narrower `except` (`GRPCError`, `OSError`) that swallows the same
way, and whether the marker a `declares` handler builds actually reaches the rendered answer —
that is each site's effect test.
"""

from __future__ import annotations

import ast
from pathlib import Path

import mcp_server.tools

TOOLS = Path(mcp_server.tools.__file__).parent

#: (module, enclosing function, nth broad handler in it) -> (category, reason)
_ACCOUNTED: dict[tuple[str, str, int], tuple[str, str]] = {
    ("enforcement.py", "_retrieve_nearby_knowledge", 0): (
        "declares", "the nearby-knowledge net is declared beside the other unread sections"),
    ("enforcement.py", "_rulebook_switched_off", 0): (
        "exempt", "unreadable limits keep the default — rules counted, the count line says when to ask"),
    ("graph.py", "_suggest_entities", 0): (
        "declares", "a failed search for similar names is not 'entity not found'"),
    ("duplicate_check.py", "check_neighbours", 0): (
        "declares", "a duplicate check that did not run is not 'no similar entries'"),
    ("duplicate_check.py", "_read_body", 0): (
        "declares", "a neighbour whose body was not read is 'not judged', never a verdict"),
    ("knowledge_tool.py", "_store_one", 0): (
        "reports", "each failed item of a batch store is listed with its error"),
    ("metrics.py", "get_quality_dashboard", 0): (
        "declares", "the problem-kinds read is declared unread on the dashboard"),
    ("projects.py", "get_project_overview", 0): (
        "declares", "statistics that could not be read are not 'no graph data'"),
    ("search.py", "_with_written_knowledge", 0): (
        "declares", "written knowledge that could not be looked up is not 'none matched'"),
    ("search.py", "_token_backoff", 0): (
        "declares", "a token index that did not answer is not 'nothing found'"),
    ("task_workspace.py", "brief_me_on_diff", 0): (
        "declares", "an FQN whose brief failed is named among the unreachable"),
    ("tickets.py", "_tickets_by_code", 0): (
        "declares", "tickets that could not be looked up are not 'no tickets for this code'"),
    ("branch_anchors.py", "_observed_branch", 0): (
        "refuses", "the write is refused rather than anchored on a guessed branch"),
    ("branch_anchors.py", "_anchors_for_named_branch", 0): (
        "reports", "the resolution's warning tells the caller the entry went to the defaults"),
    ("branch_anchors.py", "_project_has_branches", 0): (
        "exempt", "a lookup outage must not refuse a write the author cannot fix, see docstring"),
    ("review_defects.py", "check_findings", 0): (
        "reports", "the review answer says 'defect register: NOT CHECKED' with the cause; the findings stay whole"),
    ("origin_line.py", "_branch_rows", 0): (
        "reports", "place_by_origin puts a warning on the resolution: the session's reads were not used"),
    ("branch_anchors.py", "_projects_reported_instead", 0): (
        "exempt", "it only decorates a refusal already decided, and may only add a cause"),
    ("switch_mode.py", "_client_session", 0): (
        "exempt", "reading a request header that is absent means no session, nothing was read"),
}

_CATEGORIES = {"declares", "reports", "refuses", "exempt"}


def _is_broad(handler: ast.ExceptHandler) -> bool:
    kind = handler.type
    if kind is None:
        return True
    names = kind.elts if isinstance(kind, ast.Tuple) else [kind]
    return any(isinstance(n, ast.Name) and n.id in ("Exception", "BaseException") for n in names)


def _handlers(source: str) -> list[tuple[str, int, ast.ExceptHandler]]:
    found: list[tuple[str, int, ast.ExceptHandler]] = []
    counts: dict[str, int] = {}

    def walk(node: ast.AST, function: str) -> None:
        for child in ast.iter_child_nodes(node):
            name = child.name if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef) else function
            if isinstance(child, ast.ExceptHandler) and _is_broad(child):
                index = counts.get(function, 0)
                counts[function] = index + 1
                found.append((function, index, child))
            walk(child, name)

    walk(ast.parse(source), "<module>")
    return found


def _builds_a_marker(handler: ast.ExceptHandler) -> bool:
    for node in ast.walk(handler):
        if isinstance(node, ast.Call):
            func = node.func
            name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
            if name == "degraded_marker":
                return True
        if isinstance(node, ast.Dict):
            keys = {k.value for k in node.keys if isinstance(k, ast.Constant)}
            if {"kind", "detail"} <= keys:
                return True
    return False


def _all_handlers() -> dict[tuple[str, str, int], ast.ExceptHandler]:
    found: dict[tuple[str, str, int], ast.ExceptHandler] = {}
    for path in sorted(TOOLS.rglob("*.py")):
        for function, index, handler in _handlers(path.read_text()):
            found[(path.relative_to(TOOLS).as_posix(), function, index)] = handler
    return found


def test_the_detector_sees_a_silent_swallow_and_the_marker_check_tells_them_apart() -> None:
    """Control: a planted handler of each shape is found, and only the one with a marker passes."""
    planted = (
        "async def silent():\n    try:\n        x()\n    except Exception:\n        stats = {}\n"
        "async def declared():\n    try:\n        x()\n    except Exception as exc:\n"
        "        unread.append(degraded_marker('stats', '', exc))\n"
    )
    found = {(f, i): h for f, i, h in _handlers(planted)}
    assert set(found) == {("silent", 0), ("declared", 0)}
    assert not _builds_a_marker(found[("silent", 0)])
    assert _builds_a_marker(found[("declared", 0)])


def test_every_broad_handler_is_classified_and_every_entry_still_exists() -> None:
    found = _all_handlers()
    assert len(found) >= 10, "the walk found almost nothing — the gate would check nothing"
    unclassified = sorted(set(found) - set(_ACCOUNTED))
    stale = sorted(set(_ACCOUNTED) - set(found))
    assert not unclassified, (
        f"broad except with no decision: {unclassified} — declare the unread part "
        "(degraded_marker + fmt_degraded), report or refuse in words, or exempt with a reason"
    )
    assert not stale, f"classified handlers that no longer exist: {stale}"


def test_every_category_is_known_and_every_reason_is_written() -> None:
    for key, (category, reason) in _ACCOUNTED.items():
        assert category in _CATEGORIES, key
        assert len(reason.split()) >= 5, f"{key}: a decision needs its reason in words"


def test_every_declaring_handler_builds_a_marker() -> None:
    found = _all_handlers()
    silent = sorted(
        key for key, (category, _) in _ACCOUNTED.items()
        if category == "declares" and key in found and not _builds_a_marker(found[key])
    )
    assert not silent, f"said to declare, but builds no marker: {silent}"
