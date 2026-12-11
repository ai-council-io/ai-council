"""The writer's line on a knowledge write by an existing entry (BR-1.1).

The caller states it in the query parameters a read takes, ``branch``, ``repo_id``, ``task_id`` and
``base``: the branch its working tree is on, measured by the MCP tool, the repository when it named one,
the task stand it works in, whose own uncommitted entries are on its line (ADR-061 §4), and the base its
tree measured beside the branch (``git merge-base HEAD <default branch>``, ADR-233).
This layer decides nothing by it. A route declares ``Depends(remember_writer_line)`` beside its
edit gate and spreads ``writer_fields(request)`` into the request it sends graph-service, which
judges the write by the rule it reads by. Empty is a writer with no line, read as a reader
without one — never filled in with a default branch here.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated, Protocol, TypedDict

from fastapi import Query, Request


@dataclass(frozen=True)
class WriterLine:
    """The branch the writer's tree is on, the repository when named, the stand, the base; empty when unmeasured."""

    branch: str = ""
    repo_id: str = ""
    task_id: str = ""
    base: str = ""


class WriterFields(TypedDict):
    """The fields a graph-service write request carries the line in — exactly these four."""

    branch: str
    repo_id: str
    task_id: str
    base: str


def remember_writer_line(
    request: Request,
    branch: Annotated[str, Query(description="The branch the writer's working tree is on")] = "",
    repo_id: Annotated[str, Query(description="The repository the branch is in, when named")] = "",
    task_id: Annotated[str, Query(description="The task stand the writer works in, if any")] = "",
    base: Annotated[str, Query(description="git merge-base HEAD <default branch> in the writer's tree")] = "",
) -> None:
    """Keep the stated line on the request, the way the auth layer keeps the caller's id."""
    request.state.writer_line = WriterLine(branch=branch, repo_id=repo_id, task_id=task_id, base=base)


def writer_fields(request: Request) -> WriterFields:
    """The line as the fields of a graph-service request. Raises if the route never declared it."""
    line: WriterLine = request.state.writer_line
    return WriterFields(branch=line.branch, repo_id=line.repo_id, task_id=line.task_id, base=line.base)


class _WriterRule(Protocol):
    line_unmeasured: str
    held_reason: str
    hold_only_if_bound: bool
    held_lines: list[str]
    held_author_lines: list[str]


class WriterRuleFields(TypedDict):
    """The HK-D25 fields of a create request, as `CreateKnowledgeRequest` takes them."""

    line_unmeasured: str
    held_reason: str
    hold_only_if_bound: bool
    held_lines: list[str]
    held_author_lines: list[str]


def writer_rule_fields(body: _WriterRule) -> WriterRuleFields:
    """HK-D25's writer rule as a create request carries it: the unmeasured-line mark and the (conditional) hold.

    mcp-server sets them from what it measured of the writing session; a REST caller that sets them marks or holds
    only its own new entry, which is why they are passed on rather than refused.
    """
    return {
        "line_unmeasured": body.line_unmeasured,
        "held_reason": body.held_reason,
        "hold_only_if_bound": body.hold_only_if_bound,
        "held_lines": list(body.held_lines),
        "held_author_lines": list(body.held_author_lines),
    }
