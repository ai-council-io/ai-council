"""B minus A on the delivery bench's rows — the figures `knowledge/note/f16a91d8b9af454e9733bb8aa0f265ce` prints.

    python -m ai_council_eval.delivery_bench compare --plan item1-v3 [--hooks v1,v2] [--with-code-only]

## What it does NOT do

- Pool rows made through different hooks unless told they are equivalent (`hooks`): a run the hooks
  changed under (`a->b`) counts only when every version it went through is named. Whether two versions
  are equivalent is read by diffing their archives in `<root>/hooks/`, not decided here.
- Decide anything. The preregistration decides; this prints differences with their intervals.
- Price anything. Runs are compared on the token counts the client reports, kind by kind; a dollar figure
  would be an estimate at list rates, not a bill (owner decision 2026-10-28).
- Resample sessions: each run is one fresh session on one fresh fixture, so the bootstrap resamples runs
  within each arm.

A run whose check could not call the function wrote no code — in stage 5 an agent that stopped to ask,
because the rulebook says "knowledge base first" and the bench has no knowledge tools. It is an answer
and a wrong one (`records.AgentRun.answered`), and it is also a cheap run, so it is counted apart and can
be left out (`with_code_only`).
"""

from __future__ import annotations

import random
import statistics

from ai_council_eval.delivery_bench import records

__all__ = ["compare", "render"]

#: The token kinds the client reports, each compared on its own.
TOKEN_KINDS = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")
#: What each run is compared on: the delivery figures of the run's transcript (`runner.audit_run`),
#: the client's own token totals (`usage.*`, read by `_stream_totals`) and the checks.
KEYS = ("reissue_input_tokens", "reissue_output_tokens", "refusals", "requests", "delivered_chars",
        "rule_repeat_chars", *(f"usage.{k}" for k in TOKEN_KINDS), "fact_used", "rule_followed")


def _stream_totals(run: records.AgentRun) -> dict | None:
    """The client's token totals of the run: `stream_spend` (every agent — rows since 2026-10-28) or, on an
    older row, `stream_usage` (the main agent). On this bench the two are one count: a run cannot start a
    subagent, `Agent` and `Task` being outside `runner.ALLOWED_TOOLS`."""
    spend = run.audit.get("stream_spend")
    if isinstance(spend, dict) and isinstance(spend.get("total"), dict):
        return spend["total"]
    usage = run.audit.get("stream_usage")
    return usage if isinstance(usage, dict) else None


def _value(run: records.AgentRun, key: str) -> float | None:
    if key in ("fact_used", "rule_followed"):
        return 1.0 if run.checks.get(key) is True else 0.0
    if key.startswith("usage."):
        usage = _stream_totals(run)
        raw = usage.get(key[len("usage."):]) if usage is not None else None
    else:
        raw = run.audit.get(key)
    return float(raw) if isinstance(raw, (int, float)) and not isinstance(raw, bool) else None


def _counted(run: records.AgentRun, hooks: set[str] | None, majority: str) -> bool:
    if hooks is None:
        return run.hooks == majority
    return set(run.hooks.split("->")) <= hooks


def _bootstrap(a: list[float], b: list[float], replicates: int, seed: int) -> tuple[float, float]:
    rng = random.Random(seed)

    def resampled(values: list[float]) -> float:
        return statistics.fmean([values[rng.randrange(len(values))] for _ in values])

    diffs = sorted(resampled(b) - resampled(a) for _ in range(replicates))
    return diffs[int(0.025 * (replicates - 1))], diffs[int(0.975 * (replicates - 1))]


def compare(runs: list[records.AgentRun], plan: str, hooks: set[str] | None = None, with_code_only: bool = False,
            replicates: int = 10_000, seed: int = 0) -> dict:
    """Per task and over all tasks: each key's per-run mean in A and B, B minus A and its 95 % interval."""
    rows = [r for r in runs if r.plan == plan and r.arm in ("A", "B")]
    versions = sorted({r.hooks for r in rows})
    majority = max(versions, key=lambda v: sum(r.hooks == v for r in rows)) if rows else ""
    left_out = sorted(r.run_id for r in rows if not _counted(r, hooks, majority))
    rows = [r for r in rows if _counted(r, hooks, majority) and r.answered]
    no_code = {arm: sorted(r.run_id for r in rows if r.arm == arm and "error" in r.checks) for arm in ("A", "B")}
    if with_code_only:
        rows = [r for r in rows if "error" not in r.checks]
    tasks: dict[str, dict[str, dict[str, float | int | None]]] = {}
    for task in ("all", *sorted({r.task for r in rows})):
        subset = [r for r in rows if task == "all" or r.task == task]
        per_key: dict[str, dict[str, float | int | None]] = {}
        for key in KEYS:
            a = [v for r in subset if r.arm == "A" and (v := _value(r, key)) is not None]
            b = [v for r in subset if r.arm == "B" and (v := _value(r, key)) is not None]
            if not a or not b:
                continue
            low, high = _bootstrap(a, b, replicates, seed)
            per_key[key] = {"a_mean": statistics.fmean(a), "a_n": len(a), "b_mean": statistics.fmean(b),
                            "b_n": len(b), "b_minus_a": statistics.fmean(b) - statistics.fmean(a),
                            "low": low, "high": high}
        for arm in ("A", "B"):
            arm_rows = [r for r in subset if r.arm == arm]
            per_key[f"first_writes.{arm}"] = {"rules_before": sum(_value(r, "rules_before") or 0 for r in arm_rows),
                                              "first_writes": sum(_value(r, "first_writes") or 0 for r in arm_rows)}
        tasks[task] = per_key
    return {"plan": plan, "versions": versions, "left_out": left_out, "no_code": no_code, "tasks": tasks}


def render(result: dict) -> str:
    """The comparison as a person reads it: every mean with its n, every difference with its interval."""
    lines = [f"plan {result['plan']}; hook versions {', '.join(result['versions']) or '-'}"]
    if result["left_out"]:
        lines.append(f"left out, another hooks version: {', '.join(result['left_out'])}")
    lines.append(f"runs that wrote no code: A {len(result['no_code']['A'])}, B {len(result['no_code']['B'])}")
    for task, per_key in result["tasks"].items():
        lines.append(f"\n== {task}")
        for key, row in per_key.items():
            if key.startswith("first_writes."):
                lines.append(f"  rules before first write, {key[-1]}: "
                             f"{row['rules_before']:.0f}/{row['first_writes']:.0f}")
                continue
            lines.append(f"  {key:34s} A {row['a_mean']:12.4f} (n={row['a_n']})  B {row['b_mean']:12.4f} "
                         f"(n={row['b_n']})  B-A {row['b_minus_a']:12.4f}  95% [{row['low']:.4f}, {row['high']:.4f}]")
    return "\n".join(lines) + "\n"
