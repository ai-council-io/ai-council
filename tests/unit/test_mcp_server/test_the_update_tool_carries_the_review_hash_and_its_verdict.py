"""AF-111 at the LAST hop: the MCP tool is the only surface an agent has, and both halves of
promotion die there if it does not carry them.

Two gaps, both found by mutation rather than by reading, and both invisible to every other
test in this change:

    tool stops forwarding `expected_content_hash`   -> promotion becomes unreachable from the
                                                       only surface agents use; graph-service
                                                       stays perfectly correct and never fires
    render stops calling `_promotion_notice`        -> the entry IS promoted and the writer is
                                                       never told, which is the AF-36 defect
                                                       this project already paid for once

The first is the "a capability must be reachable on the configuration the product ships" rule:
a promotion path nobody can invoke is written, not shipped. The second is "a computed signal
must be rendered where it is read".
"""
from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from mcp_server.tools import knowledge_tool as kt

_HASH = "e" * 64


class _Client:
    """Records what the tool actually sent, which is the only thing worth asserting here."""

    def __init__(self, result: dict[str, Any]) -> None:
        self.result = result
        self.sent: dict[str, Any] = {}

    async def update_knowledge(
        self, _pid: str, _fqn: str, data: dict[str, Any], *, line: object,
    ) -> dict[str, Any]:
        self.sent = dict(data)
        return self.result


_OK: dict[str, Any] = {
    "fqn": "p::knowledge/changelog/d", "title": "t", "linked_count": 0,
    "updated": True, "tags": [], "delivery_reach": "", "has_stored_patterns": False,
}


async def _call(client: _Client, **kw: Any) -> str:
    with (
        patch.object(kt, "resolve_project", AsyncMock(return_value="p")),
        patch.object(kt, "get_client", return_value=client),
    ):
        # `.fn` when FastMCP wrapped it, the function itself otherwise. Read off the object
        # rather than assumed: which one it is depends on import order elsewhere, and a test
        # that guessed would fail for a reason unrelated to its subject.
        tool = getattr(kt.update_knowledge, "fn", kt.update_knowledge)
        return await tool(fqn="p::knowledge/changelog/d", project="p", **kw)


class TestTheHashReachesTheServer:
    @pytest.mark.asyncio
    async def test_a_caller_that_read_the_entry_can_say_so(self) -> None:
        """THE SUBJECT. Without this parameter arriving, `guard.verified` is never true and
        the whole promotion road is dead on the surface agents actually use."""
        client = _Client(_OK)

        await _call(client, content="reviewed", expected_content_hash=_HASH)

        assert client.sent.get("expected_content_hash") == _HASH

    @pytest.mark.asyncio
    async def test_a_caller_that_did_not_read_sends_nothing(self) -> None:
        """THE CONTROL. Sending a manufactured hash on the caller's behalf would claim a
        guarantee nobody offered — the exact reasoning AF-82 used to leave this path
        unguarded by default, preserved rather than overturned."""
        client = _Client(_OK)

        await _call(client, content="reviewed")

        assert "expected_content_hash" not in client.sent

    @pytest.mark.asyncio
    async def test_an_append_keeps_precedence_over_a_callers_hash(self) -> None:
        """`_compose_append` read the body itself moments ago and composed onto THAT text.
        A caller's hash from an earlier read would refuse a write that is current by
        construction, so the append's own hash wins — in the composed field (HK-7.31), which holds
        the compare-and-set and is never taken as proof that the caller read the entry (AF-111)."""
        client = _Client(_OK)
        with patch.object(
            kt, "_compose_append", AsyncMock(return_value=("old\nnew", "", "f" * 64)),
        ):
            await _call(client, append_content="new", expected_content_hash=_HASH)

        assert client.sent.get("composed_over_hash") == "f" * 64
        assert "expected_content_hash" not in client.sent


class TestTheVerdictReachesTheWriter:
    @pytest.mark.asyncio
    async def test_a_promotion_on_the_update_path_is_named_in_the_response(self) -> None:
        """The render must CALL the notice, not merely mention the key somewhere in the file.

        The sibling gate checks that the renderer module reads every key the producer sets —
        which stayed green with the call deleted from this path, because the store path still
        reads it. Only executing the update render tells the two apart.
        """
        client = _Client({**_OK, "promoted_from_provisional": True})

        rendered = await _call(client, content="reviewed", expected_content_hash=_HASH)

        assert "PROMOTED" in rendered

    @pytest.mark.asyncio
    async def test_an_ordinary_update_says_nothing_about_promotion(self) -> None:
        """The control: most updates promote nothing, and a line that always appeared would
        tell every author their entry left a layer it was never in."""
        client = _Client(_OK)

        rendered = await _call(client, content="edited")

        assert "PROMOTED" not in rendered
