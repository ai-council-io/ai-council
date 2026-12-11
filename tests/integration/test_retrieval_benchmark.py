"""The retrieval benchmark, run as an integration test (AM-8.1.b).

Acceptance for the parent block: a run prints numbers and needs no manual interpretation.

## Why this is a test rather than a script

A benchmark nobody runs rots, and this repository already holds the proof: the previous
harness in `.benchmarks/skill-evals/` printed `Pass Rate 0% ± 0%` over intact per-run data
for months because its aggregator never ingested the rows, and nothing complained. A script
you must remember to run has no one to complain to.

As a test it runs on every integration pass, against `tests/reference/projects/python_clean_arch`
— which is in git, so the corpus, the code under measurement and the numbers are all
reproducible by any reader. That is what makes the resulting scorecard falsifiable.

## The gate is a regression floor, not a target

A hard "recall@5 >= 0.62" is the standard way a quality gate dies: set high it flakes and
gets deleted by the first irritated commit, set low it catches nothing. So the assertions
here are of two kinds:

1. **Per-question floors** on questions with an unambiguous answer — an exact-name search
   must still find the thing it names. These cannot drift.
2. **An aggregate floor** set BELOW the measured value with room to spare, whose job is to
   catch a collapse (a broken cypher, a lost expansion) rather than to certify quality.

## What this does NOT measure, said here rather than discovered later

The reference project is a small hand-written fixture, not real code, and the graph it is
scored against carries **no embeddings** — the pipeline test seeds Neo4j only. So this
measures the LEXICAL path on synthetic code. Numbers about retrieval quality on real
projects belong to AM-8.2's scorecard with its own corpus; conflating the two would be
exactly the "apples vs oranges" the roadmap warns about.
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import Generator
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest
from ai_council_eval.adapters import GrepFile, grep_rank
from ai_council_eval.corpus import load_corpus, verify_gold_exists
from ai_council_eval.run_record import RunMeta, write_run
from ai_council_eval.scoring import QuestionScore, Summary, aggregate, score_question
from ai_council_plugins.runner import run_analysis
from analysis_worker.serialization import stringify_properties
from graph_service.domain.search import search_entities
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

_REFERENCE = Path(__file__).parent.parent / "reference"
PROJECT_DIR = _REFERENCE / "projects" / "python_clean_arch"
CORPUS_PATH = _REFERENCE / "corpora" / "python_clean_arch_retrieval.json"
PROJECT_ID = "bookshop"

#: The window the retriever is asked for. Larger than the biggest k so the corpus's own
#: recall@10 is not silently capped by the request size — a benchmark that limits the
#: retriever below its own reporting window measures the harness, not the retriever.
FETCH_LIMIT = 30

#: Aggregate collapse floors. Deliberately well below the measured values (recorded in the
#: progress file) — their job is to catch a broken cypher or a lost expansion, not to
#: certify quality. Raising them to "just below current" is how a gate starts flaking.
MIN_RECALL_AT_10 = 0.50
MIN_MRR = 0.50

#: A PER-QUESTION floor, added because the aggregate one demonstrably does not do this job.
#: The first version of the AM-4.8 ranking fix dropped `q-persistence-module` from recall@10
#: 0.750 to 0.250 while the AGGREGATE recall@10 stayed at 0.900 — comfortably above the
#: collapse floor. I caught it by reading the per-question table, not by a failing test.
#: A single question losing three quarters of its gold is a regression whether or not the
#: mean absorbs it.
MIN_PER_QUESTION_RECALL_AT_10 = 0.50

#: Questions whose answer is unambiguous: the search names a thing, the thing must come
#: back. These are the assertions that cannot drift with data or model changes.
MUST_HIT_AT_1 = ("q-exact-book-repository", "q-exact-create-order")


@pytest.fixture()
def event_loop() -> Generator[asyncio.AbstractEventLoop, None, None]:
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


@pytest.fixture()
def graph_repo(
    neo4j_container: Neo4jContainer, event_loop: asyncio.AbstractEventLoop,
) -> Generator[Neo4jRepository, None, None]:
    uri = neo4j_container.get_connection_url()
    driver = AsyncGraphDatabase.driver(uri, auth=("neo4j", "password"))
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        yield repo
    event_loop.run_until_complete(repo.close())


@pytest.fixture()
def grep_files() -> list[GrepFile]:
    """The reference project as the grep baseline sees it: files, text, and what they define.

    Built from the SAME analysis run that seeds the graph, so both adapters answer from one
    description of one project. Reading the files off disk separately would let the two
    columns drift apart without anyone noticing.
    """
    results = run_analysis(PROJECT_DIR, PROJECT_ID, ["python"])
    file_fqn_by_path: dict[str, str] = {}
    for layer_result in results.values():
        for node in (layer_result.nodes if layer_result and layer_result.nodes else []):
            if node.label == "File":
                # `bookshop::file/src/...` -> `src/...`
                file_fqn_by_path[node.fqn.split("::", 1)[-1].split("/", 1)[-1]] = node.fqn

    defines: dict[str, list[str]] = {}
    for layer_result in results.values():
        for edge in (layer_result.edges if layer_result and layer_result.edges else []):
            if edge.edge_type == "DEFINES":
                defines.setdefault(edge.source_fqn, []).append(edge.target_fqn)

    files: list[GrepFile] = []
    for rel_path, fqn in sorted(file_fqn_by_path.items()):
        on_disk = PROJECT_DIR / rel_path
        try:
            text = on_disk.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            # A binary or unreadable file is still greppable by NAME, so it stays in the
            # list with empty text rather than being dropped — dropping it would silently
            # shrink the baseline's reach.
            text = ""
        files.append(
            GrepFile(
                path=rel_path, fqn=fqn, text=text,
                defines=tuple(sorted(defines.get(fqn, ()))),
            ),
        )
    return files


@pytest.fixture()
def seeded_graph(
    graph_repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
) -> Generator[tuple[Neo4jRepository, frozenset[str]], None, None]:
    """Analyse the reference project into Neo4j and yield the repo plus every stored FQN.

    The FQN set is what makes gold verification free: the same run that seeds the graph
    knows exactly which ids exist, so a typo in the corpus is caught here instead of
    scoring 0 forever and reading as a retrieval failure.
    """
    results = run_analysis(PROJECT_DIR, PROJECT_ID, ["python"])
    stored: set[str] = set()
    for layer_result in results.values():
        if not layer_result or not layer_result.nodes:
            continue
        for node in layer_result.nodes:
            # As the product stores it: the one serializer the analysis writes through, which encodes
            # lists and maps (L9 `offenders`) that Neo4j would refuse raw.
            props: dict[str, object] = dict(stringify_properties(node.properties))
            props["project_id"] = PROJECT_ID
            event_loop.run_until_complete(
                graph_repo.upsert_node(label=node.label, fqn=node.fqn, properties=props),
            )
            stored.add(node.fqn)
    yield graph_repo, frozenset(stored)
    event_loop.run_until_complete(graph_repo.query("MATCH (n) DETACH DELETE n"))


@pytest.mark.integration
class TestTheCorpusItself:
    def test_the_corpus_loads(self) -> None:
        corpus = load_corpus(CORPUS_PATH)
        assert corpus.questions
        assert corpus.ks

    def test_every_gold_id_exists_in_the_analysed_project(
        self, seeded_graph: tuple[Neo4jRepository, frozenset[str]],
    ) -> None:
        """A mistyped gold id scores 0 on every run and looks like the retriever missing it.

        This is the check that keeps the corpus honest, and it is why the corpus is written
        against a project that is in git: the ground truth is reproducible.
        """
        _repo, stored = seeded_graph
        corpus = load_corpus(CORPUS_PATH)
        missing = verify_gold_exists(corpus, stored)
        assert missing == {}, (
            "gold ids that do not exist in the analysed project: "
            + json.dumps({q: sorted(ids) for q, ids in missing.items()}, indent=2)
        )


@pytest.mark.integration
class TestTheRun:
    """One run, scored, written as NDJSON, then asserted against."""

    def _run(
        self,
        seeded: tuple[Neo4jRepository, frozenset[str]],
        loop: asyncio.AbstractEventLoop,
    ) -> tuple[Summary, dict[str, QuestionScore], Path]:
        repo, _stored = seeded
        corpus = load_corpus(CORPUS_PATH)

        scores = []
        for question in corpus.questions:
            found = loop.run_until_complete(
                search_entities(
                    repo, project_id=PROJECT_ID, query=question.question, limit=FETCH_LIMIT,
                ),
            )
            ranked = [str(row["fqn"]) for row in found["results"]]
            scores.append(
                score_question(
                    question_id=question.id,
                    ranked=ranked,
                    gold=question.gold,
                    ks=corpus.ks,
                    kind=question.kind,
                ),
            )

        # Run material — not documentation, not a fixture. `.benchmarks/` is gitignored on
        # purpose; only the corpus and this test are tracked.
        out_dir = Path(
            os.environ.get("AI_COUNCIL_BENCHMARK_DIR", ".benchmarks/retrieval"),
        )
        out_dir.mkdir(parents=True, exist_ok=True)
        path = out_dir / "python_clean_arch_lexical.ndjson"
        write_run(
            path,
            RunMeta(
                corpus=corpus.name,
                adapter="lexical-graph",
                project=PROJECT_ID,
                # The executor is the code path under measurement, because there is no
                # model in this adapter. The field exists because the previous harness's
                # runs are irreproducible for exactly one reason: it recorded nothing.
                executor="graph_service.domain.search.search_entities",
                started_at="reference-run",
            ),
            scores,
        )
        return aggregate(scores), {s.question_id: s for s in scores}, path

    def test_the_run_prints_numbers_that_need_no_interpretation(
        self,
        seeded_graph: tuple[Neo4jRepository, frozenset[str]],
        event_loop: asyncio.AbstractEventLoop,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """The block's acceptance, asserted as a property of the output."""
        summary, by_id, path = self._run(seeded_graph, event_loop)

        with capsys.disabled():
            print(f"\n--- retrieval benchmark: {path} ---")
            print(f"questions: {summary.questions}  duplicates: {summary.duplicates}")
            for k in sorted(summary.recall_at):
                print(f"recall@{k}: {summary.recall_at[k]:.3f}")
            print(f"MRR:       {summary.mrr:.3f}")
            for score in sorted(by_id.values(), key=lambda s: s.mrr):
                print(
                    f"  {score.question_id:<28} {score.kind:<14} "
                    f"mrr={score.mrr:.3f} r@10={score.recall_at[10]:.3f} "
                    f"returned={score.returned}",
                )

        assert summary.questions > 0
        assert summary.mrr is not None
        assert set(summary.recall_at) == {1, 5, 10}

    def test_an_unambiguous_name_search_still_finds_what_it_names(
        self,
        seeded_graph: tuple[Neo4jRepository, frozenset[str]],
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """The assertions that cannot drift: a floor tied to meaning, not to a measurement."""
        _summary, by_id, _path = self._run(seeded_graph, event_loop)
        for question_id in MUST_HIT_AT_1:
            score = by_id[question_id]
            assert score.mrr == 1.0, (
                f"{question_id}: an exact-name search no longer returns the named entity "
                f"first (mrr={score.mrr})"
            )

    def test_the_aggregate_has_not_collapsed(
        self,
        seeded_graph: tuple[Neo4jRepository, frozenset[str]],
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """A collapse floor, deliberately far below the measured value.

        Its job is a broken cypher or a lost query expansion, not certifying quality.
        """
        summary, _by_id, _path = self._run(seeded_graph, event_loop)
        assert summary.recall_at[10] >= MIN_RECALL_AT_10, (
            f"recall@10 collapsed to {summary.recall_at[10]:.3f}"
        )
        assert summary.mrr is not None
        assert summary.mrr >= MIN_MRR, f"MRR collapsed to {summary.mrr:.3f}"

    def test_no_single_question_lost_most_of_its_gold(
        self,
        seeded_graph: tuple[Neo4jRepository, frozenset[str]],
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """The gate the aggregate floor cannot provide.

        A mean over ten questions absorbs one question collapsing; this does not. See
        `MIN_PER_QUESTION_RECALL_AT_10` for the regression that proved it necessary.
        """
        _summary, by_id, _path = self._run(seeded_graph, event_loop)
        sunk = {
            qid: score.recall_at[10]
            for qid, score in by_id.items()
            if score.recall_at[10] < MIN_PER_QUESTION_RECALL_AT_10
        }
        assert sunk == {}, f"questions that lost most of their gold: {sunk}"

    def test_the_written_summary_can_be_recomputed_from_its_own_rows(
        self,
        seeded_graph: tuple[Neo4jRepository, frozenset[str]],
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """The property that separates a measurement from a claim, checked on a real run."""
        from ai_council_eval.run_record import read_run

        _summary, _by_id, path = self._run(seeded_graph, event_loop)
        read_run(path, verify=True)


@pytest.mark.integration
class TestTwoAdaptersOnOneCorpus:
    """AM-8.2.a: the same questions answered two ways, in one report.

    The third column (pure vector) is deliberately absent rather than faked. The embedding
    model lives only inside the vector-service image (`/opt/fastembed_cache`, baked in so the
    build never reaches HuggingFace), and a deterministic stub embedder would produce a column
    that measures nothing while looking exactly like a measurement. It is AM-8.2.b, and the
    scorecard says so.
    """

    def _score_grep(
        self, corpus_path: Path, files: list[GrepFile],
    ) -> list[QuestionScore]:
        corpus = load_corpus(corpus_path)
        return [
            score_question(
                question_id=q.id,
                ranked=grep_rank(q.question, files),
                gold=q.gold,
                ks=corpus.ks,
                kind=q.kind,
            )
            for q in corpus.questions
        ]

    def test_both_adapters_produce_comparable_columns(
        self,
        seeded_graph: tuple[Neo4jRepository, frozenset[str]],
        grep_files: list[GrepFile],
        event_loop: asyncio.AbstractEventLoop,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """The block's acceptance: one corpus, several adapters, numbers side by side."""
        lexical, lex_by_id, _path = TestTheRun()._run(seeded_graph, event_loop)  # noqa: SLF001
        grep_scores = self._score_grep(CORPUS_PATH, grep_files)
        grep = aggregate(grep_scores)
        grep_by_id = {s.question_id: s for s in grep_scores}

        out_dir = Path(os.environ.get("AI_COUNCIL_BENCHMARK_DIR", ".benchmarks/retrieval"))
        out_dir.mkdir(parents=True, exist_ok=True)
        write_run(
            out_dir / "python_clean_arch_grep.ndjson",
            RunMeta(
                corpus=load_corpus(CORPUS_PATH).name,
                adapter="grep",
                project=PROJECT_ID,
                executor="ai_council_eval.adapters.grep_rank",
                started_at="reference-run",
            ),
            grep_scores,
        )

        with capsys.disabled():
            print("\n--- two adapters, one corpus ---")
            print(f"{'metric':<14}{'grep':>10}{'lexical-graph':>16}")
            for k in sorted(lexical.recall_at):
                print(
                    f"recall@{k:<8}{grep.recall_at[k]:>10.3f}{lexical.recall_at[k]:>16.3f}",
                )
            assert grep.mrr is not None and lexical.mrr is not None
            print(f"{'MRR':<14}{grep.mrr:>10.3f}{lexical.mrr:>16.3f}")
            print(f"\n{'question':<28}{'kind':<15}{'grep r@10':>10}{'lex r@10':>10}")
            for qid in sorted(grep_by_id):
                print(
                    f"{qid:<28}{grep_by_id[qid].kind:<15}"
                    f"{grep_by_id[qid].recall_at[10]:>10.3f}"
                    f"{lex_by_id[qid].recall_at[10]:>10.3f}",
                )

        assert grep.questions == lexical.questions, (
            "the two columns must answer the SAME questions or they are not comparable"
        )
        assert set(grep.recall_at) == set(lexical.recall_at)

    def test_the_baseline_cannot_reach_derived_entities_and_the_report_shows_it(
        self, grep_files: list[GrepFile],
    ) -> None:
        """Stated as an assertion so the ceiling cannot be quietly lost.

        `table/orders` and `aggregate/Order` are produced by analysis and defined by no file.
        A scorecard that dropped such questions to make the columns look alike would be
        comparing the graph path against a straw man.
        """
        ranked = set(grep_rank("orders", grep_files))
        for derived in (f"{PROJECT_ID}::table/orders", f"{PROJECT_ID}::aggregate/Order"):
            assert derived not in ranked, f"grep unexpectedly reached {derived}"
