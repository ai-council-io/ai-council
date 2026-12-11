"""Reciprocal Rank Fusion (AM-13.2).

Built to answer one question with data: does the identifier-token path belong BESIDE the
lexical search or INSTEAD of it? The measured deficit decides the shape — and on the reference
corpus the lexical column is already recall@10 = 1.000 with recall@1 = 0.317, so what is
missing is ORDER, not reach. A separate mode replaces an ordering; only a fusion can improve
one.

An item absent from a list loses nothing by being absent — tested here directly. But note what
that does NOT mean, because assuming it cost this project a wrong prediction: no-penalty is
about SCORES. Fusion still inserts the weaker system's hits, and they push the stronger list's
gold past a fixed cutoff. Measured (AM-13.2.b): fusing the token column into the lexical one
came out neutral: recall@1, recall@10 and MRR identical, a small recall@5 dip. The safety
property is narrower than it sounds — it protects a score, not a position — but on this corpus
the practical effect was nil, and the two earlier runs that showed damage were measuring their
own seeding defects.

## The weighted half, and why it is in the same file (AF-100)

`fuse_ranked_sources` lived in `rag_service.rank_fusion` — a second implementation of
this same idea, differing in tie-breaking, in whether a silent source is renormalised
away, and in whether the caller gets scores back. Two implementations of one idea in two
packages is how a change to one leaves the other behind, in a component whose entire job
is to produce a reproducible order. Its tests moved here with it.
"""

from __future__ import annotations

import pytest
from ai_council_shared.ranking import (
    RRF_K,
    fuse_ranked_sources,
    order_across_scales,
    rrf_fuse,
    rrf_scores,
)


class TestTheScore:
    def test_the_first_position_is_worth_one_over_k_plus_one(self) -> None:
        assert rrf_scores([["a"]])["a"] == pytest.approx(1 / (RRF_K + 1))

    def test_appearing_in_both_lists_beats_appearing_in_one(self) -> None:
        scores = rrf_scores([["a", "b"], ["b", "a"]])
        assert scores["a"] == pytest.approx(scores["b"])

        scores = rrf_scores([["a", "b"], ["a", "c"]])
        # `b` and `c` each sit second in their own list, so they tie — position is what RRF
        # reads, and neither list says anything about the other's runner-up.
        assert scores["a"] > scores["b"]
        assert scores["b"] == pytest.approx(scores["c"])

    def test_an_absent_item_is_not_penalised(self) -> None:
        """A system that never heard of an item does not lower its score.

        Scoped deliberately to the SCORE: this does not imply recall@k is preserved, which is
        the inference AM-13.2.b measured and disproved.
        """
        alone = rrf_scores([["x"]])["x"]
        with_a_silent_second_system = rrf_scores([["x"], ["y", "z"]])["x"]
        assert with_a_silent_second_system == pytest.approx(alone)

    def test_a_repeated_item_is_scored_at_its_first_position(self) -> None:
        """A list that repeats an item is not thereby more confident about it."""
        assert rrf_scores([["a", "a", "a"]])["a"] == pytest.approx(1 / (RRF_K + 1))

    def test_empty_ids_are_ignored(self) -> None:
        assert rrf_scores([["", "a"]]) == {"a": pytest.approx(1 / (RRF_K + 2))}

    def test_a_negative_k_is_refused(self) -> None:
        """k = 0 is legitimate (pure reciprocal rank); negative is a mis-set knob and would
        produce negative or infinite contributions."""
        with pytest.raises(ValueError, match="non-negative"):
            rrf_scores([["a"]], k=-1)


class TestTheFusedOrder:
    def test_agreement_between_lists_wins(self) -> None:
        fused = rrf_fuse([
            ["shared", "only-first"],
            ["only-second", "shared"],
        ])
        assert fused[0] == "shared"

    def test_a_high_k_keeps_the_top_positions_from_dominating(self) -> None:
        """The whole point of k: one system's confident first place must not outweigh the
        other system's agreement across its first few."""
        first_only = rrf_fuse([["a", "b", "c"], ["b", "c", "d"]])
        assert first_only[0] == "b"

    def test_ties_break_on_best_position_then_id(self) -> None:
        """Two items with identical scores would otherwise order by dict insertion, i.e. by
        whichever retriever happened to answer first."""
        # Equal score AND equal best position: the id decides, so the run is reproducible
        # rather than ordered by whichever retriever answered first.
        assert rrf_fuse([["z"], ["a"]]) == ["a", "z"]
        assert rrf_fuse([["b", "a"], ["a", "b"]]) == ["a", "b"]

        # Position beats id when the scores tie: `b` is second in both lists, `a` only in one,
        # so `a` scores lower and cannot be rescued by sorting earlier alphabetically.
        assert rrf_fuse([["x", "b"], ["y", "b"]])[0] == "b"

    def test_every_input_item_survives(self) -> None:
        """Fusion re-orders; it must never drop a candidate one of the systems found."""
        fused = rrf_fuse([["a", "b"], ["c"], []])
        assert set(fused) == {"a", "b", "c"}

    def test_an_empty_input_fuses_to_nothing(self) -> None:
        assert rrf_fuse([]) == []
        assert rrf_fuse([[], []]) == []

    def test_one_list_passes_through_in_order(self) -> None:
        """With a single system, fusion must be the identity — otherwise adding a second
        retriever that returns nothing would change the answer."""
        assert rrf_fuse([["a", "b", "c"]]) == ["a", "b", "c"]

    def test_a_silent_second_system_changes_nothing(self) -> None:
        assert rrf_fuse([["a", "b", "c"], []]) == ["a", "b", "c"]


def _ids(rows: list[tuple[str, float]]) -> list[str]:
    return [key for key, _score in rows]


class TestTheConstantScoreBiasIsGone:
    def test_a_constant_score_source_no_longer_sweeps_the_page(self) -> None:
        """The exact shape of the old defect: graph 0.85 flat, vector 0.71–0.75."""
        fused = fuse_ranked_sources({
            "graph": ["g1", "g2", "g3"],
            "vector": ["v1", "v2", "v3"],
        })
        order = _ids(fused)
        assert order[0] in ("g1", "v1")
        assert order[1] in ("g1", "v1"), f"one source took both top slots: {order}"
        assert order.index("v1") < order.index("g3"), (
            f"the whole graph list still precedes the vector list: {order}"
        )

    def test_each_sources_internal_order_is_preserved(self) -> None:
        fused = _ids(fuse_ranked_sources({
            "graph": ["g1", "g2", "g3"],
            "vector": ["v1", "v2", "v3"],
        }))
        for src in ("g", "v"):
            got = [k for k in fused if k.startswith(src)]
            assert got == sorted(got), f"{src} was reshuffled: {got}"


class TestAgreementAdds:
    def test_an_item_found_by_both_sources_outranks_one_found_by_one(self) -> None:
        """Two independent retrievers agreeing is stronger than one asserting."""
        fused = _ids(fuse_ranked_sources({
            "graph": ["solo_g", "both"],
            "vector": ["solo_v", "both"],
        }))
        assert fused[0] == "both", f"agreement lost to a single-source hit: {fused}"

    def test_deep_agreement_outranks_a_single_first_place_and_that_is_the_premise(
        self,
    ) -> None:
        """Checked by arithmetic, and the literature default was kept over intuition.

        With k=60 and equal weights, a lone rank-1 scores 0.5/61 = 0.0082, while an item
        sitting at rank 22 in one source and 21 in the other scores
        0.5/82 + 0.5/81 = 0.0123 and wins.

        The first version of this test asserted the opposite, on the intuition that a
        first place should beat a weak agreement. That intuition contradicts what RRF is
        for: k=60 deliberately flattens the gap between adjacent ranks so that agreement
        between independent retrievers can outweigh one retriever's confidence. The
        validated default was kept and the test corrected, rather than tuning k until the
        guess came true.
        """
        fused = _ids(fuse_ranked_sources({
            "graph": ["top"] + [f"pad{i}" for i in range(20)] + ["late"],
            "vector": [f"other{i}" for i in range(20)] + ["late"],
        }))
        assert fused[0] == "late"

    def test_a_first_place_in_both_sources_beats_everything(self) -> None:
        fused = _ids(fuse_ranked_sources({
            "graph": ["both", "g2"],
            "vector": ["both", "v2"],
        }))
        assert fused[0] == "both"

    def test_a_lone_first_place_still_beats_a_lone_later_hit(self) -> None:
        """Within one source, rank order is respected — flattening is not erasure."""
        fused = _ids(fuse_ranked_sources({"graph": ["first", "second", "third"]}))
        assert fused == ["first", "second", "third"]


class TestWeights:
    def test_a_heavier_source_wins_a_rank_tie(self) -> None:
        fused = _ids(fuse_ranked_sources(
            {"graph": ["g1"], "vector": ["v1"]},
            weights={"graph": 0.8, "vector": 0.2},
        ))
        assert fused[0] == "g1"

    def test_reversing_the_weights_reverses_the_tie(self) -> None:
        fused = _ids(fuse_ranked_sources(
            {"graph": ["g1"], "vector": ["v1"]},
            weights={"graph": 0.2, "vector": 0.8},
        ))
        assert fused[0] == "v1"

    def test_a_source_with_no_configured_weight_still_contributes(self) -> None:
        """An unconfigured source must not silently vanish from the ranking."""
        fused = _ids(fuse_ranked_sources(
            {"graph": ["g1"], "surprise": ["s1"]},
            weights={"graph": 0.5},
        ))
        assert "s1" in fused


class TestRenormalisationOnAnEmptyStream:
    def test_the_top_score_does_not_depend_on_a_silent_source(self) -> None:
        """The point of renormalisation, stated as a number.

        A vector-only query must produce the same top score as it would if vector were
        the only configured source — otherwise the score reports "less relevant" purely
        because the graph side had nothing to say.
        """
        with_silent_peer = fuse_ranked_sources(
            {"graph": [], "vector": ["v1", "v2"]},
            weights={"graph": 0.5, "vector": 0.5},
        )
        alone = fuse_ranked_sources({"vector": ["v1", "v2"]}, weights={"vector": 1.0})
        assert with_silent_peer[0][1] == alone[0][1]

    def test_a_missing_source_key_counts_as_silent_too(self) -> None:
        absent = fuse_ranked_sources({"vector": ["v1"]}, weights={"graph": 0.5, "vector": 0.5})
        alone = fuse_ranked_sources({"vector": ["v1"]}, weights={"vector": 1.0})
        assert absent[0][1] == alone[0][1]

    def test_renormalisation_does_not_reorder_a_single_source_page(self) -> None:
        """Stated as a test because the honest claim is narrow: comparability, not order."""
        rows = fuse_ranked_sources(
            {"graph": [], "vector": ["v1", "v2", "v3"]},
            weights={"graph": 0.9, "vector": 0.1},
        )
        assert _ids(rows) == ["v1", "v2", "v3"]

    def test_weights_that_do_not_sum_to_one_are_normalised(self) -> None:
        """Callers should not have to hand-balance the configuration."""
        a = fuse_ranked_sources({"graph": ["g1"], "vector": ["v1"]}, weights={"graph": 2, "vector": 2})
        b = fuse_ranked_sources({"graph": ["g1"], "vector": ["v1"]}, weights={"graph": 0.5, "vector": 0.5})
        assert a[0][1] == b[0][1]


class TestEdges:
    def test_no_sources_yields_nothing(self) -> None:
        assert fuse_ranked_sources({}) == []

    def test_all_sources_empty_yields_nothing(self) -> None:
        assert fuse_ranked_sources({"graph": [], "vector": []}) == []

    def test_a_zero_weight_source_is_excluded_but_does_not_break_the_fusion(self) -> None:
        fused = _ids(fuse_ranked_sources(
            {"graph": ["g1"], "vector": ["v1"]},
            weights={"graph": 0.0, "vector": 1.0},
        ))
        assert fused == ["v1"]

    def test_all_weights_zero_falls_back_to_equal_weighting(self) -> None:
        """Rather than dividing by zero, or returning an empty page for a real result."""
        fused = _ids(fuse_ranked_sources(
            {"graph": ["g1"], "vector": ["v1"]},
            weights={"graph": 0.0, "vector": 0.0},
        ))
        assert set(fused) == {"g1", "v1"}

    def test_duplicates_within_one_source_are_counted_once(self) -> None:
        """A source that returns the same key twice must not double-vote."""
        fused = fuse_ranked_sources({"graph": ["g1", "g1", "g2"]})
        assert len(fused) == 2

    def test_the_k_constant_is_documented_and_positive(self) -> None:
        assert RRF_K > 0


# --- rows scored on several scales (KC-2.26) ------------------------------------------------------
#
# Each collection's cosine comes from the model that embedded it, and a cosine means nothing across
# models: measured on this base, the mean pairwise cosine of the knowledge entries is 0.643 under
# bge-small-en-v1.5 and 0.822 under multilingual-e5-large. Sorting the union by score would hand
# the page to whichever model reads higher. Within a scale the score is the order; across scales
# only positions are comparable.


def _row(key: str, scale: str, score: float) -> dict[str, object]:
    return {"key": key, "scale": scale, "score": score}


def _order(rows: list[dict[str, object]]) -> list[dict[str, object]]:
    return order_across_scales(
        rows,
        scale_of=lambda r: str(r["scale"]),
        key_of=lambda r: str(r["key"]),
        score_of=lambda r: float(r["score"]),  # type: ignore[arg-type]
    )


class TestOneScaleIsTheScoreOrder:
    """Every collection on one model is the product today, and nothing about it may move."""

    def test_one_scale_comes_back_in_score_order_row_for_row(self) -> None:
        rows = [_row("a", "bge", 0.61), _row("b", "bge", 0.74), _row("c", "bge", 0.70), _row("d", "bge", 0.74)]

        out = _order(rows)

        assert out == sorted(rows, key=lambda r: -float(r["score"])), "a stable score sort, ties as given"  # type: ignore[arg-type]
        assert all(any(o is r for r in rows) for o in out), "the caller's own row objects, not copies"


class TestSeveralScalesShareThePage:
    def test_the_scale_that_reads_higher_does_not_take_the_page(self) -> None:
        """The defect this exists for: every e5 cosine here is above every bge cosine, so a raw sort
        puts all four knowledge rows first and the code answer fifth."""
        rows = [
            *(_row(f"k{i}", "e5", 0.84 - i / 100) for i in range(4)),
            _row("code-answer", "bge", 0.71), _row("code-2", "bge", 0.66),
        ]
        assert [r["key"] for r in sorted(rows, key=lambda r: -float(r["score"]))][4] == "code-answer"  # type: ignore[arg-type]

        top_two = {r["key"] for r in _order(rows)[:2]}

        assert top_two == {"k0", "code-answer"}, "each scale's best reaches the top"

    def test_within_a_scale_the_score_still_decides(self) -> None:
        rows = [_row("low", "e5", 0.80), _row("code", "bge", 0.70), _row("high", "e5", 0.90)]

        keys = [r["key"] for r in _order(rows)]

        assert keys.index("high") < keys.index("low")


class TestNothingIsLost:
    def test_every_row_comes_back_once_including_rows_with_no_key(self) -> None:
        rows = [
            _row("a", "e5", 0.9), _row("", "e5", 0.8), _row("", "bge", 0.7),
            _row("b", "bge", 0.6), _row("", "bge", 0.5),
        ]

        out = _order(rows)

        assert len(out) == len(rows)
        assert {id(r) for r in out} == {id(r) for r in rows}, "a row without a key is still a row"

    def test_no_rows_is_no_rows(self) -> None:
        assert _order([]) == []

    def test_rows_sharing_a_key_come_back_together_at_its_place(self) -> None:
        """Merging is the caller's job; this function only orders, so two rows with one key — one
        per scale here — both come back, next to each other, and the key's agreement lifts them."""
        rows = [
            _row("solo-e5", "e5", 0.90), _row("shared", "e5", 0.80),
            _row("shared", "bge", 0.70), _row("solo-bge", "bge", 0.69),
        ]

        keys = [r["key"] for r in _order(rows)]

        assert keys[0] == keys[1] == "shared", "a key found on both scales beats one found on only one"
        assert len(keys) == 4
