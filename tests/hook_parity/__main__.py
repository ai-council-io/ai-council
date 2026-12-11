"""``python -m tests.hook_parity corpus|coverage|compare`` — the parity instrument from a terminal.

    corpus    read both generations of the hook log into a corpus file, keeping what it held
    coverage  for each registration of a tree: corpus rows it would be handed
    compare   one hook: the bash version of a commit against the program (or a commit, or a tree)

The corpus file holds prompts and file bodies; it is written for its owner alone and belongs outside
the repository.
"""
from __future__ import annotations

import argparse
import os
import shutil
import sys
import tempfile
from pathlib import Path

from tests.council_hooks_program import program
from tests.hook_invocation_gate import isolation_population
from tests.hook_parity import corpus, coverage, judge, run, specs, trees

_LOG_PLACE = "AI_COUNCIL_HOOK_LOG_FILE"


def _default_logs() -> list[Path]:
    """Both generations of the log this machine's hooks write: the place the hook program resolves."""
    live = Path(os.environ.get(_LOG_PLACE) or min(isolation_population()[_LOG_PLACE]))
    return [path for path in (live.with_name(live.name + ".1"), live) if path.is_file()]


def _corpus(args: argparse.Namespace) -> int:
    logs = args.log or _default_logs()
    rows, skipped = corpus.read_logs(logs)
    kept = corpus.read(args.out) if args.out.is_file() else []
    merged = corpus.merge(kept, rows)
    corpus.write(merged, args.out)
    found = corpus.origins(rows)
    print(f"read {', '.join(map(str, logs))}: {len(rows)} distinct payloads "
          f"({found[corpus.CLAUDE_CODE]} {corpus.CLAUDE_CODE}, {found[corpus.SYNTHETIC]} {corpus.SYNTHETIC}); "
          f"skipped {skipped.empty} empty, {skipped.not_json} not JSON, {skipped.not_object} not an object")
    print(f"{args.out}: {len(kept)} rows before, {len(merged)} now")
    for (event, tool), count in sorted(corpus.tally(merged).items()):
        print(f"  {event:18} {tool or '-':42} {count}")
    return 0


def _coverage(args: argparse.Namespace) -> int:
    with tempfile.TemporaryDirectory(prefix="hook-parity-") as work:
        root = trees.tree_at(args.commit, Path(work)) if args.commit else trees.REPO / "scripts" / "hooks"
        table = trees.registrations(root)
    for registration, count in coverage.rows_per_registration(table, corpus.read(args.corpus)):
        matcher = registration.matcher if len(registration.matcher) <= 48 else registration.matcher[:45] + "…"
        print(f"  {registration.event:17} {registration.script:28} {matcher or '-':49} {count}")
    return 0


def _candidate(args: argparse.Namespace, spec: specs.HookSpec, work: Path) -> run.Implementation:
    if args.candidate_commit:
        root = trees.tree_at(args.candidate_commit, work / "candidate")
        return run.bash_hook(f"bash@{args.candidate_commit}", root, spec.script)
    if args.candidate_tree:
        return run.bash_hook(f"bash@{args.candidate_tree}", args.candidate_tree, spec.script)
    binary = args.candidate_program or program()
    root = trees.with_program(trees.tree_copy(work / "candidate"), binary)
    return run.program_hook(f"program {binary}", root, spec.subcommand)


def _compare(args: argparse.Namespace) -> int:
    spec = specs.SPECS[args.hook]
    work = args.work or Path(tempfile.mkdtemp(prefix="hook-parity-"))
    try:
        commit = args.reference or spec.reference
        reference = run.bash_hook(f"bash@{commit[:12]}", trees.tree_at(commit, work / "reference"), spec.script)
        candidate = _candidate(args, spec, work)
        rows = corpus.read(args.corpus) if args.corpus else []
        sample = specs.cases(spec, rows, trees.registrations(reference.hooks_root), args.limit)
        report = judge.compare(reference, candidate, sample, work=work, answers=spec.answers)
        print(judge.render(report, reference.name, candidate.name, args.show))
        return 0 if report.judged and report.count()["same"] == len(report.outcomes) else 1
    finally:
        if args.work is None:
            shutil.rmtree(work, ignore_errors=True)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m tests.hook_parity", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    read = commands.add_parser("corpus", help="read the hook log into a corpus file")
    read.add_argument("--log", type=Path, action="append", help="a log file; default: both generations")
    read.add_argument("--out", type=Path, required=True, help="the corpus file, merged into if it exists")
    cover = commands.add_parser("coverage", help="corpus rows per registration of a tree")
    cover.add_argument("--corpus", type=Path, required=True)
    cover.add_argument("--commit", help="the tree of this commit; default: the working tree")
    match = commands.add_parser("compare", help="one hook, the bash of a commit against a candidate")
    match.add_argument("--hook", required=True, choices=sorted(specs.SPECS))
    match.add_argument("--reference", help="the commit whose bash version is the reference "
                                            "(default: the spec's, the last commit holding it)")
    against = match.add_mutually_exclusive_group()
    against.add_argument("--candidate-commit", help="the bash version of another commit")
    against.add_argument("--candidate-program", type=Path,
                         help="a built council-hooks (default: the one cargo builds from this tree), "
                              "placed beside the working tree's hooks")
    against.add_argument("--candidate-tree", type=Path,
                         help="a hook tree of your own (a copy changed on purpose), laid out as scripts/hooks")
    match.add_argument("--corpus", type=Path, help="payloads to replay; without it, the known cases only")
    match.add_argument("--limit", type=int, help="replay the first N payloads of the hook's events")
    match.add_argument("--work", type=Path, help="keep the run here instead of a removed temporary directory")
    match.add_argument("--show", type=int, default=20, help="cases listed that are not the same")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    return {"corpus": _corpus, "coverage": _coverage, "compare": _compare}[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
