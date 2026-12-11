"""Replacing one piece of a long entry in place: `update_knowledge(old_text=…, new_text=…)`.

`update_knowledge` could change a body in two ways only — `content` (send the whole new body)
and `append_content` (add to the end). On 2026-11-12 that left a 314 000-character index with a
retracted rule standing in it, because removing the rule meant re-typing the body, and a
37 000-character prompt entry with one stale copy of a short block in the middle. The tool even
advised the impossible road: every correction landing in a tail was answered "update_knowledge
(content=...) replaces the whole body".

So the piece crosses the tool boundary and the tool composes — the shape `append_content` set
(`knowledge/decision/b7782f3436e641939a69e620bea2242f`): read the entry, replace exactly one
occurrence, write the whole body through the unchanged RPC under the hash that was read. These
tests pin what a replacement API loses text by when nobody writes it down: a piece that occurs
twice replaced at the first place, a miss written as a hit, a body that moved overwritten, a
retry after a timeout applied twice.
"""
from __future__ import annotations

import re
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from grpclib.const import Status
from mcp_server.xml_text import xml_text

from tests.unit.test_mcp_server.gateway_refusal import gateway_refusal

FQN = "proj::knowledge/decision/index"
HASH = "a" * 64

BODY = (
    "# Index\n\n"
    "## Rule 2026-11-12 (tracker author) — when an acceptance finding becomes an item\n\n"
    "An acceptance finding becomes an item when it blocks the next step.\n\n"
    "## Program\n\nItem 1, item 2, item 3.\n"
)
RULE = (
    "## Rule 2026-11-12 (tracker author) — when an acceptance finding becomes an item\n\n"
    "An acceptance finding becomes an item when it blocks the next step.\n\n"
)


def _client(body: str = BODY, *, content_hash: str = HASH) -> MagicMock:
    client = MagicMock()
    client.get_knowledge = AsyncMock(return_value={
        "fqn": FQN, "type": "decision", "format": "markdown", "title": "Index",
        "content": body, "content_hash": content_hash, "tags": [], "affected_patterns": [],
    })
    client.update_knowledge = AsyncMock(return_value={
        "fqn": FQN, "title": "Index", "linked_count": 2, "content_hash": "b" * 64,
    })
    return client


async def _update(client: MagicMock, **kwargs: Any) -> str:
    from mcp_server.tools.knowledge_tool import update_knowledge

    fn = getattr(update_knowledge, "fn", update_knowledge)
    with (
        patch("mcp_server.tools.knowledge_tool.resolve_project", new=AsyncMock(return_value="proj-id")),
        patch("mcp_server.tools.knowledge_tool.get_client", return_value=client),
    ):
        return await fn(fqn=FQN, project="proj", **kwargs)


def _sent(client: MagicMock) -> dict[str, object]:
    return client.update_knowledge.await_args.args[2]


# ---------------------------------------------------------------------------
# The replacement itself
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_one_occurrence_is_replaced_and_every_other_byte_stays() -> None:
    client = _client()
    new = "## Rule 2026-11-12 — WITHDRAWN the same day\n\n"

    xml = await _update(client, old_text=RULE, new_text=new)

    at = BODY.index(RULE)
    sent = str(_sent(client)["content"])
    assert sent == BODY[:at] + new + BODY[at + len(RULE):]
    assert 'replaced="true"' in xml, xml
    # What changed, where, and how big the body is now — the receipt an author checks.
    assert f"{len(RULE)}" in xml and f"{len(new)}" in xml
    assert f"offset {at}" in xml
    assert f"body is now {len(sent)}" in xml


@pytest.mark.asyncio
async def test_an_empty_new_text_cuts_the_piece_out() -> None:
    client = _client()

    await _update(client, old_text=RULE, new_text="")

    assert _sent(client)["content"] == BODY.replace(RULE, "")


@pytest.mark.asyncio
async def test_the_hash_of_the_body_it_read_travels_with_the_write() -> None:
    """AF-82: a body composed from a read must land on THAT body or be refused.

    HK-7.31: it travels in its own field. The read this call composed over holds the compare-and-set,
    but it is not the caller's expectation — a draft promoted on it would be a draft nobody read (AF-111).
    """
    client = _client()

    await _update(client, old_text=RULE, new_text="")

    sent = _sent(client)
    assert sent["composed_over_hash"] == HASH
    assert "expected_content_hash" not in sent


@pytest.mark.asyncio
async def test_a_body_that_moved_between_the_read_and_the_write_is_refused_and_nothing_else_is_sent() -> None:
    client = _client()
    # Built by the gateway's own code: graph-service answers ABORTED for a stale hash.
    client.update_knowledge = AsyncMock(side_effect=await gateway_refusal(
        Status.ABORTED, "The entry changed since you read it — its body is now ccc…",
    ))

    xml = await _update(client, old_text=RULE, new_text="")

    assert '<knowledge_conflict kind="changed_since_read">' in xml, xml
    assert "Nothing was written" in xml
    assert client.update_knowledge.await_count == 1, "a refused write must not be retried by the tool"
    # HK-7.31: the check the refusal reports is the composed read, in its own field (see above).
    assert _sent(client)["composed_over_hash"] == HASH
    assert "expected_content_hash" not in _sent(client)


@pytest.mark.asyncio
async def test_title_and_tags_change_in_the_same_call() -> None:
    client = _client()

    await _update(client, old_text="item 2", new_text="item two", title="Index (renamed)",
                  tags=["index", "program"])

    sent = _sent(client)
    assert sent["title"] == "Index (renamed)"
    assert sent["tags"] == ["index", "program"]
    assert "item two" in str(sent["content"])


@pytest.mark.asyncio
async def test_a_three_hundred_thousand_character_entry_changes_only_the_piece() -> None:
    sections = [f"## Section {i}\n\nbody {i} " + "x" * 1000 + "\n\n" for i in range(300)]
    body = "# Long index\n\n" + "".join(sections)
    assert len(body) > 300_000, f"fixture too small: {len(body)}"
    client = _client(body)
    old = "## Section 150\n\nbody 150 "

    await _update(client, old_text=old, new_text="## Section 150 (revised)\n\nbody 150 ")

    sent = str(_sent(client)["content"])
    at = body.index(old)
    assert sent[:at] == body[:at]
    assert sent[at + len("## Section 150 (revised)\n\nbody 150 "):] == body[at + len(old):]


@pytest.mark.asyncio
async def test_a_piece_copied_from_the_rendered_answer_finds_the_stored_text() -> None:
    """AF-229: get_knowledge renders `>` as `&gt;` and a stored `&gt;` as `&amp;gt;`. A piece an
    agent copies out of that answer must find the body's own text after one decoding step."""
    body = "Before.\n\nIf a > b then x &gt; y.\n\nAfter.\n"
    client = _client(body)
    piece = "If a > b then x &gt; y."

    await _update(client, old_text=xml_text(piece), new_text=xml_text("If a ≥ b."))

    assert _sent(client)["content"] == "Before.\n\nIf a ≥ b.\n\nAfter.\n"


# ---------------------------------------------------------------------------
# Refusals — each says what does not go with what
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_old_text_without_new_text_asks_what_goes_in_its_place() -> None:
    client = _client()

    xml = await _update(client, old_text=RULE)

    assert "<knowledge_error>" in xml
    assert "new_text=''" in xml, "the refusal must say how to cut a piece"
    client.get_knowledge.assert_not_awaited()
    client.update_knowledge.assert_not_awaited()


@pytest.mark.asyncio
async def test_new_text_without_old_text_is_refused() -> None:
    client = _client()

    xml = await _update(client, new_text="something")

    assert "<knowledge_error>" in xml and "old_text" in xml
    client.update_knowledge.assert_not_awaited()


@pytest.mark.asyncio
async def test_the_same_text_on_both_sides_is_refused() -> None:
    client = _client()

    xml = await _update(client, old_text="Item 2", new_text="Item 2")

    assert "<knowledge_error>" in xml and "same" in xml
    client.update_knowledge.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(("other", "named"), [
    ({"content": "a whole new body"}, "content"),
    ({"append_content": "a tail"}, "append_content"),
])
async def test_old_text_beside_another_body_edit_is_refused(other: dict[str, object], named: str) -> None:
    client = _client()

    xml = await _update(client, old_text="Item 2", new_text="Item two", **other)

    assert "<knowledge_error>" in xml
    assert "old_text" in xml and named in xml
    client.update_knowledge.assert_not_awaited()


@pytest.mark.asyncio
async def test_an_empty_old_text_is_refused() -> None:
    client = _client()

    xml = await _update(client, old_text="", new_text="x")

    assert "<knowledge_error>" in xml and "empty" in xml
    client.update_knowledge.assert_not_awaited()


@pytest.mark.asyncio
async def test_cutting_the_whole_body_is_refused_rather_than_written_as_nothing() -> None:
    """graph-service reads an empty `content` as "leave the body" (`req.content or None`), so a
    write of an empty body would answer success and change nothing."""
    client = _client("only text\n")

    xml = await _update(client, old_text="only text\n", new_text="")

    assert "<knowledge_error>" in xml and "delete_knowledge" in xml
    client.update_knowledge.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_miss_names_how_much_matched_where_and_shows_both_sides_of_the_divergence() -> None:
    body = "alpha beta gamma delta epsilon zeta eta theta iota kappa lambda mu nu xi\n"
    client = _client(body)

    xml = await _update(client, old_text="gamma delta EPSILON", new_text="GAMMA-DELTA-EPSILON")

    assert "<knowledge_not_found" in xml, xml
    assert 'matched="12"' in xml, "12 leading characters ('gamma delta ') stand in the body"
    assert f'at="{body.index("gamma")}"' in xml
    # 40 characters of each side at the point they part.
    assert xml_text(body[body.index("epsilon"):body.index("epsilon") + 40]) in xml
    assert "EPSILON" in xml
    client.update_knowledge.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_miss_where_not_even_the_first_character_stands_says_so() -> None:
    client = _client("abc\n")

    xml = await _update(client, old_text="xyz", new_text="q")

    assert 'matched="0"' in xml
    client.update_knowledge.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_piece_that_stands_more_than_once_is_refused_with_every_offset() -> None:
    body = "".join(f"line {i}: TODO\n" for i in range(14))
    client = _client(body)

    xml = await _update(client, old_text="TODO", new_text="done")

    assert "<knowledge_ambiguous" in xml, xml
    assert 'count="14"' in xml
    offsets = [m.start() for m in re.finditer("TODO", body)]
    for at in offsets[:10]:
        assert str(at) in xml
    assert str(offsets[10]) not in xml, "at most ten offsets are named"
    assert "longer" in xml, "the refusal must say how to make the piece unique"
    client.update_knowledge.assert_not_awaited()


@pytest.mark.asyncio
async def test_overlapping_occurrences_count_as_two() -> None:
    """`str.count("aaa", "aa")` is 1, yet "aa" stands at 0 and at 1: replacing "the one" would
    be a guess about which."""
    client = _client("xaaay\n")

    xml = await _update(client, old_text="aa", new_text="b")

    assert 'count="2"' in xml, xml
    client.update_knowledge.assert_not_awaited()


# ---------------------------------------------------------------------------
# A retry after a timeout must neither fail nor double
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_replacement_already_applied_is_reported_unchanged_and_nothing_is_written() -> None:
    new = "item two"
    applied = BODY.replace("item 2", new)
    assert applied != BODY
    client = _client(applied)

    xml = await _update(client, old_text="item 2", new_text=new)

    assert "<knowledge_unchanged" in xml, xml
    assert "already applied" in xml
    assert f'new_text_at="{applied.index(new)}"' in xml, "say where new_text stands"
    client.update_knowledge.assert_not_awaited()


@pytest.mark.asyncio
async def test_an_unchanged_answer_also_shows_where_old_text_parted_from_the_body() -> None:
    """The rule reads "old_text gone, new_text present" as applied — and a short new_text
    stands in many bodies by accident. The answer must let the reader see the miss."""
    body = "alpha beta gamma delta epsilon\n"
    client = _client(body)

    xml = await _update(client, old_text="gamma delta EPSILON", new_text="g")

    assert "<knowledge_unchanged" in xml, xml
    assert 'matched="12"' in xml
    assert "EPSILON" in xml
    client.update_knowledge.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_repeated_cut_is_not_read_as_applied() -> None:
    """An empty new_text is in every body, so "already applied" cannot be read from it — the
    answer is a miss that says an earlier cut would look the same."""
    client = _client(BODY.replace(RULE, ""))

    xml = await _update(client, old_text=RULE, new_text="")

    assert "<knowledge_not_found" in xml, xml
    assert "earlier" in xml
    client.update_knowledge.assert_not_awaited()


# ---------------------------------------------------------------------------
# The advice the tool gives about a correction names the road that exists now
# ---------------------------------------------------------------------------


def test_the_correction_placement_advice_names_the_in_place_edit() -> None:
    from mcp_server.tools.knowledge_tool import _correction_placement_notice

    lines = _correction_placement_notice({"correction_placement": {
        "at": 9000, "indexed_through": 2000, "markers": ["retracted"],
    }})
    text = "\n".join(lines)

    assert "update_knowledge(old_text=" in text, text
    assert "replaces the whole body" not in text


# ---------------------------------------------------------------------------
# Telemetry — the new arguments are measured, their text never leaves
# ---------------------------------------------------------------------------


def test_fingerprints_measure_the_pieces_without_carrying_their_text() -> None:
    from mcp_server.telemetry.fingerprints import REGISTRY

    old = "SECRET_OLD_PIECE_" + "o" * 50
    new = "SECRET_NEW_PIECE_" + "n" * 80
    fp = REGISTRY.get("update_knowledge").extract({"old_text": old, "new_text": new, "project": "p"})
    flat = " ".join(f"{k}={v}" for k, v in fp.items())

    assert "SECRET_" not in flat
    assert fp.get("old_text_length") == str(len(old)), fp
    assert fp.get("new_text_length") == str(len(new)), fp
