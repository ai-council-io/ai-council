"""Reading a long entry in parts: `get_knowledge(find=…)`, `max_chars`, and a negative `offset`.

The window `get_knowledge` sends is declared (`knowledge/decision/60abf8bed3e549508409b4b95aba86f7`),
but on 2026-11-12 reaching a place inside a 314 000-character entry still meant guessing: the tail
took two calls (an offset past the end to learn the size, then size minus k), no window smaller
than 40 000 characters could be asked for, and the hash an editor needs was read with
`offset=900000`. These tests pin the three ways in that replace the guessing, and the property
each one rests on: an offset `find` names is the number `offset` takes, counted in the STORED
body — not in the escaped text the answer prints.
"""
from __future__ import annotations

import re
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

FQN = "proj::knowledge/decision/index"
HASH = "d" * 64


def _entry(body: str, **extra: object) -> dict[str, object]:
    return {"fqn": FQN, "type": "decision", "format": "markdown", "title": "Index",
            "content": body, "content_hash": HASH, "tags": ["index"],
            "affected_patterns": ["knowledge_tool"], **extra}


async def _get(body: str, **kwargs: Any) -> str:
    from mcp_server.tools.knowledge_tool import get_knowledge
    from mcp_server.writer_line import ReaderLine

    client = MagicMock()
    client.get_knowledge = AsyncMock(return_value=_entry(body))
    fn = getattr(get_knowledge, "fn", get_knowledge)
    with (
        patch("mcp_server.tools.knowledge_tool.resolve_project", new=AsyncMock(return_value="proj-id")),
        patch("mcp_server.tools.knowledge_tool.get_client", return_value=client),
        patch("mcp_server.tools.knowledge_tool.measured_line", new=AsyncMock(return_value=ReaderLine())),
    ):
        return await fn(fqn=FQN, project="proj", **kwargs)


def _matches(xml: str) -> list[int]:
    return [int(m) for m in re.findall(r'<match offset="(\d+)"', xml)]


def _content(xml: str) -> str:
    m = re.search(r"<content>(.*)</content>", xml, re.S)
    assert m is not None, xml
    return m.group(1)


# ---------------------------------------------------------------------------
# find
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_find_offsets_are_str_find_offsets_in_the_stored_body() -> None:
    """Known answer, on a body where escaping moves every offset: `<`, `>` and `&` before each
    match grow by 3–4 characters when rendered, so offsets counted in the answer's text differ."""
    body = "".join(f"<{i}> a & b\n## Heading {i}\n" for i in range(5))
    expected = []
    at = body.find("## Heading")
    while at != -1:
        expected.append(at)
        at = body.find("## Heading", at + 1)

    xml = await _get(body, find="## Heading")

    assert _matches(xml) == expected
    assert "<content>" not in xml, "find answers with matches, not the body"
    assert 'total="5"' in xml


@pytest.mark.asyncio
async def test_each_match_carries_its_line() -> None:
    body = "first line\nthe needle is here\nlast line\n"

    xml = await _get(body, find="needle")

    assert '<match offset="15"' in xml
    assert "the needle is here</match>" in xml


@pytest.mark.asyncio
async def test_a_line_longer_than_three_hundred_characters_is_shown_in_part() -> None:
    body = "y" * 2_000 + "NEEDLE" + "z" * 2_000 + "\n"

    xml = await _get(body, find="NEEDLE")

    shown = re.search(r"<match [^>]*>(.*?)</match>", xml, re.S)
    assert shown is not None
    assert len(shown.group(1)) <= 300
    assert "NEEDLE" in shown.group(1)


@pytest.mark.asyncio
async def test_a_query_without_capitals_ignores_case_and_one_with_capitals_does_not() -> None:
    body = "Alpha\nalpha\nALPHA\n"

    loose = await _get(body, find="alpha")
    strict = await _get(body, find="Alpha")

    assert _matches(loose) == [0, 6, 12]
    assert _matches(strict) == [0]


@pytest.mark.asyncio
async def test_at_most_thirty_matches_a_call_and_next_offset_continues() -> None:
    body = "".join(f"row {i:03d} mark\n" for i in range(45))
    every = [m.start() for m in re.finditer("mark", body)]

    first = await _get(body, find="mark")
    nxt = re.search(r'next_offset="(\d+)"', first)

    assert _matches(first) == every[:30]
    assert 'total="45"' in first and 'shown="30"' in first
    assert nxt is not None and int(nxt.group(1)) == every[30]
    second = await _get(body, find="mark", offset=int(nxt.group(1)))
    assert _matches(second) == every[30:]
    assert "next_offset" not in second


@pytest.mark.asyncio
async def test_no_match_is_said_plainly_with_how_much_was_searched() -> None:
    body = "x" * 1234

    xml = await _get(body, find="absent")

    assert 'total="0"' in xml
    assert "0 matches" in xml and "1234 characters" in xml
    assert "<match " not in xml


@pytest.mark.asyncio
async def test_find_together_with_max_chars_is_refused() -> None:
    xml = await _get("body\n", find="body", max_chars=10)

    assert "<knowledge_error>" in xml and "find" in xml and "max_chars" in xml


# ---------------------------------------------------------------------------
# max_chars
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_max_chars_zero_is_the_header_with_the_hash_and_no_body() -> None:
    body = "secret-body-text " * 100

    xml = await _get(body, max_chars=0)

    assert "secret-body-text" not in xml
    assert f'content_hash="{HASH}"' in xml
    assert "<title>Index</title>" in xml and "<tags>index</tags>" in xml
    assert "<affected_patterns>knowledge_tool</affected_patterns>" in xml
    assert f'chars="{len(body)}"' in xml, "the header names the body's size"
    assert "<content>" not in xml


@pytest.mark.asyncio
async def test_max_chars_smaller_than_the_body_is_a_declared_window_cut_at_a_paragraph() -> None:
    body = "".join(f"Paragraph {i} runs on for a while.\n\n" for i in range(200))

    xml = await _get(body, max_chars=500)

    shown = _content(xml)
    to = int(re.search(r'to="(\d+)"', xml).group(1))  # type: ignore[union-attr]
    assert 0 < len(shown) <= 500
    assert shown.endswith("while.\n\n"), "the window cut mid-paragraph"
    assert f'next_offset="{to}"' in xml
    assert shown == body[:to]


@pytest.mark.asyncio
async def test_max_chars_at_least_the_body_returns_it_as_today() -> None:
    """Control: asking for more than there is changes nothing about an ordinary read."""
    body = "short body\n"

    xml = await _get(body, max_chars=10_000)

    assert "<body_window" not in xml
    assert _content(xml) == body


@pytest.mark.asyncio
async def test_a_negative_max_chars_is_refused() -> None:
    xml = await _get("body\n", max_chars=-5)

    assert "<knowledge_error>" in xml and "max_chars" in xml


# ---------------------------------------------------------------------------
# A negative offset reads from the end
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_negative_offset_reads_the_last_characters() -> None:
    body = "".join(f"line {i:05d}\n" for i in range(5_000))

    xml = await _get(body, offset=-3000)

    assert _content(xml) == body[-3000:]
    assert f'from="{len(body) - 3000}"' in xml, "the window names its absolute start"
    assert "last window" in xml


@pytest.mark.asyncio
async def test_a_negative_offset_beyond_the_start_reads_from_the_start() -> None:
    body = "a short body\n"

    xml = await _get(body, offset=-10_000)

    assert _content(xml) == body


@pytest.mark.asyncio
async def test_find_from_a_negative_offset_searches_the_tail() -> None:
    body = "mark\n" * 10

    xml = await _get(body, find="mark", offset=-10)

    assert _matches(xml) == [40, 45]


# ---------------------------------------------------------------------------
# Telemetry — sizes, never text
# ---------------------------------------------------------------------------


def test_fingerprints_measure_the_read_without_carrying_what_was_searched() -> None:
    from mcp_server.telemetry.fingerprints import REGISTRY

    secret = "SECRET_SEARCH_" + "s" * 30
    fp = REGISTRY.get("get_knowledge").extract(
        {"fqn": FQN, "find": secret, "max_chars": 500, "offset": -3000},
    )
    flat = " ".join(f"{k}={v}" for k, v in fp.items())

    assert "SECRET_" not in flat
    assert fp.get("find_length") == str(len(secret)), fp
    assert fp.get("max_chars") == "500", fp
    assert fp.get("offset_from_end") == "true", fp
