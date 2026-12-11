"""`brief_me_on`, `check_conventions_before_editing` and `get_knowledge` go out from the measured base (BR-3.3).

The listing and every write already carry the base the context hook measured beside the branch (ADR-233):
the gateway's branch memo keeps both in ONE reading and `session-branch` answers them together. These three
reads carried the branch and dropped the base, so once graph-service cuts the default line at the base, a brief
or a rule check would answer from a different moment of the project than the listing beside it.

The reading is produced by the REAL memo and the REAL route (an in-memory Redis behind them). The last hop is
the real client against a recording transport: what it puts on the wire is what the gateway reads.

WHAT TURNS THESE RED: a tool that measures the branch alone (`read_branch`) instead of the line; a client that
takes the line and does not send its base; `all_branches` sending a base, or asking for a reading at all.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from api_gateway import branch_memo
from api_gateway.reader_at import ReaderAt
from api_gateway.routes import conventions
from mcp_server.gateway_client import AsyncHTTPClient
from mcp_server.tools import enforcement
from mcp_server.tools.knowledge_tool import get_knowledge
from mcp_server.writer_line import ReaderLine

from tests.unit.branch_memo_double import use_fake_redis
from tests.unit.gateway_double import gateway_double
from tests.unit.mcp_caller import calling_as

_PID = "pid"
_REPO = "22222222-2222-2222-2222-222222222222"
_FQN = "pid::knowledge/note/entry"
_BASE = "0123456789abcdef0123456789abcdef01234567"
_BRIEF = {"target_fqn": "x", "target_type": "File", "knowledge": [], "conventions": [], "degraded": []}
_CHECK = {"results": [], "project_conventions": [], "warnings": [], "procedures": [], "degraded": []}
_ENTRY = {"fqn": _FQN, "title": "t", "type": "note", "content": "body", "content_hash": "h"}


async def _gateway_answer(monkeypatch: pytest.MonkeyPatch, *, base: str) -> dict[str, Any]:
    """What the real `session-branch` route answers after the hook reported ``feat/x`` with ``base``."""
    use_fake_redis(monkeypatch)
    await branch_memo.remember("s-1", _PID, ReaderAt(branch="feat/x", base=base), "TREE", user_id="u")
    caller = SimpleNamespace(state=SimpleNamespace(treeless=False, user_id="u"))
    return await conventions.get_session_branch(caller, _PID, session_id="s-1")  # type: ignore[arg-type]


async def _as_caller(client: AsyncMock, call: Any, *, repo: str = "") -> Any:  # noqa: ANN401
    async def _nearby(*_a: Any, **_k: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        return []

    with (
        patch("mcp_server.tools.enforcement.resolve_project", new=AsyncMock(return_value=_PID)),
        patch("mcp_server.tools.enforcement.resolve_repo", new=AsyncMock(return_value=repo)),
        patch("mcp_server.tools.enforcement.get_client", return_value=client),
        patch("mcp_server.tools.enforcement._retrieve_nearby_knowledge", new=_nearby),
        patch("mcp_server.tools.knowledge_tool.resolve_project", new=AsyncMock(return_value=_PID)),
        patch("mcp_server.tools.knowledge_tool.get_client", return_value=client),
        calling_as(session_id="s-1"),
    ):
        return await call()


@pytest.mark.asyncio
async def test_a_brief_reads_from_the_base_its_branch_was_measured_beside(monkeypatch: pytest.MonkeyPatch) -> None:
    client = gateway_double(get_session_branch=await _gateway_answer(monkeypatch, base=_BASE), brief_me_on=_BRIEF)

    await _as_caller(client, lambda: enforcement.brief_me_on(target="services/app/x.py", project="p"), repo=_REPO)

    assert client.brief_me_on.await_args.kwargs["line"] == ReaderLine(branch="feat/x", repo_id=_REPO, base=_BASE)


@pytest.mark.asyncio
async def test_a_rule_check_reads_from_the_base_its_branch_was_measured_beside(monkeypatch: pytest.MonkeyPatch) -> None:
    client = gateway_double(
        get_session_branch=await _gateway_answer(monkeypatch, base=_BASE),
        check_conventions_before_editing=_CHECK, context_delivery_limits={},
    )

    await _as_caller(client, lambda: enforcement.check_conventions_before_editing(
        paths=["services/app/x.py"], project="p",
    ))

    assert client.check_conventions_before_editing.await_args.kwargs["line"] == ReaderLine(branch="feat/x", base=_BASE)


@pytest.mark.asyncio
async def test_an_entry_is_read_from_the_base_its_branch_was_measured_beside(monkeypatch: pytest.MonkeyPatch) -> None:
    client = gateway_double(get_session_branch=await _gateway_answer(monkeypatch, base=_BASE), get_knowledge=_ENTRY)

    await _as_caller(client, lambda: get_knowledge(fqn=_FQN, project="p"))

    assert client.get_knowledge.await_args.kwargs["line"] == ReaderLine(branch="feat/x", base=_BASE)


@pytest.mark.asyncio
async def test_a_reading_with_no_base_briefs_as_before(monkeypatch: pytest.MonkeyPatch) -> None:
    """The control, and every hook that predates the base: the branch alone."""
    client = gateway_double(get_session_branch=await _gateway_answer(monkeypatch, base=""), brief_me_on=_BRIEF)

    await _as_caller(client, lambda: enforcement.brief_me_on(target="services/app/x.py", project="p"))

    assert client.brief_me_on.await_args.kwargs["line"] == ReaderLine(branch="feat/x")


@pytest.mark.asyncio
async def test_every_branch_is_asked_without_a_base(monkeypatch: pytest.MonkeyPatch) -> None:
    """`all_branches` is a scope, not a position: no line to cut, so no base, and no reading is taken."""
    client = gateway_double(
        get_session_branch=await _gateway_answer(monkeypatch, base=_BASE), brief_me_on=_BRIEF,
        check_conventions_before_editing=_CHECK, context_delivery_limits={},
    )

    await _as_caller(client, lambda: enforcement.brief_me_on(
        target="services/app/x.py", project="p", all_branches=True,
    ))
    await _as_caller(client, lambda: enforcement.check_conventions_before_editing(
        paths=["services/app/x.py"], project="p", all_branches=True,
    ))

    assert client.brief_me_on.await_args.kwargs["line"] == ReaderLine(branch="*")
    assert client.check_conventions_before_editing.await_args.kwargs["line"] == ReaderLine(branch="*")
    client.get_session_branch.assert_not_awaited()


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
async def test_the_client_sends_the_base_the_gateway_reads() -> None:
    seen: list[httpx.Request] = []
    client = _recording_client(seen, {})
    line = ReaderLine(branch="feat/x", repo_id=_REPO, task_id="t-7", base=_BASE)
    with calling_as(session_id="s-1"), patch(
        "mcp_server.gateway_client.incoming_authorization", return_value="Bearer t",
    ):
        await client.brief_me_on(_PID, "x.py", line=line)
        await client.check_conventions_before_editing(_PID, ["x.py"], line=line)
        await client.get_knowledge(_PID, _FQN, line=line)
        await client.get_knowledge(_PID, _FQN)

    brief, check = json.loads(seen[0].content), json.loads(seen[1].content)
    assert (brief["branch"], brief["repo"], brief["base"]) == ("feat/x", _REPO, _BASE)
    assert (check["branch"], check["repo"], check["base"]) == ("feat/x", _REPO, _BASE)
    assert dict(seen[2].url.params) == {"branch": "feat/x", "repo_id": _REPO, "task_id": "t-7", "base": _BASE}
    assert dict(seen[3].url.params) == {}, "control: a reader that says nothing sends nothing"
