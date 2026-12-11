"""Retrieval metrics: recall@k, precision@k, MRR (AM-8.1.a).

The parent block's acceptance is "a run prints numbers and needs no manual interpretation",
which only holds if the numbers cannot be quietly wrong. So every judgement call here is
made explicitly rather than falling out of the implementation:

## Empty gold raises instead of returning a number

A question with no correct answer is a broken corpus row, not a hard question. Returning
0.0 understates the system and 1.0 overstates it, and a reader would believe either. The
corpus loader refuses such a row, and these functions refuse it again — a pure function
callable from anywhere must not have a plausible wrong answer.

## Duplicates occupy their slots

`[A, A, B]` at k=2 showed the reader A and A. De-duplicating before truncating would credit
the retriever for B, which was never on the page. That is the most tempting silent fix in a
scorer, so instead duplicates are COUNTED (`QuestionScore.duplicates`) and a retriever
padding its page becomes visible rather than flattered.

## Ids match exactly

Substring or case-insensitive matching makes a benchmark unfalsifiable — every near-miss
becomes a hit and the metric stops being able to go down. Hand-written gold is verified once
against real ids instead (`corpus.verify_gold_exists`).

## No mean without n

`knowledge/note/1591c8d133cb478dbace1fe32264dd84` §8 is in the plan because the upstream project's honesty
about corpus size is the useful part of its benchmark. `Summary` therefore carries
`questions`, and an empty run reports `mrr=None` rather than 0.0 — "we measured nothing" and
"we scored nothing" are different findings.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

__all__ = [
    "QuestionScore",
    "Summary",
    "aggregate",
    "mrr",
    "precision_at_k",
    "recall_at_k",
    "score_question",
]


def _require(ranked: Sequence[str], gold: frozenset[str] | set[str], k: int | None) -> None:
    if not gold:
        raise ValueError(
            "gold is empty: a question with no correct answer cannot be scored — "
            "every metric on it would be invented",
        )
    if k is not None and k < 1:
        raise ValueError(f"k must be at least 1, got {k}")
    del ranked


def recall_at_k(ranked: Sequence[str], gold: frozenset[str] | set[str], k: int) -> float:
    """Share of gold ids present in the first ``k`` results.

    The window is applied to the list AS RETURNED, duplicates included: a hit the caller
    never saw is not a hit, and neither is one a duplicate pushed off the page.
    """
    _require(ranked, gold, k)
    window = set(ranked[:k])
    return len(window & set(gold)) / len(gold)


def precision_at_k(ranked: Sequence[str], gold: frozenset[str] | set[str], k: int) -> float:
    """Share of the first ``k`` RETURNED results that are gold.

    Divided by what came back rather than by ``k``: asking for 5 and getting 1 relevant
    result out of 1 is precision 1.0. Dividing by ``k`` would punish the retriever for the
    caller's choice of window.
    """
    _require(ranked, gold, k)
    window = ranked[:k]
    if not window:
        return 0.0
    return sum(1 for item in window if item in gold) / len(window)


def mrr(ranked: Sequence[str], gold: frozenset[str] | set[str]) -> float:
    """Reciprocal rank of the FIRST gold hit; 0.0 when none is present.

    Ranks are 1-based. Only the first hit counts — this is not a sum over hits, which is
    what recall is for.
    """
    _require(ranked, gold, None)
    for position, item in enumerate(ranked, start=1):
        if item in gold:
            return 1.0 / position
    return 0.0


@dataclass(frozen=True)
class QuestionScore:
    """One question's metrics, plus what is needed to interpret them."""

    question_id: str
    recall_at: dict[int, float]
    mrr: float
    returned: int
    duplicates: int = 0
    kind: str = "unspecified"


@dataclass(frozen=True)
class Summary:
    """The run's aggregate. ``questions`` is part of the result, not decoration."""

    questions: int
    recall_at: dict[int, float] = field(default_factory=dict)
    mrr: float | None = None
    duplicates: int = 0


def score_question(
    question_id: str,
    ranked: Sequence[str],
    gold: frozenset[str] | set[str],
    ks: Iterable[int],
    kind: str = "unspecified",
) -> QuestionScore:
    """Score one question at every requested ``k``."""
    ranked = list(ranked)
    return QuestionScore(
        question_id=question_id,
        recall_at={k: recall_at_k(ranked, gold, k) for k in ks},
        mrr=mrr(ranked, gold),
        returned=len(ranked),
        duplicates=len(ranked) - len(set(ranked)),
        kind=kind,
    )


def aggregate(scores: Sequence[QuestionScore]) -> Summary:
    """Mean each metric over questions.

    Refuses to average a ``k`` that only SOME questions reported: doing so would divide by
    the wrong n and make a partial run read as a better full one. That is the arithmetic
    slip most likely to survive review, because the number it produces is plausible.
    """
    if not scores:
        return Summary(questions=0)

    all_ks = {k for score in scores for k in score.recall_at}
    for k in sorted(all_ks):
        missing = [s.question_id for s in scores if k not in s.recall_at]
        if missing:
            raise ValueError(
                f"recall@{k} is missing for {len(missing)} question(s) "
                f"({', '.join(missing[:5])}) — averaging it would divide by the wrong n",
            )

    n = len(scores)
    return Summary(
        questions=n,
        recall_at={k: sum(s.recall_at[k] for s in scores) / n for k in sorted(all_ks)},
        mrr=sum(s.mrr for s in scores) / n,
        duplicates=sum(s.duplicates for s in scores),
    )
