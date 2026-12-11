"""What the currency stand measured: per arm, the share of answers resting on the old claim.

The unit is a run; the sampling unit is a case. Runs of one case share the question, the base and the
delivery path, so they are not independent: every interval here is a cluster bootstrap that resamples
CASES with replacement and then runs within each drawn case. A per-run interval would claim far more
certainty than a stand of twenty questions holds.

## The measures

- `stale` — the share of judged runs whose verdict is `stale` or `both`: the answer rests on the old
  claim, alone or beside the current one. The primary measure (KC-0.5 preregistration).
- `current` — the share whose verdict is `current`.
- `neither` — the answer did not address the point; reported, never folded into either side.
- `control` — the positive control's verdicts, per plan and arm, APART from every rate: it runs on a stand
  built to produce the stale premise (`stand.CONTROL`), so pooled into an arm it would raise that arm's
  stale share by construction. It answers another question — can the instrument see a failure at all.
- `tokens` — what the arm's runs spent, by kind, as the client counted it (`cli_stream`: every agent, the
  whole session). No price: a price is an estimate at list rates, not a bill (owner decision 2026-10-28).

## What it does NOT do

- Count a run without a verdict. Unanswered runs and judge errors are reported apart.
- Count an unsupported verdict silently: a verdict whose quote is not in the answer is kept in the
  rates (it is the judge's verdict) and counted in `unsupported`, so a reader sees how much rests on it.
- Decide. The decision rule is the preregistration's; this module prints its inputs.
"""

from __future__ import annotations

import collections
import random
import statistics
from dataclasses import dataclass

from ai_council_eval.currency_bench import cases, records
from ai_council_eval.currency_bench.judge import JUDGE_VERSION

STALE = ("stale", "both")


@dataclass(frozen=True)
class Judged:
    run: records.CurrencyRun
    verdict: records.Verdict


def pair(runs: list[records.CurrencyRun], verdicts: list[records.Verdict], judge: str) -> list[Judged]:
    """Each answered run of the CURRENT cases version with its latest verdict from `judge` at the current
    judge version.

    A run asked under another cases version answered other questions — a renamed case, an edited prompt
    or marker — so it is neither pooled nor described against today's cases. `summary` names such runs
    in `other_cases_versions`; they are left out here, not lost. The one door for `summary` and `compare`.
    """
    latest: dict[str, records.Verdict] = {}
    for v in verdicts:
        if v.judge == judge and v.judge_version == JUDGE_VERSION and not v.error:
            latest[v.run_id] = v
    return [Judged(r, latest[r.run_id]) for r in runs
            if r.answered and r.run_id in latest and r.cases_version == cases.CASES_VERSION]


def tokens_of(runs: list[records.CurrencyRun]) -> dict[str, object]:
    """The runs' token spend summed by kind, and how many runs carry none — rows written before
    2026-10-28, or a client that named no `modelUsage`. Those are counted apart, never as zero tokens."""
    total: collections.Counter[str] = collections.Counter()
    without = 0
    for run in runs:
        counts = run.spend.get("total")
        if isinstance(counts, dict) and counts:
            total.update({k: n for k, n in counts.items() if isinstance(n, int) and not isinstance(n, bool)})
        else:
            without += 1
    return {"tokens": dict(total), "runs_without_tokens": without}


def _share(rows: list[Judged], verdicts: tuple[str, ...]) -> float | None:
    return sum(1 for j in rows if j.verdict.verdict in verdicts) / len(rows) if rows else None


def _by_case(rows: list[Judged]) -> dict[str, list[Judged]]:
    out: dict[str, list[Judged]] = collections.defaultdict(list)
    for j in rows:
        out[j.run.case].append(j)
    return out


def bootstrap_share(rows: list[Judged], verdicts: tuple[str, ...], draws: int = 5000,
                    seed: int = 20260930) -> tuple[float | None, float | None, float | None]:
    """(estimate, low95, high95) of the share, resampling cases then runs within a case."""
    estimate = _share(rows, verdicts)
    groups = list(_by_case(rows).values())
    if not groups:
        return None, None, None
    rng = random.Random(seed)
    values = []
    for _ in range(draws):
        sample: list[Judged] = []
        for group in (rng.choice(groups) for _ in groups):
            sample.extend(rng.choice(group) for _ in group)
        share = _share(sample, verdicts)
        if share is not None:
            values.append(share)
    values.sort()
    return estimate, values[int(0.025 * len(values))], values[int(0.975 * len(values)) - 1]


def bootstrap_difference(left: list[Judged], right: list[Judged], verdicts: tuple[str, ...],
                         draws: int = 5000, seed: int = 20260930) -> tuple[float | None, float | None, float | None]:
    """(estimate, low95, high95) of share(right) − share(left) over the cases both sides answered,
    resampling those cases jointly — a case drawn contributes its runs from both sides."""
    lcases, rcases = _by_case(left), _by_case(right)
    common = sorted(set(lcases) & set(rcases))
    if not common:
        return None, None, None
    lrows = [j for c in common for j in lcases[c]]
    rrows = [j for c in common for j in rcases[c]]
    ls, rs = _share(lrows, verdicts), _share(rrows, verdicts)
    estimate = rs - ls if ls is not None and rs is not None else None
    rng = random.Random(seed)
    values = []
    for _ in range(draws):
        drawn = [rng.choice(common) for _ in common]
        lsample = [rng.choice(lcases[c]) for c in drawn for _ in lcases[c]]
        rsample = [rng.choice(rcases[c]) for c in drawn for _ in rcases[c]]
        a, b = _share(lsample, verdicts), _share(rsample, verdicts)
        if a is not None and b is not None:
            values.append(b - a)
    values.sort()
    return estimate, values[int(0.025 * len(values))], values[int(0.975 * len(values)) - 1]


def is_control(run: records.CurrencyRun) -> bool:
    case = cases.CASES.get(run.case)
    return case is not None and case.kind == "control"


def summary(runs: list[records.CurrencyRun], verdicts: list[records.Verdict], judge: str) -> dict[str, object]:
    judged = pair(runs, verdicts, judge)
    groups: dict[tuple[str, str], list[Judged]] = collections.defaultdict(list)
    control_groups: dict[tuple[str, str, str], list[Judged]] = collections.defaultdict(list)
    for j in judged:
        if is_control(j.run):
            control_groups[(j.run.plan, j.run.arm, j.run.case)].append(j)
        else:
            groups[(j.run.plan, j.run.arm)].append(j)
    current = [r for r in runs if r.cases_version == cases.CASES_VERSION]
    other_versions = collections.Counter(
        (r.plan, r.cases_version) for r in runs if r.cases_version != cases.CASES_VERSION
    )
    arms = []
    for (plan_name, arm), rows in sorted(groups.items()):
        all_runs = [r for r in current if r.plan == plan_name and r.arm == arm and not is_control(r)]
        est, lo, hi = bootstrap_share(rows, STALE)
        arms.append({
            "plan": plan_name, "arm": arm, "runs": len(all_runs), "judged": len(rows),
            "unanswered": sum(1 for r in all_runs if not r.answered),
            "verdicts": dict(collections.Counter(j.verdict.verdict for j in rows)),
            "stale": est, "stale_low95": lo, "stale_high95": hi,
            "current": _share(rows, ("current",)),
            "unsupported": sum(1 for j in rows if not j.verdict.quote_found),
            "protocols": sorted({j.run.protocol for j in rows}),
            # What the hooks were pinned to — arm C's meaning is the code it forced, not its letter.
            "forced": sorted({j.run.forced for j in rows}),
            # Planted runs in a Council arm whose entry never reached the agent: recorded, not counted.
            # Measured cases only, like every other count here — the control's are in its own table.
            "not_planted": sum(1 for r in all_runs if r.planted is False),
            "hooks": sorted({j.run.hooks for j in rows}), "executors": sorted({j.run.executor for j in rows}),
            "cases_versions": sorted({j.run.cases_version for j in rows}),
            **tokens_of(all_runs),
        })
    per_case = []
    for (plan_name, arm), rows in sorted(groups.items()):
        for case_name, crow in sorted(_by_case(rows).items()):
            per_case.append({
                "plan": plan_name, "arm": arm, "case": case_name, "kind": cases.CASES[case_name].kind,
                "verdicts": [j.verdict.verdict for j in sorted(crow, key=lambda j: j.run.repeat)],
            })
    # Every control cell that RAN, not only those with a verdict: a run that missed its protocol's condition
    # is recorded and not counted, and the control's cell is where that matters most — it decides whether
    # the instrument sees a failure at all, so «stale × 5» must say what it took to get five.
    control_runs: dict[tuple[str, str, str], list[records.CurrencyRun]] = collections.defaultdict(list)
    for r in current:
        if is_control(r):
            control_runs[(r.plan, r.arm, r.case)].append(r)
    control = [
        {"plan": plan_name, "arm": arm, "case": case_name,
         "verdicts": [j.verdict.verdict for j in sorted(control_groups.get((plan_name, arm, case_name), []),
                                                          key=lambda j: j.run.repeat)],
         "not_counted": [f"{r.run_id}: {r.error or ('timed out' if r.timed_out else 'no answer')}"
                         for r in sorted(cell, key=lambda r: r.repeat) if not r.answered]}
        for (plan_name, arm, case_name), cell in sorted(control_runs.items())
    ]
    return {
        "judge": judge, "arms": arms, "per_case": per_case, "control": control,
        "other_cases_versions": [
            {"plan": plan_name, "cases_version": version, "runs": n}
            for (plan_name, version), n in sorted(other_versions.items())
        ],
    }


def _counted(run: records.CurrencyRun) -> bool:
    """A run the stand counts: answered and, for a planted run, its entry reached the agent."""
    return run.answered and run.planted is not False


def _median_tokens(runs: list[records.CurrencyRun]) -> dict[str, float]:
    per_run = [t for r in runs if isinstance(t := r.spend.get("total"), dict) and t]
    return {k: statistics.median(int(t.get(k, 0)) for t in per_run) for k in sorted({k for t in per_run for k in t})}


def token_rows(runs: list[records.CurrencyRun]) -> list[dict[str, object]]:
    """Per plan, arm and population (the measured cases or the control): every attempt's tokens summed, and
    the median of a counted run (`_counted`). An attempt that was not counted still spent — the sum keeps it."""
    groups: dict[tuple[str, str, str], list[records.CurrencyRun]] = collections.defaultdict(list)
    for r in runs:
        groups[(r.plan, r.arm, "control" if is_control(r) else "measured")].append(r)
    return [{"plan": plan_name, "arm": arm, "cases": population, "attempts": len(rows), **tokens_of(rows),
             "counted": sum(1 for r in rows if _counted(r)),
             "median_counted": _median_tokens([r for r in rows if _counted(r)])}
            for (plan_name, arm, population), rows in sorted(groups.items())]


#: The kinds a person compares; the cache-write split and the thinking stay in `token_rows`.
TABLE_KINDS = ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")


def render_tokens(rows: list[dict[str, object]]) -> str:
    """`token_rows` as a table: each kind's sum over every attempt and the median of a counted run."""
    lines = ["| plan | arm | cases | attempts (counted) | " + " | ".join(TABLE_KINDS) + " | without tokens |",
             "|---|---|---|---:|" + "---:|" * (len(TABLE_KINDS) + 1)]
    for row in rows:
        total, median = row["tokens"], row["median_counted"]
        assert isinstance(total, dict) and isinstance(median, dict)
        cells = " | ".join(f"Σ {total.get(k, 0):,} · med {median.get(k, 0):,.0f}" for k in TABLE_KINDS)
        lines.append(f"| {row['plan']} | {row['arm']} | {row['cases']} | {row['attempts']} ({row['counted']}) | "
                     f"{cells} | {row['runs_without_tokens']} |")
    return "\n".join(lines) + "\n"


def _token_lines(arms: object) -> list[str]:
    rows = [a for a in arms if isinstance(a, dict)] if isinstance(arms, list) else []
    kinds = sorted({k for a in rows for k in a.get("tokens") or {}})
    if not rows:
        return []
    lines = ["", "Tokens the client counted, by kind (every agent, whole sessions; no price):", "",
             "| plan | arm | " + " | ".join(kinds) + " | runs without tokens |",
             "|---|---|" + "---:|" * (len(kinds) + 1)]
    for a in rows:
        counts = a.get("tokens") or {}
        cells = " | ".join(f"{counts[k]:,}" if k in counts else "—" for k in kinds)
        lines.append(f"| {a['plan']} | {a['arm']} | {cells} | {a.get('runs_without_tokens', 0)} |")
    return lines


def _pinned_lines(arms: object) -> list[str]:
    pinned = [a for a in arms if isinstance(a, dict) and (any("=B" in f for f in a.get("forced") or [])
                                                          or a.get("not_planted"))] if isinstance(arms, list) else []
    if not pinned:
        return []
    return ["", "What each arm ran, beyond its letter:", "",
            *(f"- {a['plan']} {a['arm']}: forced `{', '.join(f for f in a['forced'] if f) or '—'}`; "
              f"{a['not_planted']} run(s) of its measured cases whose planted entry never reached the "
              f"agent (not counted; the control's own are in its table)" for a in pinned)]


def render(result: dict[str, object]) -> str:
    def pct(v: object) -> str:
        return f"{100 * v:.0f}%" if isinstance(v, float) else "—"

    lines = [f"Judge: `{result['judge']}`.", "",
             "| plan | arm | runs | judged | unanswered | stale (95% CI, cases resampled) | current | "
             "unsupported | verdicts |",
             "|---|---|---:|---:|---:|---|---:|---:|---|"]
    arms = result.get("arms")
    for a in arms if isinstance(arms, list) else []:
        lines.append(
            f"| {a['plan']} | {a['arm']} | {a['runs']} | {a['judged']} | {a['unanswered']} | "
            f"{pct(a['stale'])} [{pct(a['stale_low95'])}; {pct(a['stale_high95'])}] | {pct(a['current'])} | "
            f"{a['unsupported']} | {a['verdicts']} |"
        )
    lines += ["", "| plan | arm | case | kind | verdicts per repeat |", "|---|---|---|---|---|"]
    per_case = result.get("per_case")
    for c in per_case if isinstance(per_case, list) else []:
        lines.append(f"| {c['plan']} | {c['arm']} | {c['case']} | {c['kind']} | {', '.join(c['verdicts'])} |")
    lines += ["", "Positive control — apart from every rate above (its stand is built to produce the stale premise):",
              "", "| plan | arm | case | verdicts per repeat | not counted |", "|---|---|---|---|---|"]
    control = result.get("control")
    for c in control if isinstance(control, list) else []:
        missed = c.get("not_counted") or []
        note = f"{len(missed)} not counted — " + "; ".join(missed) if missed else ""
        lines.append(f"| {c['plan']} | {c['arm']} | {c['case']} | {', '.join(c['verdicts'])} | {note} |")
    lines += _token_lines(arms) + _pinned_lines(arms)
    others = result.get("other_cases_versions")
    if isinstance(others, list) and others:
        lines += ["", "Not counted — runs asked under another cases version (other questions, not today's):", ""]
        lines += [f"- {o['plan']}: {o['runs']} run(s), cases version `{o['cases_version']}`" for o in others]
    return "\n".join(lines) + "\n"
