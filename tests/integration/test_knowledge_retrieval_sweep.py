"""The parameter sweep that decides the retrieval numbers (AF-196 / AF-197 / AF-201).

Three numbers govern semantic retrieval in this product, and until this file none of them could
be re-derived:

* the query-side instruction prefix — whether it exists at all (AF-196);
* the per-collection character cap, and the embedding-text format that cap forces (AF-197);
* the score floors `find_similar_implementations` applies to both its halves (AF-201).

## Why this is a test that SKIPS rather than a script

The project's rule is that a benchmark nobody runs rots, so benchmarks are tests
(`test_retrieval_benchmark.py`). But this one needs a real stand: the corpus is thousands of
real entries, and shrinking it to something CI can carry would change the thing being measured
— on a twenty-entry fixture every cap wins.

So it follows the precedent already set by `test_retrieval_vector_adapter.py`, which skips
with a message naming the script that fixes it rather than substituting a stub embedder. An
absent column that says why is strictly more honest than a present one that lies. What lives in
git is the QUESTION SET (`tests/reference/corpora/knowledge_retrieval_live.json`), so two
people with two stands still run the same twelve questions.

The previous measurement of these same parameters was made by a one-off script in a session
scratchpad. Its numbers are quoted in three places and can be re-derived by nobody. That is
the actual defect this file closes.

## How to run it

    bash scripts/fetch-embedding-model.sh          # once, out of the image, no network
    FASTEMBED_CACHE_PATH=~/.cache/ai-council-fastembed \\
    AI_COUNCIL_SWEEP_PROJECT_ID=<project uuid> \\
      uv run pytest tests/integration/test_knowledge_retrieval_sweep.py -q -s

Optional: `AI_COUNCIL_SWEEP_QDRANT` (default http://localhost:6333),
`AI_COUNCIL_SWEEP_NEO4J` (default http://localhost:7474), `AI_COUNCIL_SWEEP_NEO4J_AUTH`
(default neo4j:password), `AI_COUNCIL_BENCHMARK_DIR` (default .benchmarks/retrieval).

## What is held fixed, and why that is the whole design

The DOCUMENT vectors for `code_elements`, `architecture` and `quality` are the ones already
stored on the stand — the actual production vectors, not a re-embedding of them. Only the
thing under test moves. For the prefix arm nothing is re-embedded at all: the prefix is a
query-side change, so re-embedding documents would measure noise. For the cap/format arm only
the knowledge documents are rebuilt, because that is the only collection whose cap is being
considered.
"""

from __future__ import annotations

import json
import os
import pathlib
import re
import urllib.error
import urllib.request
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from ai_council_eval.corpus import load_corpus
from ai_council_eval.run_record import RunMeta, write_run
from ai_council_eval.scoring import QuestionScore, aggregate, score_question
from ai_council_plugins.runner import run_analysis
from ai_council_shared import embedding_model
from ai_council_shared.embedding_model import (
    BGE_SMALL_EN,
    MULTILINGUAL_E5_LARGE,
    MULTILINGUAL_E5_SMALL,
    PARAPHRASE_MULTILINGUAL_MINILM,
    EmbeddingModel,
    model_for,
)
from ai_council_shared.embedding_text import (
    _PART_SEP,  # noqa: PLC2701 — the separator the producer joins with, not a copy of it
    join_embedding_parts,
    max_chars_for,
)
from ai_council_shared.ranking import order_across_scales
from ai_council_shared.retrieval_floors import (
    duplicate_warning_floor_for_model,
    likely_duplicate_floor_for_model,
    relevance_floor_for_model,
)
from ai_council_shared.vector_collections import (
    ARCHITECTURE,
    CODE_ELEMENTS,
    KNOWLEDGE_COLLECTION,
    QUALITY,
    SEARCHABLE_COLLECTIONS,
)
from analysis_worker.storage import (
    _NODE_TEXT_FIELDS,  # noqa: PLC2701 — derived from the producer; see `_label_heads`
    LABEL_TO_COLLECTION,
    node_to_text,
)

from tests.integration.embedder_residency import (
    CANDIDATE_POOLING_NOTICE,
    resident_only_here,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.filterwarnings(CANDIDATE_POOLING_NOTICE),
]

_REPO = Path(__file__).resolve().parents[2]
CORPUS_PATH = _REPO / "reference" / "corpora" / "knowledge_retrieval_live.json"
if not CORPUS_PATH.exists():  # pragma: no cover - layout guard
    CORPUS_PATH = _REPO / "tests" / "reference" / "corpora" / "knowledge_retrieval_live.json"

CROSSLINGUAL_PATH = CORPUS_PATH.with_name("knowledge_retrieval_crosslingual.json")

QDRANT = os.getenv("AI_COUNCIL_SWEEP_QDRANT", "http://localhost:6333")
NEO4J = os.getenv("AI_COUNCIL_SWEEP_NEO4J", "http://localhost:7474")
NEO4J_AUTH = os.getenv("AI_COUNCIL_SWEEP_NEO4J_AUTH", "neo4j:password")
PROJECT_ID = os.getenv("AI_COUNCIL_SWEEP_PROJECT_ID", "")

#: Caps to sweep for the knowledge collection. 160 is the incumbent — it must be in the sweep,
#: or the table cannot say whether moving is an improvement or just a move.
CAP_CANDIDATES: tuple[int, ...] = tuple(
    int(c) for c in os.getenv("AI_COUNCIL_SWEEP_CAPS", "160,256,384,512").split(",") if c.strip()
)

#: A collection name used only by this sweep, so the cap under test goes through the same
#: registry and the same truncation the product uses instead of a private copy of them.
_SWEEP_COLLECTION = "__sweep__"

#: How deep each question is scored. Deep enough that the floor table shows a floor REMOVING
#: rows rather than showing the depth limit doing it.
DEPTH = 200

#: Stamped once per process so every arm of one run carries the same start time.
_STARTED_AT = datetime.now(tz=UTC).isoformat()


def _absent() -> Measured:
    """A variant that could not be measured at all.

    A row rather than a raised exception, because "this model is not on this host" is a fact
    about the host and losing the other three columns to it would be the instrument breaking on
    a missing input. It carries no scores, which is how the printer tells it apart from a
    variant that scored zero — and those two must never look the same.
    """
    return Measured(summary=aggregate([]), scores=(), best_ranks={}, kept={})


@contextmanager
def _cap_registered(collection: str, cap: int) -> Iterator[None]:
    """Register ``cap`` for ``collection`` for the duration of one arm."""
    from ai_council_shared import embedding_text

    embedding_text._MAX_CHARS_BY_COLLECTION[collection] = cap  # noqa: SLF001 — the knob under test
    try:
        yield
    finally:
        embedding_text._MAX_CHARS_BY_COLLECTION.pop(collection, None)  # noqa: SLF001


#: Score floors to sweep. 0.3 is what `find_similar_implementations` uses on both halves and
#: 0.62 is the measured `RELEVANCE_FLOOR`; the pair is the whole point of AF-201.
#:
#: **What this list does NOT do: span a model whose cosines live somewhere else.** These seven
#: values are a fact about `bge-small-en-v1.5`, whose live pairwise mean is 0.630 — the same
#: class of defect as the single `RELEVANCE_FLOOR` this sweep exists to measure, one floor up.
#: Measured 2026-08-27: on `multilingual-e5-large` (mean 0.818) EVERY value from 0.00 to 0.70
#: leaves all 200 rows and moves no metric by a digit, so the table reads "no floor does
#: anything" when what happened is that the sweep never reached the distribution. Override with
#: `AI_COUNCIL_SWEEP_FLOORS` when measuring a model on another scale; a candidate's own
#: percentiles come from `test_the_pairwise_distribution`.
FLOOR_CANDIDATES: tuple[float, ...] = tuple(
    float(f) for f in os.getenv(
        "AI_COUNCIL_SWEEP_FLOORS", "0.0,0.3,0.4,0.5,0.62,0.65,0.70",
    ).split(",") if f.strip()
)

#: Models to sweep for the language boundary (AF-260). The incumbent is FIRST and is not
#: optional: without it the table cannot say whether a candidate is an improvement or a move.
#:
#: `multilingual-e5-large` is the upper control rather than a serious candidate — at 1024 dims
#: adopting it means rebuilding every Qdrant collection as a container, not merely re-embedding
#: it, so it is here to price what the 384-dim candidates cost in quality.
#: `paraphrase-multilingual-MiniLM` is the control expected to LOSE: it is distilled for
#: cross-lingual sentence similarity rather than for query-to-passage retrieval, so if it wins
#: the crossing cells, those cells are measuring translation alignment and the corpus needs
#: work before a model is chosen from it.
MODEL_CANDIDATES: tuple[EmbeddingModel, ...] = (
    BGE_SMALL_EN,
    MULTILINGUAL_E5_SMALL,
    PARAPHRASE_MULTILINGUAL_MINILM,
    MULTILINGUAL_E5_LARGE,
)

#: Models whose re-embedding of the WHOLE pool is affordable enough to confirm on. Filled from
#: the screening arm rather than hard-coded — see `test_the_language_boundary`.
FULL_POOL_MODELS = os.getenv("AI_COUNCIL_SWEEP_FULL_POOL", "").split(",")

#: Narrows the candidate list for ONE run, so a host that cannot hold the biggest model beside
#: the rest can walk them in separate processes and read the columns side by side. Empty means
#: all of `MODEL_CANDIDATES`. A named model that is not a candidate FAILS rather than being
#: skipped: a typo that silently drops a column would print a table missing the incumbent.
SWEEP_MODELS = [n.strip() for n in os.getenv("AI_COUNCIL_SWEEP_MODELS", "").split(",") if n.strip()]


def _candidates() -> tuple[EmbeddingModel, ...]:
    if not SWEEP_MODELS:
        return MODEL_CANDIDATES
    known = {m.name: m for m in MODEL_CANDIDATES}
    unknown = [n for n in SWEEP_MODELS if n not in known]
    if unknown:
        msg = f"AI_COUNCIL_SWEEP_MODELS names no known candidate: {unknown}"
        raise AssertionError(msg)
    return tuple(known[n] for n in SWEEP_MODELS)


@contextmanager
def _model_registered(collection: str, model: EmbeddingModel) -> Iterator[None]:
    """Register ``model`` for ``collection`` for the duration of one arm.

    Same shape as `_cap_registered`, and for the same reason: the arm goes through the
    PRODUCTION registry and the production embedder, so what is measured is what would ship.
    A private embedder holding the candidate would measure a code path nobody runs — and this
    file already has the scar for that, where an unregistered collection silently took the
    default cap and made four arms print identical numbers.
    """
    # Restore what was there, not `pop`: since KC-2.26 the knowledge collection is registered, and a
    # pop on exit would erase the shipped model for everything after the arm.
    previous = embedding_model._MODEL_BY_COLLECTION.get(collection)  # noqa: SLF001
    embedding_model._MODEL_BY_COLLECTION[collection] = model  # noqa: SLF001 — the knob under test
    try:
        yield
    finally:
        if previous is None:
            embedding_model._MODEL_BY_COLLECTION.pop(collection, None)  # noqa: SLF001
        else:
            embedding_model._MODEL_BY_COLLECTION[collection] = previous  # noqa: SLF001


# --------------------------------------------------------------------------------------
# Reaching the stand
# --------------------------------------------------------------------------------------

def _post(url: str, payload: dict[str, Any], *, auth: str | None = None) -> dict[str, Any]:
    body = json.dumps(payload).encode()
    request = urllib.request.Request(  # noqa: S310 — a localhost stand named by env
        url, data=body, headers={"Content-Type": "application/json"},
    )
    if auth:
        import base64

        token = base64.b64encode(auth.encode()).decode()
        request.add_header("Authorization", f"Basic {token}")
    with urllib.request.urlopen(request, timeout=120) as response:  # noqa: S310
        return json.loads(response.read())


def _stand_is_reachable() -> str:
    """Empty string when the stand can be measured, else the reason it cannot."""
    if not PROJECT_ID:
        return "AI_COUNCIL_SWEEP_PROJECT_ID is unset — this sweep needs a real stand to measure"
    if not os.getenv("FASTEMBED_CACHE_PATH"):
        return (
            "FASTEMBED_CACHE_PATH is unset — run scripts/fetch-embedding-model.sh and point "
            "it at the cache, so the column is measured with the model the services use"
        )
    try:
        _post(f"{QDRANT}/collections/{KNOWLEDGE_COLLECTION}/points/count", {"exact": False})
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        return f"qdrant at {QDRANT} is unreachable: {exc}"
    return ""


@dataclass(frozen=True)
class Point:
    """One stored point: what it is, and the vector the stand actually holds for it."""

    fqn: str
    collection: str
    title: str
    vector: tuple[float, ...]
    #: The capped text this point was embedded FROM, straight out of the payload.
    #:
    #: Carried so that a candidate model can rebuild a non-knowledge collection without going
    #: back to the graph for it. That matters for the model arm and only there: a model change
    #: invalidates EVERY collection at once, so a pool mixing one model's knowledge vectors
    #: with another model's code vectors is not a ranking of anything. Empty for a point
    #: written before the payload carried `text`, and such a point is dropped from a rebuilt
    #: pool rather than embedded as "".
    text: str = ""


def _scroll(collection: str) -> Iterator[dict[str, Any]]:
    offset: Any = None
    while True:
        payload: dict[str, Any] = {
            "limit": 2000,
            "with_payload": True,
            "with_vector": True,
            "filter": {"must": [{"key": "project_id", "match": {"value": PROJECT_ID}}]},
        }
        if offset is not None:
            payload["offset"] = offset
        result = _post(f"{QDRANT}/collections/{collection}/points/scroll", payload)["result"]
        yield from result["points"]
        offset = result.get("next_page_offset")
        if offset is None:
            return


def _stored_points() -> list[Point]:
    """Every production point of this project, with the vector the stand holds."""
    points: list[Point] = []
    for collection in SEARCHABLE_COLLECTIONS:
        for raw in _scroll(collection):
            payload = raw.get("payload") or {}
            vector = raw.get("vector")
            if not isinstance(vector, list):
                continue
            points.append(Point(
                fqn=str(payload.get("fqn") or ""),
                collection=collection,
                title=str(payload.get("title") or payload.get("name") or ""),
                vector=tuple(float(v) for v in vector),
                text=str(payload.get("text") or ""),
            ))
    return points


def _knowledge_entries() -> list[dict[str, str]]:
    """title / type / content for every knowledge entry, straight from the graph.

    Qdrant only holds the CAPPED embedding text, so the bodies needed to evaluate a wider cap
    are not there — reading them from the graph is the only way to ask "what if the cap were
    bigger", rather than assuming.
    """
    # `deleted_at IS NULL`, and the predicate it REPLACED is the point (AF-274).
    #
    # This read used to filter on `coalesce(k.is_deleted, false) = false`. There is no
    # `is_deleted` property on a `:KnowledgeEntry` — a soft delete sets `deleted_at` — so
    # `coalesce` returned `false` for every row and the filter removed NOTHING. Measured on the
    # live stand: 1514 entries in the graph, 958 of them live, so every arm of this sweep was
    # scored over a corpus more than a third of which had already been deleted or merged away.
    #
    # It is not a cosmetic difference. The pairwise arm reported 437 pairs above the curator's
    # auto-merge bar; over LIVE entries the same measurement finds ZERO, because the band was
    # made almost entirely of curation-session logs and test artefacts that previous passes had
    # already removed. A number that describes the graveyard cannot be used to set a threshold
    # for the living.
    cypher = (
        "MATCH (k:KnowledgeEntry) "
        "WHERE k.project_id = $pid AND k.deleted_at IS NULL "
        "RETURN k.fqn AS fqn, k.title AS title, k.type AS type, "
        "substring(coalesce(k.content, ''), 0, 4000) AS content"
    )
    response = _post(
        f"{NEO4J}/db/neo4j/tx/commit",
        {"statements": [{"statement": cypher, "parameters": {"pid": PROJECT_ID}}]},
        auth=NEO4J_AUTH,
    )
    if response.get("errors"):
        pytest.skip(f"neo4j refused the corpus query: {response['errors']}")
    rows = response["results"][0]["data"]
    return [
        {
            "fqn": str(row["row"][0] or ""),
            "title": str(row["row"][1] or ""),
            "type": str(row["row"][2] or ""),
            "content": str(row["row"][3] or ""),
        }
        for row in rows
    ]


# --------------------------------------------------------------------------------------
# Scoring
# --------------------------------------------------------------------------------------

def _matrix(points: Sequence[Point]) -> Any:
    """L2-normalised document matrix, so a cosine is one dot product.

    numpy rather than a Python loop because the pool is ~35 000 points and the sweep scores it
    sixteen times; the loop version took minutes per arm, which is how a benchmark quietly
    turns into a benchmark nobody runs.
    """
    import numpy

    matrix = numpy.asarray([p.vector for p in points], dtype=numpy.float32)
    norms = numpy.linalg.norm(matrix, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return matrix / norms


def _ranked_titles(
    query_vector: Sequence[float], matrix: Any, titles: list[str], depth: int,
) -> list[tuple[str, float]]:
    import numpy

    query = numpy.asarray(query_vector, dtype=numpy.float32)
    norm = float(numpy.linalg.norm(query)) or 1.0
    sims = matrix @ (query / norm)
    take = min(depth, sims.shape[0])
    top = numpy.argpartition(-sims, take - 1)[:take]
    top = top[numpy.argsort(-sims[top])]
    return [(titles[i], float(sims[i])) for i in top]


#: A title with Cyrillic in it. This base is bilingual and the model is not (AF-240), so every
#: table here is reported split by this axis — an aggregate over both halves would average a
#: working retrieval with a structurally broken one and describe neither.
_CYRILLIC = re.compile(r"[А-Яа-яЁё]")


@dataclass(frozen=True)
class Measured:
    """One variant's numbers, kept together with the rank distribution behind them."""

    summary: Any
    #: Per-question scores, kept so `write_run` can put the rows on disk under the summary.
    #: A summary that cannot be recomputed from its rows is a claim, not a measurement —
    #: `ai_council_eval.run_record` exists because of a rollup that printed zeros over intact
    #: gradings.
    scores: tuple[Any, ...]
    #: Rank of the best-placed gold per question, or None when no gold was retrieved at all.
    best_ranks: dict[str, int | None]
    #: Rows left above the floor per question. A floor's JOB is to remove rows, and recall@k
    #: cannot see that: a floor that cuts only non-gold rows leaves recall identical while
    #: changing everything about what the reader is handed. Reporting recall alone is how a
    #: floor gets called "harmless" when it is doing nothing, and "safe" when it is doing
    #: everything.
    kept: dict[str, int]

    def median_rank(self, ids: Sequence[str] | None = None) -> float | None:
        wanted = list(ids) if ids is not None else list(self.best_ranks)
        found = sorted(r for qid, r in self.best_ranks.items() if qid in wanted and r is not None)
        if not found:
            return None
        middle = len(found) // 2
        return float(found[middle]) if len(found) % 2 else (found[middle - 1] + found[middle]) / 2

    def answered(self, ids: Sequence[str] | None = None) -> tuple[int, int]:
        """How many questions the median above was computed over, and how many were asked.

        This exists because the two numbers are not the same one, and reporting the median
        without it is the defect recorded in `knowledge/note/4fe349db`: `median_rank` drops a
        question whose gold fell outside the scored depth, so two arms scored at the same depth
        can have DIFFERENT denominators — and the arm that found MORE golds prints the WORSE
        median, because the ones it newly found sit at the bottom and drag it up. Measured on
        the AF-378 arm, that inverted the sign of an A/B: 8 -> 14 at depth 200 against
        1245 -> 270 at full depth.

        The cure is full depth (see the boundary arms), not a caveat. This method is the guard
        that says so where the number is READ if anybody ever truncates again.
        """
        wanted = list(ids) if ids is not None else list(self.best_ranks)
        return (
            sum(1 for qid, r in self.best_ranks.items() if qid in wanted and r is not None),
            sum(1 for qid in self.best_ranks if qid in wanted),
        )


def _measure(
    corpus: Any,
    query_vectors: dict[str, list[float]],
    points: Sequence[Point],
    floor: float = 0.0,
    depth: int = DEPTH,
) -> Measured:
    """Score every question, and keep where its best gold actually landed.

    `recall@k` alone cannot compare two variants on this corpus: the honest ranks are in the
    tens, so every k below them reads as 0.000 for both arms. The rank of the best gold stays
    informative exactly where recall saturates, which is most of this table.
    """
    matrix = _matrix(points)
    titles = [p.title or p.fqn for p in points]
    scores: list[QuestionScore] = []
    best_ranks: dict[str, int | None] = {}
    kept_rows: dict[str, int] = {}
    for question in corpus.questions:
        rows = _ranked_titles(query_vectors[question.id], matrix, titles, depth)
        kept = [(title, sim) for title, sim in rows if sim >= floor]
        ranked = [title for title, _sim in kept]
        positions = [i for i, title in enumerate(ranked, 1) if title in question.gold]
        best_ranks[question.id] = positions[0] if positions else None
        kept_rows[question.id] = len(kept)
        scores.append(score_question(
            question.id, ranked, question.gold, corpus.ks, question.kind,
        ))
    return Measured(
        summary=aggregate(scores),
        scores=tuple(scores),
        best_ranks=best_ranks,
        kept=kept_rows,
    )


def _by_gold_language(corpus: Any) -> dict[str, list[str]]:
    """Question ids split by whether their gold titles are Cyrillic."""
    split: dict[str, list[str]] = {"latin": [], "cyrillic": []}
    for question in corpus.questions:
        cyrillic = sum(1 for gold in question.gold if _CYRILLIC.search(gold))
        split["cyrillic" if cyrillic * 2 > len(question.gold) else "latin"].append(question.id)
    return split


def _table(rows: list[tuple[str, Measured]], corpus: Any) -> str:
    split = _by_gold_language(corpus)
    header = (
        f"{'variant':<48} {'R@10':>7} {'R@50':>7} {'MRR':>7} "
        f"{'med.rank':>9} {'lat':>6} {'cyr':>6} {'kept':>6}"
    )
    out = ["", header, "-" * len(header)]
    for label, measured in rows:
        recall = measured.summary.recall_at

        def rank(ids: Sequence[str] | None, m: Measured = measured) -> str:
            value = m.median_rank(ids)
            return "  none" if value is None else f"{value:>6.0f}"

        out.append(
            f"{label:<48} {recall.get(10, 0):>7.3f} {recall.get(50, 0):>7.3f} "
            f"{measured.summary.mrr:>7.3f} {rank(None):>9} "
            f"{rank(split['latin'])} {rank(split['cyrillic'])} "
            f"{sorted(measured.kept.values())[len(measured.kept) // 2]:>6}"
        )
    out.append(
        f"(med.rank = median rank of the best gold; lat/cyr = the same, split by gold language; "
        f"kept = median rows left above the floor, of {DEPTH} scored. "
        f"{len(split['latin'])} latin / {len(split['cyrillic'])} cyrillic questions.)"
    )
    return "\n".join(out)


# --------------------------------------------------------------------------------------
# The sweep
# --------------------------------------------------------------------------------------

@pytest.fixture(scope="module")
def stand() -> tuple[Any, list[Point], list[dict[str, str]], Any]:
    reason = _stand_is_reachable()
    if reason:
        pytest.skip(reason)
    from vector_service.embedder import Embedder

    corpus = load_corpus(CORPUS_PATH)
    points = _stored_points()
    assert points, "the stand holds no points for this project — nothing to measure"
    entries = _knowledge_entries()
    assert entries, "the stand holds no knowledge entries for this project"

    embedder = Embedder()
    missing = _gold_not_in(corpus, points)
    assert not missing, (
        "gold titles with no point in the stand's own vectors: " + "; ".join(sorted(missing))
        + ". A corpus scoring against nothing reads exactly like a retrieval regression, so "
        "this fails instead. (The arms that REBUILD their pool check against that pool "
        "instead — see `_gold_not_in`.)"
    )
    return corpus, points, entries, embedder


def _gold_not_in(corpus: Any, pool: Sequence[Point]) -> set[str]:
    """Gold titles that ``pool`` cannot return, taken from THE POOL THAT WILL BE SCORED.

    The argument is the pool rather than "the stand" on purpose, and the difference is not
    pedantic — this file holds two kinds of arm, and they retrieve from different populations:

        prefix / floor-on-stored arms   score the stand's OWN Qdrant vectors  -> `points`
        model / full-pool arms          score a pool REBUILT from the graph   -> `_rebuilt(...)`

    Checking the second kind against `points` was wrong in BOTH directions, measured on this
    stand 2026-08-27:

        3 of 31 crosslingual gold titles are live entries with no Qdrant point yet, so the
          check REFUSED a corpus every one of whose golds was in the pool about to be scored;
        799 titles carry a Qdrant point while no live entry bears them (AF-274 — a soft delete
          does not evict the vector), so a gold naming any of those would have PASSED and then
          been unretrievable in the rebuilt pool — which is exactly the "scores zero, reads
          like a retrieval regression" failure this check exists to prevent.

    Passing the pool makes the population impossible to get wrong: it is the same object the
    next line ranks against.
    """
    present = {p.title for p in pool if p.collection == KNOWLEDGE_COLLECTION}
    wanted = {gold for question in corpus.questions for gold in question.gold}
    return wanted - present


def test_the_query_instruction_prefix(
    stand: tuple[Any, list[Point], list[dict[str, str]], Any], capsys: Any,
) -> None:
    """AF-196: the same stored vectors, the same questions, one changed query text.

    Documents are untouched — that is what makes this arm interpretable at all. Anything else
    moving would leave "the prefix helped" and "the re-embedding helped" indistinguishable.
    """
    corpus, points, _entries, embedder = stand
    questions = {q.id: q.question for q in corpus.questions}

    bare = dict(zip(
        questions,
        embedder.embed_documents(list(questions.values()), KNOWLEDGE_COLLECTION),
        strict=True,
    ))
    prefixed = dict(zip(
        questions,
        embedder.embed_queries(list(questions.values()), KNOWLEDGE_COLLECTION),
        strict=True,
    ))

    without = _measure(corpus, bare, points)
    with_prefix = _measure(corpus, prefixed, points)

    with capsys.disabled():
        print(_table([
            ("no prefix (what the product used to do)", without),
            ("query instruction prefix", with_prefix),
        ], corpus))

    assert bare != prefixed, "the two arms produced identical vectors — the prefix is not applied"


def test_the_knowledge_cap_and_format(
    stand: tuple[Any, list[Point], list[dict[str, str]], Any], capsys: Any,
) -> None:
    """AF-197: cap × format, with the non-knowledge collections held at their stored vectors.

    The format question cannot be separated from the cap question and this is not laziness:
    `knowledge_embedding_text` dropped entry bodies BECAUSE at 160 characters a body buys ~60
    characters of a heading. Every cap therefore has its own best format, and measuring one
    while assuming the other is how the current pair was chosen.
    """
    corpus, points, entries, embedder = stand
    others = [p for p in points if p.collection != KNOWLEDGE_COLLECTION]
    questions = {q.id: q.question for q in corpus.questions}
    # Both query sides, because the two parameters INTERACT and measuring either alone answers
    # the wrong question. `bge`'s instruction is documented for short-query-to-long-PASSAGE
    # retrieval; while the cap is 160 the documents are titles, i.e. short — so the prefix is
    # being applied to a symmetric task. Raising the cap is what would make the task
    # asymmetric, and only the crossed table can say whether it actually does.
    query_sides = {
        "bare": dict(zip(
            questions,
            embedder.embed_documents(list(questions.values()), KNOWLEDGE_COLLECTION),
            strict=True,
        )),
        "pref": dict(zip(
            questions,
            embedder.embed_queries(list(questions.values()), KNOWLEDGE_COLLECTION),
            strict=True,
        )),
    }

    formats = {
        "title | type": lambda e: join_embedding_parts(
            e["title"], f"type: {e['type']}" if e["type"] else "",
        ),
        "title | type | body": lambda e: join_embedding_parts(
            e["title"], f"type: {e['type']}" if e["type"] else "", e["content"],
        ),
    }

    rows: list[tuple[str, Any]] = []
    for cap in CAP_CANDIDATES:
        for name, build in formats.items():
            texts = [build(entry) for entry in entries]
            # The cap under test is REGISTERED, and the production capping path applies it.
            #
            # The first version cut the texts here and handed them to a collection nobody
            # registers, reasoning that an unregistered name means "no cap". It does not: an
            # unregistered name takes the DEFAULT cap, which is the incumbent 160 — so every
            # arm was silently re-cut to 160 and all four caps printed byte-identical numbers.
            # The table caught it precisely because identical is not a plausible measurement.
            with _cap_registered(_SWEEP_COLLECTION, cap):
                vectors = embedder.embed_documents(texts, _SWEEP_COLLECTION)
            rebuilt = [
                Point(
                    fqn=entry["fqn"],
                    collection=KNOWLEDGE_COLLECTION,
                    title=entry["title"],
                    vector=tuple(vector),
                )
                for entry, vector in zip(entries, vectors, strict=True)
            ]
            pool = [*others, *rebuilt]
            for side, query_vectors in query_sides.items():
                rows.append((
                    f"cap {cap:>4}  {name:<20} q={side}",
                    _measure(corpus, query_vectors, pool),
                ))

    with capsys.disabled():
        print(_table(rows, corpus))


def test_the_score_floors(
    stand: tuple[Any, list[Point], list[dict[str, str]], Any], capsys: Any,
) -> None:
    """AF-201: what each candidate floor keeps and what it throws away.

    Reported as recall AT a floor rather than as a single recommended number: a floor is a
    trade, and a table is the only honest way to hand somebody a trade.
    """
    corpus, points, _entries, embedder = stand
    questions = {q.id: q.question for q in corpus.questions}
    query_vectors = dict(zip(
        questions,
        embedder.embed_queries(list(questions.values()), KNOWLEDGE_COLLECTION),
        strict=True,
    ))

    rows = [
        (f"floor {floor:.3f}", _measure(corpus, query_vectors, points, floor=floor))
        for floor in FLOOR_CANDIDATES
    ]
    with capsys.disabled():
        print(_table(rows, corpus))


# --------------------------------------------------------------------------------------
# The language boundary (AF-260) and the pairwise distribution (AF-262)
# --------------------------------------------------------------------------------------

def _by_cell(corpus: Any) -> dict[str, list[str]]:
    """Question ids grouped by the corpus's own `kind`.

    The crosslingual corpus puts the CELL there — `en->ru`, `ru->en`, `en->en`, `ru->ru` — so
    the grouping is read off the fixture instead of being re-derived here by looking for
    Cyrillic. `_by_gold_language` guesses gold language by majority vote and folds a genuinely
    mixed question into the latin column; a corpus that states its own axis cannot be guessed
    wrong.
    """
    cells: dict[str, list[str]] = {}
    for question in corpus.questions:
        cells.setdefault(question.kind, []).append(question.id)
    return cells


def _cell_table(rows: list[tuple[str, Measured]], corpus: Any) -> str:
    """Median rank of the best gold per cell, which is what the language boundary shows up in.

    Recall is reported too, but the ranks are the column to read: on a base of thousands the
    honest ranks are in the tens, so a variant that moves an answer from rank 976 to rank 12
    can leave every recall@k identical at 0.000 and still be the whole finding.
    """
    cells = _by_cell(corpus)
    order = [c for c in ("en->en", "ru->ru", "en->ru", "ru->en") if c in cells]
    order += [c for c in sorted(cells) if c not in order]
    header = f"{'variant':<46} {'R@10':>7} {'R@50':>7} {'MRR':>7} " + "".join(
        f"{cell:>9}" for cell in order
    )
    out = ["", header, "-" * len(header)]
    partial: list[str] = []
    for label, measured in rows:
        recall = measured.summary.recall_at
        cell_values = []
        for cell in order:
            value = measured.median_rank(cells[cell])
            found, asked = measured.answered(cells[cell])
            if value is None:
                cell_values.append("     none")
                partial.append(f"{label} / {cell}: 0 of {asked}")
                continue
            # A star means the median was computed over FEWER questions than the cell holds,
            # so this variant's number is not comparable with its neighbour's. It is a guard
            # rather than decoration: at full depth every gold is on the stand by construction
            # (`_gold_not_in` asserts it), so a star can only mean somebody scored
            # at a truncated depth again.
            mark = "" if found == asked else "*"
            cell_values.append(f"{value:>{9 - len(mark)}.0f}{mark}")
            if found != asked:
                partial.append(f"{label} / {cell}: {found} of {asked}")
        out.append(
            f"{label:<46} {recall.get(10, 0):>7.3f} {recall.get(50, 0):>7.3f} "
            f"{measured.summary.mrr:>7.3f}{''.join(cell_values)}",
        )
    counts = ", ".join(f"{cell}: {len(cells[cell])}" for cell in order)
    out.append(f"(cells are median rank of the best gold. Questions ASKED per cell — {counts}.)")
    if partial:
        out.append(
            "  NOT COMPARABLE — a starred median was computed over fewer questions than were "
            "asked, so the arm that found MORE golds prints the WORSE number:",
        )
        out.extend(f"    {line}" for line in partial)
    return "\n".join(out)


def _rebuilt(
    embedder: Any, entries: Sequence[dict[str, str]], collection: str,
) -> list[Point]:
    """Knowledge points re-embedded through the production path for whatever is registered."""
    texts = [
        join_embedding_parts(
            entry["title"],
            f"type: {entry['type']}" if entry["type"] else "",
            entry["content"],
        )
        for entry in entries
    ]
    vectors = embedder.embed_documents(texts, collection)
    return [
        Point(
            fqn=entry["fqn"],
            collection=KNOWLEDGE_COLLECTION,
            title=entry["title"],
            vector=tuple(vector),
            text=text,
        )
        for entry, text, vector in zip(entries, texts, vectors, strict=True)
    ]


def _rebuilt_others(embedder: Any, others: Sequence[Point], collection: str) -> list[Point]:
    """Non-knowledge points re-embedded from the text their payload carries.

    Dropping the ones with no stored text rather than embedding `""`: a zero vector is not a
    neutral member of a ranking, it is a row that can never be retrieved and silently shrinks
    the pool the gold has to beat. How many were dropped is printed, because a pool that
    quietly lost a tenth of its rows makes every rank in the table look better.
    """
    usable = [p for p in others if p.text]
    vectors = embedder.embed_documents([p.text for p in usable], collection)
    return [
        Point(fqn=p.fqn, collection=p.collection, title=p.title, vector=tuple(v), text=p.text)
        for p, v in zip(usable, vectors, strict=True)
    ]


def _asked(embedder: Any, corpus: Any, collection: str) -> dict[str, list[float]]:
    """Every question of ``corpus``, embedded as a QUERY for ``collection``'s model."""
    questions = {q.id: q.question for q in corpus.questions}
    return dict(zip(
        questions,
        embedder.embed_queries(list(questions.values()), collection),
        strict=True,
    ))


def _write(label: str, corpus: Any, measured: Measured, executor: str) -> None:
    """Put one arm's rows on disk, so the table in a document has a file behind it."""
    directory = pathlib.Path(os.getenv("AI_COUNCIL_BENCHMARK_DIR", ".benchmarks/retrieval"))
    directory.mkdir(parents=True, exist_ok=True)
    slug = re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_")
    write_run(
        directory / f"{corpus.name}__{slug}.ndjson",
        RunMeta(
            corpus=corpus.name,
            adapter="vector (knowledge sweep)",
            project=PROJECT_ID,
            executor=executor,
            started_at=_STARTED_AT,
        ),
        list(measured.scores),
    )


#: Where the auto-merge bar could plausibly sit, swept so it can be CHOSEN rather than kept.
_MERGE_CANDIDATES: tuple[float, ...] = (0.85, 0.90, 0.92, 0.95, 0.97, 0.98, 0.99, 0.995)


def _pair_distribution(matrix: Any) -> dict[str, float]:
    """Upper-triangle cosine distribution of a document matrix.

    Blockwise rather than one N×N array: ~1500 entries is 2.2M floats and fits, but the curator
    runs this same full matrix on whatever a project holds, so the shape measured here has to
    stay the shape it measures.

    Returns percentiles as well as counts, because a COUNT cannot answer the question the
    threshold asks. "437 pairs above 0.92" says nothing about whether 0.92 is the right place
    to cut; the percentile does, and it is the only form in which the number transfers when the
    distribution moves underneath it.
    """
    import numpy

    total = 0
    summed = 0.0
    counts = dict.fromkeys(_MERGE_CANDIDATES, 0)
    # A reservoir of the top tail, kept sorted: the percentiles that matter here are all above
    # p99, and holding 1.1M floats to compute them would be the one part of this sweep whose
    # memory grows with the square of the base.
    tail_keep = 200_000
    tail: Any = numpy.empty(0, dtype=numpy.float32)
    for start in range(0, matrix.shape[0], 512):
        block = matrix[start : start + 512] @ matrix.T
        for offset, row in enumerate(block):
            index = start + offset
            rest = row[index + 1 :]
            total += rest.shape[0]
            summed += float(rest.sum())
            for bar in _MERGE_CANDIDATES:
                counts[bar] += int((rest >= bar).sum())
            tail = numpy.concatenate([tail, rest])
            if tail.shape[0] > tail_keep * 2:
                tail = numpy.sort(tail)[-tail_keep:]
    tail = numpy.sort(tail)[-tail_keep:] if tail.shape[0] > tail_keep else numpy.sort(tail)

    out: dict[str, float] = {"pairs": float(total), "mean": summed / total if total else 0.0}
    for bar in _MERGE_CANDIDATES:
        out[f"n>={bar}"] = float(counts[bar])
    for quantile in (99.0, 99.9, 99.99):
        # Positions counted from the WHOLE population, located inside the kept tail.
        wanted = int(round(total * (1 - quantile / 100)))
        out[f"p{quantile}"] = (
            float(tail[-wanted]) if 0 < wanted <= tail.shape[0] else float(tail[-1])
        )
    out["max"] = float(tail[-1]) if tail.shape[0] else 0.0
    return out


def _print_pair_tables(rows: list[tuple[str, dict[str, float] | None]]) -> None:
    measured = [(name, d) for name, d in rows if d is not None]
    shape = f"{'model':<58} {'mean':>7} {'p99':>7} {'p99.9':>7} {'p99.99':>7} {'max':>7}"
    print(shape)
    print("-" * len(shape))
    for name, d in measured:
        print(
            f"{name:<58} {d['mean']:>7.3f} {d['p99.0']:>7.3f} {d['p99.9']:>7.3f} "
            f"{d['p99.99']:>7.3f} {d['max']:>7.3f}",
        )
    bars = f"\n{'model':<58}" + "".join(f"{bar:>9}" for bar in _MERGE_CANDIDATES)
    print(bars)
    print("-" * (58 + 9 * len(_MERGE_CANDIDATES)))
    for name, d in measured:
        print(
            f"{name:<58}" + "".join(
                f"{int(d[f'n>={bar}']):>9}" for bar in _MERGE_CANDIDATES
            ),
        )
    for name, d in rows:
        if d is None:
            print(f"  {name}")
    print(
        "(counts are pairs at or above each bar. The likely-duplicate bar decides which "
        "neighbours of a stored entry are judged as copies, so what matters is not the count but "
        "where the count stops being near-duplicates — which is why the percentiles are here: "
        "an absolute cosine does not transfer between models, a position in the distribution "
        "does. The body measure in mcp_server.knowledge_overlap is lexical and unaffected "
        "by the model; it judges whatever this column lets through.)",
    )


def test_the_language_boundary(
    stand: tuple[Any, list[Point], list[dict[str, str]], Any], capsys: Any,
) -> None:
    """AF-260: does retrieval cross the language boundary, and which model makes it.

    ## What is held fixed, and the one thing that cannot be

    Everything the other arms hold fixed moves here, because a model change is not a parameter
    change: a text embedded by another model is a vector in another space. So both sides move
    together — the knowledge documents are rebuilt with the candidate and the questions are
    embedded with the same candidate, through the production `Embedder` and the production
    registry, at the shipped cap.

    ## Why the pool is knowledge-only

    Because the alternative is worse, not because it is cheaper. Scoring against the stand's
    stored code/structure/quality vectors would compare a candidate model's knowledge vectors
    against the incumbent's code vectors — two different spaces in one ranking, which is not a
    measurement of anything. Re-embedding all ~35 000 points for all four candidates is the
    honest alternative and it is what `test_the_language_boundary_on_the_full_pool` does for
    the two models worth confirming.

    The audit's own number for this defect is a knowledge-only rank (976 of 1018), so this arm
    is directly comparable to the finding it exists to close.
    """
    sibling, points, entries, embedder = stand
    corpus = load_corpus(CROSSLINGUAL_PATH)
    knowledge_pool_size = sum(1 for p in points if p.collection == KNOWLEDGE_COLLECTION)

    rows: list[tuple[str, Measured]] = []
    sibling_rows: list[tuple[str, Measured]] = []
    floor_rows: list[tuple[str, list[tuple[float, Measured]]]] = []
    for model in _candidates():
        with resident_only_here(embedder, model):
            with _model_registered(_SWEEP_COLLECTION, model), _cap_registered(
                _SWEEP_COLLECTION, max_chars_for(KNOWLEDGE_COLLECTION),
            ):
                try:
                    pool = _rebuilt(embedder, entries, _SWEEP_COLLECTION)
                    asked = {
                        name: _asked(embedder, c, _SWEEP_COLLECTION)
                        for name, c in (("cross", corpus), ("sibling", sibling))
                    }
                except Exception as exc:  # noqa: BLE001 — an absent model is a column, not a crash
                    rows.append((f"{model.name} — UNAVAILABLE: {type(exc).__name__}", _absent()))
                    continue
            # Checked HERE, against the pool this arm ranks — not against the stand's stored points
            # in the fixture. `_gold_not_in` carries the measurement that says why those are two
            # different populations. Outside the `try` on purpose: inside it, the `except` above
            # would swallow this assertion and print the model as "UNAVAILABLE: AssertionError".
            for scored_name, scored in (("crosslingual", corpus), ("sibling", sibling)):
                absent = _gold_not_in(scored, pool)
                assert not absent, (
                    f"{scored_name} gold titles absent from the pool rebuilt for {model.name}: "
                    + "; ".join(sorted(absent))
                )
            # Full depth, NOT the DEPTH window. A median over "the questions this arm answered"
            # is not comparable between arms that answered different questions, and the arm that
            # found MORE golds prints the WORSE median because the newly-found ones sit at the
            # bottom. Measured on the AF-378 arm: 8 -> 14 at depth 200, 1245 -> 270 at full depth —
            # the truncation inverted the sign. Ranking to the bottom costs nothing; the whole
            # similarity matrix is already computed. See `Measured.answered`.
            measured = _measure(corpus, asked["cross"], pool, depth=len(pool))
            rows.append((model.name, measured))
            _write(f"model {model.name}", corpus, measured, executor=f"fastembed {model.name}")

            # The SAME documents, scored against the twelve questions the previous block wrote.
            # A model chosen on a corpus written by the person choosing it is a model chosen on
            # taste with extra steps, and this corpus was written before the language boundary was
            # the question — so it cannot have been shaped to answer it either way.
            # The relevance floor is a fact about ONE model (see `relevance_floor_for_model`), so a
            # candidate arrives with NO floor and its rows travel unfiltered until this table
            # gives it one. Measured on the knowledge pool because that is the collection the
            # floor would govern — carrying a number from the code side is the move AF-261
            # measured the cost of.
            floor_rows.append((model.name, [
                (floor, _measure(corpus, asked["cross"], pool, floor=floor))
                for floor in FLOOR_CANDIDATES
            ]))

            sibling_measured = _measure(sibling, asked["sibling"], pool, depth=len(pool))
            sibling_rows.append((model.name, sibling_measured))
            _write(
                f"model {model.name} sibling", sibling, sibling_measured,
                executor=f"fastembed {model.name}",
            )

    with capsys.disabled():
        print(f"\nknowledge-only pool: {knowledge_pool_size} points, "
              f"{len(entries)} entries rebuilt per arm")
        print(_cell_table([r for r in rows if r[1].scores], corpus))
        for label, measured in rows:
            if not measured.scores:
                print(f"  {label}")
        print(f"\nCONTROL — the same documents against {sibling.name} "
              f"({len(sibling.questions)} questions, all English, written for another question):")
        print(_table(sibling_rows, sibling))
        _print_floor_table(floor_rows)


def test_the_pairwise_distribution(
    stand: tuple[Any, list[Point], list[dict[str, str]], Any], capsys: Any,
) -> None:
    """AF-262: the full pairwise distribution each model produces over the live knowledge base.

    `store_knowledge` names an existing entry a likely duplicate at
    `retrieval_floors.LIKELY_DUPLICATE_FLOOR`, a cosine keyed by model, and a cosine keyed by model
    is a property of this distribution. Until KC-2.21 the nightly curator also merged clusters
    unattended above 0.92; that bar and the record of the band above it went with the curator,
    and so did this arm's check of the record. The distribution stays measured: it is how a
    likely-duplicate bar for a new model gets its number, and how the shipped one is re-read.
    """
    _corpus, _points, entries, embedder = stand

    rows: list[tuple[str, dict[str, float] | None]] = []
    for model in _candidates():
        with resident_only_here(embedder, model):
            with _model_registered(_SWEEP_COLLECTION, model), _cap_registered(
                _SWEEP_COLLECTION, max_chars_for(KNOWLEDGE_COLLECTION),
            ):
                try:
                    pool = _rebuilt(embedder, entries, _SWEEP_COLLECTION)
                except Exception as exc:  # noqa: BLE001 — an absent model is a row, not a crash
                    rows.append((f"{model.name} — UNAVAILABLE: {type(exc).__name__}", None))
                    continue

            measured = _pair_distribution(_matrix(pool))
            rows.append((model.name, measured))

    with capsys.disabled():
        pairs = len(entries) * (len(entries) - 1) // 2
        print(f"\npairwise over {len(entries)} knowledge entries, {pairs} pairs")
        _print_pair_tables(rows)
        for name, measured in rows:
            if measured is not None:
                print(f"  {name}: likely-duplicate bar {likely_duplicate_floor_for_model(name)}")


def _print_floor_table(rows: list[tuple[str, list[tuple[float, Measured]]]]) -> None:
    """What each candidate floor keeps and costs, per model.

    A floor is a TRADE and a table is the only honest way to hand somebody one, so this prints
    what each value removes beside what it costs — recall alone cannot see a floor doing its
    job, because a floor that cuts only non-gold rows leaves recall identical while changing
    everything the reader is handed.
    """
    header = f"{'model / floor':<58} {'kept':>7} {'R@10':>7} {'R@50':>7} {'MRR':>7}"
    print("\n" + header)
    print("-" * len(header))
    for name, measurements in rows:
        for floor, measured in measurements:
            kept = sorted(measured.kept.values())[len(measured.kept) // 2] if measured.kept else 0
            print(
                f"{name + '  @ ' + format(floor, '.2f'):<58} {kept:>7} "
                f"{measured.summary.recall_at.get(10, 0):>7.3f} "
                f"{measured.summary.recall_at.get(50, 0):>7.3f} "
                f"{measured.summary.mrr:>7.3f}",
            )
    print(
        f"(kept = median rows above the floor, of {DEPTH} scored. The floor a model needs is "
        f"the first value that removes anything without costing a gold answer; it is NOT "
        f"transferable between models — the incumbent's 0.62 sits on a distribution whose mean "
        f"is 0.630, and a model with a mean of 0.831 lets nearly everything past it.)",
    )


def test_the_language_boundary_on_the_full_pool(
    stand: tuple[Any, list[Point], list[dict[str, str]], Any], capsys: Any,
) -> None:
    """The screening arm's answer, re-checked against everything `ask_question` searches.

    The knowledge-only pool of `test_the_language_boundary` is the right instrument for
    comparing four models cheaply, and it is NOT the thing the product does: `ask_question`
    fans out over all four collections, so a knowledge entry has to beat code rows to be seen.
    A model that lifts the crossing cells among knowledge entries and then loses them to
    ~34 000 code rows would look like a win in the screening table and change nothing for a
    reader.

    So the pool here is rebuilt whole — every collection, one model at a time, from the text
    each point's payload carries. That costs one full re-embed of the project per model, which
    is why it runs for two of them rather than four: the incumbent, and whichever 384-dim
    candidate the screening arm chose. `AI_COUNCIL_SWEEP_FULL_POOL` names them explicitly when
    a different pair needs confirming.
    """
    _corpus, points, entries, embedder = stand
    corpus = load_corpus(CROSSLINGUAL_PATH)
    wanted = [name.strip() for name in FULL_POOL_MODELS if name.strip()] or [
        BGE_SMALL_EN.name, MULTILINGUAL_E5_SMALL.name,
    ]
    chosen = [m for m in MODEL_CANDIDATES if m.name in wanted]
    assert chosen, f"AI_COUNCIL_SWEEP_FULL_POOL named no known model: {wanted}"

    others = [p for p in points if p.collection != KNOWLEDGE_COLLECTION]
    without_text = sum(1 for p in others if not p.text)
    questions = {q.id: q.question for q in corpus.questions}

    rows: list[tuple[str, Measured]] = []
    floor_rows: list[tuple[str, list[tuple[float, Measured]]]] = []
    for model in chosen:
        with resident_only_here(embedder, model):
            with _model_registered(_SWEEP_COLLECTION, model), _cap_registered(
                _SWEEP_COLLECTION, max_chars_for(KNOWLEDGE_COLLECTION),
            ):
                try:
                    knowledge = _rebuilt(embedder, entries, _SWEEP_COLLECTION)
                    query_vectors = dict(zip(
                        questions,
                        embedder.embed_queries(list(questions.values()), _SWEEP_COLLECTION),
                        strict=True,
                    ))
                except Exception as exc:  # noqa: BLE001 — an absent model is a column, not a crash
                    rows.append((f"{model.name} — UNAVAILABLE: {type(exc).__name__}", _absent()))
                    continue
            # The other collections keep their OWN cap, which is the whole point of the cap being
            # per-collection: rebuilding code at the knowledge cap would measure a pipeline nobody
            # runs and would take six times as long doing it.
            with _model_registered(CODE_ELEMENTS, model):
                rebuilt_others = _rebuilt_others(embedder, others, CODE_ELEMENTS)
            pool = [*rebuilt_others, *knowledge]
            absent = _gold_not_in(corpus, pool)
            assert not absent, (
                f"crosslingual gold titles absent from the full pool rebuilt for {model.name}: "
                + "; ".join(sorted(absent))
            )
            # Full depth for the same reason as the screening arm, and it matters more here: the
            # pool is ~35 000 points, so a 200-row window drops most crossing questions and the
            # cell medians would be computed over whatever each model happened to fit inside it.
            measured = _measure(corpus, query_vectors, pool, depth=len(pool))
            rows.append((f"{model.name} (full pool)", measured))
            _write(
                f"model {model.name} full pool", corpus, measured,
                executor=f"fastembed {model.name}",
            )
            # The relevance floor is a FACT ABOUT THE MODEL, and it has to be re-derived here
            # rather than carried across. `RELEVANCE_FLOOR` = 0.62 was measured on the incumbent,
            # whose pairwise mean is 0.630; a model whose mean is 0.831 would let essentially
            # everything past 0.62, and the bar that exists to let `ask_question` say "nothing
            # matched" would stop being able to say it. Reported for the FULL pool because that is
            # what the floor is applied to in production.
            # These keep the DEPTH window on purpose, unlike the rank table above: a floor is
            # applied in production to what retrieval already returned, so "how many rows survive"
            # is a question about a window and scoring to the bottom of the pool would measure a
            # pipeline nobody runs.
            floor_rows.append((model.name, [
                (floor, _measure(corpus, query_vectors, pool, floor=floor))
                for floor in FLOOR_CANDIDATES
            ]))

    with capsys.disabled():
        print(
            f"\nfull pool: {len(others)} non-knowledge points "
            f"({without_text} dropped for carrying no stored text) + {len(entries)} knowledge",
        )
        print(_cell_table([r for r in rows if r[1].scores], corpus))
        for label, measured in rows:
            if not measured.scores:
                print(f"  {label}")
        _print_floor_table(floor_rows)


# --------------------------------------------------------------------------------------
# KC-2.26 — ONE collection moved: the page a mixed deployment builds
# --------------------------------------------------------------------------------------
#
# `test_the_language_boundary_on_the_full_pool` re-embeds EVERY collection with the candidate, so
# it prices moving the whole product. The proposal on the table moves `architecture_insights`
# alone (`knowledge/decision/9cbe52870c964b2f80bbe5e4f1539c56`), and then one page holds cosines of
# two models: e5-large knowledge reads ~0.82 on average where bge-small code reads ~0.63. What
# that costs depends entirely on how the page is ordered, so the ordering is the variable here and
# it is the PRODUCT's own function (`order_across_scales`, what `ask_question` and the gateway's
# semantic search call), not a copy of it.
#
# What it does NOT measure: the product retrieves ten rows per collection and probe and applies a
# per-model floor before ordering; this ranks the whole pool, unfloored, so it says where a gold
# row lands in the full order, not whether the product's fan-out fetched it. The page cut is the
# product's own (`MAX_SOURCES`), imported, so "on the page" moves with it.

MIXED_CANDIDATE = os.getenv("AI_COUNCIL_SWEEP_MIXED_CANDIDATE", MULTILINGUAL_E5_LARGE.name)


@dataclass(frozen=True)
class _Ranked:
    """One row of a mixed page: the key its corpus names gold by, its model, its own cosine."""

    key: str
    scale: str
    score: float


def _suffix(fqn: str) -> str:
    """The label corpus names gold by the FQN after `::` (`_ids_are_fqn_suffixes`)."""
    return fqn.split("::", 1)[-1]


def _mixed_measured(
    corpus: Any,
    knowledge: tuple[list[str], Any, dict[str, list[float]], str],
    others: tuple[list[str], Any, dict[str, list[float]], str],
    order: str,
) -> Measured:
    """Rank every question over knowledge + others and keep where its best gold landed.

    `order` is `"score"` (one sort over the union of raw cosines — what a page does today) or
    `"scales"` (`order_across_scales`). Each side is (keys, matrix, query vectors, model name).
    """
    import numpy

    k_keys, k_matrix, k_queries, k_scale = knowledge
    o_keys, o_matrix, o_queries, o_scale = others
    scores: list[QuestionScore] = []
    best_ranks: dict[str, int | None] = {}
    for question in corpus.questions:
        rows: list[_Ranked] = []
        for keys, matrix, queries, scale in (
            (k_keys, k_matrix, k_queries, k_scale), (o_keys, o_matrix, o_queries, o_scale),
        ):
            query = numpy.asarray(queries[question.id], dtype=numpy.float32)
            sims = matrix @ (query / (float(numpy.linalg.norm(query)) or 1.0))
            rows.extend(_Ranked(key, scale, float(sim)) for key, sim in zip(keys, sims, strict=True))
        if order == "score":
            ordered = sorted(rows, key=lambda r: -r.score)
        else:
            ordered = order_across_scales(
                rows, scale_of=lambda r: r.scale, key_of=lambda r: r.key, score_of=lambda r: r.score,
            )
        ranked = [r.key for r in ordered]
        positions = [i for i, key in enumerate(ranked, 1) if key in question.gold]
        best_ranks[question.id] = positions[0] if positions else None
        scores.append(score_question(question.id, ranked, question.gold, corpus.ks, question.kind))
    return Measured(summary=aggregate(scores), scores=tuple(scores), best_ranks=best_ranks, kept={})


def _on_page_table(rows: list[tuple[str, Measured]], groups: dict[str, list[str]], page: int) -> str:
    """How many questions of each group have their gold on the product's page — the rule's measure."""
    header = f"{'variant':<46}" + "".join(f"{g:>16}" for g in groups)
    out = ["", f"gold ON THE PAGE (rank <= {page}, rag_service.evidence_answer.MAX_SOURCES)", header,
           "-" * len(header)]
    for label, measured in rows:
        cells = []
        for ids in groups.values():
            on = sum(1 for qid in ids if (measured.best_ranks.get(qid) or 10**9) <= page)
            median = measured.median_rank(ids)
            cells.append(f"{on:>3}/{len(ids):<3} med {median if median is not None else '-':>5}")
        out.append(f"{label:<46}" + "".join(f"{c:>16}" for c in cells))
    return "\n".join(out)


def test_a_mixed_deployment_on_the_full_pool(
    stand: tuple[Any, list[Point], list[dict[str, str]], Any], capsys: Any,
) -> None:
    """Knowledge on the candidate, every other collection on the incumbent, three orderings.

    C — today: every collection on the incumbent, the union sorted by score.
    R — knowledge moved, the union still sorted by raw score: a move with nothing else changed.
    F — knowledge moved, the page ordered by `order_across_scales`, as the product now does.

    Knowledge is rebuilt from LIVE entries for both models — the stored points still carry
    deleted entries (AF-274) — so C and F differ in the model and the ordering only. The other
    collections keep the vectors the stand holds: that IS the mixed deployment, and no re-embed of
    ~36 000 code rows is needed to measure it. Two corpora, one per side of the page: the
    crosslingual one (gold in knowledge, four language cells) and AF-378's label corpus (gold in
    `architecture` / `quality`, the code side a moved knowledge collection could crowd out).
    """
    from rag_service.evidence_answer import MAX_SOURCES

    _corpus, points, entries, embedder = stand
    crosslingual = load_corpus(CROSSLINGUAL_PATH)
    labels = load_corpus(LABEL_CORPUS_PATH)
    incumbent = model_for(KNOWLEDGE_COLLECTION)
    candidate = next((m for m in MODEL_CANDIDATES if m.name == MIXED_CANDIDATE), None)
    assert candidate is not None, f"AI_COUNCIL_SWEEP_MIXED_CANDIDATE names no known model: {MIXED_CANDIDATE}"
    assert candidate.name != incumbent.name, "the candidate is the incumbent — nothing would be mixed"
    for collection in (CODE_ELEMENTS, ARCHITECTURE, QUALITY):
        assert model_for(collection) == incumbent, f"{collection} is not on the incumbent; the arm assumes it is"

    others = [p for p in points if p.collection != KNOWLEDGE_COLLECTION]
    o_keys = [_suffix(p.fqn) for p in others]
    missing = {g for q in labels.questions for g in q.gold} - set(o_keys)
    assert not missing, f"label gold with no point among the other collections: {sorted(missing)}"
    o_matrix = _matrix(others)
    with resident_only_here(embedder, incumbent):
        o_queries = {**_asked(embedder, crosslingual, CODE_ELEMENTS), **_asked(embedder, labels, CODE_ELEMENTS)}

    sides: dict[str, tuple[list[str], Any, dict[str, list[float]], str]] = {}
    for model in (incumbent, candidate):
        with resident_only_here(embedder, model), _model_registered(_SWEEP_COLLECTION, model), \
                _cap_registered(_SWEEP_COLLECTION, max_chars_for(KNOWLEDGE_COLLECTION)):
            pool = _rebuilt(embedder, entries, _SWEEP_COLLECTION)
            absent = _gold_not_in(crosslingual, pool)
            assert not absent, (
                f"crosslingual gold absent from the knowledge rebuilt for {model.name}: {sorted(absent)}"
            )
            queries = {
                **_asked(embedder, crosslingual, _SWEEP_COLLECTION),
                **_asked(embedder, labels, _SWEEP_COLLECTION),
            }
        sides[model.name] = ([p.title for p in pool], _matrix(pool), queries, model.name)
    o_side = (o_keys, o_matrix, o_queries, incumbent.name)

    arms = {
        "C  today (all on the incumbent)": (sides[incumbent.name], "score"),
        "R  knowledge moved, sorted by raw score": (sides[candidate.name], "score"),
        "F  knowledge moved, order_across_scales": (sides[candidate.name], "scales"),
    }
    cross_rows: list[tuple[str, Measured]] = []
    label_rows: list[tuple[str, Measured]] = []
    for label, (k_side, order) in arms.items():
        cross_rows.append((label, _mixed_measured(crosslingual, k_side, o_side, order)))
        label_rows.append((label, _mixed_measured(labels, k_side, o_side, order)))
        for corpus, measured in ((crosslingual, cross_rows[-1][1]), (labels, label_rows[-1][1])):
            _write(f"mixed {label} {corpus.name}", corpus, measured, executor=f"fastembed {candidate.name}")
    # CONTROL: with one model the product's ordering IS the score order — C ordered by
    # `order_across_scales` must land every gold exactly where the plain sort did.
    control = _mixed_measured(labels, sides[incumbent.name], o_side, "scales")
    assert control.best_ranks == label_rows[0][1].best_ranks, "one scale moved under order_across_scales"

    cells = _by_cell(crosslingual)
    groups = {
        "crossing": cells.get("en->ru", []) + cells.get("ru->en", []),
        "direct": cells.get("en->en", []) + cells.get("ru->ru", []),
    }
    with capsys.disabled():
        print(
            f"\nmixed deployment: {len(others)} other points on {incumbent.name} (stored) + "
            f"{len(entries)} live knowledge entries rebuilt on each model; candidate {candidate.name}",
        )
        print(_cell_table(cross_rows, crosslingual))
        print(_on_page_table(cross_rows, groups, MAX_SOURCES))
        print(_on_page_table(label_rows, {"code (labels)": [q.id for q in labels.questions]}, MAX_SOURCES))
        for label, measured in label_rows:
            print(f"  {label}: label ranks {dict(sorted(measured.best_ranks.items()))}")


# --------------------------------------------------------------------------------------
# KC-2.26, step 2 — the candidate's own bars, and what a mixed page costs a question about code
# --------------------------------------------------------------------------------------
#
# Every cosine bar over the knowledge collection is a fact about the model that built it. Three of
# them have no value for the candidate yet: the relevance floor (`_RELEVANCE_FLOOR_BY_MODEL`, read
# at import — registering the candidate without it raises `KeyError` in every service that imports
# `retrieval_floors`), the bands `rag_service.relevance.RELEVANCE_BANDS` prints, and
# `DUPLICATE_WARNING_FLOOR`, the "similar entries" bar of `store_knowledge`. Each is derived here by
# a rule written before the run (`knowledge/decision/` of KC-2.26 step 2), never translated.
#
# The code side: step 1's code corpus could not move (its answers sit at rank ~14 500 among 56 000
# code points even today). This uses the reference project instead, whose code questions DO reach
# the page, mixed with this stand's knowledge — irrelevant to a bookshop by construction, so every
# knowledge row on such a page is a row taken from code. The page is built the product's way: each
# row cut by its own model's floor first, then `order_across_scales`.
#
# What it does NOT measure: whether the product's fan-out fetches these rows (it takes ten per
# collection and probe), questions with derived probes, or knowledge that a code question should
# legitimately pull in — on a bookshop it never should, on this project it often would.

CODE_CORPUS_PATH = CORPUS_PATH.with_name("python_clean_arch_retrieval.json")
REFERENCE_PROJECT_DIR = CORPUS_PATH.parent.parent / "projects" / "python_clean_arch"
REFERENCE_PROJECT_ID = "bookshop"

#: Below the weakest answer, the margin the candidate's floor keeps. The incumbent's 0.62 sat 0.047
#: below the weakest real question's TOP row of twelve; this is measured against the weakest GOLD
#: row of seventy-two, which is the stricter reading: a floor exists to cut the tail, never an answer.
CANDIDATE_FLOOR_MARGIN = 0.03

#: The incumbent's bands, read as positions in its own distribution of answers.
_INCUMBENT_BANDS = {"strong": 0.75, "typical": 0.65}


def _gold_cosine(corpus: Any, keys: list[str], matrix: Any, queries: dict[str, list[float]]) -> dict[str, float]:
    """The best cosine of a gold row per question — the row a floor must never cut."""
    import numpy

    out: dict[str, float] = {}
    for question in corpus.questions:
        query = numpy.asarray(queries[question.id], dtype=numpy.float32)
        sims = matrix @ (query / (float(numpy.linalg.norm(query)) or 1.0))
        golden = [float(sims[i]) for i, key in enumerate(keys) if key in question.gold]
        assert golden, (
            f"{question.id}: no gold row in the pool, looked for {sorted(question.gold)}"
        )
        out[question.id] = max(golden)
    return out


def _pairs_at_or_above(matrix: Any) -> Any:
    """Every pairwise cosine of the pool, upper triangle, sorted high to low."""
    import numpy

    sims = matrix @ matrix.T
    upper = sims[numpy.triu_indices(sims.shape[0], k=1)]
    return numpy.sort(upper)[::-1]


def _reference_code_pool(embedder: Any) -> tuple[list[str], list[str], Any]:
    """(fqns, collections, matrix) of the reference project's vectorised nodes, on their own model."""
    results = run_analysis(REFERENCE_PROJECT_DIR, REFERENCE_PROJECT_ID, ["python"])
    by_collection: dict[str, list[tuple[str, str]]] = {}
    for layer_result in results.values():
        for node in (layer_result.nodes if layer_result and layer_result.nodes else []):
            collection = LABEL_TO_COLLECTION.get(node.label)
            if collection:
                by_collection.setdefault(collection, []).append((node.fqn, node_to_text(node)))
    fqns: list[str] = []
    collections: list[str] = []
    points: list[Point] = []
    for collection, items in by_collection.items():
        vectors = embedder.embed_documents([text for _fqn, text in items], collection)
        for (fqn, text), vector in zip(items, vectors, strict=True):
            fqns.append(fqn)
            collections.append(collection)
            points.append(Point(fqn=fqn, collection=collection, title="", vector=tuple(vector), text=text))
    return fqns, collections, _matrix(points)


def _code_page(
    corpus: Any,
    code: tuple[list[str], list[str], Any, dict[str, list[float]]],
    knowledge: tuple[list[str], Any, dict[str, list[float]], str, float | None],
    page: int,
) -> tuple[Measured, list[int]]:
    """The product's page for each code question: each row cut by its model's floor, then ordered.

    Returns where the best gold landed and how many knowledge rows sit on each page.
    """
    import numpy

    c_keys, c_collections, c_matrix, c_queries = code
    k_keys, k_matrix, k_queries, k_scale, k_floor = knowledge
    scores: list[QuestionScore] = []
    best_ranks: dict[str, int | None] = {}
    on_page_knowledge: list[int] = []
    for question in corpus.questions:
        rows: list[_Ranked] = []
        query = numpy.asarray(c_queries[question.id], dtype=numpy.float32)
        sims = c_matrix @ (query / (float(numpy.linalg.norm(query)) or 1.0))
        for key, collection, sim in zip(c_keys, c_collections, sims, strict=True):
            floor = relevance_floor_for_model(model_for(collection).name)
            if floor is None or float(sim) >= floor:
                rows.append(_Ranked(key, model_for(collection).name, float(sim)))
        query = numpy.asarray(k_queries[question.id], dtype=numpy.float32)
        sims = k_matrix @ (query / (float(numpy.linalg.norm(query)) or 1.0))
        rows.extend(
            _Ranked(f"knowledge::{key}", k_scale, float(sim))
            for key, sim in zip(k_keys, sims, strict=True)
            if k_floor is None or float(sim) >= k_floor
        )
        ordered = order_across_scales(
            rows, scale_of=lambda r: r.scale, key_of=lambda r: r.key, score_of=lambda r: r.score,
        )
        ranked = [r.key for r in ordered]
        positions = [i for i, key in enumerate(ranked, 1) if key in question.gold]
        best_ranks[question.id] = positions[0] if positions else None
        on_page_knowledge.append(sum(1 for key in ranked[:page] if key.startswith("knowledge::")))
        scores.append(score_question(question.id, ranked, question.gold, corpus.ks, question.kind))
    return (
        Measured(summary=aggregate(scores), scores=tuple(scores), best_ranks=best_ranks, kept={}),
        on_page_knowledge,
    )


def test_the_candidate_bars_and_the_code_page(
    stand: tuple[Any, list[Point], list[dict[str, str]], Any], capsys: Any,
) -> None:
    """The candidate's relevance floor, bands and "similar" bar, and the code page at that floor.

    Rules (written before the run):
    * floor — the largest value on a 0.01 grid at least `CANDIDATE_FLOOR_MARGIN` below the weakest
      gold cosine of the live and crosslingual corpora (72 questions);
    * bands — the candidate's cosine at the same quantile of its gold cosines as each incumbent band
      holds among the incumbent's gold cosines on the same questions;
    * "similar" — the candidate's cosine with as many live-entry pairs at or above it as the
      incumbent has at or above `DUPLICATE_WARNING_FLOOR`;
    * code page — C (all on the incumbent, its floor on every row) against F (knowledge on the
      candidate at its derived floor), and F without a floor as the control that shows the cut.
    """
    import numpy
    from rag_service.evidence_answer import MAX_SOURCES

    live, _points, entries, embedder = stand
    crosslingual = load_corpus(CROSSLINGUAL_PATH)
    code_corpus = load_corpus(CODE_CORPUS_PATH)
    incumbent = model_for(KNOWLEDGE_COLLECTION)
    candidate = next((m for m in MODEL_CANDIDATES if m.name == MIXED_CANDIDATE), None)
    assert candidate is not None and candidate.name != incumbent.name

    with resident_only_here(embedder, incumbent):
        c_keys, c_collections, c_matrix = _reference_code_pool(embedder)
        c_queries = _asked(embedder, code_corpus, CODE_ELEMENTS)
    wanted = {g for q in code_corpus.questions for g in q.gold}
    reachable = wanted & set(c_keys)
    assert reachable, (
        "no code gold among the reference project's vectorised nodes, looked for "
        + "; ".join(sorted(wanted))
    )

    sides: dict[str, tuple[list[str], Any, dict[str, list[float]], dict[str, list[float]]]] = {}
    for model in (incumbent, candidate):
        with resident_only_here(embedder, model), _model_registered(_SWEEP_COLLECTION, model), \
                _cap_registered(_SWEEP_COLLECTION, max_chars_for(KNOWLEDGE_COLLECTION)):
            pool = _rebuilt(embedder, entries, _SWEEP_COLLECTION)
            for corpus in (live, crosslingual):
                absent = _gold_not_in(corpus, pool)
                assert not absent, f"{corpus.name}: gold absent for {model.name}: {sorted(absent)}"
            queries = {
                **_asked(embedder, live, _SWEEP_COLLECTION),
                **_asked(embedder, crosslingual, _SWEEP_COLLECTION),
            }
            code_queries = _asked(embedder, code_corpus, _SWEEP_COLLECTION)
        sides[model.name] = ([p.title for p in pool], _matrix(pool), queries, code_queries)

    gold: dict[str, dict[str, float]] = {}
    for name, (keys, matrix, queries, _cq) in sides.items():
        gold[name] = {
            **_gold_cosine(live, keys, matrix, queries),
            **_gold_cosine(crosslingual, keys, matrix, queries),
        }

    def derived_floor(name: str) -> float:
        return float(numpy.floor((min(gold[name].values()) - CANDIDATE_FLOOR_MARGIN) * 100) / 100)

    floor = derived_floor(candidate.name)
    inc_gold = numpy.asarray(sorted(gold[incumbent.name].values()))
    cand_gold = numpy.asarray(sorted(gold[candidate.name].values()))
    bands = {
        band: float(numpy.round(numpy.quantile(cand_gold, float(numpy.mean(inc_gold < value))), 2))
        for band, value in _INCUMBENT_BANDS.items()
    }
    inc_pairs = _pairs_at_or_above(sides[incumbent.name][1])
    cand_pairs = _pairs_at_or_above(sides[candidate.name][1])
    incumbent_similar_bar = duplicate_warning_floor_for_model(incumbent.name)
    similar_count = int(numpy.sum(inc_pairs >= incumbent_similar_bar))
    similar = float(numpy.floor(cand_pairs[max(similar_count - 1, 0)] * 100) / 100)

    # The floor sweep: what each value cuts on real questions, and how many answers it would lose.
    grid = [round(floor + step / 100, 2) for step in range(-4, 9)]
    sweep: list[tuple[float, float, int]] = []
    keys, matrix, queries, _cq = sides[candidate.name]
    for value in grid:
        kept = []
        for vector in queries.values():
            query = numpy.asarray(vector, dtype=numpy.float32)
            sims = matrix @ (query / (float(numpy.linalg.norm(query)) or 1.0))
            kept.append(int(numpy.sum(sims >= value)))
        lost = sum(1 for cosine in gold[candidate.name].values() if cosine < value)
        sweep.append((value, float(numpy.median(kept)), lost))

    code = (c_keys, c_collections, c_matrix, c_queries)
    inc_keys, inc_matrix, _q, inc_cq = sides[incumbent.name]
    cand_keys, cand_matrix, _q2, cand_cq = sides[candidate.name]
    arms = {
        "C  today (knowledge on the incumbent, its floor)": (
            inc_keys, inc_matrix, inc_cq, incumbent.name, relevance_floor_for_model(incumbent.name)),
        f"F  knowledge on the candidate, floor {floor:.2f}": (
            cand_keys, cand_matrix, cand_cq, candidate.name, floor),
        "F0 knowledge on the candidate, no floor (control)": (
            cand_keys, cand_matrix, cand_cq, candidate.name, None),
    }
    answerable = [q.id for q in code_corpus.questions if set(q.gold) & reachable]
    page_rows: list[tuple[str, Measured, list[int]]] = []
    for label, side in arms.items():
        measured, knowledge_on_page = _code_page(code_corpus, code, side, MAX_SOURCES)
        page_rows.append((label, measured, knowledge_on_page))
        _write(f"code page {label} {code_corpus.name}", code_corpus, measured, executor=f"fastembed {candidate.name}")

    with capsys.disabled():
        print(f"\n--- KC-2.26 step 2: bars for {candidate.name} over {len(entries)} live entries ---")
        print(f"weakest gold cosine of {len(gold[candidate.name])} questions: "
              f"{candidate.name} {min(gold[candidate.name].values()):.3f}, "
              f"{incumbent.name} {min(gold[incumbent.name].values()):.3f}")
        print(f"floor by the rule: {candidate.name} {floor:.2f}; the same rule on {incumbent.name} gives "
              f"{derived_floor(incumbent.name):.2f} (shipped {relevance_floor_for_model(incumbent.name)})")
        print(f"{'floor':>6} {'rows kept (median)':>19} {'gold lost':>10}")
        for value, kept, lost in sweep:
            print(f"{value:>6.2f} {kept:>19.1f} {lost:>10}{'  <- derived' if value == floor else ''}")
        print(f"bands: {bands} (incumbent {_INCUMBENT_BANDS}, at quantiles "
              f"{ {b: round(float(numpy.mean(inc_gold < v)), 3) for b, v in _INCUMBENT_BANDS.items()} })")
        print(f"similar bar: {similar:.2f} — {similar_count} live pairs at or above "
              f"{incumbent_similar_bar} on {incumbent.name}, "
              f"{int(numpy.sum(cand_pairs >= similar))} at or above {similar:.2f} on {candidate.name}")
        print(f"\ncode page: {len(c_keys)} reference points, {len(answerable)} of "
              f"{len(code_corpus.questions)} questions answerable; page = {MAX_SOURCES}")
        for label, measured, knowledge_on_page in page_rows:
            on = sum(1 for qid in answerable if (measured.best_ranks.get(qid) or 10**9) <= MAX_SOURCES)
            recall = measured.summary.recall_at
            print(f"  {label:<52} on page {on}/{len(answerable)}  R@10 {recall.get(10, 0):.3f}  "
                  f"knowledge rows on the page median {numpy.median(knowledge_on_page):.0f} "
                  f"max {max(knowledge_on_page)}  ranks {dict(sorted(measured.best_ranks.items()))}")

    # Controls stated before the run: a sweep whose ends agree is not measuring the distribution,
    # and a grid on which every value loses an answer cannot have produced the derived floor.
    assert sweep[0][1] >= sweep[-1][1], "a higher floor kept more rows"
    assert any(lost == 0 for _v, _k, lost in sweep), "every floor of the grid loses an answer"
# --------------------------------------------------------------------------------------
# AF-378 — does the FIELD LABEL behave as content?
# --------------------------------------------------------------------------------------
#
# `node_to_text` prints `f"{key}: {rendered}"`, so `name`, `description`, `smell_type`,
# `sub_attribute` and the trailing `{Label}` are ordinary tokens of the text a cosine is taken
# over. AF-378 measured that a query CONTAINING a field name pulls nodes with no substantive
# overlap; what nobody measured is the other half — what carrying those labels costs an ordinary
# question that never mentions them.
#
# Three things about the shape of this arm, each of which was a decision:
#
# * **The stripped arm is built by REMOVING labels from the stored text, not by editing
#   `node_to_text`.** Production stays untouched for a measurement, and both arms then come from
#   one source, so a difference cannot be a difference between two producers.
# * **BOTH arms are re-embedded here**, including the one that reproduces today's text. Scoring
#   the stored vectors against a freshly embedded rival would leave "the labels cost this" and
#   "the re-embedding cost this" indistinguishable. The faithfulness of the reproduction is
#   asserted against the stored vectors instead, which is a control the confounded version could
#   not have.
# * **`code_elements` is excluded BY DECLARATION**, not by silence: at 160 000 points on this
#   stand a two-arm re-embed is hours, and a result read as covering all three collections when
#   it covers two is exactly the misreading this file exists to prevent.
#
# ## What this arm does NOT measure — it is not the same intervention as the edit
#
# The stripped arm removes labels from `payload["text"]`, which is text `cap_embedding_text` has
# ALREADY truncated. The production edit would strip inside `node_to_text`, i.e. BEFORE the cap.
# Those are different interventions, and the difference is not small: measured by a peer session
# on this stand, the overwhelming majority of points sit exactly AT the cap, so what fits inside
# the window is decided by whether the labels came off before or after it.
#
#     here            strip a capped string   -> the arm is SHORTER, no content is gained
#     the real edit   strip, then cap         -> more CONTENT fits in the same window
#
# So this arm measures only the cost of CARRYING label tokens, never the content the edit would
# additionally admit. The direction is favourable — an arm that only loses tokens and still wins
# understates an edit that also gains content — but that is an argument, not a measurement, and
# it belongs here rather than in a report because this is where a reader of the numbers is.
# Named by `ai-council-56`, who rebuild from the graph and cap afterwards.

LABEL_CORPUS_PATH = CORPUS_PATH.with_name("architecture_quality_label_retrieval.json")

#: The collections this arm covers. See the exclusion above — it is a stated limit, not an
#: oversight, and the printed header repeats it so a reader of the output cannot miss it.
_LABEL_ARM_COLLECTIONS: tuple[str, ...] = (ARCHITECTURE, QUALITY)


def _label_heads(node_label: str) -> frozenset[str]:
    """Every OUTER head `node_to_text` can print for one node, derived from the producer.

    Derived rather than listed: `_NODE_TEXT_FIELDS` is what the writer iterates, so a property
    added there appears here without anyone remembering this file. The node's own label is the
    head of the trailing `{Label}: {fqn}` part.

    INNER keys are deliberately NOT in this set. `evidence_to_prose` keeps them on purpose —
    its docstring says why: a surviving inner key is a ROLE (`interface: UserRepository`), part
    of what the thing IS. AF-378's subject is only the label naming the container.
    """
    return frozenset({*_NODE_TEXT_FIELDS, node_label})


def _strip_labels(text: str, node_label: str) -> tuple[str, int]:
    """``text`` with its outer field labels removed, and how many heads were not recognised.

    The unrecognised count is returned rather than logged because it is the instrument's own
    error rate: a head this does not know is a part left with its label on, i.e. an arm that is
    less stripped than it claims. Measured on this stand it is ~1 in 1200, and the cause is a
    VALUE containing ": " rather than a label anyone forgot.
    """
    heads = _label_heads(node_label)
    kept: list[str] = []
    unknown = 0
    for part in text.split(_PART_SEP):
        head, sep, rest = part.partition(": ")
        if sep and head in heads:
            kept.append(rest)
        else:
            if sep:
                unknown += 1
            kept.append(part)
    return _PART_SEP.join(kept), unknown


def _label_pool() -> tuple[list[Point], list[str]]:
    """Every architecture/quality point of this project, keyed by its FQN SUFFIX.

    The suffix is the id the corpus carries: the prefix is the project's UUID, which differs on
    every installation, so gold written with it would be unusable anywhere else. `_measure`
    ranks by `Point.title`, so the suffix goes there.
    """
    points: list[Point] = []
    labels: list[str] = []
    for collection in _LABEL_ARM_COLLECTIONS:
        for raw in _scroll(collection):
            payload = raw.get("payload") or {}
            vector = raw.get("vector")
            text = str(payload.get("text") or "")
            fqn = str(payload.get("fqn") or "")
            if not isinstance(vector, list) or not text or "::" not in fqn:
                continue
            points.append(Point(
                fqn=fqn,
                collection=collection,
                title=fqn.split("::", 1)[1],
                vector=tuple(float(v) for v in vector),
                text=text,
            ))
            # The node label comes from the PAYLOAD, never from the tail of the text.
            # `cap_embedding_text` truncates, so a capped point's last part is whatever
            # survived — reading a label off it would strip a label where there is none and
            # give the two arms different noise. Measured while preparing this item.
            labels.append(str(payload.get("label") or ""))
    return points, labels


def _reembedded(embedder: Any, points: Sequence[Point], texts: Sequence[str]) -> list[Point]:
    """``points`` carrying vectors for ``texts``, embedded as DOCUMENTS through the real path."""
    vectors = embedder.embed_documents(list(texts), _LABEL_ARM_COLLECTIONS[0])
    return [
        Point(fqn=p.fqn, collection=p.collection, title=p.title, vector=tuple(v), text=t)
        for p, t, v in zip(points, texts, vectors, strict=True)
    ]


@pytest.fixture(scope="module")
def label_stand() -> tuple[Any, list[Point], list[str], Any]:
    reason = _stand_is_reachable()
    if reason:
        pytest.skip(reason)
    from vector_service.embedder import Embedder

    corpus = load_corpus(LABEL_CORPUS_PATH)
    points, labels = _label_pool()
    assert points, (
        f"the stand holds no {'/'.join(_LABEL_ARM_COLLECTIONS)} points for this project — "
        f"a corpus scored against nothing reads exactly like a retrieval regression"
    )
    present = {p.title for p in points}
    missing = {g for q in corpus.questions for g in q.gold} - present
    assert not missing, (
        "gold that is not on this stand: " + "; ".join(sorted(missing))
        + ". Either the analysis moved or the ids were mistyped; both score 0 forever and are "
        "indistinguishable from the retrieval missing them, so this fails instead."
    )
    return corpus, points, labels, Embedder()


class TestTheFieldLabelAsContent:
    """AF-378: what the outer field labels cost a question that never mentions them."""

    def test_the_reproduction_matches_what_the_stand_holds(
        self, label_stand: tuple[Any, list[Point], list[str], Any], capsys: Any,
    ) -> None:
        """The control that makes the comparison below readable at all.

        The labelled arm re-embeds the payload's own text, so it should reproduce the vector
        the stand already holds. If it does not, this harness is not embedding what production
        embedded, and any difference the stripped arm shows is a difference between two
        harnesses rather than between two texts.
        """
        import numpy

        _corpus, points, _labels, embedder = label_stand
        # STRATIFIED, and the reason is a defect this control had in its first form: it took
        # `points[:400]`, which is the head of the scroll and therefore one collection
        # entirely. It reported a perfect 1.0000 having never looked at `quality` — a control
        # that cannot fail on the half most likely to fail. Reported by a peer session
        # measuring the same seam, who found ~33% of `quality` texts not reproducing while
        # `architecture` was clean; that split is invisible to any unstratified sample.
        per_collection = 300
        sample: list[Point] = []
        for collection in _LABEL_ARM_COLLECTIONS:
            sample += [p for p in points if p.collection == collection][:per_collection]
        rebuilt = _reembedded(embedder, sample, [p.text for p in sample])
        cosines: dict[str, list[float]] = {c: [] for c in _LABEL_ARM_COLLECTIONS}
        for stored, fresh in zip(sample, rebuilt, strict=True):
            a = numpy.asarray(stored.vector, dtype=numpy.float32)
            b = numpy.asarray(fresh.vector, dtype=numpy.float32)
            cosines[stored.collection].append(
                float(a @ b / ((numpy.linalg.norm(a) * numpy.linalg.norm(b)) or 1.0)),
            )
        with capsys.disabled():
            print("\nreproduction control, PER COLLECTION (an aggregate would hide a split):")
            for collection, values in cosines.items():
                if not values:
                    print(f"  {collection:<16} no points sampled")
                    continue
                below = sum(1 for v in values if v <= 0.999)
                print(
                    f"  {collection:<16} n={len(values):<5} min {min(values):.4f}  "
                    f"median {sorted(values)[len(values) // 2]:.4f}  "
                    f"{below} of {len(values)} below 0.999",
                )
        for collection, values in cosines.items():
            assert values, f"no {collection} points reached the control — it cannot fail"
            worst = min(values)
            assert worst > 0.999, (
                f"a re-embed of {collection}'s stored text does not reproduce the stored "
                f"vector (worst cosine {worst:.4f}) — this harness is not on the production "
                f"path for that collection, so the arms below would compare two harnesses "
                f"rather than two texts"
            )

    def test_both_arms_are_scored_and_the_stripping_declares_its_error(
        self, label_stand: tuple[Any, list[Point], list[str], Any], capsys: Any,
    ) -> None:
        """The measurement AF-378 asks for: labelled against stripped, one source, two arms."""
        corpus, points, labels, embedder = label_stand

        labelled_texts = [p.text for p in points]
        stripped_texts: list[str] = []
        unknown_heads = 0
        for point, node_label in zip(points, labels, strict=True):
            text, unknown = _strip_labels(point.text, node_label)
            stripped_texts.append(text)
            unknown_heads += unknown
        unchanged = sum(1 for a, b in zip(labelled_texts, stripped_texts, strict=True) if a == b)

        query_vectors = _asked(embedder, corpus, _LABEL_ARM_COLLECTIONS[0])
        # Scored to the BOTTOM of the pool, not to `DEPTH`.
        #
        # The first run of this arm used the default 200 and the median rank it printed was
        # not comparable between the arms: the labelled arm placed 4 of 13 questions inside
        # the window and the stripped arm placed 6, so the two medians were taken over
        # DIFFERENT populations and the arm that answered MORE questions printed the worse
        # median. Ranking every point gives every question a rank in both arms, which is the
        # only way the per-question shift below means anything.
        depth = len(points)
        arms = {
            "labelled (what the stand holds today)":
                _measure(corpus, query_vectors,
                         _reembedded(embedder, points, labelled_texts), depth=depth),
            "labels stripped from the same text":
                _measure(corpus, query_vectors,
                         _reembedded(embedder, points, stripped_texts), depth=depth),
        }

        with capsys.disabled():
            print(
                f"\n--- AF-378: the field label as content ---\n"
                f"pool {len(points)} points over {', '.join(_LABEL_ARM_COLLECTIONS)} "
                f"(code_elements EXCLUDED by declaration — {len(corpus.questions)} questions)\n"
                f"stripping: {unknown_heads} unrecognised heads, "
                f"{unchanged} of {len(points)} texts unchanged by it",
            )
            header = f"{'arm':<40} {'R@1':>7} {'R@5':>7} {'R@10':>7} {'MRR':>7} {'med.rank':>9}"
            print(header)
            print("-" * len(header))
            for label, measured in arms.items():
                recall = measured.summary.recall_at
                rank = measured.median_rank(None)
                print(
                    f"{label:<40} {recall.get(1, 0):>7.3f} {recall.get(5, 0):>7.3f} "
                    f"{recall.get(10, 0):>7.3f} {measured.summary.mrr:>7.3f} "
                    f"{'none' if rank is None else f'{rank:.0f}':>9}",
                )
            print(f"\n{'question':<26}{'kind':<16}{'labelled':>10}{'stripped':>10}   shift")
            for question in corpus.questions:
                before = arms["labelled (what the stand holds today)"].best_ranks[question.id]
                after = arms["labels stripped from the same text"].best_ranks[question.id]
                shift = (
                    "—" if before is None or after is None
                    else ("=" if before == after else f"{before - after:+d}")
                )
                print(
                    f"{question.id:<26}{question.kind:<16}"
                    f"{'none' if before is None else before:>10}"
                    f"{'none' if after is None else after:>10}   {shift}",
                )

        for label, measured in arms.items():
            _write(f"af378 {label}", corpus, measured,
                   f"fastembed {model_for(ARCHITECTURE).name}")

        # The positive control: the one question written with heavy overlap must be answered by
        # BOTH arms. A run that misses it is measuring a broken pool, not a property of labels.
        for label, measured in arms.items():
            control = measured.best_ranks["q-pattern-provider"]
            assert control is not None and control <= 10, (
                f"the {label} arm put the positive control at {control} — the pool or the "
                f"embedder is wrong, and nothing else in this table can be read"
            )
        # And the intervention has to HAVE DONE something to the input, or the two arms are one
        # arm printed twice. This asserts the input moved, never which way the numbers went:
        # deciding the direction by assertion is what the item forbids.
        assert unchanged < len(points) // 2, (
            f"{unchanged} of {len(points)} texts came through the stripping unchanged — "
            f"the arms are too nearly identical for their difference to mean anything"
        )
