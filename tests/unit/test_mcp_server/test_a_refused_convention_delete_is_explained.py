"""What the agent reads when a convention delete is refused, and when it changed nothing.

Until 2026-10-13 the tool read `deleted` out of a 200 payload and printed "Convention not
found" for every falsy answer — which was the only answer graph-service could give, because a
rule nobody found came back as a receipt rather than a status. Both halves are fixed: the server
refuses with NOT_FOUND / PERMISSION_DENIED, and the tool turns each into a sentence.

The refusals are built by the gateway's own code (`gateway_refusal`), not written here: a
hand-written body is the author's belief about the gateway, and on 2026-09-23 that belief was
wrong in exactly this place — `detail` is `{"error", "message"}`, and the MCP hop had been
rendering the Python repr of that dict to the agent while every unit test stayed green.

Why the tool catches 403 and 404 itself, when `wrap_tool_with_enforcement` already maps them:
its 403 message sends the reader to Roles & Permissions, and this 403 is about whose draft the
rule is — something no administrator can grant away. Its 404 message is about identifiers in
general; this one names the tool that prints the FQNs this caller can see.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import httpx
import pytest
from grpclib.const import Status
from mcp_server.tools.conventions_tool import delete_convention

from tests.unit.test_mcp_server.gateway_refusal import gateway_refusal

FQN = "convention/a-rule-the-hook-printed"


def _patched(client: AsyncMock):  # noqa: ANN202
    return (
        patch("mcp_server.tools.conventions_tool.resolve_project",
              new=AsyncMock(return_value="pid")),
        patch("mcp_server.tools.conventions_tool.get_client", return_value=client),
    )


async def _answer(*, result: dict[str, object] | None = None,
                  error: Exception | None = None) -> str:
    client = AsyncMock()
    client.delete_convention = (
        AsyncMock(side_effect=error) if error is not None
        else AsyncMock(return_value=result or {})
    )
    project, get_client = _patched(client)
    with project, get_client:
        return await delete_convention(convention_fqn=FQN, project="p")


@pytest.mark.asyncio
async def test_a_rule_that_is_not_there_is_named_with_the_way_to_find_one() -> None:
    refusal = await gateway_refusal(Status.NOT_FOUND, f"Convention not found: {FQN}")

    answer = await _answer(error=refusal)

    assert "<error>" in answer
    assert FQN in answer
    assert "list_conventions" in answer, "the agent is told nothing it can do next"


@pytest.mark.asyncio
async def test_another_persons_draft_is_explained_in_the_server_s_own_words() -> None:
    refusal = await gateway_refusal(
        Status.PERMISSION_DENIED, "Cannot delete another user's draft",
    )

    answer = await _answer(error=refusal)

    assert "another user's draft" in answer, (
        "the reason died at this hop, so the agent reads a generic permission message and "
        "goes looking for a grant that would not help"
    )
    assert "Roles & Permissions" not in answer


@pytest.mark.asyncio
async def test_a_status_the_tool_does_not_own_is_left_to_the_enforcement_wrapper() -> None:
    """A 409 is not this tool's to word: it passes through as the error it is."""
    refusal = await gateway_refusal(Status.FAILED_PRECONDITION, "something else entirely")

    client = AsyncMock()
    client.delete_convention = AsyncMock(side_effect=refusal)
    project, get_client = _patched(client)
    with project, get_client, pytest.raises(httpx.HTTPStatusError):
        await delete_convention(convention_fqn=FQN, project="p")


@pytest.mark.asyncio
async def test_a_deleted_rule_is_reported_deleted() -> None:
    answer = await _answer(result={"fqn": f"pid::{FQN}", "deleted": True,
                                   "already_deleted": False, "restorable": True})

    assert "<convention_deleted" in answer
    assert "already_deleted" not in answer


@pytest.mark.asyncio
async def test_a_rule_that_was_already_deleted_is_not_reported_as_a_change() -> None:
    answer = await _answer(result={"fqn": f"pid::{FQN}", "deleted": True,
                                   "already_deleted": True, "restorable": True})

    assert "already deleted" in answer, (
        "a true no-op was reported as a deletion, so the reader looks for a change that "
        "this call did not make"
    )


@pytest.mark.asyncio
async def test_a_server_that_switched_nothing_off_is_not_called_not_found() -> None:
    """The residual case: the rule was there at the probe and gone at the write.

    Not-found now arrives as a 404, so this answer must say what it actually knows instead of
    repeating the old guess.
    """
    answer = await _answer(result={"fqn": f"pid::{FQN}", "deleted": False})

    assert "<error>" in answer
    assert "not found" not in answer.lower(), "a race is still being reported as not-found"
    assert "switched nothing off" in answer
