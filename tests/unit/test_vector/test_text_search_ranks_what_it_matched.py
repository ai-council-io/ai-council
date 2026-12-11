"""The text index must ORDER what it matched, not hand back an arbitrary slice of it.

## The defect

`TextSearch` was a Qdrant `scroll` with a token filter. `scroll` walks the storage layout and has
no ordering, so a term matching thirty entries returned thirty in whatever order the segments
happened to hold — and the caller took the first `limit` of them.

Measured on the live stand the hour body identifiers first reached the searchable surface:

    reachable by an identifier from the body   0.000 (by construction) -> 0.900
    R@1                                        0.133
    median rank of the found                   8      among 20-50 equal matches

Session f2 predicted both branches before the run: R@1 moving more than reachability would have
meant indexing was the problem; the reverse means the terms are present and nothing ranks them.
The reverse happened, which is what this file answers.

## Why over-fetching is part of the fix and not an optimisation

Ranking the first `limit` rows of an unordered scan ranks an arbitrary sample. The window has to
be wider than the answer, or the sort merely reorders whatever the storage offered first.
"""

from __future__ import annotations

from ai_council_shared.identifier_tokens import BODY_TERM_COUNTS_FIELD, token_query_fields
from vector_service.repository import _text_rank


def _row(title: str = "", counts: str = "") -> dict[str, object]:
    return {"title": title, BODY_TERM_COUNTS_FIELD: counts}


class TestWhatOutranksWhat:
    def test_a_title_hit_beats_any_body_count(self) -> None:
        """A title says what an entry IS about; a body says what it touches."""
        routed = token_query_fields("avg_lcom")

        in_title = _text_rank(_row(title="avg_lcom is never zero"), routed)
        in_body_often = _text_rank(_row(counts="avg_lcom:97"), routed)

        assert in_title > in_body_often

    def test_more_uses_outrank_fewer(self) -> None:
        routed = token_query_fields("avg_lcom")

        assert _text_rank(_row(counts="avg_lcom:9"), routed) > _text_rank(
            _row(counts="avg_lcom:2"), routed,
        )

    def test_a_row_the_ranker_cannot_read_scores_zero(self) -> None:
        """Honest rather than penalised: the filter matched it on something not in the payload.

        Every non-knowledge collection sends no counts at all, so this is the ordinary case for
        them and must not reorder them into nonsense.
        """
        assert _text_rank(_row(), token_query_fields("avg_lcom")) == 0.0

    def test_a_multi_token_query_adds_its_tokens(self) -> None:
        """`user id` must prefer the row that answers BOTH words."""
        routed = token_query_fields("user id")

        both = _text_rank(_row(counts="user:3 id:3"), routed)
        one = _text_rank(_row(counts="user:3"), routed)

        assert both > one


class TestTheCountsAreReadTheWayTheyWereWritten:
    def test_a_compound_identifier_scores_under_its_tokens(self) -> None:
        """`avg_lcom:7` is written whole and queried as `avg` + `lcom`.

        The writer stores the identifier as it appears; `token_query_fields` splits the query.
        If this function compared them unsplit, every compound identifier — most of them —
        would score zero while matching, and the ranking would be silently absent exactly
        where the terms are richest.
        """
        assert _text_rank(_row(counts="avg_lcom:7"), token_query_fields("avg_lcom")) == 14.0

    def test_rubbish_in_the_field_does_not_crash_the_ranking(self) -> None:
        """A payload is data from another service, and one bad pair must not lose the query."""
        row = _row(counts="avg_lcom:7 broken nocolon: :5 x:notanumber")

        assert _text_rank(row, token_query_fields("avg_lcom")) == 14.0

    def test_the_highest_count_wins_a_repeated_token(self) -> None:
        """`user_id:2 user_name:9` both contribute `user`; the stronger evidence stands."""
        assert _text_rank(_row(counts="user_id:2 user_name:9"), token_query_fields("user")) == 9.0
