"""A knowledge write by an existing entry goes out from the line the writer's tree measured (BR-1.1).

The line is measured, never named (AF-345): the same `get_session_branch` reading a read takes.
A writer the tree could not place — nothing measured, two trees disagreeing, no tree at all — is
sent with an EMPTY line, never a default branch: graph-service then reads it as it reads a reader
without a line. Each test drives the real tool against a gateway double that answers only what it
is asked, and the last hop is the real client against a recording transport.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from mcp_server.gateway_client import AsyncHTTPClient
from mcp_server.tools import knowledge_tool
from mcp_server.tools.knowledge_tool import (
    delete_knowledge,
    merge_knowledge,
    supersede_knowledge,
    update_knowledge,
)
from mcp_server.writer_line import WriterLine

from tests.unit.gateway_double import gateway_double
from tests.unit.mcp_caller import calling_as

_FQN = "pid::knowledge/note/entry"
_OTHER = "pid::knowledge/note/other"
_REPO = "22222222-2222-2222-2222-222222222222"

_ON_FEATURE = {"branch": "feat/x", "observed_at": 1, "age_seconds": 3, "source": "session", "candidates": []}
_NOTHING = {"branch": "", "observed_at": None, "age_seconds": None, "source": "", "candidates": []}
_TWO_TREES = {**_NOTHING, "candidates": ["feat/x", "feat/y"]}
_TREELESS = {**_NOTHING, "treeless": True}
_BRANCHES = {"branches": [{"name": "feat/x", "repo_id": _REPO, "status": "active"}]}

_UPDATED = {"fqn": _FQN, "title": "t", "type": "note", "linked_count": 0, "content_hash": "h1"}


async def _as_caller(client: AsyncMock, call: Any) -> Any:  # noqa: ANN401
    with (
        patch("mcp_server.tools.knowledge_tool.resolve_project", new=AsyncMock(return_value="pid")),
        patch("mcp_server.tools.knowledge_tool.get_client", return_value=client),
        calling_as(session_id="s-1"),
    ):
        return await call()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("measured", "line"),
    [
        (_ON_FEATURE, WriterLine(branch="feat/x")),
        (_NOTHING, WriterLine()),
        (_TWO_TREES, WriterLine()),
        (_TREELESS, WriterLine()),
    ],
    ids=["measured", "nothing-measured", "two-trees-disagree", "no-tree"],
)
async def test_an_update_sends_the_line_its_tree_measured(measured: dict[str, Any], line: WriterLine) -> None:
    client = gateway_double(get_session_branch=measured, update_knowledge=_UPDATED)

    await _as_caller(client, lambda: update_knowledge(fqn=_FQN, project="p", title="new title"))

    client.update_knowledge.assert_awaited_once()
    assert client.update_knowledge.await_args.kwargs["line"] == line


@pytest.mark.asyncio
async def test_an_update_with_a_move_reuses_the_move_s_measurement() -> None:
    """One reading, not two: the move measured the tree, and the edit goes out from that line."""
    moved = {"fqn": _FQN, "moved": True, "anchored_before": ["main"], "anchored_branches": ["feat/x"]}
    client = gateway_double(
        get_session_branch=_ON_FEATURE, list_branches=_BRANCHES,
        update_knowledge=_UPDATED, move_knowledge=moved,
    )

    await _as_caller(client, lambda: update_knowledge(
        fqn=_FQN, project="p", title="new title", move_to_current_branch=True,
    ))

    assert client.update_knowledge.await_args.kwargs["line"] == WriterLine(branch="feat/x")
    assert client.get_session_branch.await_count == 1


@pytest.mark.asyncio
async def test_a_delete_sends_the_measured_line() -> None:
    client = gateway_double(get_session_branch=_ON_FEATURE, delete_knowledge={"fqn": _FQN, "deleted": True})

    await _as_caller(client, lambda: delete_knowledge(fqn=_FQN, project="p"))

    assert client.delete_knowledge.await_args.kwargs["line"] == WriterLine(branch="feat/x")


@pytest.mark.asyncio
async def test_a_supersession_sends_the_measured_line() -> None:
    client = gateway_double(get_session_branch=_ON_FEATURE, supersede_knowledge={"superseded_title": "a"})

    await _as_caller(client, lambda: supersede_knowledge(
        fqn=_FQN, superseded_by=_OTHER, reason="the other says it better", project="p",
    ))

    assert client.supersede_knowledge.await_args.kwargs["line"] == WriterLine(branch="feat/x")


@pytest.mark.asyncio
async def test_a_merge_sends_the_measured_line() -> None:
    merged = {"fqn": _FQN, "title": "t", "linked_count": 0, "deleted_count": 1}
    client = gateway_double(get_session_branch=_ON_FEATURE, merge_knowledge=merged)

    await _as_caller(client, lambda: merge_knowledge(
        target_fqn=_FQN, source_fqns=[_OTHER], project="p", merged_content="both, said once",
    ))

    assert client.merge_knowledge.await_args.kwargs["line"] == WriterLine(branch="feat/x")


class _StopAfterTheWriteError(Exception):
    """Ends a store right after the write is sent: the report after it is not this test's subject."""


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("measured", "line"),
    [(_ON_FEATURE, WriterLine(branch="feat/x", repo_id=_REPO)), (_TREELESS, WriterLine(repo_id=_REPO))],
    ids=["measured", "no-tree"],
)
async def test_a_store_by_title_sends_the_line_that_placed_its_anchors(
    measured: dict[str, Any], line: WriterLine,
) -> None:
    """An upsert by title can land on an existing entry, so it carries the line too — the SAME
    reading `resolve_anchors` took to place the entry, not a second ask."""
    client = gateway_double(
        get_session_branch=measured, list_branches=_BRANCHES, create_knowledge=_StopAfterTheWriteError(),
    )

    async def _store() -> object:
        prepared = await knowledge_tool._prepare_entry(
            client, "pid", type="note", title="t", content="c", format="markdown",
            tags=None, affected_patterns=None, cited_files=None, repo_id=_REPO,
        )
        return await knowledge_tool._store_prepared(client, "pid", prepared, entry_type="note")

    with pytest.raises(_StopAfterTheWriteError):
        await _as_caller(client, _store)

    assert client.create_knowledge.await_args.kwargs["line"] == line
    assert client.get_session_branch.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("line", "query"),
    [
        (WriterLine(branch="feat/x", repo_id=_REPO), {"branch": "feat/x", "repo_id": _REPO}),
        (WriterLine(branch="feat/x", task_id="task-7"), {"branch": "feat/x", "task_id": "task-7"}),
        (WriterLine(), {}),
    ],
    ids=["a-line", "a-stand-s-line", "no-line"],
)
async def test_the_client_sends_the_line_as_a_read_s_query(line: WriterLine, query: dict[str, str]) -> None:
    """The last hop, through the real client: the pair a read sends, and nothing when there is none."""
    seen: list[httpx.Request] = []

    def _answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"fqn": _FQN})

    client = AsyncHTTPClient(base_url="http://gateway")
    client._client = httpx.AsyncClient(  # noqa: SLF001 — the recording transport stands in for the network
        base_url="http://gateway", transport=httpx.MockTransport(_answer),
    )
    with calling_as(session_id="s-1"), patch(
        "mcp_server.gateway_client.incoming_authorization", return_value="Bearer t",
    ):
        await client.update_knowledge("pid", _FQN, {"title": "t"}, line=line)
        await client.delete_knowledge("pid", _FQN, "pid::knowledge/note/next", line=line)

    assert dict(seen[0].url.params) == query
    assert dict(seen[1].url.params) == {**query, "superseded_by": "pid::knowledge/note/next"}


@pytest.mark.asyncio
async def test_a_write_from_a_task_stand_carries_the_stand() -> None:
    """BR-1.2: a stand's own uncommitted entries are on its line alone (ADR-061 §4), for writers too."""
    client = gateway_double(get_session_branch=_ON_FEATURE, update_knowledge=_UPDATED)

    with patch("mcp_server.tools.branch_anchors.current_task_id", return_value="task-7"):
        await _as_caller(client, lambda: update_knowledge(fqn=_FQN, project="p", title="new title"))

    assert client.update_knowledge.await_args.kwargs["line"] == WriterLine(branch="feat/x", task_id="task-7")
