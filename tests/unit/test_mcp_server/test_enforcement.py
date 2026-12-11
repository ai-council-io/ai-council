"""Tests for the MCP permission-error mapper (ADR-041 phase 7.1)."""
from __future__ import annotations

import httpx
import pytest
from grpclib.const import Status
from mcp.server.mcpserver.exceptions import ToolError
from mcp_server.enforcement import (
    TOOL_PERMISSION_HINTS,
    wrap_all_tools_with_enforcement,
    wrap_tool_with_enforcement,
)

from tests.unit.test_mcp_server.gateway_refusal import RENDERINGS, gateway_refusal


def _http_error(status: int) -> httpx.HTTPStatusError:
    request = httpx.Request("GET", "http://api-gateway/api/v1/projects/p/knowledge")
    response = httpx.Response(status_code=status, request=request)
    return httpx.HTTPStatusError("err", request=request, response=response)


@pytest.mark.asyncio
async def test_403_with_hint_maps_to_permission_message() -> None:
    async def fn(**_kwargs: object) -> str:
        raise _http_error(403)

    wrapped = wrap_tool_with_enforcement("store_knowledge", fn)
    with pytest.raises(ToolError) as ei:
        await wrapped()
    msg = str(ei.value)
    assert "Permission denied" in msg
    assert "knowledge:edit" in msg  # hint surfaced
    assert "store_knowledge" in msg


@pytest.mark.asyncio
async def test_403_without_hint_generic_message() -> None:
    async def fn(**_kwargs: object) -> str:
        raise _http_error(403)

    wrapped = wrap_tool_with_enforcement("some_unmapped_tool", fn)
    with pytest.raises(ToolError) as ei:
        await wrapped()
    msg = str(ei.value)
    assert "Permission denied" in msg
    # No hint clause when the tool isn't in the registry.
    assert "requires the" not in msg


@pytest.mark.asyncio
async def test_401_maps_to_clear_auth_message() -> None:
    """A gateway 401 (missing/invalid forwarded credential) becomes a legible,
    actionable message instead of an opaque HTTPStatusError."""
    async def fn(**_kwargs: object) -> str:
        raise _http_error(401)

    wrapped = wrap_tool_with_enforcement("list_knowledge", fn)
    with pytest.raises(ToolError) as ei:
        await wrapped()
    msg = str(ei.value)
    assert "not authenticated" in msg.lower() or "token is missing" in msg.lower()
    assert "AI_COUNCIL_API_TOKEN" in msg  # dev remediation
    assert "council-agent install" in msg  # VM remediation


@pytest.mark.asyncio
async def test_404_maps_to_not_found_or_no_access() -> None:
    async def fn(**_kwargs: object) -> str:
        raise _http_error(404)

    wrapped = wrap_tool_with_enforcement("brief_me_on", fn)
    with pytest.raises(ToolError) as ei:
        await wrapped()
    msg = str(ei.value)
    # Leads with the caller-fixable cause (a mistyped/mangled identifier)
    # instead of asserting cross-company as the likely reason; the
    # visibility cause is still surfaced, but last.
    assert "exact and complete" in msg
    assert "different company" in msg


@pytest.mark.asyncio
async def test_a_404_that_names_what_was_not_found_hands_that_sentence_to_the_agent() -> None:
    """Since 2026-10-14 a read of an absent entry or rule is a 404 carrying the server's sentence.

    Before, it was a 200 with an `error` key and the tool printed that key; the status fix must
    not cost the agent the one sentence that says WHICH address was not found. Built by the
    gateway's own code, not written here.
    """
    from grpclib.const import Status

    from tests.unit.test_mcp_server.gateway_refusal import gateway_refusal

    sentence = "Knowledge entry not found: p::knowledge/note/nobody-wrote-this"
    refusal = await gateway_refusal(Status.NOT_FOUND, sentence)

    async def fn(**_kwargs: object) -> str:
        raise refusal

    wrapped = wrap_tool_with_enforcement("get_knowledge", fn)
    with pytest.raises(ToolError) as ei:
        await wrapped()
    msg = str(ei.value)
    assert sentence in msg, msg
    assert "different company" not in msg, (
        "the server named the absent address; guessing at another company's project is noise"
    )


@pytest.mark.asyncio
async def test_other_status_reraises_original() -> None:
    async def fn(**_kwargs: object) -> str:
        raise _http_error(500)

    wrapped = wrap_tool_with_enforcement("brief_me_on", fn)
    with pytest.raises(httpx.HTTPStatusError):
        await wrapped()


@pytest.mark.asyncio
async def test_non_http_error_passthrough() -> None:
    async def fn(**_kwargs: object) -> str:
        raise ValueError("boom")

    wrapped = wrap_tool_with_enforcement("brief_me_on", fn)
    with pytest.raises(ValueError, match="boom"):
        await wrapped()


@pytest.mark.asyncio
async def test_success_passthrough() -> None:
    async def fn(**kwargs: object) -> str:
        return f"ok:{kwargs.get('x')}"

    wrapped = wrap_tool_with_enforcement("brief_me_on", fn)
    assert await wrapped(x=1) == "ok:1"


def test_registry_hints_are_well_formed() -> None:
    valid_actions = {"view", "edit", "create", "run"}
    for tool, hint in TOOL_PERMISSION_HINTS.items():
        assert tool  # non-empty key
        assert ":" in hint, f"hint for {tool} must be 'feature:action'"
        feature, action = hint.split(":", 1)
        assert feature, f"empty feature in hint for {tool}"
        assert action in valid_actions, f"unexpected action '{action}' for {tool}"


class _FakeTool:
    def __init__(self, fn: object) -> None:
        self.fn = fn


class _FakeToolManager:
    def __init__(self, tools: dict[str, _FakeTool]) -> None:
        self._tools = tools


class _FakeMcp:
    def __init__(self, tools: dict[str, _FakeTool]) -> None:
        self._tool_manager = _FakeToolManager(tools)


@pytest.mark.asyncio
async def test_wrap_all_tools_wraps_and_maps() -> None:
    async def original(**_kwargs: object) -> str:
        raise _http_error(403)

    tools = {"store_knowledge": _FakeTool(original)}
    mcp = _FakeMcp(tools)
    count = wrap_all_tools_with_enforcement(mcp)  # type: ignore[arg-type]
    assert count == 1
    # The replaced fn now maps 403 -> RuntimeError with the hint.
    with pytest.raises(ToolError) as ei:
        await tools["store_knowledge"].fn()  # type: ignore[operator]
    assert "knowledge:edit" in str(ei.value)


def _validation_error(detail: object) -> httpx.HTTPStatusError:
    request = httpx.Request(
        "POST", "http://api-gateway/api/v1/projects/p/conventions",
    )
    response = httpx.Response(
        status_code=422, request=request, json={"detail": detail},
    )
    return httpx.HTTPStatusError("err", request=request, response=response)


@pytest.mark.asyncio
async def test_422_surfaces_which_field_is_wrong() -> None:
    """A validation failure must name the offending field and say what is
    wrong with it. A bare "422 Unprocessable Entity" tells the agent that
    something in a body it just wrote is invalid, without a hint which part —
    exactly the dead end hit on 2026-07-24 when a mis-shaped
    ``binding_conditions`` was (correctly) rejected."""
    async def fn(**_kwargs: object) -> str:
        raise _validation_error([
            {
                "type": "extra_forbidden",
                "loc": ["body", "binding_conditions", "fqn_match"],
                "msg": "Extra inputs are not permitted",
            },
        ])

    wrapped = wrap_tool_with_enforcement("create_convention", fn)
    with pytest.raises(ToolError) as ei:
        await wrapped()
    msg = str(ei.value)
    assert "binding_conditions.fqn_match" in msg
    assert "Extra inputs are not permitted" in msg
    assert "create_convention" in msg


@pytest.mark.asyncio
async def test_422_reports_every_offending_field() -> None:
    async def fn(**_kwargs: object) -> str:
        raise _validation_error([
            {"type": "missing", "loc": ["body", "name"], "msg": "Field required"},
            {
                "type": "too_short",
                "loc": ["body", "binding_conditions", "conditions"],
                "msg": "List should have at least 1 item",
            },
        ])

    wrapped = wrap_tool_with_enforcement("create_convention", fn)
    with pytest.raises(ToolError) as ei:
        await wrapped()
    msg = str(ei.value)
    assert "name" in msg
    assert "binding_conditions.conditions" in msg


@pytest.mark.asyncio
async def test_422_with_a_plain_string_detail_is_passed_through() -> None:
    """Not every 422 comes from pydantic — a hand-raised HTTPException carries
    a plain string, and it must survive rather than be dropped for not
    matching the list shape."""
    async def fn(**_kwargs: object) -> str:
        raise _validation_error("conventions cannot be created in draft mode")

    wrapped = wrap_tool_with_enforcement("create_convention", fn)
    with pytest.raises(ToolError) as ei:
        await wrapped()
    assert "draft mode" in str(ei.value)


@pytest.mark.asyncio
async def test_422_with_unreadable_body_still_names_the_tool() -> None:
    """A 422 whose body is not JSON must not turn into a crash inside the
    error handler — the agent still gets something actionable."""
    request = httpx.Request("POST", "http://api-gateway/api/v1/x")
    response = httpx.Response(status_code=422, request=request, content=b"<html>")
    error = httpx.HTTPStatusError("err", request=request, response=response)

    async def fn(**_kwargs: object) -> str:
        raise error

    wrapped = wrap_tool_with_enforcement("create_convention", fn)
    with pytest.raises(ToolError) as ei:
        await wrapped()
    assert "create_convention" in str(ei.value)


@pytest.mark.asyncio
async def test_500_still_propagates_unchanged() -> None:
    async def fn(**_kwargs: object) -> str:
        raise _http_error(500)

    wrapped = wrap_tool_with_enforcement("create_convention", fn)
    with pytest.raises(httpx.HTTPStatusError):
        await wrapped()


_SENTENCE = "A convention named 'r' already exists in this project (pid::convention/r)."


@pytest.mark.asyncio
@pytest.mark.parametrize("rendering", RENDERINGS)
@pytest.mark.parametrize(
    "grpc_status",
    [
        Status.ALREADY_EXISTS,
        Status.INVALID_ARGUMENT,
        Status.FAILED_PRECONDITION,
        Status.RESOURCE_EXHAUSTED,
    ],
)
async def test_every_caller_fault_arrives_with_the_servers_reason(
    grpc_status: Status, rendering: str,
) -> None:
    """The gateway forwards the domain's own sentence for every caller-fault status (one table,
    ADR-122). Only 422 used to reach the agent with it; a 409 from a taken convention name
    (ADR-141) arrived as `Client error '409 Conflict' for url …` — a status and an address.

    The refusal is built by the gateway's own code: its structured rendering carries
    `{"error", "message"}`, and a sentence-only fixture here once let the Python repr of that
    dict reach agents while this test stayed green (found on the live stand, 2026-09-23)."""
    error = await gateway_refusal(grpc_status, _SENTENCE, rendering=rendering)

    async def fn(**_kwargs: object) -> str:
        raise error

    wrapped = wrap_tool_with_enforcement("create_convention", fn)
    with pytest.raises(ToolError) as ei:
        await wrapped()
    message = str(ei.value)
    assert _SENTENCE in message
    assert "{'" not in message and "'message'" not in message, message
    assert str(error.response.status_code) in message
    assert "create_convention" in message


@pytest.mark.asyncio
async def test_a_structured_refusal_without_a_sentence_still_names_its_code() -> None:
    """A servicer that raised without a message leaves `message` empty; the stable code is then
    the only reason there is, and it is still better than a repr of the envelope."""
    error = await gateway_refusal(Status.ALREADY_EXISTS, "")

    async def fn(**_kwargs: object) -> str:
        raise error

    wrapped = wrap_tool_with_enforcement("create_convention", fn)
    with pytest.raises(ToolError) as ei:
        await wrapped()
    message = str(ei.value)
    assert "already_exists" in message
    assert "{'" not in message, message


@pytest.mark.asyncio
async def test_a_caller_fault_without_a_readable_body_still_names_its_status() -> None:
    request = httpx.Request("POST", "http://api-gateway/api/v1/x")
    response = httpx.Response(status_code=409, request=request, content=b"<html>")
    error = httpx.HTTPStatusError("err", request=request, response=response)

    async def fn(**_kwargs: object) -> str:
        raise error

    wrapped = wrap_tool_with_enforcement("create_convention", fn)
    with pytest.raises(ToolError) as ei:
        await wrapped()
    assert "409" in str(ei.value)
