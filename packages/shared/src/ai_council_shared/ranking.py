"""Combining several ranked lists into one (AM-13.2, AF-100).

Reciprocal Rank Fusion. Two uses, one implementation:

* deciding by measurement whether the identifier-token path (AM-13.1.b) belongs BESIDE the
  lexical search or INSTEAD of it — unweighted, ids out (`rrf_fuse`);
* fusing the graph and vector halves of the evidence page — weighted, `(key, score)` pairs
  out (`fuse_ranked_sources`).

They lived as two functions in two packages until AF-100. That was not a harmless duplication:
they disagreed about tie-breaking, about whether a silent source is renormalised away, and
about whether the caller gets scores back — three ways for a change to one to leave the other
behind, in a component whose whole job is to produce a reproducible order.

## Why RRF rather than combining scores

The lists being merged do not share a scale, and some of them have no meaningful score at all:
the token path is a payload FILTER (every hit satisfies the query equally, so
`vector_service` deliberately reports no score), while the lexical path ranks by a tier
integer plus name length, and the graph half assigns a CONSTANT. Normalising those onto one
axis would require inventing a conversion between "rank 2, name 14 characters" and "matched as
a whole token", and any such conversion is a guess presented as arithmetic.

RRF avoids the question entirely: it reads only POSITIONS. That is also why it is the standard
answer for this shape of problem (Cormack et al., 2009) — it beat score-based fusion of the
same systems without needing per-system tuning.

**What it costs, said here rather than discovered later:** the output score is a position
weight, not a similarity, so nothing downstream can use it to decide whether a row is relevant
AT ALL. A relevance bar therefore belongs in front of this function, on each source's own
scale, never behind it (AF-143).

## Why k = 60

The constant from the original paper, and it is not a knob to fiddle with here. Its role is to
flatten the difference between the very top positions so one system's confident first place
cannot dominate the other system's first three. Lowering it makes the fusion behave like "trust
whoever is first"; raising it makes every list nearly equal regardless of order. 60 is the value
the literature reports as robust across collections, and this project has no measurement that
would justify a different one — inventing one would be tuning against a ten-question corpus.

## Why this SUMS, when the variant merge in AM-4.4.a insisted on max

Two different situations, and telling them apart is the design:

* AM-4.4.a merged probes derived from ONE question against ONE source. The same entity
  seen three times is one piece of evidence, so summing inflates it — hence max.
* Here, independent retrievers agree on an item. Agreement across retrievers is genuinely
  stronger evidence than one retriever's opinion, so contributions add.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import TypeVar

__all__ = [
    "DEFAULT_SOURCE_WEIGHTS",
    "RRF_K",
    "fuse_ranked_sources",
    "order_across_scales",
    "rrf_fuse",
    "rrf_scores",
]

_Row = TypeVar("_Row")

#: Cormack et al. (2009). See the module docstring for why this is not a tunable.
RRF_K = 60

#: Starting balance between the two retrievers of the evidence page. Equal, because there is no
#: measurement yet saying either is the better predictor of a useful answer — and inventing an
#: asymmetry without evidence would just be the old constant-score bias with extra steps.
DEFAULT_SOURCE_WEIGHTS: Mapping[str, float] = {"graph": 0.5, "vector": 0.5}


def rrf_scores(
    rankings: Iterable[Sequence[str]],
    k: int = RRF_K,
) -> dict[str, float]:
    """RRF score per item: the sum of ``1 / (k + rank)`` over the lists containing it.

    Ranks are 1-based, so the first position contributes ``1 / (k + 1)``.

    An item absent from a list contributes NOTHING from that list rather than a penalty: a
    system that has never heard of an item does not lower its SCORE.

    **But no-penalty is a statement about SCORES, not about recall@k.** Fusion still INSERTS
    the weaker system's hits, and those outrank part of the stronger list, so gold can be
    pushed past a fixed cutoff. Whether it actually is has to be measured.

    Measured on the reference corpus (AM-13.2.b): fusing the token column into an already
    saturated lexical one is essentially NEUTRAL — recall@1, recall@10 and MRR come out
    identical (0.317 / 1.000 / 0.900), with a small recall@5 dip (0.967 → 0.917). So fusion
    was rejected for buying nothing, not for doing harm.

    That correction is worth the words: the first two runs reported real damage, and both
    figures were artefacts of how the fixture was SEEDED (the wrong name field, then duplicate
    points per FQN). Seeding fidelity dominated the result twice over the algorithm.

    Duplicate ids within one list are scored at their FIRST position — a list that repeats an
    item is not thereby more confident about it.
    """
    if k < 0:
        raise ValueError(f"k must be non-negative, got {k}")

    scores: dict[str, float] = {}
    for ranking in rankings:
        seen: set[str] = set()
        for index, item in enumerate(ranking, start=1):
            if not item or item in seen:
                continue
            seen.add(item)
            scores[item] = scores.get(item, 0.0) + 1.0 / (k + index)
    return scores


def rrf_fuse(
    rankings: Iterable[Sequence[str]],
    k: int = RRF_K,
) -> list[str]:
    """One ranked list, best first.

    Ties break on the item's best position across the input lists, then on the id itself, so a
    run is reproducible. Without that, two items with identical scores would order by dict
    insertion, which changes with the order the retrievers happened to answer in.
    """
    materialised = [list(ranking) for ranking in rankings]
    scores = rrf_scores(materialised, k=k)

    best_position: dict[str, int] = {}
    for ranking in materialised:
        for index, item in enumerate(ranking, start=1):
            if item and index < best_position.get(item, 1 << 30):
                best_position[item] = index

    return sorted(
        scores,
        key=lambda item: (-scores[item], best_position.get(item, 1 << 30), item),
    )


def _effective_weights(
    contributing: Sequence[str],
    weights: Mapping[str, float] | None,
) -> dict[str, float]:
    """Weights for the sources that actually returned something, summing to 1.

    A source present in the configuration but silent on this query is excluded, and its
    share goes to the rest — that is the renormalisation. A source with no configured
    weight still participates on an equal footing rather than silently vanishing: dropping
    an unknown source would make adding a third retriever a no-op that looks like a wiring
    bug.
    """
    configured = dict(weights) if weights is not None else dict(DEFAULT_SOURCE_WEIGHTS)
    raw = {
        source: float(configured.get(source, 1.0))
        for source in contributing
    }
    positive = {source: w for source, w in raw.items() if w > 0}
    if not positive:
        # Every contributing source was weighted zero. Returning nothing would discard
        # real results because of a configuration mistake, so fall back to equal weight.
        positive = dict.fromkeys(raw, 1.0)

    total = sum(positive.values())
    return {source: w / total for source, w in positive.items()}


def fuse_ranked_sources(
    ranked: Mapping[str, Sequence[str]],
    weights: Mapping[str, float] | None = None,
) -> list[tuple[str, float]]:
    """Fuse per-source ranked key lists into one ranking, highest score first.

    ``ranked`` maps a source name to its keys IN ITS OWN ORDER of preference. Only the
    order is used; scores are deliberately not accepted, because accepting them invites
    the very cross-scale comparison this replaces.

    A key repeated within one source counts once — a source does not get to vote twice
    for the same item.

    ## The defect this exists to fix

    `ContextAssembler` ranked graph and vector chunks together by a raw `relevance` field.
    Graph chunks are assigned a CONSTANT — 0.85, or 0.9 for smell details — while vector
    chunks carry a raw cosine, which on this corpus runs about 0.71–0.75. So sorting by
    `relevance` never compared relevance: every graph chunk outranked every vector chunk on
    every query, by construction. Worse, `_trim_to_token_limit` cuts from the tail, so the
    vector side was always the first thing dropped when a query ran tight on tokens, and no
    query could change that.

    ## What renormalisation does, and what it does not

    When a configured source contributes nothing, its weight is redistributed over the sources
    that did. That makes the fused score comparable ACROSS QUERIES: without it, a score
    silently depends on whether some other source happened to be silent, so 0.06 and 0.12
    could describe equally good matches.

    It does not reorder a page that came from one source — every row scales by the same
    factor. The ordering fix comes from fusion replacing raw-score comparison; renormalisation
    only makes the resulting numbers mean the same thing from one query to the next.
    """
    contributing = [source for source, keys in ranked.items() if keys]
    if not contributing:
        return []

    effective = _effective_weights(contributing, weights)

    scores: dict[str, float] = {}
    for source in contributing:
        weight = effective.get(source)
        if not weight:
            continue
        seen: set[str] = set()
        rank = 0
        for key in ranked[source]:
            if key in seen:
                continue
            seen.add(key)
            rank += 1
            scores[key] = scores.get(key, 0.0) + weight / (RRF_K + rank)

    # Sorted by score, then by key, so an exact tie is resolved deterministically rather
    # than by dict iteration order — a fused ranking that shuffles between runs cannot be
    # measured, and AM-4.4's acceptance is a measurement.
    return sorted(scores.items(), key=lambda item: (-item[1], item[0]))


def order_across_scales(
    rows: Sequence[_Row],
    *,
    scale_of: Callable[[_Row], str],
    key_of: Callable[[_Row], str],
    score_of: Callable[[_Row], float],
) -> list[_Row]:
    """Order rows whose scores were measured on different scales — one scale per embedding model.

    **What it does not do.** It does not make two scales comparable: nothing here converts an e5
    cosine into a bge one, and the published score of a row stays its own model's cosine. Across
    scales only POSITIONS are compared, so each scale's first row reaches the top of the page
    whether or not it is any good — a relevance bar belongs in front of this function, on each
    scale (`relevance_floor_for_model`), never behind it. Nor does it merge rows: the caller merges
    probes first (`merge_by_max_score`), and rows sharing a key all come back, side by side.

    Within a scale the score IS comparable, and rows keep their score order. Across scales it is
    not: measured on this base (KC-2.26), the mean pairwise cosine of the knowledge entries is
    0.643 under bge-small-en-v1.5 and 0.822 under multilingual-e5-large, so sorting the union by
    score hands the whole page to whichever model reads higher. The scales are therefore fused by
    position with `rrf_fuse`; a key ranked on two scales adds up, as agreement does there.

    One scale — every collection on one model — comes back in exactly the stable score order, so
    nothing moves until a second model is registered. A row with an empty key gets one of its own
    rather than being dropped: `rrf_scores` skips empty items, and an anonymous row is still
    evidence.
    """
    by_scale: dict[str, list[tuple[str, _Row]]] = {}
    for index, row in enumerate(rows):
        scale = scale_of(row)
        by_scale.setdefault(scale, []).append((key_of(row) or f"#{scale}#{index}", row))
    ranked = [sorted(keyed, key=lambda item: -score_of(item[1])) for keyed in by_scale.values()]
    if len(ranked) <= 1:
        return [row for keyed in ranked for _key, row in keyed]
    rows_of: dict[str, list[tuple[int, _Row]]] = {}
    for keyed in ranked:
        for position, (key, row) in enumerate(keyed):
            rows_of.setdefault(key, []).append((position, row))
    order = rrf_fuse([[key for key, _row in keyed] for keyed in ranked])
    # Rows sharing a key sit at that key's place, the best-placed first.
    return [row for key in order for _position, row in sorted(rows_of[key], key=lambda item: item[0])]
