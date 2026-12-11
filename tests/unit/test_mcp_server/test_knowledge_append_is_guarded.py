"""An append must land on the body it was composed from (AF-82).

`_compose_append` reads an entry, glues the delta onto its tail and sends the whole
composed body. Until 2026-08-17 nothing tied the write to the read: whatever landed in
between was simply overwritten. That is not hypothetical — the Stop-hook curation ritual
did exactly this to a confirmed append (`appended 2810 chars`), silently, and the loss
surfaced only by accident hours later.

The fix is a compare-and-set: the hash read on the way in travels back as
`expected_content_hash`, and a body that moved makes the server refuse. These tests pin
the two halves that make it real — the tool must SEND the hash, and it must render the
refusal as an instruction rather than as a fault, because an error the model reads as
transient invites a retry of the same stale body.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from grpclib.const import Status

from tests.unit.test_mcp_server.gateway_refusal import gateway_refusal

DELTA = "## Pass 54 (2026-08-17)\n\n1 merge.\n"
HASH = "c" * 64


def _client(*, content_hash: str | None = HASH) -> MagicMock:
    entry: dict[str, object] = {
        "fqn": "proj::knowledge/changelog/log",
        "type": "changelog",
        "format": "markdown",
        "title": "Curation log",
        "content": "# Curation log\n",
        "tags": [],
        "affected_patterns": [],
    }
    if content_hash is not None:
        entry["content_hash"] = content_hash
    client = MagicMock()
    client.get_knowledge = AsyncMock(return_value=entry)
    client.update_knowledge = AsyncMock(return_value={"fqn": entry["fqn"], "title": "Curation log"})
    client.merge_knowledge = AsyncMock(
        return_value={"fqn": entry["fqn"], "title": "Curation log", "deleted_count": 1},
    )
    return client


async def _update(client: MagicMock, **kwargs) -> str:  # noqa: ANN003
    from mcp_server.tools.knowledge_tool import update_knowledge

    fn = getattr(update_knowledge, "fn", update_knowledge)
    with (
        patch("mcp_server.tools.knowledge_tool.resolve_project", new=AsyncMock(return_value="proj-id")),
        patch("mcp_server.tools.knowledge_tool.get_client", return_value=client),
    ):
        return await fn(fqn="proj::knowledge/changelog/log", project="proj", **kwargs)


async def _merge(client: MagicMock, **kwargs) -> str:  # noqa: ANN003
    from mcp_server.tools.knowledge_tool import merge_knowledge

    fn = getattr(merge_knowledge, "fn", merge_knowledge)
    with (
        patch("mcp_server.tools.knowledge_tool.resolve_project", new=AsyncMock(return_value="proj-id")),
        patch("mcp_server.tools.knowledge_tool.get_client", return_value=client),
    ):
        return await fn(
            target_fqn="proj::knowledge/changelog/log",
            source_fqns=["proj::knowledge/note/pass54"],
            project="proj",
            **kwargs,
        )


class TestTheReadIsTiedToTheWrite:
    @pytest.mark.asyncio
    async def test_an_append_sends_the_hash_it_read(self) -> None:
        client = _client()

        await _update(client, append_content=DELTA)

        sent = client.update_knowledge.await_args.args[2]
        # HK-7.31: the read it composed over holds the compare-and-set, in its own field — the
        # caller never saw those bytes, so it is not their expectation and promotes no draft (AF-111).
        assert sent.get("composed_over_hash") == HASH
        assert "expected_content_hash" not in sent

    @pytest.mark.asyncio
    async def test_an_appended_merge_sends_it_too(self) -> None:
        client = _client()

        await _merge(client, append_content=DELTA)

        sent = client.merge_knowledge.await_args.args[1]
        assert sent.get("expected_content_hash") == HASH

    @pytest.mark.asyncio
    async def test_a_full_body_replacement_claims_nothing(self) -> None:
        """The control case, and it is not pedantry.

        A caller replacing the whole body has not necessarily read anything, so sending
        a hash on its behalf would assert a guarantee nobody gave. A test that only
        checked "the field is present" would pass on a version that always sends it.
        """
        client = _client()

        await _update(client, content="a brand new body")

        sent = client.update_knowledge.await_args.args[2]
        assert "expected_content_hash" not in sent

    @pytest.mark.asyncio
    async def test_an_entry_predating_adr_053_is_still_writable(self) -> None:
        """No stored hash means nothing to compare — the append must still go through,
        rather than making those entries permanently unappendable."""
        client = _client(content_hash=None)

        result = await _update(client, append_content=DELTA)

        sent = client.update_knowledge.await_args.args[2]
        assert "expected_content_hash" not in sent
        assert "error" not in result


class TestTheRefusalIsReadableAsAnInstruction:
    @pytest.mark.asyncio
    async def test_a_conflict_is_not_rendered_as_a_plain_error(self) -> None:
        """409 means "re-read and redo", and the text has to say so.

        Rendered as a generic error, the natural next move is to retry the identical
        call — which sends the same stale body again and fails again.
        """
        client = _client()
        # Built by the gateway's own code: graph-service raises ABORTED for a stale body, and the
        # one table renders it 409 with `detail.error == "aborted"`.
        client.update_knowledge = AsyncMock(side_effect=await gateway_refusal(
            Status.ABORTED, "The entry changed since you read it — its body is now abc…",
        ))

        result = await _update(client, append_content=DELTA)

        assert '<knowledge_conflict kind="changed_since_read">' in result
        assert "Nothing was written" in result
        assert "Re-read" in result

    @pytest.mark.asyncio
    async def test_a_real_fault_still_raises(self) -> None:
        """Control: only caller-fixable statuses become verdicts. A 500 rendered as a
        tidy report would hide an outage behind a message that reads like advice."""
        client = _client()
        response = httpx.Response(
            500, text="boom", request=httpx.Request("PUT", "http://gw/knowledge"),
        )
        client.update_knowledge = AsyncMock(
            side_effect=httpx.HTTPStatusError("boom", request=response.request, response=response),
        )

        with pytest.raises(httpx.HTTPStatusError):
            await _update(client, append_content=DELTA)
