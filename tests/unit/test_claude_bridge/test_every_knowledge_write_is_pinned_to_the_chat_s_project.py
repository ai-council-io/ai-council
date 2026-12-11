"""Every MCP tool that writes into a project is pinned by the AI Chat to the chat's own project (ADR-051).

The chat may READ friendly projects, and writes knowledge only to its current one: the decider
compares the `project` argument of every tool in `_KNOWLEDGE_WRITE_TOOLS` with the session's project.
That set was written by hand, and by 2026-11-12 it had missed two writers — `supersede_knowledge` and
`update_convention` — while a third, `store_knowledge_files`, was about to be added. A tool missing
there is not refused: the chat writes into whatever project the model names.

So the population is derived from the other side of the seam: every tool the MCP profile tags `Write`
whose signature takes `project`. Each is pinned, or exempt with the reason written here.

WHAT TURNS IT RED, seen: `store_knowledge_files` removed from the set; a Write tool added with no
decision; an exemption naming a tool that no longer writes or no longer exists.
"""

from __future__ import annotations

import ast
from pathlib import Path

import ai_council_shared
import mcp_server.tools
import yaml
from claude_bridge import chat_permission

TOOLS = Path(mcp_server.tools.__file__).parent
PROFILES = Path(ai_council_shared.__file__).parent / "resources" / "mcp_tool_profiles.yml"
PREFIX = "mcp__ai-council__"

#: Write tools that take `project` and are deliberately NOT pinned, with the reason.
EXEMPT: dict[str, str] = {
    "record_check_commands": "a project's settings, not its knowledge; the gateway checks project:edit",
    "record_deployment_recipe": "a project's settings, not its knowledge; the gateway checks project:edit",
    "record_deployment_secret_path": "a project's settings, not its knowledge; the gateway checks project:edit",
    "review_local_changes": "reviews the caller's own diff; it writes a review run, no knowledge",
    "run_task_analysis": "analyses the caller's own task; it writes no knowledge",
}


def _write_tools() -> set[str]:
    profile = yaml.safe_load(PROFILES.read_text(encoding="utf-8"))
    return {name for name, marks in (profile.get("tools") or {}).items() if "Write" in (marks or [])}


def _tools_taking_project() -> set[str]:
    found: set[str] = set()
    for path in TOOLS.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.AsyncFunctionDef | ast.FunctionDef):
                continue
            registered = any(
                isinstance(d, ast.Call) and getattr(d.func, "attr", "") == "tool" for d in node.decorator_list
            )
            if registered and "project" in {a.arg for a in node.args.args + node.args.kwonlyargs}:
                found.add(node.name)
    return found


def _population() -> set[str]:
    return _write_tools() & _tools_taking_project()


def test_the_population_is_found() -> None:
    """A walk that finds nothing would pass everything."""
    population = _population()
    assert {"store_knowledge", "store_knowledge_files", "create_convention"} <= population, sorted(population)


def test_every_write_into_a_project_is_pinned_or_exempt_with_a_reason() -> None:
    pinned = {name.removeprefix(PREFIX) for name in chat_permission._KNOWLEDGE_WRITE_TOOLS}

    undecided = sorted(_population() - pinned - set(EXEMPT))

    assert not undecided, (
        f"{undecided} write into a project and the AI Chat does not pin them to its own: add them to "
        "chat_permission._KNOWLEDGE_WRITE_TOOLS, or to EXEMPT here with the reason"
    )


def test_no_decision_names_a_tool_that_does_not_write_into_a_project() -> None:
    pinned = {name.removeprefix(PREFIX) for name in chat_permission._KNOWLEDGE_WRITE_TOOLS}
    population = _population()

    assert not sorted(pinned - population), "pinned tools that are not Write tools taking project"
    assert not sorted(set(EXEMPT) - population), "exempt tools that are not Write tools taking project"
    assert not pinned & set(EXEMPT), "a tool cannot be both pinned and exempt"
