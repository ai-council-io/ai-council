"""The corpus format and its loader (AM-8.1.a).

A corpus is the part of a benchmark that silently decides the answer. These tests fix the
failure modes that produce a number nobody can challenge:

* a row with **no gold** — every metric on it is invented, so it is refused at load;
* a gold id that **does not exist** in the project — it scores 0 forever and reads as a
  retrieval failure, when it is a typo in the corpus. Verified against a real id set, and
  the refusal names the ids so they can be fixed;
* **duplicate question ids** — the run's per-question rows stop being addressable and the
  aggregate silently double-counts one question;
* an **undeclared k** — asking for recall@10 from a corpus that never said so.

The format is JSON rather than YAML because the run output is NDJSON and one parser is
enough; `.benchmarks/skill-evals/evals.json` already uses JSON for the same material.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from ai_council_eval.corpus import (
    Corpus,
    CorpusError,
    load_corpus,
    verify_gold_exists,
)


def _write(tmp_path: Path, payload: object) -> Path:
    path = tmp_path / "corpus.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _valid(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "name": "ai-council-retrieval-v1",
        "project": "ai-council",
        "ks": [1, 5, 10],
        "questions": [
            {
                "id": "q-grpc-helpers",
                "question": "How are gRPC channels created in this project?",
                "gold": ["packages/shared/src/ai_council_shared/grpc_client.py"],
            },
        ],
    }
    base.update(overrides)
    return base


class TestLoading:
    def test_a_valid_corpus_loads(self, tmp_path: Path) -> None:
        corpus = load_corpus(_write(tmp_path, _valid()))
        assert isinstance(corpus, Corpus)
        assert corpus.name == "ai-council-retrieval-v1"
        assert corpus.ks == (1, 5, 10)
        assert len(corpus.questions) == 1
        assert corpus.questions[0].gold == frozenset(
            {"packages/shared/src/ai_council_shared/grpc_client.py"},
        )

    def test_the_declared_ks_are_sorted_and_deduplicated(self, tmp_path: Path) -> None:
        corpus = load_corpus(_write(tmp_path, _valid(ks=[10, 1, 5, 5])))
        assert corpus.ks == (1, 5, 10)

    def test_a_question_may_carry_a_kind_for_slicing_the_report(
        self, tmp_path: Path,
    ) -> None:
        """§8 of the analysis found preferences retrieve far worse than facts.

        A single aggregate hides that, so a question can declare its kind and the report
        can be cut by it.
        """
        payload = _valid()
        payload["questions"] = [
            {"id": "q1", "question": "q", "gold": ["a"], "kind": "convention"},
        ]
        corpus = load_corpus(_write(tmp_path, payload))
        assert corpus.questions[0].kind == "convention"

    def test_kind_defaults_to_unspecified_rather_than_empty(self, tmp_path: Path) -> None:
        corpus = load_corpus(_write(tmp_path, _valid()))
        assert corpus.questions[0].kind == "unspecified"


class TestRefusals:
    def test_a_question_with_no_gold_is_refused(self, tmp_path: Path) -> None:
        """Every metric on such a row is invented. The refusal names the row."""
        payload = _valid()
        payload["questions"] = [{"id": "q-empty", "question": "q", "gold": []}]
        with pytest.raises(CorpusError, match="q-empty"):
            load_corpus(_write(tmp_path, payload))

    def test_duplicate_question_ids_are_refused(self, tmp_path: Path) -> None:
        """Otherwise the aggregate double-counts and the rows stop being addressable."""
        payload = _valid()
        payload["questions"] = [
            {"id": "q1", "question": "a", "gold": ["x"]},
            {"id": "q1", "question": "b", "gold": ["y"]},
        ]
        with pytest.raises(CorpusError, match="q1"):
            load_corpus(_write(tmp_path, payload))

    def test_a_missing_question_text_is_refused(self, tmp_path: Path) -> None:
        payload = _valid()
        payload["questions"] = [{"id": "q1", "gold": ["x"]}]
        with pytest.raises(CorpusError, match="question"):
            load_corpus(_write(tmp_path, payload))

    def test_an_empty_corpus_is_refused(self, tmp_path: Path) -> None:
        """A run over zero questions prints zeros that read as a failing system."""
        with pytest.raises(CorpusError, match="questions"):
            load_corpus(_write(tmp_path, _valid(questions=[])))

    def test_no_ks_is_refused(self, tmp_path: Path) -> None:
        with pytest.raises(CorpusError, match="ks"):
            load_corpus(_write(tmp_path, _valid(ks=[])))

    def test_a_non_positive_k_is_refused(self, tmp_path: Path) -> None:
        with pytest.raises(CorpusError, match="k"):
            load_corpus(_write(tmp_path, _valid(ks=[0, 5])))

    def test_malformed_json_is_refused_with_the_path(self, tmp_path: Path) -> None:
        path = tmp_path / "corpus.json"
        path.write_text("{not json", encoding="utf-8")
        with pytest.raises(CorpusError, match="corpus.json"):
            load_corpus(path)

    def test_a_missing_file_is_refused_with_the_path(self, tmp_path: Path) -> None:
        with pytest.raises(CorpusError, match="nope.json"):
            load_corpus(tmp_path / "nope.json")


class TestGoldVerification:
    """The check that stops a typo from reading as a retrieval failure forever.

    Exact id matching (pinned in `test_scoring.py`) means a mistyped gold id scores 0 on
    every run and looks exactly like the retriever missing it. Verified once, loudly.
    """

    def test_gold_that_all_exists_passes(self, tmp_path: Path) -> None:
        corpus = load_corpus(_write(tmp_path, _valid()))
        missing = verify_gold_exists(
            corpus, {"packages/shared/src/ai_council_shared/grpc_client.py", "other"},
        )
        assert missing == {}

    def test_gold_that_does_not_exist_is_reported_per_question(
        self, tmp_path: Path,
    ) -> None:
        payload = _valid()
        payload["questions"] = [
            {"id": "q1", "question": "q", "gold": ["real", "typo"]},
            {"id": "q2", "question": "q", "gold": ["real"]},
        ]
        corpus = load_corpus(_write(tmp_path, payload))
        missing = verify_gold_exists(corpus, {"real"})
        assert missing == {"q1": frozenset({"typo"})}

    def test_an_empty_id_set_reports_everything_rather_than_passing(
        self, tmp_path: Path,
    ) -> None:
        """A verification against nothing must not read as "all gold verified".

        The likely cause is that the id source failed, and silently passing would stamp
        an unverified corpus as verified.
        """
        corpus = load_corpus(_write(tmp_path, _valid()))
        missing = verify_gold_exists(corpus, set())
        assert missing != {}
