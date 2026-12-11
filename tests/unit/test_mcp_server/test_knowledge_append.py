"""Extending a very large entry by sending only the delta (AM-1.4).

`merge_knowledge` and `update_knowledge` both demanded the WHOLE new body. The
curation-history changelog is 272 356 characters (measured 2026-08-12: 1390
lines, 162 `## Pass N` sections, an append-only log), so folding a 2 KB pass note
into it required the model to re-emit a quarter of a million characters
verbatim. That is not expensive, it is impossible — and it is impossible at the
CALLER's boundary, not on the wire: grpclib enforces no max message size and
nginx allows 300m, so the composed body travels server-to-server without
complaint.

So the delta is what crosses the tool boundary, and the tool composes. The 300 K
case below is the roadmap's acceptance criterion; the rest are the ways an append
API loses text if nobody writes them down:

* a retry after a timeout appending the same section twice,
* `append_content` and full-content both supplied, silently picking one,
* the delta running into the previous line because nothing separated them.
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

EXISTING = "# Curation log\n\n## Pass 1 (2026-01-01)\n\nnothing merged.\n"
DELTA = "## Pass 53 (2026-08-12)\n\n1 merge, 0 deletions.\n"


def _client(existing: str = EXISTING) -> MagicMock:
    """A gateway client whose target entry holds ``existing``."""
    client = MagicMock()
    client.get_knowledge = AsyncMock(
        return_value={
            "fqn": "proj::knowledge/changelog/log",
            "type": "changelog",
            "format": "markdown",
            "title": "Curation log",
            "content": existing,
            "tags": [],
            "affected_patterns": [],
        },
    )
    client.merge_knowledge = AsyncMock(
        return_value={"fqn": "proj::knowledge/changelog/log", "title": "Curation log",
                      "linked_count": 3, "deleted_count": 1},
    )
    client.update_knowledge = AsyncMock(
        return_value={"fqn": "proj::knowledge/changelog/log", "title": "Curation log",
                      "linked_count": 3},
    )
    return client


async def _merge(client: MagicMock, **kwargs) -> str:  # noqa: ANN003
    from mcp_server.tools.knowledge_tool import merge_knowledge

    fn = getattr(merge_knowledge, "fn", merge_knowledge)
    with (
        patch("mcp_server.tools.knowledge_tool.resolve_project",
              new=AsyncMock(return_value="proj-id")),
        patch("mcp_server.tools.knowledge_tool.get_client", return_value=client),
    ):
        return await fn(
            target_fqn="proj::knowledge/changelog/log",
            source_fqns=["proj::knowledge/note/pass53"],
            project="proj",
            **kwargs,
        )


async def _update(client: MagicMock, **kwargs) -> str:  # noqa: ANN003
    from mcp_server.tools.knowledge_tool import update_knowledge

    fn = getattr(update_knowledge, "fn", update_knowledge)
    with (
        patch("mcp_server.tools.knowledge_tool.resolve_project",
              new=AsyncMock(return_value="proj-id")),
        patch("mcp_server.tools.knowledge_tool.get_client", return_value=client),
    ):
        return await fn(fqn="proj::knowledge/changelog/log", project="proj", **kwargs)


def _sent_merge_body(client: MagicMock) -> str:
    return client.merge_knowledge.await_args.args[1]["merged_content"]


def _sent_update_body(client: MagicMock) -> str:
    return client.update_knowledge.await_args.args[2]["content"]


# ---------------------------------------------------------------------------
# merge_knowledge — append
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_append_sends_existing_plus_delta() -> None:
    client = _client()
    xml = await _merge(client, append_content=DELTA)

    body = _sent_merge_body(client)
    assert body.startswith(EXISTING), "the existing body must survive verbatim"
    assert body.endswith(DELTA), "the delta must land at the end"
    assert "appended" in xml.lower()
    # The merge half still happens: sources are consolidated, not just appended.
    assert client.merge_knowledge.await_args.args[1]["source_fqns"] == [
        "proj::knowledge/note/pass53",
    ]


@pytest.mark.asyncio
async def test_three_hundred_thousand_characters_survive_intact() -> None:
    """The roadmap's acceptance: the curation log merges without losing text."""
    # Shaped like the real log: many sections, a unique marker in each.
    sections = [f"## Pass {i} (2026-01-01)\n\nbody {i} " + "x" * 1000 + "\n\n" for i in range(300)]
    existing = "# Curation log\n\n" + "".join(sections)
    assert len(existing) > 300_000, f"fixture too small: {len(existing)}"

    client = _client(existing)
    await _merge(client, append_content=DELTA)
    body = _sent_merge_body(client)

    assert len(body) == len(existing) + len(DELTA), (
        f"length changed: {len(existing)} + {len(DELTA)} != {len(body)}"
    )
    assert body[: len(existing)] == existing, "existing text was altered"
    assert body.endswith(DELTA)
    # Spot-check that no section was dropped in the middle.
    for i in (0, 150, 299):
        assert f"## Pass {i} (2026-01-01)" in body, f"section {i} lost"


@pytest.mark.asyncio
async def test_repeating_the_same_append_is_a_no_op() -> None:
    """A timeout then a retry must not duplicate a section of a durable log."""
    client = _client(EXISTING + DELTA)
    xml = await _merge(client, append_content=DELTA)

    client.merge_knowledge.assert_not_awaited()
    assert "already" in xml.lower(), xml


@pytest.mark.asyncio
async def test_append_and_full_content_together_are_refused() -> None:
    client = _client()
    xml = await _merge(client, merged_content="whole new body", append_content=DELTA)

    assert "<knowledge_error>" in xml
    client.merge_knowledge.assert_not_awaited()


@pytest.mark.asyncio
async def test_neither_content_nor_append_is_refused() -> None:
    client = _client()
    xml = await _merge(client)

    assert "<knowledge_error>" in xml
    client.merge_knowledge.assert_not_awaited()


@pytest.mark.asyncio
async def test_full_replace_path_is_untouched() -> None:
    client = _client()
    await _merge(client, merged_content="whole new body")

    assert _sent_merge_body(client) == "whole new body"
    # A replace must not read the old body — it would be a pointless round-trip
    # against an entry whose size is the whole reason append exists.
    client.get_knowledge.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_separator_is_inserted_when_the_body_does_not_end_in_a_blank_line() -> None:
    client = _client("## Pass 1\n\nlast line with no trailing newline")
    await _merge(client, append_content=DELTA)

    body = _sent_merge_body(client)
    assert "no trailing newline\n\n## Pass 53" in body, (
        f"sections ran together: ...{body[-90:]!r}"
    )


@pytest.mark.asyncio
async def test_an_unreadable_target_reports_the_cause_and_writes_nothing() -> None:
    client = _client()
    client.get_knowledge = AsyncMock(return_value={"error": "entry not found"})

    xml = await _merge(client, append_content=DELTA)

    assert "<knowledge_error>" in xml
    assert "not found" in xml, "the cause must survive into what the caller reads"
    client.merge_knowledge.assert_not_awaited()


# ---------------------------------------------------------------------------
# update_knowledge — append (the same defect; the more common case)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_update_append_sends_existing_plus_delta() -> None:
    client = _client()
    xml = await _update(client, append_content=DELTA)

    body = _sent_update_body(client)
    assert body.startswith(EXISTING)
    assert body.endswith(DELTA)
    assert "appended" in xml.lower()


@pytest.mark.asyncio
async def test_update_append_and_content_together_are_refused() -> None:
    client = _client()
    xml = await _update(client, content="whole new body", append_content=DELTA)

    assert "<knowledge_error>" in xml
    client.update_knowledge.assert_not_awaited()


@pytest.mark.asyncio
async def test_update_repeating_the_same_append_is_a_no_op() -> None:
    client = _client(EXISTING + DELTA)
    xml = await _update(client, append_content=DELTA)

    client.update_knowledge.assert_not_awaited()
    assert "already" in xml.lower()


# ---------------------------------------------------------------------------
# Telemetry — a new argument must not leak, and must still be measured
# ---------------------------------------------------------------------------


def test_fingerprints_measure_the_append_without_carrying_its_text() -> None:
    from mcp_server.telemetry.fingerprints import REGISTRY

    secret = "SECRET_APPENDED_PROSE_" + "y" * 200
    for tool in ("merge_knowledge", "update_knowledge"):
        fp = REGISTRY.get(tool).extract({"append_content": secret, "project": "p"})
        flat = " ".join(f"{k}={v}" for k, v in fp.items())
        assert "SECRET_APPENDED_PROSE" not in flat, f"{tool} leaked the appended text"
        assert str(len(secret)) in flat or "append" in flat.lower(), (
            f"{tool} does not record that an append happened: {fp}"
        )
