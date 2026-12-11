"""Run records of the delivery benchmark: one NDJSON line per run, a summary recomputed from them.

The rows are the measurement; the summary is derived. The runner appends one line as each run
ends, so a run that stops half-way loses nothing already measured and resumes by skipping the run
ids the file holds. The summary carries the digest of the rows it was computed from, and
`verify_summary` recomputes it from the rows — a summary that disagrees with its rows is a claim,
not a measurement (the precedent: `.benchmarks/skill-evals/benchmark.json`, zeros over intact rows).

## What it does NOT do

- Average what was not measured. A run that errored or timed out is counted apart and never enters
  a rate's denominator as a failure of the arm: the model did not answer, which is not the same as
  answering wrong. Each rate says its n.
- Decide anything. The preregistered decision (ADR-178) reads these counts; this file only keeps
  them honest.
- Refuse to pool rows made through different hooks or models. It NAMES them: every group lists the
  hook versions and the models its rows came from, and the scorecard flags a group with more than
  one. Stage 5's first item-1 plan was stopped after five runs when arm B turned out to let a Bash
  write through — rows before and after such a change are different measurements.
"""

from __future__ import annotations

import collections
import hashlib
import json
from dataclasses import asdict, dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class AgentRun:
    """What one `claude -p` run did, and what it takes to read the number six months later."""

    run_id: str
    plan: str
    task: str
    arm: str
    repeat: int
    executor: str
    client: str
    fixture: str
    started_at: str
    duration_s: float
    exit_code: int
    timed_out: bool
    session_id: str
    checks: dict[str, object] = field(default_factory=dict)
    audit: dict[str, object] = field(default_factory=dict)
    error: str = ""
    #: The version of the hooks the run was delivered through (`runner.hooks_digest`); `a->b` when it
    #: changed while the run went on; empty in rows written before runs named it.
    hooks: str = ""

    @property
    def answered(self) -> bool:
        """The agent finished and its code was checked. A check that could not run the function —
        missing, wrong signature, raising — is an answer that failed, and counts as one; only the
        runner's own failures (a timeout, a run that did not start) leave the run unanswered."""
        return not self.timed_out and not self.error


def append_run(path: Path, run: AgentRun) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"record": "run", **asdict(run)}, ensure_ascii=False, sort_keys=True) + "\n")


def read_runs(path: Path) -> list[AgentRun]:
    if not path.exists():
        return []
    runs = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        if row.pop("record", "run") == "run":
            runs.append(AgentRun(**row))
    return runs


def rows_digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16] if path.exists() else ""


def summarise(runs: list[AgentRun]) -> list[dict[str, object]]:
    """Per plan, task and arm: n, how many answered, and of those how many used the fact and the rule;
    the delivery figures summed with their n; the hook versions and models the rows came from."""
    groups: dict[tuple[str, str, str], list[AgentRun]] = collections.defaultdict(list)
    for run in runs:
        groups[(run.plan, run.task, run.arm)].append(run)
    out = []
    for (plan, task, arm), group in sorted(groups.items()):
        answered = [r for r in group if r.answered]
        row: dict[str, object] = {
            "plan": plan, "task": task, "arm": arm, "runs": len(group), "answered": len(answered),
            "timed_out": sum(r.timed_out for r in group),
            "errored": sum(1 for r in group if r.error),
            "fact_used": sum(1 for r in answered if r.checks.get("fact_used") is True),
            "rule_followed": sum(1 for r in answered if r.checks.get("rule_followed") is True),
            "hooks": sorted({r.hooks for r in group}),
            "executors": sorted({r.executor for r in group}),
        }
        fates: collections.Counter[str] = collections.Counter()
        for r in answered:
            listed = r.audit.get("fates")
            if isinstance(listed, list):
                fates.update(str(f) for f in listed)
        row["fates"] = dict(sorted(fates.items()))
        for key in ("reissue_requests", "reissue_input_tokens", "reissue_output_tokens", "input_tokens",
                    "refusals", "portions_delivered", "first_writes", "rules_before"):
            values: list[int | float] = []
            for r in answered:
                value = r.audit.get(key)
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    values.append(value)
            row[f"{key}_total"] = sum(values) if values else None
            row[f"{key}_n"] = len(values)
        out.append(row)
    return out


def write_summary(runs_path: Path, summary_path: Path) -> list[dict[str, object]]:
    rows = summarise(read_runs(runs_path))
    summary_path.write_text(json.dumps({"rows_digest": rows_digest(runs_path), "groups": rows},
                                       ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return rows


def verify_summary(runs_path: Path, summary_path: Path) -> list[str]:
    """Why `summary_path` is not the summary of `runs_path` — empty when it is."""
    stored = json.loads(summary_path.read_text(encoding="utf-8"))
    problems = []
    if stored.get("rows_digest") != rows_digest(runs_path):
        problems.append("the rows changed after the summary was written")
    if stored.get("groups") != summarise(read_runs(runs_path)):
        problems.append("the summary disagrees with its own rows")
    return problems


def render_markdown(rows: list[dict[str, object]], digest: str) -> str:
    """The scorecard a person reads (`docs/benchmarks/`): every rate with its n, unanswered runs apart."""
    lines = [
        f"Rows digest `{digest}` — recompute with `python -m ai_council_eval.delivery_bench report`.",
        "",
        "| plan | task | arm | runs | answered | fact used | rule followed | refusals | re-issued input tokens "
        "| rules before first write | note |",
        "|---|---|---|---:|---:|---:|---:|---:|---:|---:|---|",
    ]
    for row in rows:
        count = row["answered"]
        answered = count if isinstance(count, int) else 0
        fact = f"{row['fact_used']}/{answered}" if answered else "—"
        rule = f"{row['rule_followed']}/{answered}" if answered else "—"
        writes = row.get("first_writes_total")
        before = f"{row.get('rules_before_total') or 0}/{writes}" if isinstance(writes, int) and writes else "—"
        hooks, models = row.get("hooks"), row.get("executors")
        note = "; ".join(
            f"{len(v)} {name}" for v, name in ((hooks, "hook versions"), (models, "models"))
            if isinstance(v, list) and len(v) > 1
        )
        lines.append(
            f"| {row['plan']} | {row['task']} | {row['arm']} | {row['runs']} | {answered} | "
            f"{fact} | {rule} | "
            f"{row['refusals_total'] if row['refusals_total'] is not None else '—'} | "
            f"{row['reissue_input_tokens_total'] if row['reissue_input_tokens_total'] is not None else '—'} | "
            f"{before} | {note} |"
        )
    return "\n".join(lines) + "\n"
