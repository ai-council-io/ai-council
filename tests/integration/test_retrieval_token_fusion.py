"""Does the token path belong BESIDE the lexical search, or INSTEAD of it? (AM-13.2.b)

The roadmap's acceptance is "the gap between literal and semantic is closed; measured through
the AM-8 harness". Reading the existing scorecard first changed what the question even is:

| metric    | grep  | vector | lexical graph |
|-----------|-------|--------|---------------|
| recall@1  | 0.000 | 0.233  | **0.317**     |
| recall@10 | 0.492 | 0.767  | **1.000**     |
| MRR       | 0.241 | 0.767  | **0.900**     |

The lexical column is SATURATED at recall@10 — 1.000 on all ten questions, after AM-4.7/4.8/4.9.
So on this corpus the deficit is not reach but ORDER: recall@1 is 0.317. That distinction
decides the shape of the answer, and it decides it before any new code:

* a **third mode** on `search_code` can only replace one ordering with another, and cannot
  improve a column that already finds everything;
* a **fusion** could in principle raise recall@1 and MRR — that was the prior.

## The measured answer: do not fuse

The prior was wrong, and the assertion written to check it is what said so.

| metric    | lexical | token | RRF fused |
|-----------|---------|-------|-----------|
| recall@1  | 0.317   | 0.125 | 0.317     |
| recall@5  | 0.967   | 0.458 | 0.917     |
| recall@10 | 1.000   | 0.500 | 1.000     |
| MRR       | 0.900   | 0.583 | 0.900     |

Fusion is NEUTRAL here: recall@1, recall@10 and MRR are identical to the lexical column, with a
small recall@5 dip. It buys nothing, so it is not wired — that is the decision, and it rests on
"no benefit" rather than on "harm".

## Three runs, and the first two measured their own seeding

These are the THIRD numbers this file produced, and the corrections matter more than the
algorithm did:

1. seeded from `node.name` — an attribute that is empty on every node the plugins emit, so
   `search_tokens` silently took its FQN-tail fallback and the column measured path
   scaffolding. Token MRR read 0.383.
2. seeded one point per emitted node — but layers re-emit the same FQN (183 nodes over 112
   distinct FQNs here, the later copy nameless), so the same entity came back repeatedly and
   the repeats occupied slots inside the scoring window. Neo4j never had this problem because
   `upsert_node` merges by FQN; only the Qdrant side was duplicated, which made the comparison
   unfair to exactly one column. Token MRR read 0.550.
3. deduplicated by FQN, named copy winning — token MRR 0.583, and the "fusion degrades the
   column" finding evaporated.

Both defects had the same shape: something that looked like a measurement described a
configuration nobody runs. The prior — that RRF cannot lose recall because an absent item is
not penalised — was also wrong as stated (no-penalty is about scores, not recall@k), but on
this corpus its practical effect was nil.

## Why the token column is weak HERE, which is not the same as weak

`text_search` requires ALL query tokens to match one entity's name. This corpus asks prose
("where is the repository for books"), which tokenizes into many words that no single
identifier contains. The token path serves IDENTIFIER-shaped queries — `getUserById`,
`usr_id` — which is AM-13.1's acceptance, and this corpus (hand-written Python, snake_case,
natural-language questions) contains none of them.

So this file is a decision guard, not a quality gate: it pins the numbers that justified NOT
fusing. If someone improves the token path enough to change them, this test fails and the
decision has to be re-read rather than silently inherited.

## Fidelity, and one deliberate stand-in

The lexical column is the real `search_entities` against a real Neo4j, seeded by the real
analysis run — identical to `test_retrieval_benchmark.py`.

The token column is the real chain too: the payload derivation from
`ai_council_shared.identifier_tokens.search_tokens`, the real `TextIndexParams` configuration,
and `QdrantRepository.text_search` against a real Qdrant.

The one stand-in is the VECTOR: points are seeded with a dummy one. This is not a shortcut that
weakens the measurement — `text_search` is a payload filter and never reads a vector, so the
value cannot influence any number here. Contrast `test_retrieval_vector_adapter.py`, which
SKIPS rather than stub its embedder, because there the model IS the thing being measured.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Generator
from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
from ai_council_eval.corpus import load_corpus
from ai_council_eval.run_record import RunMeta, write_run
from ai_council_eval.scoring import QuestionScore, aggregate, score_question
from ai_council_plugins.runner import run_analysis
from ai_council_shared.identifier_tokens import stamp_search_tokens
from ai_council_shared.ranking import rrf_fuse
from analysis_worker.serialization import stringify_properties
from graph_service.domain.search import search_entities
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase
from qdrant_client import AsyncQdrantClient
from qdrant_client.models import Distance, PointStruct, VectorParams
from vector_service.repository import QdrantRepository

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer
    from testcontainers.community.qdrant import QdrantContainer

_REFERENCE = Path(__file__).parent.parent / "reference"
PROJECT_DIR = _REFERENCE / "projects" / "python_clean_arch"
CORPUS_PATH = _REFERENCE / "corpora" / "python_clean_arch_retrieval.json"
PROJECT_ID = "bookshop"
COLLECTION = "code_elements"
FETCH_LIMIT = 30

#: One dimension, because nothing here reads it. See the module docstring.
_DUMMY_DIM = 1

pytestmark = pytest.mark.integration


@pytest.fixture()
def event_loop() -> Generator[asyncio.AbstractEventLoop, None, None]:
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


def _analysed() -> list[Any]:
    """Every node the analysis produces, ONE per FQN.

    Layers re-emit the same FQN — measured: 183 nodes over 112 distinct FQNs here, and the
    later copy (L3_metrics) carries no `name`. Neo4j never sees that, because `upsert_node`
    merges by FQN; Qdrant would, because points are keyed by whatever id the seeder assigns.

    Seeding the duplicates cost the token column twice: the same FQN came back several times,
    and the repeats occupied slots inside the scoring window, so recall@k fell for a reason
    that exists nowhere in production. Deduplicating here is what makes the two columns
    comparable at all — the graph side was already deduplicated by the upsert.

    The named copy wins: it is the one whose payload production would carry.
    """
    results = run_analysis(PROJECT_DIR, PROJECT_ID, ["python"])
    by_fqn: dict[str, Any] = {}
    for layer_result in results.values():
        for node in (layer_result.nodes if layer_result and layer_result.nodes else []):
            existing = by_fqn.get(node.fqn)
            if existing is None:
                by_fqn[node.fqn] = node
                continue
            # Keep whichever copy has a name; otherwise the first one seen.
            if not (existing.properties or {}).get("name") and (node.properties or {}).get(
                "name",
            ):
                by_fqn[node.fqn] = node
    return list(by_fqn.values())


@pytest.fixture()
def graph_repo(
    neo4j_container: Neo4jContainer, event_loop: asyncio.AbstractEventLoop,
) -> Generator[Neo4jRepository, None, None]:
    """A repository on a real Neo4j — the same wiring `test_retrieval_benchmark.py` uses.

    Duplicated rather than shared because the two files measure different systems and must be
    able to run one without the other; the alternative is a conftest fixture that starts a
    Neo4j container for every integration test in the directory.
    """
    driver = AsyncGraphDatabase.driver(
        neo4j_container.get_connection_url(), auth=("neo4j", "password"),
    )
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        yield repo
    event_loop.run_until_complete(repo.close())


@pytest.fixture()
def seeded_graph(
    graph_repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
) -> Generator[Neo4jRepository, None, None]:
    for node in _analysed():
        # As the product stores it: the one serializer the analysis writes through, which encodes
        # lists and maps (L9 `offenders`) that Neo4j would refuse raw.
        props: dict[str, object] = dict(stringify_properties(node.properties))
        props["project_id"] = PROJECT_ID
        event_loop.run_until_complete(
            graph_repo.upsert_node(label=node.label, fqn=node.fqn, properties=props),
        )
    yield graph_repo
    event_loop.run_until_complete(graph_repo.query("MATCH (n) DETACH DELETE n"))


@pytest.fixture()
def token_repo(
    qdrant_container: QdrantContainer, event_loop: asyncio.AbstractEventLoop,
) -> Generator[QdrantRepository, None, None]:
    """The reference project in a real Qdrant, indexed the way the writer indexes it."""
    client = AsyncQdrantClient(
        host=qdrant_container.get_container_host_ip(),
        port=int(qdrant_container.get_exposed_port(6333)),
    )
    repo = QdrantRepository(client=client)

    event_loop.run_until_complete(client.create_collection(
        collection_name=COLLECTION,
        vectors_config=VectorParams(size=_DUMMY_DIM, distance=Distance.COSINE),
    ))
    # The real index configuration, from the real code path.
    event_loop.run_until_complete(repo.ensure_text_index(COLLECTION))

    points = []
    for index, node in enumerate(_analysed()):
        payload: dict[str, Any] = {
            "fqn": node.fqn,
            "project_id": PROJECT_ID,
            # `properties["name"]`, NOT `node.name`. The attribute is empty on every node the
            # plugins produce (measured: 0 of 183 for this fixture, 113 of 183 carry the
            # property), and reading the empty one silently sent `search_tokens` down its
            # FQN-tail fallback — i.e. measured a column built from path scaffolding, which is
            # exactly the structural noise AM-13.1.b removed by reading the name. A first run
            # of this file did that and its numbers were wrong.
            "name": (node.properties or {}).get("name") or "",
        }
        # The production STAMPING, not just its derivation. Calling `search_tokens` and
        # assigning one field by hand is what this harness did before, and it left every long
        # query — routed to the prefix field — matching nothing in a corpus that had it.
        stamp_search_tokens(payload)
        points.append(PointStruct(id=index, vector=[0.0], payload=payload))

    event_loop.run_until_complete(
        client.upsert(collection_name=COLLECTION, points=points, wait=True),
    )
    yield repo
    event_loop.run_until_complete(client.delete_collection(COLLECTION))
    event_loop.run_until_complete(client.close())


def _lexical_rank(
    repo: Neo4jRepository, loop: asyncio.AbstractEventLoop, question: str,
) -> list[str]:
    found = loop.run_until_complete(
        search_entities(repo, project_id=PROJECT_ID, query=question, limit=FETCH_LIMIT),
    )
    return [str(row["fqn"]) for row in found["results"]]


def _token_rank(
    repo: QdrantRepository, loop: asyncio.AbstractEventLoop, question: str,
) -> list[str]:
    rows = loop.run_until_complete(
        repo.text_search(COLLECTION, question, project_id=PROJECT_ID, limit=FETCH_LIMIT),
    )
    return [str(row.get("fqn") or "") for row in rows]


def _score(
    ranked_by_question: dict[str, list[str]], corpus: Any,
) -> tuple[Any, dict[str, QuestionScore]]:
    scores = [
        score_question(
            question_id=q.id,
            ranked=ranked_by_question[q.id],
            gold=q.gold,
            ks=corpus.ks,
            kind=q.kind,
        )
        for q in corpus.questions
    ]
    return aggregate(scores), {s.question_id: s for s in scores}


class TestTheTokenColumnAndTheFusion:
    def test_the_token_index_is_populated_at_all(
        self, token_repo: QdrantRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """A column measured against an empty index would read as "the token path is useless"
        when it means "the seeding is broken" — the two are indistinguishable downstream."""
        rows = event_loop.run_until_complete(
            token_repo.text_search(COLLECTION, "repository", project_id=PROJECT_ID, limit=5),
        )
        assert rows, "the token index returned nothing for a term the fixture certainly has"

    def test_three_columns_are_measured_and_printed(
        self,
        seeded_graph: Neo4jRepository,
        token_repo: QdrantRepository,
        event_loop: asyncio.AbstractEventLoop,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        corpus = load_corpus(CORPUS_PATH)

        lexical: dict[str, list[str]] = {}
        tokens: dict[str, list[str]] = {}
        fused: dict[str, list[str]] = {}
        for question in corpus.questions:
            lexical[question.id] = _lexical_rank(
                seeded_graph, event_loop, question.question,
            )
            tokens[question.id] = _token_rank(token_repo, event_loop, question.question)
            fused[question.id] = rrf_fuse([lexical[question.id], tokens[question.id]])

        lex_summary, lex_by_q = _score(lexical, corpus)
        tok_summary, tok_by_q = _score(tokens, corpus)
        fus_summary, fus_by_q = _score(fused, corpus)

        out_dir = Path(os.environ.get("AI_COUNCIL_BENCHMARK_DIR", ".benchmarks/retrieval"))
        out_dir.mkdir(parents=True, exist_ok=True)
        for name, by_q in {
            "token": tok_by_q,
            "lexical_plus_token_rrf": fus_by_q,
        }.items():
            write_run(
                out_dir / f"python_clean_arch_{name}.ndjson",
                RunMeta(
                    corpus=corpus.name,
                    adapter=name,
                    project=PROJECT_ID,
                    executor="qdrant text index (whitespace tokenizer, min_token_len=1)",
                    started_at="reference-run",
                ),
                list(by_q.values()),
            )

        with capsys.disabled():
            print("\n--- lexical vs token vs RRF fusion ---")
            print(f"{'metric':<12}{'lexical':>10}{'token':>10}{'fused':>10}")
            for k in sorted(lex_summary.recall_at):
                print(
                    f"recall@{k:<6}{lex_summary.recall_at[k]:>10.3f}"
                    f"{tok_summary.recall_at[k]:>10.3f}{fus_summary.recall_at[k]:>10.3f}",
                )
            print(
                f"{'MRR':<12}{lex_summary.mrr or 0:>10.3f}"
                f"{tok_summary.mrr or 0:>10.3f}{fus_summary.mrr or 0:>10.3f}",
            )
            print("\nper question (MRR):")
            for question in corpus.questions:
                qid = question.id
                print(
                    f"  {qid:<28}{lex_by_q[qid].mrr:>8.3f}"
                    f"{tok_by_q[qid].mrr:>8.3f}{fus_by_q[qid].mrr:>8.3f}",
                )

        # The two facts the decision rests on. Both are recorded as assertions so that a
        # future improvement to the token path FAILS here and forces the decision to be
        # re-read, rather than leaving a stale "do not fuse" in a document nobody opens.
        widest = max(lex_summary.recall_at)
        assert tok_summary.recall_at[widest] < lex_summary.recall_at[widest], (
            "the token column is no longer materially weaker than the lexical one on this "
            "corpus — re-read AM-13.2.b before keeping the no-fusion decision"
        )
        assert fus_summary.recall_at[widest] <= lex_summary.recall_at[widest], (
            "fusion now matches or beats the lexical column — the measurement that justified "
            "not fusing no longer holds, so decide again with these numbers"
        )
        # The lexical column must stay saturated; if it regresses, the comparison above is
        # measuring a broken retriever rather than the fusion question.
        assert lex_summary.recall_at[widest] == pytest.approx(1.0), (
            "the lexical column regressed — fix that before reading anything else here"
        )
