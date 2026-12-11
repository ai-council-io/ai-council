"""A listing that excludes retired entries says how many it excluded.

`list_knowledge` filters deleted entries out, so an agent searching for what WAS the answer
gets a result that is not empty and is silently short. The project's rule that *an empty result
is a fact* does not cover a partial one, and this is the partial case that matters most.

Measured 2026-08-22 across 223 transcripts: of 467 entries an agent had ever opened, **95
(20 %) are deleted today**, and of 318 reads of now-deleted entries **305 happened before the
deletion**. The half-remembered entry somebody is searching for is disproportionately in that
set — the removed entries are the used ones.

A COUNT, never the bodies. Showing retired content in every listing is the noise this base
already fights; one number is enough to act on, and `get_knowledge` renders each retired entry
with its marker and its successor.
"""
from __future__ import annotations

from typing import Any

from mcp_server.tools.knowledge_tool import _format_knowledge_list


def _rendered(**envelope: Any) -> str:
    data: dict[str, Any] = {
        "entries": [{"fqn": "p::knowledge/note/a", "type": "note", "title": "A"}],
        "total": 1, "offset": 0, "limit": 50, "by_type": {"note": 1},
    }
    return _format_knowledge_list({**data, **envelope})


def test_a_retired_match_is_counted_for_the_searcher() -> None:
    out = _rendered(deleted_matches=3)

    assert 'deleted_matches="3"' in out


def test_no_retired_match_adds_nothing() -> None:
    """The attribute is worth reading only while it means something. On the ordinary listing
    — the vast majority — it must not appear at all."""
    assert "deleted_matches" not in _rendered()
    assert "deleted_matches" not in _rendered(deleted_matches=0)


def test_the_bodies_are_not_shown() -> None:
    """The count is the whole point. A listing that started rendering retired entries would
    reintroduce the noise the delivery budget exists to remove."""
    out = _rendered(deleted_matches=5)

    assert out.count("<entry") == 1, "a retired entry was rendered as a result"


def test_an_empty_page_says_it_too_and_says_it_in_words() -> None:
    """The case the count exists for, and the one the first version missed.

    An empty page returns early, before the header that carried the attribute — so a search
    matching only retired entries printed "No matching entries". Beside an entry that matches
    exactly, that is not an incomplete answer, it is a false one, and it is the reading an
    agent acts on before writing a duplicate.

    Found by sessions 0d and f2 independently: 0d searched a distinctive token from the title
    of an entry they had just retired and was told nothing existed; f2 separated the two
    hypotheses with one pair of queries — `name_match="vector"` carried the attribute,
    `name_match="Short-FQN"` did not, with the same entry behind both.
    """
    out = _format_knowledge_list({
        "entries": [], "total": 0, "offset": 0, "limit": 50, "deleted_matches": 2,
    })

    assert 'deleted_matches="2"' in out
    assert "No matching entries." not in out, "the false half of the answer survived"
    assert "No LIVE entries match." in out
    assert "2 retired entries match this filter" in out


def test_an_empty_page_with_nothing_retired_reads_as_before() -> None:
    """A search that genuinely finds nothing must not grow a hedge."""
    out = _format_knowledge_list({"entries": [], "total": 0, "offset": 0, "limit": 50})

    assert "No matching entries." in out
    assert "deleted_matches" not in out


def test_one_retired_match_is_singular() -> None:
    """Small, and it is the sentence a reader is meant to trust."""
    out = _format_knowledge_list({
        "entries": [], "total": 0, "offset": 0, "limit": 50, "deleted_matches": 1,
    })

    assert "1 retired entry matches this filter" in out
