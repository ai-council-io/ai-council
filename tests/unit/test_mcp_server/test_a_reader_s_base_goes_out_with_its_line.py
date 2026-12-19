"""The base the hook measured goes out with the line an MCP read or write is made from (ADR-233, BR-3.3).

The context hook measures ``git merge-base HEAD <default branch>`` in the tree and sends it beside the
branch; the gateway's branch memo keeps both in ONE reading, and `session-branch` answers them together.
So the base an MCP call carries is the base of the same reading its branch came from — never a second ask,
never a base without the branch it was measured beside.

The reading is produced by the REAL memo and the REAL route (an in-memory Redis behind them), not written
by hand: a payload typed here would restate what this test believes the gateway answers. The last hop is
the real client against a recording transport.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from api_gateway import branch_memo
from api_gateway.reader_at import ReaderAt
from api_gateway.routes import conventions
from mcp_server.gateway_client import AsyncHTTPClient
from mcp_server.tools import graph, knowledge_tool, tickets
from mcp_server.tools.knowledge_tool import list_knowledge, update_knowledge
from mcp_server.writer_line import ReaderLine, WriterLine

from tests.unit.branch_memo_double import use_fake_redis
from tests.unit.gateway_double import gateway_double
from tests.unit.mcp_caller import calling_as

_PID = "pid"
_FQN = "pid::knowledge/note/entry"
_REPO = "22222222-2222-2222-2222-222222222222"
_BASE = "0123456789abcdef0123456789abcdef01234567"
_BRANCHES = {"branches": [{"name": "feat/x", "repo_id": _REPO, "status": "active"}]}
_UPDATED = {"fqn": _FQN, "title": "t", "type": "note", "linked_count": 0, "content_hash": "h1"}
_LISTED = {"entries": [], "total": 0, "has_more": False}


async def _gateway_answer(monkeypatch: pytest.MonkeyPatch, *, base: str, session_id: str = "s-1") -> dict[str, Any]:
    """What the real `session-branch` route answers after the hook reported ``feat/x`` with ``base``."""
    use_fake_redis(monkeypatch)
    await branch_memo.remember(session_id, _PID, ReaderAt(branch="feat/x", base=base), "TREE", user_id="u")
    caller = SimpleNamespace(state=SimpleNamespace(treeless=False, user_id="u"))
    return await conventions.get_session_branch(caller, _PID, session_id=session_id)  # type: ignore[arg-type]


async def _as_caller(client: AsyncMock, call: Any) -> Any:  # noqa: ANN401
    with (
        patch("mcp_server.tools.knowledge_tool.resolve_project", new=AsyncMock(return_value=_PID)),
        patch("mcp_server.tools.knowledge_tool.resolve_repo", new=AsyncMock(return_value="")),
        patch("mcp_server.tools.knowledge_tool.get_client", return_value=client),
        calling_as(session_id="s-1"),
    ):
        return await call()


@pytest.mark.asyncio
async def test_the_listing_reads_from_the_base_its_branch_was_measured_beside(monkeypatch: pytest.MonkeyPatch) -> None:
    client = gateway_double(get_session_branch=await _gateway_answer(monkeypatch, base=_BASE), list_knowledge=_LISTED)

    await _as_caller(client, lambda: list_knowledge(project="p"))

    assert client.list_knowledge.await_args.kwargs["line"] == ReaderLine(branch="feat/x", base=_BASE)


@pytest.mark.asyncio
async def test_a_reading_with_no_base_lists_as_before(monkeypatch: pytest.MonkeyPatch) -> None:
    """The control, and every hook that predates the base: the branch alone."""
    client = gateway_double(get_session_branch=await _gateway_answer(monkeypatch, base=""), list_knowledge=_LISTED)

    await _as_caller(client, lambda: list_knowledge(project="p"))

    assert client.list_knowledge.await_args.kwargs["line"] == ReaderLine(branch="feat/x")


@pytest.mark.asyncio
async def test_every_branch_is_asked_without_a_base(monkeypatch: pytest.MonkeyPatch) -> None:
    """`all_branches` is a scope, not a position: no line to cut, so no base, and no reading is taken."""
    client = gateway_double(get_session_branch=await _gateway_answer(monkeypatch, base=_BASE), list_knowledge=_LISTED)

    await _as_caller(client, lambda: list_knowledge(project="p", all_branches=True))

    assert client.list_knowledge.await_args.kwargs["line"] == ReaderLine(branch="*")
    client.get_session_branch.assert_not_awaited()


@pytest.mark.asyncio
async def test_an_update_goes_out_from_the_measured_base(monkeypatch: pytest.MonkeyPatch) -> None:
    client = gateway_double(
        get_session_branch=await _gateway_answer(monkeypatch, base=_BASE), update_knowledge=_UPDATED,
    )

    await _as_caller(client, lambda: update_knowledge(fqn=_FQN, project="p", title="new title"))

    assert client.update_knowledge.await_args.kwargs["line"] == WriterLine(branch="feat/x", base=_BASE)


@pytest.mark.asyncio
async def test_two_trees_disagreeing_send_neither_base() -> None:
    """No branch was measured, so no base was either: the line goes out empty, as it always did."""
    disagree = {"branch": "", "observed_at": None, "age_seconds": None, "source": "project",
                "candidates": ["feat/x", "feat/y"], "base": _BASE}
    client = gateway_double(get_session_branch=disagree, update_knowledge=_UPDATED)

    await _as_caller(client, lambda: update_knowledge(fqn=_FQN, project="p", title="new title"))

    assert client.update_knowledge.await_args.kwargs["line"] == WriterLine()


class _StopAfterTheWriteError(Exception):
    """Ends a store right after the write is sent."""


@pytest.mark.asyncio
async def test_a_store_by_title_goes_out_from_the_reading_that_placed_it(monkeypatch: pytest.MonkeyPatch) -> None:
    client = gateway_double(
        get_session_branch=await _gateway_answer(monkeypatch, base=_BASE), list_branches=_BRANCHES,
        create_knowledge=_StopAfterTheWriteError(),
    )

    async def _store() -> object:
        prepared = await knowledge_tool._prepare_entry(  # noqa: SLF001
            client, _PID, type="note", title="t", content="c", format="markdown",
            tags=None, affected_patterns=None, cited_files=None, repo_id=_REPO,
        )
        return await knowledge_tool._store_prepared(client, _PID, prepared, entry_type="note")  # noqa: SLF001

    with pytest.raises(_StopAfterTheWriteError):
        await _as_caller(client, _store)

    assert client.create_knowledge.await_args.kwargs["line"] == WriterLine(branch="feat/x", repo_id=_REPO, base=_BASE)
    assert client.get_session_branch.await_count == 1, "one reading places the entry and states the line"


def _recording_client(seen: list[httpx.Request], answer: dict[str, Any]) -> AsyncHTTPClient:
    def _answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=answer)

    client = AsyncHTTPClient(base_url="http://gateway")
    client._client = httpx.AsyncClient(  # noqa: SLF001 — the recording transport stands in for the network
        base_url="http://gateway", transport=httpx.MockTransport(_answer),
    )
    return client


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("module", "tool", "target", "path", "extra_params"),
    [(graph, "explore_entity", "file/a.py", "entity-context/file/a.py", {"snippet_lines": "30"}),
     (tickets, "get_ticket", "42", "tickets/42", {})],
)
async def test_context_and_ticket_send_the_measured_line(
    monkeypatch: pytest.MonkeyPatch, module: Any, tool: str, target: str,  # noqa: ANN401
    path: str, extra_params: dict[str, str],
) -> None:
    seen: list[httpx.Request] = []
    client = _recording_client(seen, {"entity": {"fqn": "file/a.py"}, "external_id": "42"})
    branch = await _gateway_answer(monkeypatch, base=_BASE)
    with (
        patch.object(module, "resolve_project", new=AsyncMock(return_value=_PID)),
        patch.object(module, "get_client", return_value=client),
        patch.object(client, "get_session_branch", new=AsyncMock(return_value=branch)),
        patch("mcp_server.gateway_client.incoming_authorization", return_value="Bearer t"),
        calling_as(session_id="s-1"),
    ):
        await getattr(module, tool)(target, project=_PID, repo=_REPO)

    assert [request.url.path for request in seen] == [f"/api/v1/projects/{_PID}/{path}"]
    assert dict(seen[0].url.params) == {"branch": "feat/x", "repo_id": _REPO, "base": _BASE, **extra_params}


@pytest.mark.asyncio
async def test_the_client_sends_the_base_in_the_query_a_read_takes() -> None:
    seen: list[httpx.Request] = []
    client = _recording_client(seen, _LISTED)
    with calling_as(session_id="s-1"), patch(
        "mcp_server.gateway_client.incoming_authorization", return_value="Bearer t",
    ):
        await client.list_knowledge(_PID, line=ReaderLine(branch="feat/x", repo_id=_REPO, task_id="t-7", base=_BASE))
        await client.list_knowledge(_PID)
        await client.update_knowledge(_PID, _FQN, {"title": "t"}, line=WriterLine(branch="feat/x", base=_BASE))

    assert dict(seen[0].url.params) == {"branch": "feat/x", "repo_id": _REPO, "task_id": "t-7", "base": _BASE}
    assert dict(seen[1].url.params) == {}, "control: a reader that says nothing sends nothing"
    assert dict(seen[2].url.params) == {"branch": "feat/x", "base": _BASE}
