"""The delivery benchmark's command line (ADR-178 stage 5).

    python -m ai_council_eval.delivery_bench stand            # project, analysis, planted rules and entries
    python -m ai_council_eval.delivery_bench verify           # the queue's road through the real hooks
    python -m ai_council_eval.delivery_bench run --plan pilot --arms control,A,B --repeats 2
    python -m ai_council_eval.delivery_bench report           # summary.json, recomputed from runs.ndjson
    python -m ai_council_eval.delivery_bench compare --plan item1-v3 --hooks v1,v2   # B minus A, by token kind

Run material lives in `.benchmarks/delivery/` (gitignored); the scorecard a person reads goes to
`docs/benchmarks/`, the conclusions to the knowledge base.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from ai_council_eval.delivery_bench import compare, records, runner, stand, tasks

DEFAULT_ROOT = runner.REPO / ".benchmarks" / "delivery"


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="delivery_bench", description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("command", choices=("stand", "verify", "run", "report", "compare"))
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    parser.add_argument("--plan", default="pilot")
    parser.add_argument("--tasks", default=",".join(tasks.TASKS))
    parser.add_argument("--arms", default=",".join(runner.ARMS))
    parser.add_argument("--repeats", type=int, default=2)
    parser.add_argument("--timeout", type=float, default=1200.0, help="seconds a run may take")
    parser.add_argument("--claude", default="claude")
    parser.add_argument("--skip-analysis", action="store_true")
    parser.add_argument("--hooks", default="", help="compare: hook versions declared equivalent, comma-separated")
    parser.add_argument("--with-code-only", action="store_true", help="compare: leave out runs that wrote no code")
    args = parser.parse_args(argv)
    root: Path = args.root
    root.mkdir(parents=True, exist_ok=True)

    if args.command == "stand":
        project_id = stand.ensure_project(root)
        job = "" if args.skip_analysis else stand.analyse(project_id)
        planted = stand.plant(project_id)
        manifest = {"project_id": project_id, "analysis_job": job, "fixture": runner.fixture.digest(), **planted}
        (root / "stand.json").write_text(json.dumps(manifest, indent=1) + "\n", encoding="utf-8")
        print(json.dumps(manifest, indent=1))
        return 0
    if args.command == "verify":
        result = stand.verify(root)
        (root / "verify.json").write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8")
        print(json.dumps(result, indent=1))
        failed = [task for task, row in result.items()
                  if not all(row.get(k) for k in ("A_queued", "A_key_whole"))]
        if failed:
            print(f"NOT READY: {', '.join(failed)}", file=sys.stderr)
            return 1
        return 0
    if args.command == "run":
        specs = runner.plan(args.plan, args.tasks.split(","), args.arms.split(","), args.repeats)
        runner.run_plan(specs, root, claude=args.claude, timeout_s=args.timeout)
        return 0
    if args.command == "compare":
        runs = records.read_runs(root / "runs.ndjson")
        declared = {v for v in args.hooks.split(",") if v} or None
        result = compare.compare(runs, args.plan, hooks=declared, with_code_only=args.with_code_only)
        print(compare.render(result), end="")
        return 0
    rows = records.write_summary(root / "runs.ndjson", root / "summary.json")
    table = records.render_markdown(rows, records.rows_digest(root / "runs.ndjson"))
    (root / "scorecard.md").write_text(table, encoding="utf-8")
    print(table)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
