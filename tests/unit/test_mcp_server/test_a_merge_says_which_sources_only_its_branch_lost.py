"""A merge made on a branch retires its sources on that branch only, and the agent's receipt says so (ADR-233; BR-4.7c).

graph-service answers a merge with ``deleted_count`` — every source it retired — and, beside it, which of them every
reader lost (``retired_for_everyone``) and which only the writer's branch did (``retired_on_your_branch``, a tombstone
on the line, BR-4.3c-2b-1). The receipt said "N source entries soft-deleted" for all of them: an agent on a branch read
that the sources were gone for everyone, while every other branch still reads them until the branch is merged. The
answers here are the shapes ``merge.merge_knowledge`` returns.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from mcp_server.tools import knowledge_tool as kt

_SOURCES = ["p::knowledge/note/old-a", "p::knowledge/note/old-b", "p::knowledge/note/old-c"]


class _MergeClient:
    def __init__(self, answer: dict[str, Any]) -> None:
        self._answer = answer

    async def merge_knowledge(self, _pid: str, _data: dict[str, Any], *, line: object) -> dict[str, Any]:
        return {"fqn": "p::knowledge/note/subject", "title": "Subject", "linked_count": 0, **self._answer}


async def _merge(answer: dict[str, Any]) -> str:
    with (
        patch.object(kt, "resolve_project", AsyncMock(return_value="p")),
        patch.object(kt, "get_client", return_value=_MergeClient(answer)),
    ):
        tool = getattr(kt.merge_knowledge, "fn", kt.merge_knowledge)
        return await tool(
            target_fqn="p::knowledge/note/subject", source_fqns=_SOURCES, project="p", merged_content="merged",
        )


@pytest.mark.asyncio
async def test_sources_retired_on_the_branch_alone_are_not_called_deleted_for_everyone() -> None:
    out = await _merge({
        "deleted_count": 3, "retired_for_everyone": _SOURCES[:1], "retired_on_your_branch": _SOURCES[1:],
        "revision": "p::knowledge/note/subject@2",
    })

    assert "1 source entry soft-deleted for everyone." in out, out
    assert "2 source entries retired on your branch only" in out, out
    assert "other branches still read them until your branch is merged" in out, out
    assert 'sources_on_your_branch="2"' in out, out
    assert "3 source entries soft-deleted" not in out, "the branch's two are not deleted for everyone"


@pytest.mark.asyncio
async def test_every_source_retired_for_everyone_reads_as_before() -> None:
    """The head's own line, or edits not yet revisions: graph-service sends no ``retired_on_your_branch``."""
    out = await _merge({"deleted_count": 3, "retired_for_everyone": _SOURCES})

    assert "3 source entries soft-deleted." in out, out
    assert "your branch" not in out and "sources_on_your_branch" not in out, out
