"""NDJSON run output (AM-8.1.a).

One line per question, one summary line last. The property that matters is that the summary
can always be RECOMPUTED from the rows above it — that is what separates a measurement from
a claim.

`.benchmarks/skill-evals/benchmark.json` is the counter-example already in this repo: a
rollup printing `Pass Rate 0% ± 0%` while intact per-run gradings sat beside it, because the
aggregator never ingested them. Nothing complained, and the zeros looked like a result. So
`read_run(..., verify=True)` re-derives the summary and refuses a file whose rollup disagrees
with its own rows.

Verification is OPT-IN. Reading an old run must keep working when the aggregation rules
change; a reader that hard-fails on drift makes past runs unreadable, which is a worse
failure than a stale summary.

## What a run carries besides numbers

The adapter, the corpus, the project and the **executor**. The existing skill-eval runs are
not reproducible for exactly one reason — the executor model was never recorded — so this is
a required field rather than an optional nicety.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path

from ai_council_eval.scoring import QuestionScore, Summary, aggregate

__all__ = ["RunMeta", "read_run", "write_run"]


@dataclass(frozen=True)
class RunMeta:
    """What makes a number interpretable six months later."""

    corpus: str
    adapter: str
    project: str
    executor: str
    started_at: str


def write_run(path: Path, meta: RunMeta, scores: list[QuestionScore]) -> Summary:
    """Write the run and return its summary.

    An empty run still writes a summary line: "0 questions" is a readable finding, whereas
    printing 0.0 scores reads as a failing system.
    """
    summary = aggregate(scores)
    lines: list[str] = []
    for score in scores:
        row = asdict(score)
        # JSON object keys are strings; ints would round-trip as strings anyway, so the
        # conversion is explicit here rather than a surprise on read.
        row["recall_at"] = {str(k): v for k, v in score.recall_at.items()}
        row["record"] = "question"
        lines.append(json.dumps(row, ensure_ascii=False, sort_keys=True))

    summary_row = {
        "record": "summary",
        "questions": summary.questions,
        "recall_at": {str(k): v for k, v in summary.recall_at.items()},
        "mrr": summary.mrr,
        "duplicates": summary.duplicates,
        **asdict(meta),
    }
    lines.append(json.dumps(summary_row, ensure_ascii=False, sort_keys=True))

    Path(path).write_text("\n".join(lines) + "\n", encoding="utf-8")
    return summary


def read_run(
    path: Path, verify: bool = False,
) -> tuple[RunMeta, list[QuestionScore], Summary]:
    """Read a run back as ``(meta, question rows, summary)``.

    With ``verify=True`` the summary is re-derived from the rows and a disagreement raises.
    Blank lines are tolerated so a trailing newline or two concatenated runs do not break
    the reader.
    """
    rows: list[QuestionScore] = []
    summary_row: dict[str, object] | None = None

    for line in Path(path).read_text(encoding="utf-8").split("\n"):
        stripped = line.strip()
        if not stripped:
            continue
        record = json.loads(stripped)
        if record.get("record") == "summary":
            summary_row = record
            continue
        rows.append(
            QuestionScore(
                question_id=str(record["question_id"]),
                recall_at={int(k): float(v) for k, v in record["recall_at"].items()},
                mrr=float(record["mrr"]),
                returned=int(record["returned"]),
                duplicates=int(record.get("duplicates", 0)),
                kind=str(record.get("kind", "unspecified")),
            ),
        )

    if summary_row is None:
        raise ValueError(f"run {path} has no summary line — it is truncated or not a run file")

    meta = RunMeta(
        corpus=str(summary_row.get("corpus", "")),
        adapter=str(summary_row.get("adapter", "")),
        project=str(summary_row.get("project", "")),
        executor=str(summary_row.get("executor", "")),
        started_at=str(summary_row.get("started_at", "")),
    )
    raw_mrr = summary_row.get("mrr")
    summary = Summary(
        questions=int(summary_row.get("questions", 0)),  # type: ignore[arg-type]
        recall_at={
            int(k): float(v)
            for k, v in dict(summary_row.get("recall_at") or {}).items()  # type: ignore[arg-type]
        },
        mrr=None if raw_mrr is None else float(raw_mrr),  # type: ignore[arg-type]
        duplicates=int(summary_row.get("duplicates", 0)),  # type: ignore[arg-type]
    )

    if verify:
        recomputed = aggregate(rows)
        if (
            recomputed.questions != summary.questions
            or recomputed.recall_at != summary.recall_at
            or recomputed.mrr != summary.mrr
        ):
            raise ValueError(
                f"run {path}: the summary line disagrees with its own rows "
                f"(rows give questions={recomputed.questions} mrr={recomputed.mrr}, "
                f"summary claims questions={summary.questions} mrr={summary.mrr})",
            )

    return meta, rows, summary
