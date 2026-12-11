"""AF-347: an unattributed MCP client learns it is unattributed, in a channel it reads.

The defect this pins is not that attribution breaks — it is that NOTHING told the
session. mcp-server logged a warning the agent never sees; the MCP Live panel showed a
counter the agent never opens; every harness-side hook knows the session id correctly
and so cannot observe the fault at all. The tool result is the one surface that shares
identity with the failing client, which is why the notice lives in a wrapper and not in
a hook.

Each test names the mutation that turns it red. They were run:

    drop the `if not unattributed` guard          -> test_named_client_is_left_alone
    drop the JSON guard                           -> test_a_json_result_is_never_touched
    return the result unchanged                   -> test_an_unattributed_call_is_told
    notify only once per process                  -> test_every_unattributed_call_is_told
    drop the `isinstance(result, str)` guard      -> test_a_non_string_result_survives

The fourth is the one a peer review bought. The first version rate-limited the notice per
PROCESS, because unattributed clients cannot be told apart — and a process-wide marker
suppresses OTHER sessions. Measured live 2026-08-26: a peer session, itself unattributed,
called a tool two minutes after the restart and received nothing, because THIS session had
spent the window on its own verification. The caveat explaining the limit was inside the
notice, so the only session that could read it was the one that had not been suppressed.
Silence being indistinguishable from health is the entire defect this item exists to fix,
so the limiter is gone rather than documented.
"""
from __future__ import annotations

from typing import Any

import pytest
from ai_council_shared.telemetry.mcp_middleware import TelemetryContext
from mcp_server.incoming import _REQUEST
from mcp_server.telemetry.wrap import (
    _NOTICE_NO_BRIDGE,
    _NOTICE_NO_MARKER,
    _SESSION_SOURCE_HEADER,
    _with_attribution_notice,
)

_MARKER = "<unattributed_client>"


class _FakeRequest:
    """Just enough of a Starlette request for the notice selector to read a header.

    Set into the ContextVar with a type-ignore rather than built as a real Starlette
    request: the selector reads exactly one header and nothing else, and a real request
    would need a scope, a receive channel and an app just to answer `.headers.get`.
    """

    def __init__(self, headers: dict[str, str]) -> None:
        self.headers = headers


def _ctx(session_id: str) -> TelemetryContext:
    # Every field without a default is supplied on purpose. Omitting one raises inside
    # the wrapper's try/except, which swallows it and leaves `unattributed=False` — so a
    # malformed fixture here does not fail loudly, it silently tests nothing. That is not
    # a flaw in the wrapper (telemetry must never break a tool call — see
    # test_a_broken_context_provider_cannot_break_the_call); it is why this constructor is
    # written out in full. Measured: the first version of this file omitted three fields
    # and three tests went red for a reason that had nothing to do with the subject.
    return TelemetryContext(
        session_id=session_id,
        user_id="u",
        user_name="user@example.com",
        client_name="claude-code",
        client_version="1.0",
        company_id="c",
    )


def _wrapped(session_id: str, answer: Any) -> Any:  # noqa: ANN401 — mirrors tool returns
    async def inner(**_kwargs: Any) -> Any:  # noqa: ANN401
        return answer

    return _with_attribution_notice(inner, lambda: _ctx(session_id))


@pytest.mark.asyncio
async def test_an_unattributed_call_is_told() -> None:
    """The whole point: an empty session id must reach the agent as text it reads."""
    out = await _wrapped("", "<result>ok</result>")()
    assert _MARKER in out
    assert out.startswith("<result>ok</result>"), "the real answer must survive intact"


@pytest.mark.asyncio
async def test_the_notice_carries_no_caveat_only_its_receiver_could_read() -> None:
    """The removed limiter's caveat lived inside the notice — readable only by the
    session that was NOT suppressed. Any future caveat about who is told must not
    reappear there; if delivery ever becomes partial again, that fact belongs where a
    non-receiver can see it, which no tool result can be.
    """
    for notice in (_NOTICE_NO_BRIDGE, _NOTICE_NO_MARKER):
        assert "once every" not in notice
        assert "Another agent may" not in notice


@pytest.mark.asyncio
async def test_the_notice_never_asks_for_the_impossible_header() -> None:
    """The instruction this notice carried for weeks could not be carried out.

    "Tell the user to set `X-AI-Council-Session-ID` on whatever spawns the client" is
    impossible for an interactive client: header templates in an MCP registration are
    resolved BEFORE the client mints its session id, so the value is empty and no template
    changes that (measured 2026-09-08 against a recording server — a static header beside
    it arrived intact). Agents carried it to their users as an open work item, repeatedly.

    Mutation: put either phrase back -> red.
    """
    for notice in (_NOTICE_NO_BRIDGE, _NOTICE_NO_MARKER):
        assert "X-AI-Council-Session-ID" not in notice
        assert "spawns the client" not in notice


@pytest.mark.asyncio
async def test_a_new_session_is_only_offered_after_the_installer() -> None:
    """A bare restart still fixes nothing, and the notice must not read as if it does.

    What changed is only that there is now something to restart INTO: re-running the
    installer registers the stdio bridge, and the registration is resolved when a client
    starts, so the next session is where it takes effect. Order is the whole claim —
    "start a new session" alone is the promise AF-347 refused to make.
    """
    lowered = _NOTICE_NO_BRIDGE.lower()
    assert "install-hooks.sh" in lowered
    assert "new session" in lowered
    assert lowered.index("install-hooks.sh") < lowered.index("new session")


@pytest.mark.asyncio
async def test_named_client_is_left_alone() -> None:
    """A client that names itself must never see this — it is not its problem."""
    out = await _wrapped("sess-1", "<result>ok</result>")()
    assert out == "<result>ok</result>"


@pytest.mark.asyncio
async def test_every_unattributed_call_is_told() -> None:
    """No unattributed call may be silent — silence is the misreading being fixed.

    This is the assertion a peer review bought, measured from the other side of the seam:
    with a per-process limit in place, an unattributed peer called a tool and got nothing,
    and could not tell "my notice was eaten by a neighbour" from "the notice does not fire
    on reads". Neither can any future reader, which is why no limiter may come back.
    """
    call = _wrapped("", "<result>ok</result>")
    outs = [await call() for _ in range(4)]
    assert all(_MARKER in o for o in outs), "a suppressed call is indistinguishable from a healthy one"


@pytest.mark.asyncio
async def test_two_separate_clients_are_both_told() -> None:
    """Control for the above: the wrapper must hold no state shared between clients."""
    a = _wrapped("", "<result>a</result>")
    b = _wrapped("", "<result>b</result>")
    assert _MARKER in await a()
    assert _MARKER in await b()


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", ['{"status": "ok"}', '  [1, 2, 3]'])
async def test_a_json_result_is_never_touched(payload: str) -> None:
    """mcp_server.tools.analysis renders strict JSON a caller may parse.

    Appending prose there turns a working answer into a parse error — a worse outcome
    than an unread notice.
    """
    assert await _wrapped("", payload)() == payload


@pytest.mark.asyncio
async def test_a_non_string_result_survives() -> None:
    """Concatenating onto a non-str would raise inside the wrapper and kill the call."""
    payload = {"not": "a string"}
    assert await _wrapped("", payload)() is payload


@pytest.mark.asyncio
async def test_a_broken_context_provider_cannot_break_the_call() -> None:
    """Telemetry must never be able to fail a tool. Mutation: remove the try/except."""

    def boom() -> TelemetryContext:
        msg = "no request context here"
        raise RuntimeError(msg)

    async def inner(**_kwargs: Any) -> str:
        return "<result>ok</result>"

    out = await _with_attribution_notice(inner, boom)()
    assert out == "<result>ok</result>"


@pytest.mark.asyncio
async def test_a_bridge_that_cannot_name_the_session_gets_the_other_notice() -> None:
    """Two different defects, two different fixes — and only the request tells them apart.

    A call with no ``X-AI-Council-Session-Source`` header comes from a client talking to us
    directly: it has no bridge, and the fix is to install one. A call carrying that header
    comes from a bridge that ran and could not name the session: it HAS the bridge, and the
    fix is the missing SessionStart marker. Sending the first message to the second reader
    is how a notice trains people to ignore it.

    Mutation: return one notice unconditionally -> red here or in its sibling below.
    """
    # Duck-typed on purpose: the selector reads one mapping off the request, and building a
    # real Starlette Request means inventing a scope, a receive channel and a state object,
    # none of which this test is about. Same shape as `_Exploding` below.
    token = _REQUEST.set(_FakeRequest({_SESSION_SOURCE_HEADER: "none"}))  # type: ignore[arg-type]  # type: ignore[arg-type]
    try:
        out = await _wrapped("", "<result>ok</result>")()
    finally:
        _REQUEST.reset(token)
    assert "council-hooks session-marker" in out
    assert "install-hooks.sh" in out, "the fix must still be actionable"
    assert "no SessionStart marker" in out


@pytest.mark.asyncio
async def test_a_client_with_no_bridge_gets_the_install_notice() -> None:
    """The control for the test above, on the input that produced AF-347 in the first place."""
    token = _REQUEST.set(_FakeRequest({}))  # type: ignore[arg-type]  # type: ignore[arg-type]
    try:
        out = await _wrapped("", "<result>ok</result>")()
    finally:
        _REQUEST.reset(token)
    assert "council-hooks session-marker" not in out
    assert "stdio\nbridge" in out or "stdio bridge" in out


@pytest.mark.asyncio
async def test_an_unreadable_request_still_produces_a_notice() -> None:
    """Reading the header must never be able to swallow the notice itself.

    Mutation: drop the try/except in `_attribution_notice` -> red, because a header mapping
    that raises is exactly what a future SDK change looks like.
    """

    class _Exploding:
        @property
        def headers(self) -> dict[str, str]:
            msg = "no headers here"
            raise RuntimeError(msg)

    token = _REQUEST.set(_Exploding())  # type: ignore[arg-type]
    try:
        out = await _wrapped("", "<result>ok</result>")()
    finally:
        _REQUEST.reset(token)
    assert _MARKER in out
