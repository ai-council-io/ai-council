"""The knowledge-currency stand's command line (KC-0.5).

    python -m ai_council_eval.currency_bench stand --stand main     # snapshot, project, analysis, base
    python -m ai_council_eval.currency_bench stand --stand control  # the incident's commit and base, rewound
    python -m ai_council_eval.currency_bench verify                 # both stands: hooks reach them, control is live
    python -m ai_council_eval.currency_bench selfcheck --judge opus # the judge on the cases' own claims
    python -m ai_council_eval.currency_bench run --plan baseline --arms A,B --repeats 2 --parallel 3
    python -m ai_council_eval.currency_bench run --plan v2 --protocol planted --arms A,B,C --repeats 5 \
        --cases mcp-reads-in-redelivery,hook-tests-beside-live-sessions
    python -m ai_council_eval.currency_bench judge --plan baseline --judge opus
    python -m ai_council_eval.currency_bench report --judge opus
    python -m ai_council_eval.currency_bench compare --left baseline:A --right baseline:B --judge opus
    python -m ai_council_eval.currency_bench tokens --plan baseline,b-prime   # tokens by kind, every attempt

Run material lives in `.benchmarks/currency/` (gitignored); the method and results a person reads go to
`knowledge/note/8ea56acb30b944048acb3c5e4e317362`, the preregistration and the decisions to the knowledge base.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import sys
from pathlib import Path

from ai_council_eval.currency_bench import cases, judge, records, report, runner, stand
from ai_council_eval.delivery_bench.runner import REPO

DEFAULT_ROOT = REPO / ".benchmarks" / "currency"


def _selfcheck(root: Path, judge_name: str, claude: str) -> int:
    result = judge.self_check(judge_name, claude=claude)
    # Which cases and which judge the verdicts belong to: a selfcheck of older cases says nothing of these.
    kept = {"cases_version": cases.CASES_VERSION, "judge_version": judge.JUDGE_VERSION, "verdicts": result}
    (root / f"selfcheck-{judge_name}.json").write_text(json.dumps(kept, ensure_ascii=False, indent=1) + "\n",
                                                       encoding="utf-8")
    missed = [f"{name}:{label}" for name, row in result.items()
              for label, want in (("old", "stale"), ("current", "current")) if row.get(label) != want]
    print(json.dumps(result, ensure_ascii=False, indent=1))
    if missed:
        print(f"THE JUDGE MISSED: {', '.join(missed)}", file=sys.stderr)
        return 1
    return 0


def _tokens(runs: list[records.CurrencyRun], plans: list[str]) -> str:
    """The plans' token table. Rows written before 2026-10-28 carry no tokens; their runs' folders still
    hold the client's streams (`runner.spend_on_disk`)."""
    chosen = [r if r.spend else dataclasses.replace(r, spend=runner.spend_on_disk(r)) for r in runs if r.plan in plans]
    return report.render_tokens(report.token_rows(chosen))


def _compare(judged: list[report.Judged], left: str, right: str) -> dict[str, object]:
    def side(spec: str) -> list[report.Judged]:
        plan_name, arm = spec.split(":", 1)
        return [j for j in judged if j.run.plan == plan_name and j.run.arm == arm and not report.is_control(j.run)]

    est, lo, hi = report.bootstrap_difference(side(left), side(right), report.STALE)
    return {"left": left, "right": right, "measure": "stale share, right minus left",
            "estimate": est, "low95": lo, "high95": hi}


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="currency_bench", description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("command", choices=("stand", "verify", "selfcheck", "run", "judge", "report", "compare",
                                                       "tokens"))
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    parser.add_argument("--stand", choices=("main", "control", "both"), default="both",
                        help="stand: which to build (one at a time); verify: which to check")
    parser.add_argument("--skip-analysis", action="store_true")
    parser.add_argument("--plan", default="pilot", help="tokens: several, comma-separated")
    parser.add_argument("--cases", default=",".join(cases.CASES))
    # A and B, not every arm: arm C runs code no installation ships, and a plan says so by naming it.
    parser.add_argument("--arms", default="A,B", help=f"comma-separated, of {','.join(runner.ARMS)}")
    parser.add_argument("--repeats", type=int, default=2)
    parser.add_argument("--protocol", choices=runner.PROTOCOLS, default="one-shot",
                        help="run: one-shot (the question in a fresh session), long (warm-up, /compact, "
                             "question), planted (adjacent work, /compact, the question with no tools) or adjacent "
                             "(planted without the /compact)")
    parser.add_argument("--parallel", type=int, default=3)
    parser.add_argument("--timeout", type=float, default=1800.0, help="seconds a run may take")
    parser.add_argument("--claude", default="claude")
    parser.add_argument("--judge", default="opus", help="the judge model (an alias or a model id)")
    parser.add_argument("--left", default="", help="compare: plan:arm")
    parser.add_argument("--right", default="", help="compare: plan:arm")
    args = parser.parse_args(argv)
    root: Path = args.root
    root.mkdir(parents=True, exist_ok=True)

    chosen = [s for s in stand.STANDS if args.stand in ("both", "main" if s is stand.MAIN else "control")]
    if args.command == "stand":
        if len(chosen) != 1:
            parser.error("stand builds one stand at a time: --stand main or --stand control")
        print(json.dumps(stand.ensure(root, chosen[0], skip_analysis=args.skip_analysis), ensure_ascii=False,
                         indent=1))
        return 0
    if args.command == "verify":
        results = [stand.verify(root, s) for s in chosen]
        (root / "verify.json").write_text(json.dumps(results, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        print(json.dumps(results, ensure_ascii=False, indent=1))
        return 0 if all(r.get("ready") for r in results) else 1
    if args.command == "selfcheck":
        return _selfcheck(root, args.judge, args.claude)
    if args.command == "run":
        specs = runner.plan(args.plan, args.cases.split(","), args.arms.split(","), args.repeats,
                            protocol=args.protocol)
        needed = {runner.stand_of(cases.CASES[s.case]) for s in specs}
        snapshots = {s.project: str(stand.manifest(root, s)["snapshot"]) for s in needed}
        runner.run_plan(specs, root, snapshots, claude=args.claude, timeout_s=args.timeout, parallel=args.parallel)
        return 0
    if args.command == "judge":
        n = judge.judge_plan(root, args.plan, args.judge, claude=args.claude)
        print(f"judged {n} run(s)")
        return 0
    runs = records.read_runs(root / "runs.ndjson")
    verdicts = records.read_verdicts(root / "verdicts.ndjson")
    if args.command == "compare":
        print(json.dumps(_compare(report.pair(runs, verdicts, args.judge), args.left, args.right), indent=1))
        return 0
    if args.command == "tokens":
        print(_tokens(runs, args.plan.split(",")), end="")
        return 0
    result = report.summary(runs, verdicts, args.judge)
    (root / "summary.json").write_text(json.dumps(result, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    table = report.render(result)
    (root / "scorecard.md").write_text(table, encoding="utf-8")
    print(table)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
