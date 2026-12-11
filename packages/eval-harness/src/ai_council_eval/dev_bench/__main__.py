"""The A/B development bench's command line (plan: `knowledge/decision/b25eac15b5624adaaa0afabaaffae2d9`).

    python -m ai_council_eval.dev_bench tickets --graph G --live-project L --bench-project B [--write]
    python -m ai_council_eval.dev_bench copy --source P --name NAME --state S --graph G --vector V [--tree DIR]
    python -m ai_council_eval.dev_bench resume --project COPY --state S --graph G --vector V
    python -m ai_council_eval.dev_bench check --project COPY --state S --graph G --vector V
    python -m ai_council_eval.dev_bench digest --project P --state S --graph G --vector V
    python -m ai_council_eval.dev_bench drop --project P --state S --graph G --vector V --orchestrator O
    python -m ai_council_eval.dev_bench access --project COPY --state S --authz A --key-file FILE
    python -m ai_council_eval.dev_bench advance --project COPY --bundle FILE --commit SHA --state S --orchestrator O
    python -m ai_council_eval.dev_bench series start|run|rework|continue|accept|evaluate --id SERIES …
    python -m ai_council_eval.dev_bench replay --series B --until TASK --project COPY --home H --run R …
    python -m ai_council_eval.dev_bench replay-check --series B --report R/report.json --graph G [--against P]

`tickets` copies a live project's tickets into the bench as they were at its base commit (dry run without
`--write`). `copy` makes an exact copy of a frozen project for one measurement and judges it (exit 1 when it
did not come out exact); `resume` finishes a copy a failed run left partial; `check` judges a copy again as
it stands; `digest` prints the fingerprint a measurement's article names; `drop` deletes a copy this tool
made and checks it left nothing (`project_copy.py` says what each one does and does not do); `access` makes the
bench user see the copy and nothing else, and writes its key to FILE, never to the output (`bench_access.py`).
`copy --tree DIR` gives the copy a working tree of its own, DIR beside its source's in the projects directory
(`own_tree.py`); only such a copy takes `advance`: an accepted commit from a git bundle moved into that tree and
analysed by Council, exit 0 only when the copy's graph then describes it (`accepted.py`). `--projects-dir` is
the host directory the containers mount at `/projects` (`~/projects` by default). `series` runs a series of the
keycloak measurement in its VM (`series.py`, `series_cli.py`). `replay` rebuilds a copy as B's stood when a task
started: the tasks before it advanced into it one by one, with B's own writes into Council replayed between the
advances through the client's hooks and bridge (`replay.py`, `replay_host.py`, `replay_cli.py`).

The addresses are the services' gRPC ports — state 50054, graph 50052, vector 50053, orchestrator 50055.
The compose stack does not publish them; on a Linux host each container's own address answers:
`docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' ai-council-graph-service-1`.
`copy` makes the clone root inside the container that mounts `/clones` for writing (`--clones-container`,
the orchestrator's by default).

The copy is read through graph-service and written through `BatchUpsert` — never into Neo4j directly — and
after the write it checks itself: no trace of an answer in the bench's tickets, while the live project,
the positive control, still holds them. A trace found in the bench makes the run exit 1.

A one-shot developer tool: a failed call ends the run with its error, and the copy is idempotent, so the
answer to a failure is to run it again.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

from ai_council_proto.ai_council.graph.v1 import (
    GetKnowledgeBatchRequest,
    GraphServiceStub,
    ProjectRequest,
    QueryRequest,
)
from ai_council_shared.branch_vocabulary import BRANCH_ALL
from ai_council_shared.graph_batch import EdgeRow, NodeRow, upsert_rows
from ai_council_shared.graph_query import query_rows
from ai_council_shared.grpc_client import close_channel_safely, create_stub

from ai_council_eval.dev_bench import accepted, bench_access, own_tree, project_copy, replay_cli, series_cli, tickets

_PAGE = 200


@dataclass(frozen=True)
class _Projects:
    """The live project the tickets are read from, and the bench they are copied into."""

    live: str
    bench: str

_TICKETS = ("MATCH (t:Ticket {project_id: $project_id}) "
            "RETURN properties(t) AS ticket, EXISTS { (t)<-[:DISTILLED_FROM]-() } AS distilled "
            "ORDER BY t.fqn SKIP toInteger($skip) LIMIT toInteger($limit)")
_SOURCE = "MATCH (s:TicketSource {project_id: $project_id}) RETURN properties(s) AS source"
_BENCH_TICKETS = "MATCH (t:Ticket {project_id: $project_id}) RETURN t.fqn AS fqn"
_TRACE = ("MATCH (t:Ticket {project_id: $project_id}) WHERE toLower(coalesce(t.subject, '') + ' ' + "
          "coalesce(t.description, '') + ' ' + coalesce(t.journals, '')) CONTAINS toLower($trace) RETURN count(t) AS n")


async def _query(stub: GraphServiceStub, project: str, cypher: str, **params: str) -> list[dict]:
    reply = await stub.query(QueryRequest(cypher=cypher, parameters={"project_id": project, **params},
                                          project_id=project))
    return query_rows(reply)


async def _live_tickets(stub: GraphServiceStub, ids: _Projects) -> list[tuple[dict, bool]]:
    out: list[tuple[dict, bool]] = []
    while page := await _query(stub, ids.live, _TICKETS, skip=str(len(out)), limit=str(_PAGE)):
        out += [(row["ticket"], bool(row["distilled"])) for row in page]
    return out


async def _visible(stub: GraphServiceStub, ids: _Projects, fqns: list[str]) -> set[str]:
    """Which of these entries the bench holds, under the predicate delivery reads them with (ADR-078), on every
    branch: the copy is asked what it holds, not what one line of it sees."""
    seen: set[str] = set()
    for i in range(0, len(fqns), 500):
        reply = await stub.get_knowledge_batch(GetKnowledgeBatchRequest(
            project_id=ids.bench, fqns=fqns[i:i + 500], fqns_only=True, branch=BRANCH_ALL))
        seen |= {str(e["fqn"]) for e in json.loads(reply.json_payload).get("entries", [])}
    return seen


def _take(live: list[tuple[dict, bool]]) -> tuple[list[dict[str, str]], list[str]]:
    vocab = tickets.vocabulary([t for t, _ in live])
    snapshot, notes = [], []
    restored = trimmed = 0
    for ticket, _ in live:
        props, said = tickets.at_base(ticket, tickets.KEYCLOAK, vocab)
        notes += said
        if props is not None:
            snapshot.append(props)
            restored += props["status"] != ticket.get("status")
            trimmed += props["journals"] != json.dumps(json.loads(ticket.get("journals") or "[]"), ensure_ascii=False)
    print(f"status set back to the base on {restored} ticket(s); comments cut on {trimmed}")
    return snapshot, notes


async def _plan(stub: GraphServiceStub, ids: _Projects) -> tuple[list[NodeRow], list[EdgeRow]]:
    live = await _live_tickets(stub, ids)
    source = (await _query(stub, ids.live, _SOURCE))[0]["source"]
    snapshot, notes = _take(live)
    bench = ids.bench
    wanted = [tickets.bench_entry(p["knowledge_fqn"], bench) for p in snapshot if p.get("knowledge_fqn")]
    distilled = {str(t["external_id"]) for t, d in live if d}
    nodes, edges = tickets.rows(snapshot, bench=bench, source=source, distilled=distilled,
                                bench_entries=await _visible(stub, ids, wanted))
    print(f"live tickets {len(live)}; copied {len(snapshot)}; not copied {len(live) - len(snapshot)}; "
          f"DISTILLED_FROM {sum(e.edge_type == 'DISTILLED_FROM' for e in edges)} (live {len(distilled)}); "
          "left out or dropped, named:")
    print("\n".join(f"  {n}" for n in notes) or "  nothing")
    return nodes, edges


async def _check(stub: GraphServiceStub, ids: _Projects) -> int:
    """Each trace in the bench (must be 0) beside the live project (the control: must not be 0)."""
    leaked = 0
    for trace in tickets.KEYCLOAK.traces:
        bench = (await _query(stub, ids.bench, _TRACE, trace=trace))[0]["n"]
        live = (await _query(stub, ids.live, _TRACE, trace=trace))[0]["n"]
        print(f"  trace {trace!r}: bench {bench}, live {live}")
        leaked += bench
    return leaked


async def _copy(stub: GraphServiceStub, ids: _Projects, write: bool, only: set[str] | None = None) -> int:
    try:
        nodes, edges = await _plan(stub, ids)
        if only:
            nodes, edges = tickets.only(nodes, edges, only)
    except tickets.SnapshotRefusedError as exc:
        print(f"REFUSED: {exc}")
        return 1
    if only:
        print(f"only {', '.join(f'#{t}' for t in sorted(only))}: {len(edges)} edge(s); "
              "every other ticket stays as the bench holds it")
    elif stray := tickets.strays({str(r["fqn"]) for r in await _query(stub, ids.bench, _BENCH_TICKETS)}, nodes):
        print(f"REFUSED: the bench already holds {len(stray)} ticket(s) this snapshot would not write: {stray[:10]}")
        return 1
    if not write:
        print("dry run: nothing written (--write writes it)")
        return 0
    written = await upsert_rows(stub, nodes=nodes, edges=edges)
    print(f"written: {written.nodes} node(s), {written.edges} edge(s)")
    if only:  # the reconcile is project-wide: it would move the links of tickets nobody named
        print("MENTIONS not reconciled: under --only every other ticket keeps the links it has")
    else:
        mentions = await stub.reconcile_ticket_mentions(ProjectRequest(project_id=ids.bench))
        print(f"MENTIONS reconciled: {mentions.json_payload}")
    return 1 if await _check(stub, ids) else 0


async def _tickets(address: str, ids: _Projects, write: bool, only: set[str] | None = None) -> int:
    stub, channel = create_stub(GraphServiceStub, address)
    try:
        return await _copy(stub, ids, write, only)
    finally:
        await close_channel_safely(channel)


def _report(report: project_copy.CopyReport) -> dict:
    def named(ids: list[str]) -> dict:
        return {"count": len(ids), "first": ids[:5]}
    vectors = {c: {"source_points": v.source_points, "copy_points": v.copy_points, "missing": named(v.missing),
                   "payload_differs": named(v.payload_differs), "vector_differs": named(v.vector_differs),
                   "traced": named(v.traced), "max_delta": v.max_delta} for c, v in report.vectors.items()}
    return {"source": report.source_id, "copy": report.target_id, "exact": report.exact, "moved": report.moved,
            "points": report.points, "source_graph": report.source_graph.described(),
            "copy_graph": report.copy_graph.described(), "vectors": vectors}


def _stubs(args: argparse.Namespace) -> tuple[project_copy.Stubs, list]:
    from ai_council_proto.ai_council.orchestrator.v1 import OrchestratorServiceStub
    from ai_council_proto.ai_council.state.v1 import StateServiceStub
    from ai_council_proto.ai_council.vector.v1 import VectorServiceStub

    made = [create_stub(StateServiceStub, args.state), create_stub(GraphServiceStub, args.graph),
            create_stub(VectorServiceStub, args.vector)]
    if getattr(args, "orchestrator", None):
        made.append(create_stub(OrchestratorServiceStub, args.orchestrator))
    return project_copy.Stubs(*(stub for stub, _ in made)), [channel for _, channel in made]


async def _judged(stubs: project_copy.Stubs, args: argparse.Namespace) -> project_copy.CopyReport:
    """`copy`, `resume` or `check`: each ends with the copy judged against its source."""
    if args.command == "check":
        return await project_copy.check_copy(stubs, args.project, args.batch)
    clones = project_copy.DockerCloneRoot(args.clones_container)
    if args.command == "resume":
        return await project_copy.resume_copy(stubs, args.project, clones, args.batch)
    tree = own_tree.TreeRequest(_projects_dir(args), args.tree) if args.tree else None
    return await project_copy.make_copy(stubs, args.source, project_copy.CopyTarget(args.name, tree), clones,
                                        args.batch)


async def _run(args: argparse.Namespace) -> int:
    stubs, channels = _stubs(args)
    try:
        if args.command in ("copy", "resume", "check"):
            report = await _judged(stubs, args)
            print(json.dumps(_report(report), indent=2))
            return 0 if report.exact else 1
        if args.command == "drop":
            dropped = await project_copy.drop_copy(stubs, args.project, projects=_projects_dir(args))
            print(json.dumps(asdict(dropped) | {"empty": dropped.empty}, indent=2))
            return 0 if dropped.empty else 1
        project = await project_copy.read_project(stubs.state, args.project)
        names = project_copy.placeholders(project.id, ((r.id, r.name) for r in project.repositories))
        graph = await project_copy.graph_digest(stubs.graph, project.id, names, args.batch)
        vectors = await project_copy.vector_digest(stubs.vector, project.id, names)
        print(json.dumps({"project": project.id, "graph": graph.described(), "vectors": vectors}, indent=2))
        return 0
    finally:
        for channel in channels:
            await close_channel_safely(channel)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="dev_bench", description=(__doc__ or "").split("\n\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    t = commands.add_parser("tickets", help="copy a live project's tickets into the bench as at its base")
    t.add_argument("--graph", required=True, help="graph-service gRPC address, host:port")
    t.add_argument("--live-project", required=True, help="the project the tickets are read from")
    t.add_argument("--bench-project", required=True, help="the bench they are copied into")
    t.add_argument("--write", action="store_true", help="write the copy (without it: a dry run)")
    t.add_argument("--only", nargs="+", metavar="TICKET",
                   help="write these tickets alone — a task added after the copy; the rest stays as it is")
    _copy_commands(commands)
    v = commands.add_parser("advance", help="an accepted commit from a bundle into the copy's tree, analysed")
    for flag in ("--project", "--bundle", "--commit", "--state", "--orchestrator"):
        v.add_argument(flag, required=True)
    v.add_argument("--wait-s", type=float, default=accepted.ANALYSIS_POLLING.wait_s,
                   help="how long to follow the analysis job")
    for name in ("copy", "drop", "advance"):
        commands.choices[name].add_argument("--projects-dir", default=str(Path.home() / "projects"),
                                            help="the host directory mounted at /projects in the containers")
    a = commands.add_parser("access", help="the bench user: one role on the copy, a key in a file")
    for flag in ("--project", "--state", "--authz", "--key-file"):
        a.add_argument(flag, required=True)
    series_cli.add_series_commands(commands)
    replay_cli.add_replay_command(commands)
    return parser


def _copy_commands(commands: argparse._SubParsersAction) -> None:
    """`copy`, `resume`, `check`, `digest`, `drop`: the commands that read the graph and the vectors."""
    for name, needs in (("copy", ("--source", "--name")), ("resume", ("--project",)), ("check", ("--project",)),
                        ("digest", ("--project",)),
                        ("drop", ("--project",))):
        sub = commands.add_parser(name)
        for flag in (*needs, "--state", "--graph", "--vector"):
            sub.add_argument(flag, required=True)
        sub.add_argument("--batch", type=int, default=0, help="graph nodes per call; 0 = graph-service default")
    for name in ("copy", "resume"):
        commands.choices[name].add_argument("--clones-container", default="ai-council-orchestrator-1")
    commands.choices["copy"].add_argument("--tree", help="give the copy a working tree of its own, this name in "
                                                         "--projects-dir")
    commands.choices["drop"].add_argument("--orchestrator", required=True)


def _projects_dir(args: argparse.Namespace) -> own_tree.ProjectsDir:
    return own_tree.ProjectsDir(Path(args.projects_dir).expanduser())


async def _advance(args: argparse.Namespace) -> int:
    from ai_council_proto.ai_council.orchestrator.v1 import OrchestratorServiceStub
    from ai_council_proto.ai_council.state.v1 import StateServiceStub

    (state, state_channel), (orchestrator, orchestrator_channel) = (
        create_stub(StateServiceStub, args.state), create_stub(OrchestratorServiceStub, args.orchestrator))
    try:
        polling = project_copy.Polling(args.wait_s, accepted.ANALYSIS_POLLING.poll_s)
        report = await accepted.advance(project_copy.Stubs(state, None, None, orchestrator), _projects_dir(args),
                                        args.project, accepted.Accepted(Path(args.bundle), args.commit), polling)
    finally:
        await close_channel_safely(state_channel)
        await close_channel_safely(orchestrator_channel)
    print(json.dumps(asdict(report) | {"asked": report.asked, "known": report.known}, indent=2))
    return 0 if report.known else 1


async def _access(args: argparse.Namespace) -> int:
    from ai_council_proto.ai_council.authz.v1 import AuthzServiceStub
    from ai_council_proto.ai_council.state.v1 import StateServiceStub

    (state, state_channel), (authz, authz_channel) = (create_stub(StateServiceStub, args.state),
                                                      create_stub(AuthzServiceStub, args.authz))
    try:
        access = await bench_access.grant_access(bench_access.AccessStubs(state, authz), args.project,
                                                 Path(args.key_file))
    finally:
        await close_channel_safely(state_channel)
        await close_channel_safely(authz_channel)
    print(json.dumps(asdict(access), indent=2))
    return 0


def main(argv: list[str]) -> int:
    args = _parser().parse_args(argv)
    if args.command == "tickets":
        return asyncio.run(_tickets(args.graph, _Projects(args.live_project, args.bench_project), args.write,
                                    set(args.only or ()) or None))
    try:
        if args.command == "access":
            return asyncio.run(_access(args))
        if args.command == "advance":
            return asyncio.run(_advance(args))
        if args.command == "series":
            return asyncio.run(series_cli.run_series(args))
        if args.command == "replay":
            return asyncio.run(replay_cli.run_replay(args))
        if args.command == "replay-check":
            return asyncio.run(replay_cli.run_replay_check(args))
        return asyncio.run(_run(args))
    except (project_copy.CopyRefusedError, own_tree.TreeRefusedError) as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
