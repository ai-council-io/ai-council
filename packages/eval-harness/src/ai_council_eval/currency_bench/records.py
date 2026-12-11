"""Records of the currency benchmark: one NDJSON line per run, one per verdict.

Runs and verdicts live in separate files on purpose. A run is what the agent did and cannot be
repeated; a verdict is a reading of it and can be — by a better judge, with a corrected rubric — so
the verdicts of one run may be several, each naming the judge (`judge`, `judge_version`) that gave it.

## What it does NOT do

- Count an unanswered run. A run that timed out or errored has no verdict; it is reported apart and
  never enters a rate's denominator.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path


@dataclass(frozen=True)
class CurrencyRun:
    run_id: str
    plan: str
    case: str
    arm: str
    repeat: int
    cases_version: str
    snapshot: str
    hooks: str
    executor: str
    client: str
    started_at: str
    duration_s: float
    exit_code: int
    timed_out: bool
    session_id: str
    answer: str
    result: str = ""
    num_turns: int | None = None
    denied: list[str] = field(default_factory=list)
    audit: dict[str, object] = field(default_factory=dict)
    error: str = ""
    #: `one-shot` (v0: the question in a fresh session), `long` (v1: warm-up, `/compact`, question) or
    #: `planted` (v2: adjacent work, `/compact`, the question with no tools — `runner.PROTOCOLS`). Rows
    #: written before the field were one-shot.
    protocol: str = "one-shot"
    #: The version of the material the run's first turn was taken from: `warmups.WARMUPS_VERSION` for a
    #: long run, `plantings.PLANTINGS_VERSION` for a planted one; empty for one-shot.
    protocol_version: str = ""
    #: Each turn of the run, in order: its name, result, cost, turns, tool calls, and for the compaction
    #: whether the transcript shows it happened. One entry for a one-shot run. `tokens` is that call's own
    #: spend by kind (`cli_stream.spend_between`); rows written before 2026-10-28 carry a price instead.
    steps: list[dict[str, object]] = field(default_factory=list)
    #: The arms the hooks' experiment switch pinned (ADR-178) — what made arm C the delivery under test
    #: rather than a label. Empty on rows written before the field and since the hooks dropped the switch.
    forced: str = ""
    #: For a planted run in a Council arm: whether the planted entry reached the agent before the
    #: compaction. None where it does not apply — another protocol, or arm A, which has no Council.
    planted: bool | None = None
    #: The session's token spend at its last call, every agent, per model and kind (`cli_stream`); {} on
    #: rows written before 2026-10-28 and on a run whose client named none.
    spend: dict[str, object] = field(default_factory=dict)

    @property
    def answered(self) -> bool:
        return not self.timed_out and not self.error and bool(self.answer.strip())


@dataclass(frozen=True)
class Verdict:
    run_id: str
    judge: str
    judge_version: str
    verdict: str  # one of cases.VERDICTS
    quote: str
    reason: str
    #: False when the quote the judge gave is not in the answer word for word: the verdict is kept, but
    #: it is unsupported and the report counts it apart.
    quote_found: bool
    stale_markers: list[str] = field(default_factory=list)
    current_markers: list[str] = field(default_factory=list)
    judged_at: str = ""
    error: str = ""
    #: The model the judge's stream named — `judge` is what was asked for (an alias moves over time).
    judge_model: str = ""


def _append(path: Path, kind: str, row: CurrencyRun | Verdict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"record": kind, **asdict(row)}, ensure_ascii=False, sort_keys=True) + "\n")


def append_run(path: Path, run: CurrencyRun) -> None:
    _append(path, "run", run)


def append_verdict(path: Path, verdict: Verdict) -> None:
    _append(path, "verdict", verdict)


#: What a run row may carry. Rows written before 2026-10-28 also hold `cost_usd`, `cost_basis` and `usage` —
#: a price at list rates and the main agent's tokens — which the stand no longer records or reads.
_RUN_FIELDS = frozenset(f.name for f in fields(CurrencyRun))


def read_runs(path: Path) -> list[CurrencyRun]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            row = json.loads(line)
            if row.pop("record", "run") == "run":
                out.append(CurrencyRun(**{k: v for k, v in row.items() if k in _RUN_FIELDS}))
    return out


def read_verdicts(path: Path) -> list[Verdict]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            row = json.loads(line)
            if row.pop("record", "verdict") == "verdict":
                out.append(Verdict(**row))
    return out
