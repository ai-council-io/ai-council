"""The window we TELL an author about must be the window the indexer actually leaves.

`body_budget_for` exists so a writer can say "search sees this much of your body" without
reimplementing the indexer's composition. The hazard is the usual one for a number computed
in two places: the indexer changes its parts, the advice keeps quoting the old width, and
nothing fails — the author is simply told a wrong number with total confidence.

So this gate derives the expectation from `knowledge_point_text` itself, the function that
produces the text that gets embedded. It never restates the cap, the separator, or the parts.
"""
from __future__ import annotations

import pytest
from ai_council_shared.embedding_text import body_budget_for, join_embedding_parts
from ai_council_shared.vector_collections import ARCHITECTURE_INSIGHTS
from rag_service.knowledge_index import knowledge_point_text


def _body_chars_that_survive(title: str, entry_type: str, body: str) -> int:
    """How many characters of ``body`` remain in the text the indexer stores."""
    type_part = f"type: {entry_type}" if entry_type else ""
    full = join_embedding_parts(title, type_part, body)
    body_starts_at = len(full) - len(body)
    capped = knowledge_point_text(title=title, entry_type=entry_type, content=body)
    return max(0, len(capped) - body_starts_at)


@pytest.mark.parametrize(
    ("title", "entry_type"),
    [
        ("Short", "note"),
        ("A title of quite ordinary length for this project", "decision"),
        (
            "Параметры выборки выведены из замера: потолок вошёл в идентичность вектора",
            "decision",
        ),
        ("", "note"),
        ("No type at all", ""),
        # Long enough to eat the whole cap on its own — the window must floor at zero
        # rather than go negative and be reported as a nonsense width.
        ("x" * 900, "decision"),
    ],
)
def test_the_reported_window_matches_what_the_indexer_keeps(title: str, entry_type: str) -> None:
    body = "b" * 4000
    type_part = f"type: {entry_type}" if entry_type else ""

    reported = body_budget_for(ARCHITECTURE_INSIGHTS, title, type_part)
    actual = _body_chars_that_survive(title, entry_type, body)

    assert reported == actual, (
        f"advice would tell the author {reported} characters of the body are indexed, "
        f"the indexer keeps {actual}"
    )


def test_a_body_shorter_than_the_window_is_kept_whole() -> None:
    """The control: the gate above would also pass if both sides were always zero."""
    body = "b" * 40
    assert _body_chars_that_survive("Small entry", "note", body) == len(body)
    assert body_budget_for(ARCHITECTURE_INSIGHTS, "Small entry", "type: note") > len(body)
