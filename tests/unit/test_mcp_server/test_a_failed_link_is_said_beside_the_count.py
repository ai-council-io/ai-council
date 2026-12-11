"""A write whose links could not be replaced says so beside the count it prints.

ADR-193: an entry's links are replaced in one statement, so a link statement that fails changes
nothing. graph-service then answers with `link_error` and a `linked_count` that counts the links
the entry KEPT. Printed bare, that count reads as the answer of the patterns just sent — which the
store has not applied — so every receipt that prints it prints the failure next to it.

The population is derived from the tool module, not listed: every function that renders
`linked_count` out of a write result must also render the failure.
"""
from __future__ import annotations

import asyncio
import inspect
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from mcp_server.tools import knowledge_tool as kt
from mcp_server.tools.branch_anchors import AnchorResolution

from tests.unit.gateway_double import gateway_double

_FAILED = "TransientError: Neo.TransientError.Transaction.DeadlockDetected"


def _stored(**result: Any) -> str:
    client = gateway_double(find_similar_knowledge=RuntimeError("no similarity service in a unit test"))
    base: dict[str, Any] = {"fqn": "p::knowledge/note/subject", "type": "note", "title": "Subject"}
    return asyncio.run(kt._render_stored(  # noqa: SLF001
        client, "p", {**base, **result},
        title="Subject", content="body", entry_type="note", patterns=["Gzip"],
        resolution=AnchorResolution(anchors=[]),
    ))


def test_a_store_whose_link_failed_says_it_beside_the_count() -> None:
    out = _stored(linked_count=4, link_error=_FAILED)

    assert "Linked to 4 code entities." in out
    assert "FAILED" in out and "DeadlockDetected" in out
    assert "keeps the links it had" in out


def test_a_store_whose_links_were_written_says_nothing_of_the_kind() -> None:
    """The control: printed on every write, the warning would train the reader past it."""
    out = _stored(linked_count=4, link_error="")

    assert "FAILED" not in out


class _UpdateClient:
    def __init__(self, result: dict[str, Any]) -> None:
        self.result = result

    async def update_knowledge(self, _pid: str, _fqn: str, _data: dict[str, Any], *, line: object) -> dict[str, Any]:
        return self.result


@pytest.mark.asyncio
async def test_an_update_whose_link_failed_says_it_beside_the_count() -> None:
    client = _UpdateClient({
        "fqn": "p::knowledge/note/subject", "title": "Subject", "linked_count": 4,
        "link_error": _FAILED, "tags": [], "delivery_reach": "deliverable",
    })
    with (
        patch.object(kt, "resolve_project", AsyncMock(return_value="p")),
        patch.object(kt, "get_client", return_value=client),
    ):
        tool = getattr(kt.update_knowledge, "fn", kt.update_knowledge)
        out = await tool(fqn="p::knowledge/note/subject", project="p", affected_patterns=["Gzip"])

    assert "Linked to 4 code entities." in out
    assert "FAILED" in out and "DeadlockDetected" in out


class _MergeClient:
    async def merge_knowledge(self, _pid: str, _data: dict[str, Any], *, line: object) -> dict[str, Any]:
        return {
            "fqn": "p::knowledge/note/subject", "title": "Subject", "linked_count": 4,
            "link_error": _FAILED, "deleted_count": 1,
        }


@pytest.mark.asyncio
async def test_a_merge_whose_link_failed_says_it_beside_the_count() -> None:
    with (
        patch.object(kt, "resolve_project", AsyncMock(return_value="p")),
        patch.object(kt, "get_client", return_value=_MergeClient()),
    ):
        tool = getattr(kt.merge_knowledge, "fn", kt.merge_knowledge)
        out = await tool(
            target_fqn="p::knowledge/note/subject", source_fqns=["p::knowledge/note/old"],
            project="p", merged_content="merged",
        )

    assert "Linked to 4 code entities." in out
    assert "FAILED" in out and "DeadlockDetected" in out
    assert out.index("FAILED") < out.index("soft-deleted"), "said beside the count, not after"


def test_every_receipt_that_prints_the_count_prints_the_failure() -> None:
    renderers = {
        name: src for name, fn in vars(kt).items()
        if inspect.isfunction(getattr(fn, "fn", fn))
        and 'result.get("linked_count"' in (src := inspect.getsource(getattr(fn, "fn", fn)))
    }
    # `_update_receipt` is the receipt of every update — `update_knowledge` and the files tool's.
    assert {"_render_stored", "_update_receipt", "merge_knowledge"} <= set(renderers), (
        f"the write receipts were not found: {sorted(renderers)}"
    )
    silent = [name for name, src in renderers.items() if "_link_error_notice(result)" not in src]
    assert not silent, f"these print the link count and never a failed link: {silent}"
