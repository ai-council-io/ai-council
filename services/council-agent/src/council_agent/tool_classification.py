"""Classify a worker tool call: a file-write, a sub-agent spawn, or neither.

The live mentor watches the worker's OUTPUT STREAM and is fed only the meaningful
artifacts: the worker's file-writes (:func:`is_file_write_tool`), its sub-agent
spawns (:func:`is_subagent_tool`), and its text replies. Those two predicates
schedule a background mentor evaluation; reads, meta-tools, MCP calls, web fetches —
and Bash, which would churn the mentor on benign read-only commands — are NOT fed.
Nothing here depends on the worker's permission mode or the ``can_use_tool`` gate; the
mentor reads the same event stream the UI shows.

Sub-agent spawns are watched because delegating the work to an agent team violates a
MUST convention (``task-execution-three-responsibilities-done-solo``) and a
write-triggered feed structurally cannot see it: a planning turn spawns agents and
writes nothing, so no evaluation would ever run (observed live 2026-07-27).

Lives in council-agent (NOT ``ai_council_shared``) on purpose: council-agent
deliberately has no ``ai-council-shared`` dependency (it would pull heavy deps into
the lightweight VM toolkit — see council-agent/pyproject.toml). The only consumer —
the run-prompt supervisor feed — is council-agent code, so it belongs here.
"""
from __future__ import annotations

# Built-in tools that change files / notebooks on disk.
_FILE_WRITE_BUILTINS = frozenset({
    "Write", "Edit", "MultiEdit", "NotebookEdit",
})


# Tools that hand work to a SUB-AGENT. ``Agent`` is the current name; ``Task`` was
# the earlier one and still appears in older CLI builds. Matched case-sensitively
# and exactly, so a project tool merely CONTAINING "agent" is not caught.
_SUBAGENT_BUILTINS = frozenset({
    "Agent", "Task",
})


def is_file_write_tool(tool_name: str) -> bool:
    """True only for tools that WRITE a file on disk (Write/Edit/MultiEdit/
    NotebookEdit) — NOT Bash. This is the live mentor's feed predicate."""
    return tool_name in _FILE_WRITE_BUILTINS


def is_subagent_tool(tool_name: str) -> bool:
    """True for a spawn that delegates work to a sub-agent (``Agent`` / ``Task``).

    Forbidden by the solo-execution MUST convention, so the mentor must SEE it —
    hence it triggers a watch evaluation just like a file-write does.
    """
    return tool_name in _SUBAGENT_BUILTINS
