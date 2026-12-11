"""The token path on IDENTIFIER-shaped queries — the case the prose corpus cannot show
(AM-13.2.b).

Sibling of `test_retrieval_token_fusion.py`, which measures the same three columns on
`python_clean_arch`. That corpus concluded nothing about the token path, for two reasons it
stated itself: it asks prose ("where is the repository for books") while `text_search` needs
EVERY query token to match one identifier, and its fixture is snake_case throughout, so the
camelCase splitting AM-13.1.a exists for never comes into play.

This file asks what the token path is for, against a camelCase codebase:

* `find_by_user_id` where the code says `findByUserId` — a `CONTAINS` cannot match, shared
  tokens can. This is AM-13.1's acceptance in the only form this project's vocabulary holds.
* `create order handler` where the code says `createOrderHandler`.
* `repo` where the code says `repository` — the prefix rule of AM-13.1.b.

Read the sibling's docstring before drawing conclusions from either. In particular its
three-run history: two seeding defects (an always-empty `name` attribute, then duplicate points
per FQN) each moved the numbers more than the algorithm did. Both fixes live in
`token_fusion_harness` and are inherited here rather than re-made.

## These numbers must never be pooled with the prose corpus

The questions are deliberately biased toward the token path — that is what a capability corpus
is for. Averaging the two into one "retrieval quality" figure would be the apples-and-oranges
the roadmap warns about.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Generator
from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
from ai_council_eval.corpus import load_corpus, verify_gold_exists
from ai_council_eval.run_record import RunMeta, write_run
from ai_council_shared.ranking import rrf_fuse
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase
from qdrant_client import AsyncQdrantClient
from vector_service.repository import QdrantRepository

from tests.integration.token_fusion_harness import (
    analysed_nodes,
    lexical_rank,
    print_columns,
    score_all,
    seed_graph,
    seed_tokens,
    token_rank,
)

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer
    from testcontainers.community.qdrant import QdrantContainer

_REFERENCE = Path(__file__).parent.parent / "reference"
PROJECT_DIR = _REFERENCE / "projects" / "ts_clean_arch"
CORPUS_PATH = _REFERENCE / "corpora" / "ts_clean_arch_identifier_retrieval.json"
PROJECT_ID = "ts-bookshop"
LANGUAGE = "typescript"
COLLECTION = "code_elements"

pytestmark = pytest.mark.integration


@pytest.fixture()
def event_loop() -> Generator[asyncio.AbstractEventLoop, None, None]:
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


@pytest.fixture(scope="module")
def nodes() -> list[Any]:
    """The analysis runs once: it is the slowest step and both fixtures need the same nodes."""
    return analysed_nodes(PROJECT_DIR, PROJECT_ID, LANGUAGE)


@pytest.fixture()
def seeded_graph(
    neo4j_container: Neo4jContainer,
    nodes: list[Any],
    event_loop: asyncio.AbstractEventLoop,
) -> Generator[Neo4jRepository, None, None]:
    driver = AsyncGraphDatabase.driver(
        neo4j_container.get_connection_url(), auth=("neo4j", "password"),
    )
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        seed_graph(repo, nodes, PROJECT_ID, event_loop)
        yield repo
        event_loop.run_until_complete(repo.query("MATCH (n) DETACH DELETE n"))
    event_loop.run_until_complete(repo.close())


@pytest.fixture()
def token_repo(
    qdrant_container: QdrantContainer,
    nodes: list[Any],
    event_loop: asyncio.AbstractEventLoop,
) -> Generator[QdrantRepository, None, None]:
    client = AsyncQdrantClient(
        host=qdrant_container.get_container_host_ip(),
        port=int(qdrant_container.get_exposed_port(6333)),
    )
    repo = QdrantRepository(client=client)
    seed_tokens(client, repo, nodes, PROJECT_ID, COLLECTION, event_loop)
    yield repo
    event_loop.run_until_complete(client.delete_collection(COLLECTION))
    event_loop.run_until_complete(client.close())


class TestTheCorpus:
    def test_every_gold_id_exists(self, nodes: list[Any]) -> None:
        """A typo in the gold scores 0 forever and reads as a retrieval failure.

        Verified against the SAME analysis run that seeds both stores, so the check cannot
        drift from what is actually indexed.
        """
        corpus = load_corpus(CORPUS_PATH)
        verify_gold_exists(corpus, {node.fqn for node in nodes})

    def test_the_decisive_question_is_actually_cross_convention(self) -> None:
        """Guards the corpus's own premise: if the code ever gained a `find_by_user_id`, the
        cross-convention question would silently become an exact-name question and the column
        it is meant to separate would stop being separated."""
        corpus = load_corpus(CORPUS_PATH)
        question = next(q for q in corpus.questions if q.id == "q-cross-convention-find-by-user-id")
        assert question.question == "find_by_user_id"
        assert all("findByUserId" in gold for gold in question.gold)


class TestTheColumns:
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
        backoff: dict[str, list[str]] = {}
        for question in corpus.questions:
            lexical[question.id] = lexical_rank(
                seeded_graph, PROJECT_ID, question.question, event_loop,
            )
            tokens[question.id] = token_rank(
                token_repo, PROJECT_ID, COLLECTION, question.question, event_loop,
            )
            fused[question.id] = rrf_fuse([lexical[question.id], tokens[question.id]])
            # The fourth column, and the candidate wiring: the token index is consulted ONLY
            # when the lexical path came back empty. Whatever it does then, it cannot change a
            # question the lexical path already answered — which is the property fusion lacks.
            backoff[question.id] = lexical[question.id] or tokens[question.id]

        lex_summary, lex_by_q = score_all(lexical, corpus)
        tok_summary, tok_by_q = score_all(tokens, corpus)
        fus_summary, fus_by_q = score_all(fused, corpus)
        bak_summary, bak_by_q = score_all(backoff, corpus)

        out_dir = Path(os.environ.get("AI_COUNCIL_BENCHMARK_DIR", ".benchmarks/retrieval"))
        out_dir.mkdir(parents=True, exist_ok=True)
        for name, by_q in {
            "identifier_lexical": lex_by_q,
            "identifier_token": tok_by_q,
            "identifier_rrf": fus_by_q,
            "identifier_backoff": bak_by_q,
        }.items():
            write_run(
                out_dir / f"ts_clean_arch_{name}.ndjson",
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
            print_columns(
                "identifier-shaped queries: lexical vs token vs RRF",
                corpus,
                {
                    "lexical": lex_summary, "token": tok_summary,
                    "fused": fus_summary, "backoff": bak_summary,
                },
                {
                    "lexical": lex_by_q, "token": tok_by_q,
                    "fused": fus_by_q, "backoff": bak_by_q,
                },
            )

        # The corpus exists to answer ONE question: can the token path reach an identifier the
        # lexical path cannot? That is asserted directly, on the question built for it.
        decisive = "q-cross-convention-find-by-user-id"
        assert tok_by_q[decisive].mrr > 0, (
            "the token path missed `find_by_user_id` → `findByUserId`, which is the whole "
            "capability this corpus was written to measure"
        )
        # Decides the WIRING shape, and it is a fact rather than a preference: if the lexical
        # path returns nothing at all for the decisive query, a backoff (consult tokens only
        # when lexical is empty) captures the win without touching any question lexical
        # already answers — and `q-abbrev-repo` shows fusion does touch those (1.000 → 0.143).
        with capsys.disabled():
            print("\nlexical rows returned per question:")
            for question in corpus.questions:
                rows = len(lexical[question.id])
                print(f"  {question.id:<38}{rows:>6}")

        control = "q-camel-exact-find-by-user-id"
        assert tok_by_q[control].mrr > 0, (
            "the token path missed the SAME method typed in the code's own convention, so the "
            "cross-convention result above says nothing about conventions"
        )

        # The wiring decision, asserted rather than argued: backoff must win the question the
        # lexical path cannot answer AND leave every question it can answer untouched. Fusion
        # fails the second half here (q-abbrev-repo goes 1.000 → 0.143), which is what makes
        # this comparison the decision rather than a preference.
        assert bak_by_q[decisive].mrr == pytest.approx(tok_by_q[decisive].mrr)
        for question in corpus.questions:
            if lexical[question.id]:
                assert bak_by_q[question.id].mrr == pytest.approx(
                    lex_by_q[question.id].mrr,
                ), f"{question.id}: backoff altered a question the lexical path answered"
