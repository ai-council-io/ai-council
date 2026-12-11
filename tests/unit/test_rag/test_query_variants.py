"""Query variants and max-score merging (AM-4.4.a).

A question asked in prose retrieves badly against a corpus of identifiers. "How are
conventions delivered to the agent?" carries three question words, a preposition and an
article; the signal is `conventions`, `delivered`, `agent`. So one question becomes
several probes, and their results are merged.

## Rule-based, not an LLM paraphrase

The project's zero-LLM default says retrieval must not call a model on every request, and
a paraphrase would add a network round trip plus a cost to every search. These variants
are derived mechanically — question words dropped, camelCase and snake_case split,
identifiers lifted out — which is testable, free, and deterministic.

Determinism matters beyond cost: an expansion that varies run to run makes any recall
measurement unrepeatable, and AM-4.4's acceptance is a recall comparison.

## Merging takes the MAX, never the sum

The same entity found by three variants is ONE piece of evidence about relevance, seen
three times. Summing rewards it for matching a query the caller never typed, which lets a
generic chunk that weakly matches every variant outrank the exact hit for the real
question. Max keeps each result's best evidence and nothing more.

## The ceiling is a claim about this module, so it is asserted as an equality

`MAX_PROBES` used to be 4 while the module could only ever produce 3, and the test guarding
it asserted `<= 4` on a question that produced 1. Three separate ways of being unable to
fail. The bound is now checked by driving the module to its maximum and comparing with the
imported constant, with a control question that must produce fewer.
"""

from __future__ import annotations

import ast
from dataclasses import fields
from pathlib import Path

import pytest
from ai_council_shared import embedding_model
from ai_council_shared.embedding_model import MULTILINGUAL_E5_LARGE
from ai_council_shared.vector_collections import CODE_ELEMENTS, KNOWLEDGE_COLLECTION
from rag_service.query_variants import (
    MAX_PROBES,
    QueryVariants,
    expand_question,
    merge_by_max_score,
    merge_vector_streams,
)

#: A question that exercises every derivation this module has: interrogative scaffolding to
#: strip, two identifiers to lift, and a calendar phrase to remove.
MAXIMAL_QUESTION = (
    "where is ConventionCheckHandler used and how does store_knowledge relate last week?"
)


class TestReformulations:
    def test_the_original_question_is_always_first(self) -> None:
        """What the caller actually asked outranks anything derived from it."""
        variants = expand_question("How are conventions delivered?")
        assert variants.probes[0] == "How are conventions delivered?"

    def test_question_words_are_dropped_to_leave_the_content(self) -> None:
        variants = expand_question("How are conventions delivered to the agent?")
        keyword_probe = variants.probes[1]
        for noise in ("how", "are", "to", "the"):
            assert noise not in keyword_probe.lower().split()
        assert "conventions" in keyword_probe
        assert "agent" in keyword_probe

    def test_a_question_of_only_stopwords_yields_no_empty_probe(self) -> None:
        """An empty probe matches everything, which is worse than no probe."""
        variants = expand_question("how is it?")
        assert all(probe.strip() for probe in variants.probes)

    def test_an_identifier_keeps_its_case_in_the_keyword_probe(self) -> None:
        """Lowercasing the question flattens `ConventionCheckHandler`.

        To an embedder `conventioncheckhandler` is a different token, and it is no
        longer the identifier the caller typed. Found by reading the probes produced for
        real questions rather than by a test — hence this test.
        """
        variants = expand_question("where is ConventionCheckHandler used?")
        assert "ConventionCheckHandler" in variants.probes[1]

    def test_case_survives_time_phrase_removal_too(self) -> None:
        variants = expand_question("what changed last week in ConventionCheckHandler?")
        assert "ConventionCheckHandler" in variants.probes[1]

    def test_probes_are_deduplicated(self) -> None:
        variants = expand_question("conventions")
        assert len(variants.probes) == len(set(variants.probes))


class TestTheCeilingIsReachable:
    """`MAX_PROBES` must describe what the module can do, not what someone hoped it did."""

    def test_a_maximal_question_produces_exactly_the_ceiling(self) -> None:
        probes = expand_question(MAXIMAL_QUESTION).probes
        assert len(probes) == MAX_PROBES, (
            f"the ceiling is unreachable, so nothing can ever hit it: {probes}"
        )

    def test_a_plain_question_produces_fewer(self) -> None:
        """The control case: without this, a module returning MAX_PROBES copies would pass."""
        probes = expand_question("how are conventions delivered?").probes
        assert len(probes) < MAX_PROBES

    def test_the_identifier_probe_and_its_split_form_are_different_probes(self) -> None:
        """Both are needed: one matches the identifier, the other matches prose about it."""
        probes = expand_question("where is ConventionCheckHandler used?").probes
        assert "ConventionCheckHandler" in probes
        split = [p for p in probes if p != "ConventionCheckHandler" and "convention" in p]
        assert split, f"no split-identifier probe among {probes}"

    def test_the_split_probe_spells_the_identifier_as_words(self) -> None:
        probes = expand_question("what does store_knowledge do?").probes
        assert any(
            {"knowledge", "store"} <= set(probe.split()) for probe in probes
        ), f"store_knowledge was never split into words: {probes}"

    def test_a_question_naming_nothing_gets_no_split_probe(self) -> None:
        """Control: the split probe exists because an identifier does, not by default."""
        probes = expand_question("how is quality measured?").probes
        assert len(probes) == 2  # the question and its keywords, nothing derived from names


class TestEntities:
    def test_an_identifier_is_lifted_out_as_its_own_probe(self) -> None:
        variants = expand_question("where is ConventionCheckHandler used?")
        assert "ConventionCheckHandler" in variants.entities

    def test_snake_case_counts_as_an_identifier(self) -> None:
        variants = expand_question("what does store_knowledge do?")
        assert "store_knowledge" in variants.entities

    def test_a_dotted_path_is_an_identifier(self) -> None:
        variants = expand_question("explain rag_service.assembler please")
        assert "rag_service.assembler" in variants.entities

    def test_an_ordinary_word_is_not_an_identifier(self) -> None:
        """Otherwise every noun becomes an exact-match probe and precision collapses."""
        variants = expand_question("how are conventions delivered?")
        assert variants.entities == []

    def test_a_capitalised_sentence_start_is_not_an_identifier(self) -> None:
        """`Conventions are…` starts a sentence; it is not a class name."""
        variants = expand_question("Conventions are delivered how?")
        assert "Conventions" not in variants.entities


class TestTimePhrasesAreRemovedNotStored:
    """A calendar phrase is noise in the keyword probe, and that is all it ever was here.

    A concrete `since` date used to be derived and returned, and no consumer in the repo
    read it — which reads as a working temporal filter and is not one. It cannot be applied
    on this path either: the vector filter is an equality map, and no vector payload carries
    a timestamp to compare against. Temporal questions are answered by `architecture_as_of`
    and `list_knowledge(since=…)`, which have real time in them.
    """

    def test_the_time_phrase_does_not_pollute_the_keyword_probe(self) -> None:
        variants = expand_question("what changed last week in conventions?")
        assert "week" not in variants.probes[1].lower()
        assert "conventions" in variants.probes[1]

    def test_stripping_happens_on_an_untimed_question_too_without_harm(self) -> None:
        """Control: the removal is unconditional now, so it must be a no-op here."""
        variants = expand_question("how are conventions delivered?")
        assert variants.probes[1] == "conventions delivered"

    def test_no_field_of_the_expansion_goes_unread(self) -> None:
        """Derived from the dataclass, not from a list someone must remember to update.

        The registry is `dataclasses.fields(QueryVariants)` — the producing side. A field
        added here without a consumer fails this test, which is the only thing that would
        have caught `since` sitting unread for a whole phase.
        """
        package = Path(__file__).resolve().parents[3] / (
            "services/rag-service/src/rag_service"
        )
        read: set[str] = set()
        for module in package.rglob("*.py"):
            if module.name == "query_variants.py":
                continue  # the field's own module reading it proves nothing
            tree = ast.parse(module.read_text())
            for node in ast.walk(tree):
                if isinstance(node, ast.Attribute) and "variant" in ast.unparse(
                    node.value,
                ).lower():
                    read.add(node.attr)

        declared = {f.name for f in fields(QueryVariants)}
        assert declared <= read, (
            f"computed and exported for nobody: {sorted(declared - read)}"
        )


class TestMergeByMaxScore:
    def _row(self, fqn: str, score: float) -> dict[str, object]:
        return {"fqn": fqn, "score": score}

    def test_the_best_score_wins(self) -> None:
        merged = merge_by_max_score([
            [self._row("a", 0.4)],
            [self._row("a", 0.9)],
            [self._row("a", 0.6)],
        ])
        assert len(merged) == 1
        assert merged[0]["score"] == 0.9

    def test_scores_are_never_summed(self) -> None:
        """Three weak hits must not out-rank one strong one."""
        merged = merge_by_max_score([
            [self._row("weak", 0.3)],
            [self._row("weak", 0.3)],
            [self._row("weak", 0.3)],
            [self._row("strong", 0.8)],
        ])
        assert merged[0]["fqn"] == "strong", (
            "a result matching many derived probes outranked the real answer"
        )

    def test_results_come_back_ordered_by_score(self) -> None:
        merged = merge_by_max_score([
            [self._row("mid", 0.5), self._row("low", 0.1)],
            [self._row("high", 0.9)],
        ])
        assert [r["fqn"] for r in merged] == ["high", "mid", "low"]

    def test_the_row_that_carried_the_best_score_is_the_one_kept(self) -> None:
        """Payloads differ between probes; keeping the loser's body with the winner's
        score would report a score the text never earned."""
        merged = merge_by_max_score([
            [{"fqn": "a", "score": 0.2, "text": "from probe one"}],
            [{"fqn": "a", "score": 0.7, "text": "from probe two"}],
        ])
        assert merged[0]["text"] == "from probe two"

    def test_identity_falls_back_when_there_is_no_fqn(self) -> None:
        merged = merge_by_max_score([
            [{"id": "x", "score": 0.3}],
            [{"id": "x", "score": 0.5}],
        ])
        assert len(merged) == 1
        assert merged[0]["score"] == 0.5

    def test_rows_with_no_identity_at_all_are_kept_separately(self) -> None:
        """Collapsing them under one empty key would silently drop results."""
        merged = merge_by_max_score([
            [{"score": 0.3, "text": "one"}],
            [{"score": 0.5, "text": "two"}],
        ])
        assert len(merged) == 2

    def test_empty_streams_are_ignored(self) -> None:
        merged = merge_by_max_score([[], [self._row("a", 0.5)], []])
        assert [r["fqn"] for r in merged] == ["a"]

    def test_no_streams_yields_nothing(self) -> None:
        assert merge_by_max_score([]) == []

    def test_a_missing_score_is_treated_as_zero_not_an_error(self) -> None:
        merged = merge_by_max_score([[{"fqn": "a"}], [self._row("a", 0.4)]])
        assert merged[0]["score"] == 0.4


class TestMergeVectorStreams:
    """The vector half of `ask_question` searches four collections, and each collection's cosine
    comes from its own model (KC-2.26). Probes of one collection merge by max, as before; the
    collections then share the page by position when their models differ."""

    @staticmethod
    def _row(fqn: str, collection: str, score: float) -> dict[str, object]:
        return {"fqn": fqn, "collection": collection, "score": score}

    def _streams(self) -> list[list[dict[str, object]]]:
        knowledge = [self._row(f"k{i}", KNOWLEDGE_COLLECTION, 0.84 - i / 100) for i in range(5)]
        code = [self._row("the-answer", CODE_ELEMENTS, 0.71), self._row("c2", CODE_ELEMENTS, 0.66)]
        return [knowledge, code, [self._row("k0", KNOWLEDGE_COLLECTION, 0.80)]]

    def test_one_model_everywhere_is_the_max_merge_unchanged(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # Pinned, not read: since KC-2.26 the registry names e5-large for knowledge.
        monkeypatch.delitem(embedding_model._MODEL_BY_COLLECTION, KNOWLEDGE_COLLECTION, raising=False)  # noqa: SLF001
        assert embedding_model.model_for(KNOWLEDGE_COLLECTION) == embedding_model.model_for(CODE_ELEMENTS)

        assert merge_vector_streams(self._streams()) == merge_by_max_score(self._streams())

    def test_a_collection_on_another_model_does_not_take_the_page(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setitem(
            embedding_model._MODEL_BY_COLLECTION,  # noqa: SLF001 — the registry a move edits
            KNOWLEDGE_COLLECTION, MULTILINGUAL_E5_LARGE,
        )

        merged = merge_vector_streams(self._streams())

        assert {r["fqn"] for r in merged[:2]} == {"k0", "the-answer"}, (
            "every knowledge cosine reads above every code cosine, and that is the scale, not relevance"
        )
        assert len(merged) == 7, "probes still merge by max: k0 once, not twice"
        assert next(r for r in merged if r["fqn"] == "k0")["score"] == 0.84


class TestARowsOwnModelDecidesItsScale:
    """ADR-199: a row names the model that scored it, and that — not the registry — is its scale."""

    def test_rows_of_one_collection_on_two_models_share_the_page(self) -> None:
        knowledge = [
            {"fqn": f"k{i}", "collection": KNOWLEDGE_COLLECTION, "model": MULTILINGUAL_E5_LARGE.name,
             "score": 0.84 - i / 100}
            for i in range(4)
        ]
        code = [{"fqn": "the-answer", "collection": CODE_ELEMENTS, "model": "BAAI/bge-small-en-v1.5", "score": 0.71}]

        merged = merge_vector_streams([knowledge, code])

        assert {r["fqn"] for r in merged[:2]} == {"k0", "the-answer"}, (
            "the registry says one model for both; the rows say two, and the rows are right"
        )
