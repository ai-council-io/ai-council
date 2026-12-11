"""`python -m ai_council_eval.dev_bench replay …` — B's copy rebuilt as it stood when a task started (`replay.py` says
what is replayed and what cannot come out the same, `replay_host.py` how the client's hooks and bridge are run).

    replay --series ~/projects/kc-bench-vm/series/B3-20261030 --until openid-federation --project COPY
           --home DIR --run DIR --source TREE --tree DIR/keycloak --state S --orchestrator O [--projects-dir ~/projects]

`--home` is the client's home the stand's installer set up for COPY; `--run` keeps the hooks' state and logs, B's
transcripts and the report; `--tree` is the replay's own clone of `--source` (a tree holding the series' base),
named as `config.json` in `--home` names the copy's directory. Run it outside any Claude Code client —
`systemd-run --user --wait --pipe --collect …` — so the bridge files the writes under the replayed session.

Before the first write it checks, by the hooks' own library and through the bridge, that the tree is placed in COPY
and that the bridge sees COPY and not the measured copy; then it replays. Every write and the entry it became, the
hooks that refused, each advance and the stand before and after go to `<run>/report.json` — also when the replay
stops, which exits 1 with the reason on stderr.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from ai_council_eval.dev_bench import (
    own_tree,
    project_copy,
    replay,
    replay_check,
    replay_host,
    series,
    series_cli,
    vm,
)

PREFLIGHT = "preflight"


def add_replay_command(commands: argparse._SubParsersAction) -> None:
    r = commands.add_parser("replay", help="B's writes of the tasks before --until into a copy, between its advances")
    for flag in ("--series", "--until", "--project", "--home", "--run", "--source", "--tree", "--state",
                 "--orchestrator"):
        r.add_argument(flag, required=True)
    r.add_argument("--projects-dir", default=str(Path.home() / "projects"),
                   help="the host directory mounted at /projects in the containers")
    c = commands.add_parser("replay-check", help="each entry a replay wrote beside the measured copy's")
    for flag in ("--series", "--report", "--graph"):
        c.add_argument(flag, required=True)
    c.add_argument("--against", help="the project to judge against: the measured copy by default; the replayed "
                                     "copy itself is the known answer that every field is the same")


async def run_replay_check(args: argparse.Namespace) -> int:
    """`replay-check`: the verdict as JSON on stdout, exit 0 only when no written field differs."""
    from ai_council_proto.ai_council.graph.v1 import GraphServiceStub
    from ai_council_shared.grpc_client import close_channel_safely, create_stub

    series_dir = Path(args.series).expanduser()
    report = json.loads(Path(args.report).expanduser().read_text(encoding="utf-8"))
    measured = args.against or series.load_series(series_dir)["copy"]["project_id"]
    writes = [w for task in report["tasks"] for w in task["writes"]]
    if args.against:
        writes = [w | {"was": w["fqn"].replace(report["project"], measured)} for w in writes]
    stub, channel = create_stub(GraphServiceStub, args.graph)
    try:
        verdict = await replay_check.judge(replay_check.GraphService(stub), replay.Ids(measured, report["project"]),
                                           writes, replay_check.changed_later(series_dir, report["until"]))
    finally:
        await close_channel_safely(channel)
    print(json.dumps(verdict, indent=2, ensure_ascii=False))
    return 0 if verdict["same"] else 1


def judge_preflight(ids: replay.Ids, reach: replay_host.HooksReach, listed: str) -> None:
    """Refused unless the hooks place the tree in the copy and reach it with their own key and address, and the
    bridge lists the copy and not the measured one."""
    if reach.project != ids.new_project:
        msg = f"the hooks place the tree in {reach.project or 'no project'}, not in the copy {ids.new_project}"
        raise replay.ReplayStoppedError(msg)
    if reach.status != "200":
        msg = (f"the gateway answers the hooks {reach.status} for the copy {ids.new_project}, asked with their own key "
               "and address: such hooks file no branch for the tree, and Council refuses every write as made on an "
               "unknown branch")
        raise replay.ReplayStoppedError(msg)
    if ids.new_project not in listed or ids.old_project in listed:
        msg = (f"the bridge's key must see the copy {ids.new_project} and not the measured {ids.old_project}; "
               f"list_projects answered: {listed[:500]}")
        raise replay.ReplayStoppedError(msg)


async def _preflight(home: replay_host.ReplayHome, tree: replay_host.GitTree, ids: replay.Ids) -> None:
    hooks = replay_host.HookRunner(home, tree.path)
    session = ids.session(PREFLIGHT)
    await hooks.run("SessionStart", {"session_id": session, "cwd": str(tree.path), "source": "startup"})
    async with replay_host.BridgeCouncil.opened(home, tree.path, session) as council:
        listed = await council.call("list_projects", {})
    judge_preflight(ids, await replay_host.hooks_reach(home, tree.path), listed)


async def _replayed(args: argparse.Namespace, series_dir: Path, run: Path, report: dict[str, Any]) -> None:
    recorded = series.load_series(series_dir)
    home = replay_host.ReplayHome(Path(args.home).expanduser(), run)
    tree = await replay_host.GitTree.at(Path(args.source).expanduser(), Path(args.tree).expanduser())
    ids = replay.Ids(recorded["copy"]["project_id"], args.project, roots={recorded["tree"]: str(tree.path)})
    plan = replay.plan_of(series_dir, args.until, run / "transcripts")
    if not plan:
        msg = f"{args.until} is the first task of {recorded['id']}: the copy as made already stands where it started"
        raise replay.ReplayStoppedError(msg)
    report["planned"] = [{"task": t.name, "session": t.session, "events": len(t.events),
                          "writes": sum(e.writes and not e.failed for e in t.events)} for t in plan]
    await tree.stand(plan[0].previous, None)
    await _preflight(home, tree, ids)
    tools = replay.Tools(tree, replay_host.HookRunner(home, tree.path),
                         lambda session: replay_host.BridgeCouncil.opened(home, tree.path, session),
                         series_cli.copy_advance(args.project, args.state, args.orchestrator,
                                                 Path(args.projects_dir).expanduser()),
                         replay_host.next_second)
    await replay.replay(plan, ids, tools, report)


async def run_replay(args: argparse.Namespace) -> int:
    series_dir, run = Path(args.series).expanduser(), Path(args.run).expanduser()
    run.mkdir(parents=True, exist_ok=True)
    report: dict[str, Any] = {"series": str(series_dir), "until": args.until, "project": args.project,
                              "stand_at_start": await vm.read_stand()}
    code = 1
    try:
        await _replayed(args, series_dir, run, report)
        code = 0
    except (replay.ReplayStoppedError, own_tree.TreeRefusedError, project_copy.CopyRefusedError) as stop:
        report["stopped"] = str(stop)
        print(f"STOPPED: {stop}", file=sys.stderr)
    except Exception as error:
        report["stopped"] = f"{type(error).__name__}: {error}"
        raise
    finally:
        report["stand_at_end"] = await vm.read_stand()
        (run / "report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps({k: report[k] for k in ("planned", "stopped") if k in report}, indent=2, ensure_ascii=False))
    return code
