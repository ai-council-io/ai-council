"""NDJSON run output (AM-8.1.a).

The parent block's acceptance is "a run prints numbers and needs no manual interpretation".
NDJSON is what makes that checkable rather than a claim: one line per question plus one
summary line, so the aggregate can always be RECOMPUTED from the rows underneath it.

That property is the whole reason for this file. `.benchmarks/skill-evals/benchmark.json`
is the counter-example already in this repo — a rollup that printed `Pass Rate 0% ± 0%`
while intact per-run gradings sat beside it, because the aggregator never ingested them.
A summary that cannot be re-derived from its rows is a claim, not a measurement.

So the run record also carries what makes a number interpretable at all: the adapter, the
corpus name, and the executor identity. The existing skill-evals runs are not reproducible
precisely because the executor model was never recorded.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from ai_council_eval.run_record import (
    RunMeta,
    read_run,
    write_run,
)
from ai_council_eval.scoring import QuestionScore, aggregate


def _scores() -> list[QuestionScore]:
    return [
        QuestionScore(question_id="q1", recall_at={1: 1.0, 5: 1.0}, mrr=1.0, returned=3),
        QuestionScore(
            question_id="q2", recall_at={1: 0.0, 5: 0.5}, mrr=0.5, returned=4, duplicates=1,
        ),
    ]


def _meta() -> RunMeta:
    return RunMeta(
        corpus="ai-council-retrieval-v1",
        adapter="full-path",
        project="ai-council",
        executor="graph-service@stable",
        started_at="2026-08-14T00:00:00Z",
    )


class TestTheShapeOnDisk:
    def test_one_line_per_question_plus_one_summary(self, tmp_path: Path) -> None:
        path = tmp_path / "run.ndjson"
        write_run(path, _meta(), _scores())
        lines = path.read_text(encoding="utf-8").strip().split("\n")
        assert len(lines) == 3
        kinds = [json.loads(line)["record"] for line in lines]
        assert kinds == ["question", "question", "summary"]

    def test_every_line_is_independently_parseable(self, tmp_path: Path) -> None:
        """The point of NDJSON: a truncated run is still readable up to the cut."""
        path = tmp_path / "run.ndjson"
        write_run(path, _meta(), _scores())
        for line in path.read_text(encoding="utf-8").strip().split("\n"):
            assert isinstance(json.loads(line), dict)

    def test_a_question_row_carries_its_metrics_and_its_id(self, tmp_path: Path) -> None:
        path = tmp_path / "run.ndjson"
        write_run(path, _meta(), _scores())
        row = json.loads(path.read_text(encoding="utf-8").split("\n")[0])
        assert row["question_id"] == "q1"
        assert row["recall_at"] == {"1": 1.0, "5": 1.0}
        assert row["mrr"] == 1.0
        assert row["returned"] == 3

    def test_the_summary_carries_n_and_the_metadata(self, tmp_path: Path) -> None:
        path = tmp_path / "run.ndjson"
        write_run(path, _meta(), _scores())
        summary = json.loads(path.read_text(encoding="utf-8").strip().split("\n")[-1])
        assert summary["questions"] == 2
        assert summary["adapter"] == "full-path"
        assert summary["corpus"] == "ai-council-retrieval-v1"
        assert summary["executor"] == "graph-service@stable", (
            "an unrecorded executor is why the existing skill-eval runs are not reproducible"
        )


class TestTheSummaryCanBeRecomputedFromTheRows:
    """The property that separates a measurement from a claim."""

    def test_the_written_summary_equals_aggregating_the_written_rows(
        self, tmp_path: Path,
    ) -> None:
        path = tmp_path / "run.ndjson"
        write_run(path, _meta(), _scores())
        meta, rows, summary = read_run(path)
        recomputed = aggregate(rows)
        assert summary.questions == recomputed.questions
        assert summary.recall_at == recomputed.recall_at
        assert summary.mrr == recomputed.mrr
        assert meta.adapter == "full-path"

    def test_a_hand_edited_summary_is_caught_rather_than_trusted(
        self, tmp_path: Path,
    ) -> None:
        """The skill-evals rollup printed zeros over intact rows and nothing complained."""
        path = tmp_path / "run.ndjson"
        write_run(path, _meta(), _scores())
        lines = path.read_text(encoding="utf-8").strip().split("\n")
        tampered = json.loads(lines[-1])
        tampered["mrr"] = 0.99
        lines[-1] = json.dumps(tampered)
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")

        with pytest.raises(ValueError, match="summary"):
            read_run(path, verify=True)

    def test_verification_is_off_by_default_so_reading_a_run_never_fails_on_drift(
        self, tmp_path: Path,
    ) -> None:
        """Reading an old run must still work; verifying is the caller's explicit ask."""
        path = tmp_path / "run.ndjson"
        write_run(path, _meta(), _scores())
        lines = path.read_text(encoding="utf-8").strip().split("\n")
        tampered = json.loads(lines[-1])
        tampered["mrr"] = 0.99
        lines[-1] = json.dumps(tampered)
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        _meta_read, _rows, summary = read_run(path)
        assert summary.mrr == 0.99


class TestRefusals:
    def test_writing_an_empty_run_still_produces_a_readable_summary(
        self, tmp_path: Path,
    ) -> None:
        """A run that retrieved nothing must say "0 questions", not print 0.0 scores."""
        path = tmp_path / "run.ndjson"
        write_run(path, _meta(), [])
        summary = json.loads(path.read_text(encoding="utf-8").strip())
        assert summary["record"] == "summary"
        assert summary["questions"] == 0
        assert summary["mrr"] is None

    def test_reading_a_run_with_no_summary_line_is_refused(self, tmp_path: Path) -> None:
        path = tmp_path / "run.ndjson"
        path.write_text(
            json.dumps({"record": "question", "question_id": "q1", "recall_at": {},
                        "mrr": 0.0, "returned": 0, "duplicates": 0}) + "\n",
            encoding="utf-8",
        )
        with pytest.raises(ValueError, match="summary"):
            read_run(path)

    def test_blank_lines_are_tolerated(self, tmp_path: Path) -> None:
        """A trailing newline or a concatenated run must not break the reader."""
        path = tmp_path / "run.ndjson"
        write_run(path, _meta(), _scores())
        path.write_text(
            path.read_text(encoding="utf-8").replace("\n", "\n\n"), encoding="utf-8",
        )
        _meta_read, rows, summary = read_run(path)
        assert len(rows) == 2
        assert summary.questions == 2
