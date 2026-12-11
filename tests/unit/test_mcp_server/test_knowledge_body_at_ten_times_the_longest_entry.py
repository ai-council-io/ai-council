"""The pure halves of an in-place edit and of a search, at ten times the longest entry measured.

What grows here is one entry's body: the replacement reads it whole, counts the occurrences of a
piece in it and rebuilds it; the search walks it from an offset and counts every match. The
largest body measured is `KNOWLEDGE_ENTRY_LARGEST_CHARS` (`tests/scale_profile.py`), and the
convention on volume asks for ten times that — about 4.1 million characters. Each test carries a
row whose answer is known before the run (an offset `str.find` gives, a piece that stands once),
so a version that answers "nothing" or "everything" cannot pass by accident.
"""
from __future__ import annotations

import re

from mcp_server.knowledge_body import (
    FIND_LIMIT,
    Ambiguous,
    NotFound,
    Replaced,
    compose_replacement,
    find_in_body,
)

from tests.scale_profile import HEADROOM, KNOWLEDGE_ENTRY_LARGEST_CHARS

SIZE = KNOWLEDGE_ENTRY_LARGEST_CHARS * HEADROOM


def _body() -> str:
    """Sections shaped like the long indexes: a heading, a paragraph, mostly Cyrillic prose."""
    section = "## Раздел {i}\n\nТекст раздела {i}: правило, его отмена и замер. " + "ж" * 900 + "\n\n"
    parts: list[str] = []
    size = 0
    i = 0
    while size < SIZE:
        part = section.format(i=i)
        parts.append(part)
        size += len(part)
        i += 1
    return "".join(parts)


def test_a_piece_in_the_middle_is_replaced_and_the_rest_survives() -> None:
    body = _body()
    assert len(body) >= SIZE
    middle = len(body) // 2
    heading_at = body.index("## Раздел", middle)
    piece = body[heading_at:body.index("\n\n", heading_at) + 2]
    assert body.count(piece) == 1, "the known-answer row must be unique"

    outcome = compose_replacement(body, piece, "## Раздел (снят)\n\n")

    assert isinstance(outcome, Replaced)
    assert outcome.at == heading_at
    assert outcome.body[:heading_at] == body[:heading_at]
    assert outcome.body[heading_at + len("## Раздел (снят)\n\n"):] == body[heading_at + len(piece):]


def test_a_piece_standing_everywhere_is_counted_and_refused() -> None:
    body = _body()
    every = [m.start() for m in re.finditer("## Раздел", body)]

    outcome = compose_replacement(body, "## Раздел", "x")

    assert isinstance(outcome, Ambiguous)
    assert outcome.count == len(every)
    assert list(outcome.offsets) == every[:10]


def test_a_miss_near_the_end_finds_the_longest_prefix() -> None:
    body = _body()
    last = body.rindex("## Раздел")
    tail = body[last:last + 40]
    assert body.count(tail) == 1, "the known-answer row must be unique"

    outcome = compose_replacement(body, tail + "§ not in the body", "x")

    assert isinstance(outcome, NotFound)
    assert outcome.matched == len(tail)
    assert outcome.at == last
    assert outcome.sent_next.startswith("§")


def test_find_counts_every_match_and_names_the_first_thirty_at_their_offsets() -> None:
    body = _body()
    every = [m.start() for m in re.finditer("## Раздел", body)]

    found = find_in_body(body, "## Раздел", start=0)

    assert found.total == len(every)
    assert [m.offset for m in found.shown] == every[:FIND_LIMIT]
    assert found.next_offset == every[FIND_LIMIT]


def test_find_from_the_middle_continues_where_the_offset_says() -> None:
    body = _body()
    start = len(body) // 2
    expected = body.find("## Раздел", start)

    found = find_in_body(body, "## раздел", start=start)

    assert found.shown[0].offset == expected
    assert found.total == len(re.findall("## Раздел", body[start:]))
