"""The pure-vector column of the retrieval scorecard (AM-8.2.b).

## Fidelity is the whole design constraint

A "pure vector" column is only worth printing if it measures THIS system's semantic path. So
this uses the real pieces rather than convenient stand-ins:

* `analysis_worker.storage.node_to_text` — the actual text the pipeline embeds, with its
  deliberate field order (name and signature first, `fqn`/`file_path` last, because the
  embedder truncates);
* `analysis_worker.storage.LABEL_TO_COLLECTION` — the actual label→collection routing;
* `vector_service.embedder.Embedder` — the actual model (`BAAI/bge-small-en-v1.5`), loaded from
  the same cache the services use;
* a real Qdrant, doing the real cosine search.

Writing my own chunker would have produced a column describing my chunker.

## Why it skips instead of stubbing

The model is baked into the vector-service image so the build never reaches HuggingFace, which
leaves host-side runs with nothing. `scripts/fetch-embedding-model.sh` copies it out of the
image — no network, provably the same bytes.

When it is absent this file SKIPS with a message naming that script. A deterministic stub
embedder would have produced a column that measures nothing while looking exactly like a
measurement, and a scorecard reader cannot tell those apart. An absent column that says why is
strictly more honest than a present one that lies.
"""

from __future__ import annotations

import asyncio
import os
import re
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from pathlib import Path
from statistics import median
from typing import TYPE_CHECKING, Any

import pytest
from ai_council_eval.corpus import load_corpus, verify_gold_exists
from ai_council_eval.run_record import RunMeta, write_run
from ai_council_eval.scoring import QuestionScore, aggregate, score_question
from ai_council_plugins.runner import run_analysis
from ai_council_shared.embedding_model import (
    BGE_SMALL_EN,
    MULTILINGUAL_E5_SMALL,
    PARAPHRASE_MULTILINGUAL_MINILM,
    EmbeddingModel,
    model_for,
)
from ai_council_shared.retrieval_floors import (
    BRIEFING_SIMILARITY_FLOOR,
    CODE_SIMILARITY_FLOOR,
    POSITIVE_EXAMPLE_FLOOR,
)
from ai_council_shared.vector_collections import CODE_ELEMENTS
from analysis_worker.storage import LABEL_TO_COLLECTION, node_to_text
from qdrant_client import AsyncQdrantClient
from qdrant_client.models import Distance, PointStruct, VectorParams

from tests.integration.embedder_residency import (
    CANDIDATE_POOLING_NOTICE,
    resident_only_here,
)

if TYPE_CHECKING:
    from testcontainers.community.qdrant import QdrantContainer

_REFERENCE = Path(__file__).parent.parent / "reference"
PROJECT_DIR = _REFERENCE / "projects" / "python_clean_arch"
CORPUS_PATH = _REFERENCE / "corpora" / "python_clean_arch_retrieval.json"
PROJECT_ID = "bookshop"
FETCH_LIMIT = 30

#: Vector width, taken from the model that owns the collection rather than written down.
#: It was a literal `384`, which is the incumbent's width — a wider model would have
#: created 384-wide collections here and had every upsert rejected (AF-270).
VECTOR_DIM = model_for(CODE_ELEMENTS).dim

_DEFAULT_CACHE = Path.home() / ".cache" / "ai-council-fastembed"


def _model_cache() -> Path | None:
    """The fastembed cache to use, or ``None`` when the model is not on this machine."""
    for candidate in (
        os.environ.get("FASTEMBED_CACHE_PATH"),
        os.environ.get("AI_COUNCIL_FASTEMBED_CACHE"),
        str(_DEFAULT_CACHE),
    ):
        if candidate and Path(candidate).is_dir() and any(Path(candidate).iterdir()):
            return Path(candidate)
    return None


_CACHE = _model_cache()

pytestmark = [
    pytest.mark.integration,
    pytest.mark.filterwarnings(CANDIDATE_POOLING_NOTICE),
    pytest.mark.skipif(
        _CACHE is None,
        reason=(
            "embedding model not available on this host — the vector column is SKIPPED, "
            "not stubbed. Run `bash scripts/fetch-embedding-model.sh` to copy it out of the "
            "vector-service image (no network needed)."
        ),
    ),
]


@pytest.fixture()
def event_loop() -> Generator[asyncio.AbstractEventLoop, None, None]:
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


@pytest.fixture(scope="module")
def embedder() -> Any:
    """The real embedder, pointed at the cache copied out of the service image.

    Module-scoped: loading the ONNX model costs seconds, and every question in the corpus
    needs the same model.
    """
    assert _CACHE is not None
    os.environ["FASTEMBED_CACHE_PATH"] = str(_CACHE)
    # Offline on purpose: if the cache were incomplete, a silent HuggingFace download would
    # turn "the model is missing" into a slow success with unpinned bytes.
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    from vector_service.embedder import Embedder

    instance = Embedder()
    instance.warmup()
    return instance


@pytest.fixture()
def indexed_qdrant(
    qdrant_container: QdrantContainer,
    embedder: Any,
    event_loop: asyncio.AbstractEventLoop,
) -> Generator[AsyncQdrantClient, None, None]:
    """Index the reference project the way the pipeline does, into a real Qdrant."""
    client = AsyncQdrantClient(
        host=qdrant_container.get_container_host_ip(),
        port=int(qdrant_container.get_exposed_port(6333)),
    )

    results = run_analysis(PROJECT_DIR, PROJECT_ID, ["python"])
    by_collection: dict[str, list[tuple[str, str]]] = {}
    for layer_result in results.values():
        for node in (layer_result.nodes if layer_result and layer_result.nodes else []):
            collection = LABEL_TO_COLLECTION.get(node.label)
            if not collection:
                # Not every label is vectorised, and that is a property of the system under
                # measurement rather than something to paper over here.
                continue
            by_collection.setdefault(collection, []).append(
                (node.fqn, node_to_text(node)),
            )

    for collection, items in by_collection.items():
        event_loop.run_until_complete(
            client.create_collection(
                collection_name=collection,
                vectors_config=VectorParams(size=VECTOR_DIM, distance=Distance.COSINE),
            ),
        )
        # The DOCUMENT side, named: these are stored texts, so they are embedded verbatim.
        # `embed()` is gone on purpose (AF-196) — this model is asymmetric and a call that does
        # not say which side it is on is how both sides went through one door for a year.
        vectors = embedder.embed_documents([text for _fqn, text in items], collection)
        event_loop.run_until_complete(
            client.upsert(
                collection_name=collection,
                points=[
                    PointStruct(
                        id=index,
                        vector=vector,
                        payload={"fqn": fqn, "project_id": PROJECT_ID},
                    )
                    for index, ((fqn, _text), vector) in enumerate(zip(items, vectors,
                                                                      strict=True))
                ],
            ),
        )

    yield client
    for collection in by_collection:
        event_loop.run_until_complete(client.delete_collection(collection))
    event_loop.run_until_complete(client.close())


def _vector_rank(
    client: AsyncQdrantClient,
    embedder: Any,
    loop: asyncio.AbstractEventLoop,
    question: str,
    collections: list[str],
    *,
    prefixed: bool = True,
) -> list[str]:
    """Ranked FQNs for one question, merged across collections by score.

    Merged by MAX score, never by sum: an entity present in two collections would otherwise
    outrank a better single-collection match purely for being indexed twice — the same rule
    the query-expansion merge follows.

    ``prefixed`` selects the query side's instruction (AF-196). Both arms exist because the
    acceptance asks for this corpus as well as the live one, and because this corpus is where
    the prefix is LEAST likely to help: nine of its ten questions are identifiers, which is
    exactly the short-query-to-short-document case the model card excludes. A measurement that
    only ran where a change looks good is not a measurement.
    """
    collection = collections[0] if collections else CODE_ELEMENTS
    query_vector = (
        embedder.embed_queries([question], collection)[0]
        if prefixed
        else embedder.embed_documents([question], collection)[0]
    )
    best: dict[str, float] = {}
    for collection in collections:
        # `query_points`, matching `vector_service.repository` — the client version here has
        # no `search`, and copying the project's own idiom beats guessing at the API.
        response = loop.run_until_complete(
            client.query_points(
                collection_name=collection,
                query=query_vector,
                limit=FETCH_LIMIT,
            ),
        )
        for hit in response.points:
            fqn = str((hit.payload or {}).get("fqn") or "")
            if fqn and hit.score > best.get(fqn, float("-inf")):
                best[fqn] = hit.score
    return [fqn for fqn, _score in sorted(best.items(), key=lambda kv: -kv[1])]


def _collection_exists(
    client: AsyncQdrantClient, loop: asyncio.AbstractEventLoop, collection: str,
) -> bool:
    """Whether the indexer created this collection — not every label is vectorised."""
    try:
        loop.run_until_complete(client.get_collection(collection))
    except Exception:  # noqa: BLE001 — absence is the answer, not a failure
        return False
    return True


#: Models compared on THIS corpus, i.e. on identifier-shaped code rather than on prose.
#:
#: The incumbent first and not optional. `multilingual-e5-large` is deliberately absent: the
#: question this arm answers is "what would moving `code_elements` cost", and a 1024-dim model
#: is not a candidate for a collection of ~190 000 points on CPU, so measuring it here would
#: price something nobody would buy.
CODE_MODEL_CANDIDATES: tuple[EmbeddingModel, ...] = (
    BGE_SMALL_EN,
    MULTILINGUAL_E5_SMALL,
    PARAPHRASE_MULTILINGUAL_MINILM,
)


@contextmanager
def _model_registered(collection: str, model: EmbeddingModel) -> Iterator[None]:
    """Register ``model`` for ``collection`` for the duration of one arm."""
    from ai_council_shared import embedding_model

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


class TestTheModelIsPricedOnCodeToo:
    """What a multilingual model COSTS where the queries are identifiers (AF-260).

    ## Why this arm exists and what decides on it

    The language boundary is measured on knowledge — bilingual prose — and a model chosen there
    would, without this, be adopted for `code_elements` by analogy. That is the exact move that
    put a code-throughput character cap on the knowledge collection and left it for a year
    (AF-197), taken in the other direction.

    The two collections are not the same retrieval problem. Nine of this corpus's ten questions
    are phrased as identifiers, which is the short-query-to-short-document case the bge model
    card explicitly excludes from its instruction — and it is 190 000 points against 1 500, so a
    re-index costs two orders of magnitude more. `code_elements` therefore moves only if the
    numbers here say it may, and stays with the reason written down if they do not.

    ## Why this one does not go through Qdrant

    Its siblings in this file do, on purpose: they measure the real chain. This arm compares
    MODELS, and a store that has to be re-created per model — at a different width, with the
    collections dropped between arms — would add a moving part to the thing being compared
    without adding anything to the comparison. The ranking is the same cosine Qdrant computes,
    over the same document texts from the same `node_to_text`.
    """

    def test_every_candidate_is_scored_on_identifier_shaped_questions(
        self, embedder: Any, capsys: pytest.CaptureFixture[str],
    ) -> None:
        import numpy

        corpus = load_corpus(CORPUS_PATH)
        results = run_analysis(PROJECT_DIR, PROJECT_ID, ["python"])
        documents: list[tuple[str, str, str]] = []  # (collection, fqn, text)
        for layer_result in results.values():
            for node in (layer_result.nodes if layer_result and layer_result.nodes else []):
                collection = LABEL_TO_COLLECTION.get(node.label)
                if collection:
                    documents.append((collection, node.fqn, node_to_text(node)))
        assert documents, "the reference project produced no vectorisable nodes"

        # Gold this corpus carries that the VECTOR path structurally cannot reach, because the
        # node is not vectorised at all: `table/orders` and `directory/...` have no entry in
        # `LABEL_TO_COLLECTION`. That is the same ceiling the sibling column reports for grep,
        # and it is a property of the system rather than a fault in the run — so it is counted
        # and printed, not asserted away and not silently absorbed into a lower recall.
        reachable = {fqn for _c, fqn, _t in documents}
        unreachable = verify_gold_exists(corpus, reachable)
        assert len(unreachable) < len(corpus.questions), (
            "no question's gold is vectorised at all — the analysis produced nothing "
            f"comparable: {sorted(unreachable)}"
        )

        rows: list[tuple[str, Any, list[QuestionScore]]] = []
        for model in CODE_MODEL_CANDIDATES:
            with resident_only_here(embedder, model):
                with _model_registered(CODE_ELEMENTS, model):
                    try:
                        vectors = embedder.embed_documents(
                            [text for _c, _f, text in documents], CODE_ELEMENTS,
                        )
                        queries = embedder.embed_queries(
                            [q.question for q in corpus.questions], CODE_ELEMENTS,
                        )
                    except Exception as exc:  # noqa: BLE001 — an absent model is a row, not a crash
                        rows.append((f"{model.name} — UNAVAILABLE: {type(exc).__name__}", None, []))
                        continue

                matrix = numpy.asarray(vectors, dtype=numpy.float32)
                norms = numpy.linalg.norm(matrix, axis=1, keepdims=True)
                norms[norms == 0] = 1.0
                matrix = matrix / norms
                fqns = [fqn for _c, fqn, _t in documents]

                scores: list[QuestionScore] = []
                for question, raw in zip(corpus.questions, queries, strict=True):
                    query = numpy.asarray(raw, dtype=numpy.float32)
                    query = query / (float(numpy.linalg.norm(query)) or 1.0)
                    sims = matrix @ query
                    order = numpy.argsort(-sims)[:FETCH_LIMIT]
                    # One row per FQN, best score first — a node can appear in several collections
                    # and a duplicated FQN would inflate recall@k against a window of k rows.
                    ranked: list[str] = []
                    for index in order:
                        fqn = fqns[int(index)]
                        if fqn not in ranked:
                            ranked.append(fqn)
                    scores.append(score_question(
                        question_id=question.id, ranked=ranked, gold=question.gold,
                        ks=corpus.ks, kind=question.kind,
                    ))
                rows.append((model.name, aggregate(scores), scores))

                out_dir = Path(os.environ.get("AI_COUNCIL_BENCHMARK_DIR", ".benchmarks/retrieval"))
                out_dir.mkdir(parents=True, exist_ok=True)
                slug = re.sub(r"[^a-z0-9]+", "_", model.name.lower()).strip("_")
                write_run(
                    out_dir / f"python_clean_arch_vector__{slug}.ndjson",
                    RunMeta(
                        corpus=corpus.name, adapter="pure-vector (in-memory, model arm)",
                        project=PROJECT_ID, executor=f"fastembed {model.name}",
                        started_at="reference-run",
                    ),
                    scores,
                )

        header = f"{'model':<58} {'R@1':>7} {'R@5':>7} {'R@10':>7} {'MRR':>7}"
        with capsys.disabled():
            print(f"\n--- what a model costs on identifier-shaped code "
                  f"({len(documents)} documents, {len(corpus.questions)} questions) ---")
            if unreachable:
                print(
                    f"    {len(unreachable)} question(s) have gold no model can reach here "
                    f"(the node is not vectorised): {', '.join(sorted(unreachable))}. "
                    f"Their recall is 0 for every arm, which lowers every row equally.",
                )
            print(header)
            print("-" * len(header))
            for label, summary, _scores in rows:
                if summary is None:
                    print(f"  {label}")
                    continue
                recall = summary.recall_at
                print(
                    f"{label:<58} {recall.get(1, 0):>7.3f} {recall.get(5, 0):>7.3f} "
                    f"{recall.get(10, 0):>7.3f} {summary.mrr:>7.3f}",
                )

        measured = [r for r in rows if r[1] is not None]
        assert len(measured) >= 2, (
            "fewer than two models could be measured, so there is nothing to compare — "
            "run scripts/fetch-embedding-model.sh and check the fastembed cache"
        )


class TestTheVectorColumn:
    def test_the_model_is_the_one_the_services_use(self, embedder: Any) -> None:
        """A column measured with a different model would not describe this system."""
        assert embedder.is_ready
        assert len(embedder.embed_queries(["BookRepository"], CODE_ELEMENTS)[0]) == VECTOR_DIM

    def test_the_corpus_scores_and_prints_a_column(
        self,
        indexed_qdrant: AsyncQdrantClient,
        embedder: Any,
        event_loop: asyncio.AbstractEventLoop,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        corpus = load_corpus(CORPUS_PATH)
        collections = sorted(set(LABEL_TO_COLLECTION.values()))
        present = []
        for collection in collections:
            try:
                event_loop.run_until_complete(
                    indexed_qdrant.get_collection(collection),
                )
            except Exception:
                continue
            present.append(collection)

        scores: list[QuestionScore] = [
            score_question(
                question_id=q.id,
                ranked=_vector_rank(
                    indexed_qdrant, embedder, event_loop, q.question, present,
                ),
                gold=q.gold,
                ks=corpus.ks,
                kind=q.kind,
            )
            for q in corpus.questions
        ]
        summary = aggregate(scores)

        out_dir = Path(os.environ.get("AI_COUNCIL_BENCHMARK_DIR", ".benchmarks/retrieval"))
        out_dir.mkdir(parents=True, exist_ok=True)
        write_run(
            out_dir / "python_clean_arch_vector.ndjson",
            RunMeta(
                corpus=corpus.name,
                adapter="pure-vector",
                project=PROJECT_ID,
                # The model IS the executor here, so it is what must be recorded: the same
                # run with a different model is a different measurement.
                executor=f"fastembed {model_for(CODE_ELEMENTS).name} (from vector-service image)",
                started_at="reference-run",
            ),
            scores,
        )

        with capsys.disabled():
            print(f"\n--- pure-vector adapter (collections: {', '.join(present)}) ---")
            for k in sorted(summary.recall_at):
                print(f"recall@{k}: {summary.recall_at[k]:.3f}")
            assert summary.mrr is not None
            print(f"MRR:       {summary.mrr:.3f}")
            for score in sorted(scores, key=lambda s: s.mrr):
                print(
                    f"  {score.question_id:<28}{score.kind:<15}"
                    f"mrr={score.mrr:.3f} r@10={score.recall_at[10]:.3f}",
                )

        assert summary.questions == len(corpus.questions)
        assert summary.mrr is not None

    def test_the_query_instruction_is_measured_on_this_corpus_too(
        self,
        indexed_qdrant: AsyncQdrantClient,
        embedder: Any,
        event_loop: asyncio.AbstractEventLoop,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """AF-196's second arm: the same questions, the same index, one changed query text.

        The live stand answered "does the instruction help on natural-language questions over
        a real base". This corpus answers a different and less flattering question: what does
        it do where it should NOT help — nine of these ten questions are identifiers, i.e. the
        short-query-to-short-document case `bge`'s card excludes. Running only the arm where a
        change looks good is not a measurement, so both are recorded.
        """
        corpus = load_corpus(CORPUS_PATH)
        collections = sorted(set(LABEL_TO_COLLECTION.values()))
        present = [
            collection
            for collection in collections
            if _collection_exists(indexed_qdrant, event_loop, collection)
        ]

        arms: dict[str, Any] = {}
        for label, prefixed in (("bare query", False), ("instruction prefix", True)):
            arms[label] = aggregate([
                score_question(
                    question_id=q.id,
                    ranked=_vector_rank(
                        indexed_qdrant, embedder, event_loop, q.question, present,
                        prefixed=prefixed,
                    ),
                    gold=q.gold,
                    ks=corpus.ks,
                    kind=q.kind,
                )
                for q in corpus.questions
            ])

        with capsys.disabled():
            print(f"\n--- query instruction on {corpus.name} (identifier-heavy) ---")
            for label, summary in arms.items():
                recalls = "  ".join(
                    f"R@{k} {summary.recall_at[k]:.3f}" for k in sorted(summary.recall_at)
                )
                print(f"{label:22} {recalls}  MRR {summary.mrr:.3f}")

        # No floor asserted on the DIFFERENCE: the point of this arm is to report what happens
        # on a corpus the change was not chosen for, and pinning a direction here would make
        # the column an expectation instead of a measurement. What is pinned is that both arms
        # actually ran and scored the whole corpus.
        for label, summary in arms.items():
            assert summary.questions == len(corpus.questions), f"{label} scored a partial corpus"

    def test_semantic_search_reaches_something_lexical_matching_cannot(
        self,
        indexed_qdrant: AsyncQdrantClient,
        embedder: Any,
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """The property that justifies having a vector path at all.

        `where are books stored` shares no token with `InMemoryBookRepository`, so the lexical
        path cannot reach it. If the vector column cannot either, the column is measuring a
        broken index rather than semantics, and every other number in it is suspect.
        """
        ranked = _vector_rank(
            indexed_qdrant, embedder, event_loop, "where are books stored",
            ["code_elements"],
        )
        assert ranked, "the vector index returned nothing for a plain-language question"


# ------------------------------------------------------------------------------------------
# AF-261 — the three floors that guard `code_elements`
# ------------------------------------------------------------------------------------------
#
# `retrieval_floors` carries three numbers it declares UNMEASURED, all three applied to the same
# collection and differing only in what is asked of it:
#
#     CODE_SIMILARITY_FLOOR    0.3   `_search_code`             query = the caller's question
#     BRIEFING_SIMILARITY_FLOOR 0.5  `_fetch_similar`           query = the caller's question
#     POSITIVE_EXAMPLE_FLOOR   0.4   `_fetch_positive_examples` query = a FILE PATH
#
# The first two are one question at two cut points, and this corpus is exactly their input: ten
# questions with code gold. The third is not a harder version of the same question — nobody has
# said what a cosine between a path string and a body of code MEANS — so it gets a scale rather
# than a number, and the scale carries a control whose answer is known before the run.
#
# What this arm does NOT measure, said here rather than in a report: the synthetic-descriptor
# filter that `_fetch_positive_examples` applies AFTER the floor. That filter reads the returned
# SNIPPET, and the payload indexed here carries only an fqn, so a measurement of it from this
# harness would be a measurement of my payload. It is a second cut on the same rows and it is
# out of scope for a floor sweep.

#: Cut points for the sweep. The three subjects are in it by name; the rest bracket them so the
#: table shows where the distribution IS, not only what today's numbers do to it. 0.00 and 0.99
#: are the two controls — the first must keep everything, the second must keep nothing, and a
#: sweep in which they agree is measuring nothing whatever the middle rows say.
_CODE_FLOOR_CANDIDATES: tuple[float, ...] = (
    0.0, 0.3, 0.4, 0.5, 0.6, 0.62, 0.65, 0.7, 0.75, 0.8, 0.99,
)


def _all_fqns(
    client: AsyncQdrantClient, loop: asyncio.AbstractEventLoop, collection: str,
) -> list[str]:
    """Every fqn stored in ``collection`` — the population the sweep is drawn from."""
    total = int(loop.run_until_complete(client.count(collection_name=collection)).count)
    points, _next = loop.run_until_complete(
        client.scroll(collection_name=collection, limit=max(total, 1), with_payload=True),
    )
    return [str((point.payload or {}).get("fqn") or "") for point in points]


def _scored(
    client: AsyncQdrantClient,
    embedder: Any,
    loop: asyncio.AbstractEventLoop,
    query: str,
    collection: str,
    limit: int,
) -> list[tuple[str, float]]:
    """(fqn, cosine) for one query against one collection, best first.

    The QUERY side of the asymmetric model, because all three call sites reach the store through
    `vector_service` with a caller's text — the same door, so the same instruction.
    """
    vector = embedder.embed_queries([query], collection)[0]
    response = loop.run_until_complete(
        client.query_points(collection_name=collection, query=vector, limit=limit),
    )
    return [
        (str((hit.payload or {}).get("fqn") or ""), float(hit.score)) for hit in response.points
    ]


def _module_of(path: str) -> str:
    """The dotted module a repo-relative python path becomes in an fqn.

    `src/bookshop/domain/ports.py` -> `src.bookshop.domain.ports`, and an `__init__.py` becomes
    its package. This is what makes the path arm's control possible: the entities that LIVE in
    the file being asked about are known before the query runs.
    """
    stem = path[: -len(".py")]
    if stem.endswith("/__init__"):
        stem = stem[: -len("/__init__")]
    return stem.replace("/", ".")


def _is_own_entity(fqn: str, module: str) -> bool:
    """Whether ``fqn`` is an entity declared in the module the path names."""
    suffix = fqn.split("/", 1)[-1]
    return suffix == module or suffix.startswith(module + ".")


class TestTheCodeSideFloorsAreMeasured:
    """AF-261: the numbers guarding `code_elements`, on a corpus that has code gold.

    The knowledge sweep (`test_knowledge_retrieval_sweep.py`) cannot answer for these and says
    so: it has knowledge gold and no code gold. Carrying its answer across that boundary is the
    move that left the knowledge collection on a code-shaped character cap for a year (AF-197),
    taken in the other direction — so the floors stayed declared-unmeasured instead, and this is
    the measurement they were waiting for.
    """

    def test_the_two_question_floors_are_swept_over_the_code_corpus(
        self,
        indexed_qdrant: AsyncQdrantClient,
        embedder: Any,
        event_loop: asyncio.AbstractEventLoop,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """What 0.3 and 0.5 REMOVE, and what removing it costs.

        Recall alone cannot answer this — a floor that cuts only non-gold rows leaves recall
        identical while changing everything the reader is handed — so both numbers are printed
        per cut point, the way `retrieval_floors` prints them for the knowledge side.

        Scoped to `code_elements` alone, not to every collection the indexer filled, because
        that is the collection all three call sites name. Gold that lives elsewhere is therefore
        unreachable here BY CONSTRUCTION, and the ceiling that creates is printed as the
        denominator rather than left for a reader to assume away.
        """
        corpus = load_corpus(CORPUS_PATH)
        indexed = set(_all_fqns(indexed_qdrant, event_loop, CODE_ELEMENTS))
        assert indexed, "code_elements is empty — the sweep would have nothing to cut"

        reachable = {q.id: [g for g in q.gold if g in indexed] for q in corpus.questions}
        answerable = [q for q in corpus.questions if reachable[q.id]]

        rows: list[tuple[float, float, int, int, dict[int, float]]] = []
        for floor in _CODE_FLOOR_CANDIDATES:
            kept_counts: list[int] = []
            hits: dict[int, list[float]] = {k: [] for k in corpus.ks}
            for question in answerable:
                scored = _scored(
                    indexed_qdrant, embedder, event_loop, question.question,
                    CODE_ELEMENTS, len(indexed),
                )
                kept = [fqn for fqn, score in scored if score >= floor]
                kept_counts.append(len(kept))
                gold = set(reachable[question.id])
                for k in corpus.ks:
                    hits[k].append(len(gold.intersection(kept[:k])) / len(gold))
            rows.append((
                floor,
                median(kept_counts),
                min(kept_counts),
                max(kept_counts),
                {k: sum(values) / len(values) for k, values in hits.items()},
            ))

        with capsys.disabled():
            print(f"\n--- AF-261: code_elements floors on {corpus.name} ---")
            print(
                f"population {len(indexed)} points; {len(answerable)} of "
                f"{len(corpus.questions)} questions have gold IN code_elements "
                f"(the rest is arch_group / table / directory gold, unreachable here)",
            )
            reach = sum(len(reachable[q.id]) for q in corpus.questions)
            print(
                f"gold reachable {reach} of {sum(len(q.gold) for q in corpus.questions)} — "
                f"recall below is over the reachable half, so 1.000 is its ceiling",
            )
            header = "  ".join(f"R@{k}" for k in sorted(corpus.ks))
            print(f"{'floor':>6} {'kept (median)':>14} {'min':>5} {'max':>5}   {header}")
            for floor, kept, low, high, recall in rows:
                cells = "  ".join(f"{recall[k]:.3f}" for k in sorted(corpus.ks))
                mark = ""
                if floor == CODE_SIMILARITY_FLOOR:
                    mark = "  <- CODE_SIMILARITY_FLOOR"
                elif floor == POSITIVE_EXAMPLE_FLOOR:
                    mark = "  <- POSITIVE_EXAMPLE_FLOOR (its query is a PATH; see the arm below)"
                elif floor == BRIEFING_SIMILARITY_FLOOR:
                    mark = "  <- BRIEFING_SIMILARITY_FLOOR"
                print(f"{floor:>6.2f} {kept:>14.1f} {low:>5} {high:>5}   {cells}{mark}")

        by_floor = {floor: kept for floor, kept, _low, _high, _recall in rows}
        # The control pair, stated before the run and asserted here: a sweep whose two ends
        # agree is not measuring the distribution, whatever its middle rows say.
        assert by_floor[0.0] == len(indexed), "floor 0.00 did not keep the whole population"
        assert by_floor[0.99] == 0, "floor 0.99 kept rows — the instrument cannot cut"
        assert len(answerable) >= 5, (
            f"only {len(answerable)} questions have gold in code_elements — too few to sweep"
        )

    def test_a_file_path_as_a_query_is_put_on_a_scale(
        self,
        indexed_qdrant: AsyncQdrantClient,
        embedder: Any,
        event_loop: asyncio.AbstractEventLoop,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """POSITIVE_EXAMPLE_FLOOR: the scale that did not exist, and one known-answer control.

        `_fetch_positive_examples` embeds a FILE PATH and searches code with it. The registry
        says the open question there is not the number but the SCALE, and that is right — there
        is no gold for "which code exemplifies this path". So this arm does not choose a
        threshold. It measures two things a threshold would have to be chosen against:

        * the distribution of cosines a path query produces at all, and
        * the control: where the entities that actually LIVE in that file land. If the file's
          own code does not clear the floor, the floor is removing the least arguable rows on
          the surface, and that is a fact about the number regardless of gold.

        Expected before the run, so the result can disagree: a path and its own module share
        their identifiers, so the own-entities should sit at the TOP of the ranking. Whether
        they clear 0.4 is the open question.
        """
        indexed = set(_all_fqns(indexed_qdrant, event_loop, CODE_ELEMENTS))
        paths = sorted(
            str(p.relative_to(PROJECT_DIR).as_posix())
            for p in PROJECT_DIR.rglob("*.py")
        )
        assert paths, "no python files under the reference project — nothing to ask about"

        best_overall: list[float] = []
        own_best: list[float] = []
        own_rank: list[int] = []
        without_own: list[str] = []
        rows: list[tuple[str, float, float, int, int]] = []
        kept_by_floor: dict[float, list[int]] = {f: [] for f in _CODE_FLOOR_CANDIDATES}
        for path in paths:
            module = _module_of(path)
            own = {fqn for fqn in indexed if _is_own_entity(fqn, module)}
            scored = _scored(
                indexed_qdrant, embedder, event_loop, path, CODE_ELEMENTS, len(indexed),
            )
            for floor in _CODE_FLOOR_CANDIDATES:
                kept_by_floor[floor].append(sum(1 for _fqn, s in scored if s >= floor))
            if not own:
                without_own.append(path)
                continue
            ranked_own = [(i, s) for i, (fqn, s) in enumerate(scored, 1) if fqn in own]
            top_rank, top_score = ranked_own[0]
            best_overall.append(scored[0][1])
            own_best.append(top_score)
            own_rank.append(top_rank)
            rows.append((path, scored[0][1], top_score, top_rank, len(own)))

        with capsys.disabled():
            print("\n--- AF-261: a FILE PATH as the query (POSITIVE_EXAMPLE_FLOOR) ---")
            print(
                f"{len(rows)} of {len(paths)} files have entities in code_elements; "
                f"{len(without_own)} do not and are excluded: {without_own or 'none'}",
            )
            print(f"{'path':<52}{'top':>7}{'own best':>10}{'own rank':>10}{'own n':>7}")
            for path, top, own_score, rank, count in rows:
                print(f"{path:<52}{top:>7.3f}{own_score:>10.3f}{rank:>10}{count:>7}")
            print(
                f"\ntop-1 cosine over {len(best_overall)} path queries: "
                f"min {min(best_overall):.3f}  median {median(best_overall):.3f}  "
                f"max {max(best_overall):.3f}",
            )
            print(
                f"own-entity best:  min {min(own_best):.3f}  median {median(own_best):.3f}  "
                f"max {max(own_best):.3f}   (own rank 1 on "
                f"{sum(1 for r in own_rank if r == 1)} of {len(own_rank)})",
            )
            print(
                f"\n{'floor':>6} {'kept (median of ' + str(len(paths)) + ')':>22} "
                f"{'min':>5} {'max':>5}   own code clears it",
            )
            for floor in _CODE_FLOOR_CANDIDATES:
                kept = kept_by_floor[floor]
                cleared = sum(1 for score in own_best if score >= floor)
                mark = "  <- POSITIVE_EXAMPLE_FLOOR" if floor == POSITIVE_EXAMPLE_FLOOR else ""
                print(
                    f"{floor:>6.2f} {median(kept):>22.1f} {min(kept):>5} {max(kept):>5}   "
                    f"{cleared} of {len(own_best)} paths{mark}",
                )

        assert len(rows) >= 5, f"only {len(rows)} paths had own entities — too few for a scale"
        assert max(best_overall) <= 1.0001, "a cosine above 1 — the instrument is wrong"
        # The same control pair as the question arm, and it is what makes the middle of the
        # table readable: an instrument that keeps everything at both ends is measuring nothing.
        assert median(kept_by_floor[0.0]) == len(indexed), "floor 0.00 dropped rows"
        assert max(kept_by_floor[0.99]) == 0, "floor 0.99 kept rows — the cut does not cut"

    def test_the_path_scale_is_probed_with_paths_that_name_nothing(
        self,
        indexed_qdrant: AsyncQdrantClient,
        embedder: Any,
        event_loop: asyncio.AbstractEventLoop,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """Does a path query's score say anything about the FILE, or only about being a path?

        The arm above establishes that a path query keeps the whole population up to 0.70 and
        that the file's own code ranks first every time. Both are consistent with two very
        different worlds, and a floor means opposite things in them:

        * the score tracks the file — then a cut point is a real, if unmeasured, decision;
        * the score tracks "this string looks like a path into this project" — then every path
          scores the same, the ranking's top is a near-tie, and no cut point on this axis can
          separate a relevant example from an irrelevant one at any value.

        Stated before the run: if the first world holds, a path naming code that does not exist
        should score visibly BELOW a path naming code that does. The control is the real path,
        whose answer is known.

        MEASURED, and the first world holds — the prediction that this axis was flat was wrong.
        The score falls monotonically as the path stops naming anything real (0.923 real, 0.799
        real directory with an invented file, 0.700 invented directory, 0.687 another project
        entirely), a spread of 0.236. So the axis carries information about the file and a cut
        point on it is a real decision. It is simply nowhere near 0.4: the WORST row of the
        worst probe scores 0.609, so 0.4 cannot remove a single row for any path query here.
        One row does not fit a pure "how much of this path is real" reading — a natural-language
        question, not a path at all, scores 0.720, above both invented paths — so the axis is
        not only about a path's realness, and this run does not say what else is on it.
        """
        indexed = set(_all_fqns(indexed_qdrant, event_loop, CODE_ELEMENTS))
        probes = [
            ("real, control", "src/bookshop/domain/ports.py"),
            ("real dir, invented file", "src/bookshop/domain/warehouse_gateway.py"),
            ("invented dir and file", "src/bookshop/telemetry/otlp_exporter.py"),
            ("another project entirely", "src/payments/billing/invoice_service.py"),
            ("not a path at all", "how does the bookshop store orders"),
        ]
        measured: list[tuple[str, str, float, float]] = []
        for label, probe in probes:
            scored = _scored(
                indexed_qdrant, embedder, event_loop, probe, CODE_ELEMENTS, len(indexed),
            )
            measured.append((label, probe, scored[0][1], scored[-1][1]))

        with capsys.disabled():
            print("\n--- AF-261: what a path query's score is actually about ---")
            print(f"{'probe':<28}{'top':>7}{'worst':>8}   query")
            for label, probe, top, worst in measured:
                print(f"{label:<28}{top:>7.3f}{worst:>8.3f}   {probe}")
            real = measured[0][2]
            invented = [top for label, _p, top, _w in measured[1:4]]
            print(
                f"\nreal path {real:.3f} against invented paths "
                f"{', '.join(f'{value:.3f}' for value in invented)} — "
                f"spread {max([real, *invented]) - min([real, *invented]):.3f}",
            )

        # Not an expectation about the direction: this asserts the probe RAN and that the
        # control behaved. What the spread means is reported above and argued in the tracker,
        # because a threshold nobody can choose is a finding, not a failing test.
        assert measured[0][2] > 0.5, "the control path did not even match its own file's code"
