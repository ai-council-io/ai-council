"""Precision of the knowledge listing, measured (AF-30, AM-8).

`list_knowledge(name_match=…)` is the surface an agent reaches FIRST — the KB-first gate makes
it the opening call of a turn — and until this file existed no column of the AM-8 scorecard
touched it. The code-retrieval corpus measures `search_entities` over code FQNs. That gap is
precisely why AF-30 survived a green benchmark: on the live base a two-word query answered with
seven entries, none of which contained both words, while `recall@10 = 1.000` was true and
irrelevant.

## Why precision and not recall

This listing has no relevance rank — recency is its declared contract, read newest-first by
the UI, the curator and `brief_me_on`. On a ranked surface a false positive is something sorted
low; here it is something printed INSTEAD of the answer. So the numbers that matter are
precision and the position of the first true hit, and the corpus seeds its decoys LAST so
recency puts them above the answer, exactly as a live base does to any entry older than the
noise around it.

## The A/B is against the predicate as it shipped

The "before" column is not a guess: it runs the AM-4.2 predicate verbatim (`any(term IN
$name_terms …)` over the flat expansion) against the same seeded entries, so the table shows
what changed and the control question shows what did not. A benchmark whose "before" column
cannot fail proves nothing.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Generator
from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
from ai_council_eval.corpus import Corpus, load_corpus, verify_gold_exists
from ai_council_eval.scoring import aggregate, precision_at_k, score_question
from graph_service.domain import visibility
from graph_service.domain.knowledge.entries import create_knowledge
from graph_service.domain.knowledge.listing import (
    LIST_TITLE_FILTER_SUBJECT,
    _build_list_knowledge_cypher,
    list_knowledge,
)
from graph_service.domain.query_expansion import (
    expand_query,
    positional_match_predicate,
)
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

CORPUS_PATH = (
    Path(__file__).parent.parent / "reference" / "corpora"
    / "knowledge_listing_precision.json"
)
PROJECT_ID = "kb-listing"

#: The window the listing is asked for. Larger than the biggest k in the corpus so the corpus
#: is not silently capped by the request size.
FETCH_LIMIT = 30

#: The precision the conjunction must reach on the questions that name two words. Not a floor
#: set below the measured value like the aggregate ones: on this corpus every returned row
#: either carries both words or is a defect, so anything under 1.0 IS the bug.
REQUIRED_MULTIWORD_PRECISION = 1.0

#: Questions whose answer cannot drift with data: they name two words, and a title lacking one
#: of them is never an answer to them.
MULTIWORD = ("q-multiword-response-budget", "q-multiword-council-agent")

#: The control question. One word has no conjunction and no looser reading, so before and
#: after must agree ROW FOR ROW — a fix that reorders this has changed a listing whose callers
#: read it as chronological.
CONTROL = "q-single-word-budget"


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


def _corpus() -> Corpus:
    return load_corpus(CORPUS_PATH)


def _corpus_entries() -> list[dict[str, Any]]:
    """The entries the corpus declares, in the order it declares them."""
    payload = json.loads(CORPUS_PATH.read_text(encoding="utf-8"))
    entries = payload.get("entries")
    assert isinstance(entries, list) and entries, "the corpus declares no entries to seed"
    return entries


@pytest.fixture()
def seeded_kb(
    graph_repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
) -> Generator[tuple[Neo4jRepository, frozenset[str]], None, None]:
    """Seed the corpus entries through the REAL writer, then fix their recency.

    Written with `create_knowledge` rather than raw upserts so the nodes have the shape the
    product actually stores — a fixture that hand-builds properties measures the fixture.

    The timestamps are then stamped explicitly, ascending in corpus order, because the
    ordering under test must not depend on how fast a loop runs. The corpus lists the answers
    first and the decoys last, so after this the decoys are the NEWEST entries and recency
    alone would print them above the answer.
    """
    titles: list[str] = []
    for index, entry in enumerate(_corpus_entries()):
        title = str(entry["title"])
        event_loop.run_until_complete(
            create_knowledge(
                graph_repo,
                PROJECT_ID,
                str(entry.get("type") or "note"),
                title,
                content=f"Seeded by {CORPUS_PATH.name} as: {entry.get('_role', '')}",
            ),
        )
        stamp = f"2026-01-{index + 1:02d}T00:00:00+00:00"
        event_loop.run_until_complete(
            graph_repo.query(
                "MATCH (k:KnowledgeEntry {project_id: $pid, title: $title}) "
                "SET k.created_at = $stamp, k.updated_at = $stamp",
                pid=PROJECT_ID, title=title, stamp=stamp,
            ),
        )
        titles.append(title)
    yield graph_repo, frozenset(titles)
    event_loop.run_until_complete(graph_repo.query("MATCH (n) DETACH DELETE n"))


async def _titles_now(repo: Neo4jRepository, query: str) -> list[str]:
    """The listing as the product answers it today: the real read path, titles in order."""
    result = await list_knowledge(
        repo, PROJECT_ID, name_match=query, limit=FETCH_LIMIT,
    )
    return [str(e["title"]) for e in result["entries"]]


async def _titles_as_am_4_2_shipped(repo: Neo4jRepository, query: str) -> list[str]:
    """The listing under the ORIGINAL predicate: any flat expanded term matches.

    Reconstructed here rather than kept behind a flag in production code — a legacy mode nobody
    uses is a second behaviour to maintain, and the only thing it is needed for is this table.

    The splice target is built from the product's own subject, not restated: restated as
    `toLower(k.title)` it silently stopped matching once former titles joined the filter. The
    legacy side stays `k.title` on purpose — that is the predicate as AM-4.2 shipped it, and
    the seeded entries carry no former titles, so the comparison is unaffected.
    """
    page, _count = _build_list_knowledge_cypher(
        entry_type="", include_deleted=False, name_match=query,
        tags=[], since="", limit=FETCH_LIMIT, offset=0,
    )
    legacy = page.replace(
        positional_match_predicate(LIST_TITLE_FILTER_SUBJECT),
        "any(term IN $name_terms WHERE toLower(k.title) CONTAINS term)",
    )
    assert "$name_terms" in legacy, "the legacy predicate was not spliced in"
    rows = await repo.query(
        legacy,
        # The choice of each row's text and the supersession beside it name the scope's parameters (BR-4.4): a
        # reader with no line, whose text is the head.
        **visibility.ReadScope().params(),
        pid=PROJECT_ID,
        uid="",
        name_terms=[term.lower() for term in expand_query(query)],
    )
    return [str(row["title"]) for row in rows]


@pytest.mark.integration
class TestTheCorpusItself:
    def test_the_corpus_loads(self) -> None:
        corpus = _corpus()
        assert corpus.questions
        assert corpus.ks

    def test_every_gold_title_exists_in_the_seeded_base(
        self, seeded_kb: tuple[Neo4jRepository, frozenset[str]],
    ) -> None:
        """A mistyped gold title scores 0 on every run and looks like a retrieval failure."""
        _repo, titles = seeded_kb
        missing = verify_gold_exists(_corpus(), titles)
        assert missing == {}, (
            "gold titles that were never seeded: "
            + json.dumps({q: sorted(ids) for q, ids in missing.items()}, indent=2)
        )

    def test_the_decoys_really_are_newer_than_the_answers(
        self,
        seeded_kb: tuple[Neo4jRepository, frozenset[str]],
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """Without this the whole corpus is toothless — recency has to fight the answer."""
        repo, _titles = seeded_kb
        rows = event_loop.run_until_complete(
            repo.query(
                "MATCH (k:KnowledgeEntry {project_id: $pid}) "
                "RETURN k.title AS title ORDER BY k.updated_at DESC",
                pid=PROJECT_ID,
            ),
        )
        newest = str(rows[0]["title"])
        assert newest == "The agent settles a sign-in card from history"
        answers = {
            "Response budget for the curator page",
            "The response budget is per surface, not per tool",
        }
        answer_positions = [i for i, r in enumerate(rows) if str(r["title"]) in answers]
        assert min(answer_positions) > 0, (
            "an answer is the newest entry, so recency alone would have looked correct"
        )


@pytest.mark.integration
class TestTheConjunctionIsWhatMakesTheListingPrecise:
    def test_only_titles_carrying_every_word_come_back(
        self,
        seeded_kb: tuple[Neo4jRepository, frozenset[str]],
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """The property, stated over the returned rows rather than over a list of cases."""
        repo, _titles = seeded_kb
        for question in _corpus().questions:
            words = question.question.lower().split()
            if len(words) < 2:
                continue
            titles = event_loop.run_until_complete(_titles_now(repo, question.question))
            assert titles, f"{question.id}: the answer vanished entirely"
            for title in titles:
                lowered = title.lower()
                missing = [w for w in words if w not in lowered]
                assert not missing, (
                    f"{question.id}: {title!r} came back without {missing} — "
                    "a one-word match printed as an answer to a two-word question"
                )

    def test_precision_at_5_is_perfect_on_the_two_word_questions(
        self,
        seeded_kb: tuple[Neo4jRepository, frozenset[str]],
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        repo, _titles = seeded_kb
        by_id = {q.id: q for q in _corpus().questions}
        for question_id in MULTIWORD:
            question = by_id[question_id]
            titles = event_loop.run_until_complete(_titles_now(repo, question.question))
            assert precision_at_k(titles, question.gold, 5) == REQUIRED_MULTIWORD_PRECISION

    def test_the_original_predicate_fails_the_same_assertion(
        self,
        seeded_kb: tuple[Neo4jRepository, frozenset[str]],
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """The control the plan requires: a probe with no failing case proves nothing.

        This is the defect, reproduced against a real Neo4j — the shipped predicate answers
        `response budget` with entries about budgets, and the answer is not even first.
        """
        repo, _titles = seeded_kb
        question = {q.id: q for q in _corpus().questions}["q-multiword-response-budget"]
        legacy = event_loop.run_until_complete(
            _titles_as_am_4_2_shipped(repo, question.question),
        )
        assert precision_at_k(legacy, question.gold, 5) < REQUIRED_MULTIWORD_PRECISION
        assert legacy[0] not in question.gold, (
            "the shipped predicate happened to put an answer first, so this corpus no "
            "longer reproduces the defect it was written for"
        )

    def test_the_recall_the_split_was_added_for_survives(
        self,
        seeded_kb: tuple[Neo4jRepository, frozenset[str]],
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """`council agent` must still reach `CouncilAgentService` — code has no spaces."""
        repo, _titles = seeded_kb
        titles = event_loop.run_until_complete(_titles_now(repo, "council agent"))
        assert titles == ["CouncilAgentService bootstraps from the VM image"]

    def test_the_abbreviation_acceptance_pair_still_holds(
        self,
        seeded_kb: tuple[Neo4jRepository, frozenset[str]],
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """AM-4.2's own acceptance: `k8s` finds the entry that says `kubernetes`."""
        repo, _titles = seeded_kb
        titles = event_loop.run_until_complete(_titles_now(repo, "k8s"))
        assert "Kubernetes manifests live in infrastructure/helm" in titles


@pytest.mark.integration
class TestWhatMustNotHaveChanged:
    def test_the_single_word_control_question_is_answered_identically(
        self,
        seeded_kb: tuple[Neo4jRepository, frozenset[str]],
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """Row for row, in the same order: one word has no looser reading to differ from."""
        repo, _titles = seeded_kb
        question = {q.id: q for q in _corpus().questions}[CONTROL]
        now = event_loop.run_until_complete(_titles_now(repo, question.question))
        before = event_loop.run_until_complete(
            _titles_as_am_4_2_shipped(repo, question.question),
        )
        assert now == before
        assert set(now) == set(question.gold)

    def test_the_listing_is_still_newest_first(
        self,
        seeded_kb: tuple[Neo4jRepository, frozenset[str]],
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """Recency is the contract; the repair was the filter, not the order."""
        repo, _titles = seeded_kb
        titles = event_loop.run_until_complete(_titles_now(repo, "budget"))
        assert titles == [
            "Budget enforcement architecture, two layers",
            "Turn budget measures silence, not lifetime",
            "The response budget is per surface, not per tool",
            "Response budget for the curator page",
        ]


@pytest.mark.integration
class TestAnEmptyPageExplainsItself:
    def test_it_reports_how_much_a_looser_reading_would_have_found(
        self,
        seeded_kb: tuple[Neo4jRepository, frozenset[str]],
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """Against a real database, because the hint is a second query, not a computation."""
        repo, _titles = seeded_kb
        result = event_loop.run_until_complete(
            list_knowledge(repo, PROJECT_ID, name_match="response cache", limit=20),
        )
        assert result["entries"] == []
        assert result["partial_total"] == 3, (
            "three seeded titles carry 'response'; the hint must count them under the "
            "same filters as the page"
        )
        assert result["name_words"] == ["response", "cache"]

    def test_a_query_nothing_matches_at_all_stays_silent(
        self,
        seeded_kb: tuple[Neo4jRepository, frozenset[str]],
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        repo, _titles = seeded_kb
        result = event_loop.run_until_complete(
            list_knowledge(repo, PROJECT_ID, name_match="frobnicator widget", limit=20),
        )
        assert "partial_total" not in result


@pytest.mark.integration
class TestTheRun:
    def test_the_run_prints_the_table(
        self,
        seeded_kb: tuple[Neo4jRepository, frozenset[str]],
        event_loop: asyncio.AbstractEventLoop,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """The acceptance of a benchmark block: numbers, without manual interpretation."""
        repo, _titles = seeded_kb
        corpus = _corpus()
        rows: list[str] = []
        scores_now = []
        scores_before = []
        for question in corpus.questions:
            now = event_loop.run_until_complete(_titles_now(repo, question.question))
            before = event_loop.run_until_complete(
                _titles_as_am_4_2_shipped(repo, question.question),
            )
            score_now = score_question(question.id, now, question.gold, corpus.ks, question.kind)
            score_before = score_question(
                f"{question.id}~before", before, question.gold, corpus.ks, question.kind,
            )
            scores_now.append(score_now)
            scores_before.append(score_before)
            rows.append(
                f"{question.id:<32} {question.kind:<11} "
                f"P@5 {precision_at_k(before, question.gold, 5):.3f}→"
                f"{precision_at_k(now, question.gold, 5):.3f}  "
                f"R@10 {score_before.recall_at[10]:.3f}→{score_now.recall_at[10]:.3f}  "
                f"MRR {score_before.mrr:.3f}→{score_now.mrr:.3f}  "
                f"rows {score_before.returned}→{score_now.returned}"
            )
        before_summary = aggregate(scores_before)
        now_summary = aggregate(scores_now)
        mean_precision_before = sum(
            precision_at_k(
                event_loop.run_until_complete(
                    _titles_as_am_4_2_shipped(repo, q.question),
                ), q.gold, 5,
            )
            for q in corpus.questions
        ) / len(corpus.questions)
        mean_precision_now = sum(
            precision_at_k(
                event_loop.run_until_complete(_titles_now(repo, q.question)), q.gold, 5,
            )
            for q in corpus.questions
        ) / len(corpus.questions)

        with capsys.disabled():
            print(f"\n{corpus.name} — AM-4.2 predicate → AF-30 conjunction")
            for row in rows:
                print("  " + row)
            print(
                f"  mean P@5 {mean_precision_before:.3f}→{mean_precision_now:.3f}   "
                f"mean R@10 {before_summary.recall_at[10]:.3f}→"
                f"{now_summary.recall_at[10]:.3f}   "
                f"mean MRR {(before_summary.mrr or 0):.3f}→{(now_summary.mrr or 0):.3f}",
            )

        # Precision rises and recall does not fall: the two halves of the claim, together,
        # because either alone is easy to get by breaking the other.
        assert mean_precision_now > mean_precision_before
        assert (now_summary.recall_at[10] or 0) >= (before_summary.recall_at[10] or 0)
        assert (now_summary.mrr or 0) >= (before_summary.mrr or 0)
