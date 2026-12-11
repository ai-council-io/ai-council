"""`python -m ai_council_eval.dev_bench series …` — the series runner's command line (`series.py` says what each
step does and refuses).

    series start    --id S --variant a|b --tasks 54280,52912,50740 [--kit DIR] [--claude-bin claude]
                    [--oauth-token-file ~/projects/kc-bench-vm/claude-oauth-token | --login]
                    [--from SERIES/TASK]     continue SERIES from its accepted TASK: a repeat of the tasks after it
                    B: --copy UUID --state S --graph G --vector V [--projects-dir ~/projects]
    series extend   --id S --task T          a task added to a series already started (recorded as added later)
    series run      --id S --task T          after a restore (an evaluation), puts the VM back first: the tree at
                                             the task before's result, the agent's memory from that task
    series rework   --id S --task T --text FILE
    series continue --id S --task T
    series follow   --id S --task T          a call the VM went on with after this command was gone: wait, record
    series accept   --id S --task T          B: --state S --orchestrator O [--projects-dir ~/projects]
    series evaluate --id S [--task T]        every accepted task on the reference VM, or T alone (as among them)
    series reconcile --id S                  each task's client spend beside its transcripts, and Council's traces
    series compare  --a A --b B              a series of A beside one of B (`compare.py`), written beside them

A series lives in `--root/<id>/` (`~/projects/kc-bench-vm/series` by default: under `~/projects`, where the owner
keeps work, and not hidden, so the multipass snap can read and write it). The kit (`~/projects/keycloak-bench-vm` by
default) holds the experiment's definition and tools. A step that is refused or stops exits 1 with the reason on
stderr; what it recorded stays.

The client logs in with the owner's long-lived token (`claude setup-token`, kept on the host, mode 600), which
every call is given anew — a snapshot never holds it; `--login` instead leaves the login to the owner, inside the
VM after `start`. A series records which.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Any

from ai_council_shared.grpc_client import close_channel_safely, create_stub

from ai_council_eval.dev_bench import accepted, own_tree, project_copy, series
from ai_council_eval.dev_bench.compare import CompareRefusedError
from ai_council_eval.dev_bench.vm import MachineError, MultipassEvaluation, MultipassMachine

DEFAULT_ROOT = Path.home() / "projects" / "kc-bench-vm" / "series"
DEFAULT_KIT = Path.home() / "projects" / "keycloak-bench-vm"
DEFAULT_TOKEN_FILE = Path.home() / "projects" / "kc-bench-vm" / "claude-oauth-token"
#: The preregistered bound of one call of the agent; the VM stops the service past it.
MAX_CALL_S = 21_600


def add_series_commands(commands: argparse._SubParsersAction) -> None:
    steps = commands.add_parser("series", help="run a series of the keycloak measurement").add_subparsers(
        dest="step", required=True)
    for name in ("start", "extend", "run", "rework", "continue", "follow", "accept", "evaluate", "reconcile"):
        step = steps.add_parser(name)
        step.add_argument("--id", required=True)
        step.add_argument("--root", default=str(DEFAULT_ROOT))
        if name not in ("start", "evaluate", "reconcile"):
            step.add_argument("--task", required=True)
    steps.choices["evaluate"].add_argument(
        "--task", help="judge only this task again, as among the others (a measure corrected after the evaluation)")
    pair = steps.add_parser("compare")
    pair.add_argument("--a", required=True, help="the series of variant A")
    pair.add_argument("--b", required=True, help="the series of variant B")
    pair.add_argument("--root", default=str(DEFAULT_ROOT))
    _add_start_arguments(steps.choices["start"])
    steps.choices["rework"].add_argument("--text", required=True, help="the findings the agent is given")
    for flag in ("--state", "--orchestrator"):
        steps.choices["accept"].add_argument(flag)
    for name in ("start", "accept"):
        steps.choices[name].add_argument("--projects-dir", default=str(Path.home() / "projects"))


def _add_start_arguments(start: argparse.ArgumentParser) -> None:
    start.add_argument("--variant", choices=("a", "b"), required=True)
    start.add_argument("--tasks", required=True, help="the series' tickets, in order, comma-separated")
    start.add_argument("--kit", default=str(DEFAULT_KIT))
    start.add_argument("--claude-bin", default="claude", help="the client in the VM (a stand-in only to check it)")
    start.add_argument("--max-call-s", type=int, default=MAX_CALL_S)
    login = start.add_mutually_exclusive_group()
    login.add_argument("--oauth-token-file", default=str(DEFAULT_TOKEN_FILE),
                       help="the owner's `claude setup-token` token, mode 600; never copied into a snapshot")
    login.add_argument("--login", action="store_true", help="no token: the owner logs in inside the VM")
    start.add_argument("--from", dest="start_from", metavar="SERIES/TASK",
                       help="continue the series SERIES (under --root) from its accepted TASK, with the tasks that "
                            "came after it there")
    for flag in ("--copy", "--state", "--graph", "--vector"):
        start.add_argument(flag)


def _machine(series_dir: Path) -> MultipassEvaluation:
    recorded = series.load_series(series_dir)
    auth = recorded.get("auth") or {"kind": "login"}
    token = Path(auth["file"]) if auth["kind"] == "token" else None
    return MultipassEvaluation(vm=recorded["vm"], kit=Path(recorded["kit"]), tree=recorded["tree"], token_file=token)


async def _copy_at_start(args: argparse.Namespace) -> series.CopyAtStart | None:
    """B's copy: its own tree off the project's mark, and its fingerprint as the series starts."""
    if not args.copy:
        return None
    from ai_council_proto.ai_council.graph.v1 import GraphServiceStub
    from ai_council_proto.ai_council.state.v1 import StateServiceStub
    from ai_council_proto.ai_council.vector.v1 import VectorServiceStub

    made = [create_stub(StateServiceStub, args.state), create_stub(GraphServiceStub, args.graph),
            create_stub(VectorServiceStub, args.vector)]
    stubs = project_copy.Stubs(*(stub for stub, _ in made))
    try:
        project = await project_copy.read_project(stubs.state, args.copy)
        tree = own_tree.held_tree(own_tree.ProjectsDir(Path(args.projects_dir)), project_copy.copy_mark(project))
        if tree is None:
            msg = f"{project.name} ({project.id}) has no tree of its own; B runs on a copy made with --tree"
            raise series.SeriesRefusedError(msg)
        names = project_copy.placeholders(project.id, ((r.id, r.name) for r in project.repositories))
        graph = await project_copy.graph_digest(stubs.graph, project.id, names, 0)
        vectors = await project_copy.vector_digest(stubs.vector, project.id, names)
    finally:
        for _, channel in made:
            await close_channel_safely(channel)
    return series.CopyAtStart(project.id, tree, {"graph": graph.described(), "vectors": vectors})


async def _start(args: argparse.Namespace) -> dict[str, Any]:
    kit = series.Kit.load(Path(args.kit).expanduser())
    token = None if args.login else Path(args.oauth_token_file).expanduser()
    root = Path(args.root).expanduser()
    start = series.StartPoint.parse(root, args.start_from) if args.start_from else None
    spec = series.SeriesSpec(args.id, args.variant, kit, args.tasks.split(","), args.claude_bin, args.max_call_s,
                             token, start)
    machine = MultipassMachine(vm=kit.vm, kit=kit.root, tree=kit.tree, token_file=token)
    series_dir = await series.start_series(machine, root, spec, await _copy_at_start(args))
    return series.load_series(series_dir)


def copy_advance(project_id: str, state_address: str, orchestrator_address: str, projects_dir: Path,
                 ) -> series.Advance:
    """An accepted result into the copy `project_id` and analysed there (`accepted.advance`), channels opened for
    each result and closed after it."""

    async def advance(bundle: Path, commit: str) -> dict[str, Any]:
        from ai_council_proto.ai_council.orchestrator.v1 import OrchestratorServiceStub
        from ai_council_proto.ai_council.state.v1 import StateServiceStub

        (state, a), (orchestrator, b) = (create_stub(StateServiceStub, state_address),
                                         create_stub(OrchestratorServiceStub, orchestrator_address))
        try:
            report = await accepted.advance(project_copy.Stubs(state, None, None, orchestrator),
                                            own_tree.ProjectsDir(projects_dir), project_id,
                                            accepted.Accepted(bundle, commit))
        finally:
            a.close()
            b.close()
        return asdict(report) | {"asked": report.asked, "known": report.known}

    return advance


def _advance(args: argparse.Namespace, recorded: dict[str, Any]) -> series.Advance | None:
    """B's acceptance into Council's copy, or None for A."""
    if not recorded.get("copy"):
        return None
    if not (args.state and args.orchestrator):
        return None  # refused by `accept_task`, which names what is missing
    return copy_advance(recorded["copy"]["project_id"], args.state, args.orchestrator, Path(args.projects_dir))


async def _step(args: argparse.Namespace) -> dict[str, Any]:
    series_dir = Path(args.root).expanduser() / args.id
    polling = project_copy.Polling(series.load_series(series_dir)["max_call_s"] + 600.0, series.CALL_POLL_S)
    machine = _machine(series_dir)
    if args.step == "run":
        return await series.run_task(machine, series_dir, args.task, polling)
    if args.step == "follow":
        return await series.follow_task(machine, series_dir, args.task, polling)
    if args.step in (series.REWORK, series.CONTINUE):
        text = Path(args.text) if args.step == series.REWORK else None
        return await series.resume_task(machine, series_dir, args.task, series.Resume(args.step, text), polling)
    return await series.accept_task(machine, series_dir, args.task,
                                    _advance(args, series.load_series(series_dir)))


async def run_series(args: argparse.Namespace) -> int:
    try:
        if args.step == "start":
            out = await _start(args)
        elif args.step == "extend":
            out = series.extend_series(Path(args.root).expanduser() / args.id, args.task)
        elif args.step == "evaluate":
            from ai_council_eval.dev_bench import evaluation

            series_dir = Path(args.root).expanduser() / args.id
            out = await evaluation.evaluate_series(_machine(series_dir), series_dir, args.task)
        elif args.step == "reconcile":
            from ai_council_eval.dev_bench import transcripts

            out = transcripts.reconcile_series(Path(args.root).expanduser() / args.id)
        elif args.step == "compare":
            from ai_council_eval.dev_bench import compare

            root = Path(args.root).expanduser()
            out = compare.write_comparison(root / args.a, root / args.b)
        else:
            out = await _step(args)
    except (series.SeriesRefusedError, series.SeriesStoppedError, MachineError, own_tree.TreeRefusedError,
            project_copy.CopyRefusedError, CompareRefusedError) as exc:
        print(f"{type(exc).__name__.removesuffix('Error').upper()}: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0

