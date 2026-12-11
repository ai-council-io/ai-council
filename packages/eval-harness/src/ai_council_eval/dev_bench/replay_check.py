"""What a replay (`replay.py`) left in its copy beside what B left in the measured one: each entry B wrote in the
replayed tasks, field by field, read as a reader of each copy reads it (graph-service `GetKnowledge`; the generic
`Query` may not touch knowledge, ADR-078).

Two kinds of field, judged differently:

- **Written** (`WRITTEN`) — what the writer stated and the write path stored: title, body, tags, patterns, type,
  format, the files it cites and on what basis, where it came from, its author, the branches it lives on. A replay
  that went as B's writes went leaves each equal, the measured copy's ids read as the copy's (`replay.Ids.rewrite`).
  A difference here is the replay's failure (`same` is false).
- **Derived** (`DERIVED`) — what Council worked out since: the code each pattern binds to and how much
  (`pattern_bindings`, `linked_count`), the mark of work not committed yet, whether the tree reading was recorded.
  Today's Council analysed the replayed results, the measured copy was analysed then and went on through the tasks
  after them, so these are reported, not judged: the read gives counts, not the entities behind them, and cannot
  tell later code from an analysis that came out otherwise.

Entries B changed in the tasks after the replayed ones are named and left out (`changed_later`): the measured copy
holds them as those tasks left them.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from ai_council_proto.ai_council.graph.v1 import GraphServiceStub, ProjectEntityRequest
from grpclib.const import Status
from grpclib.exceptions import GRPCError

from ai_council_eval.dev_bench import replay, transcripts
from ai_council_eval.dev_bench.series import load_series

WRITTEN = ("title", "content", "tags", "affected_patterns", "type", "format", "cited_files", "basis", "source",
           "author_ids", "branches")
DERIVED = ("uncommitted", "pattern_bindings", "linked_count", "validation_state", "recorded", "off_base_anchors",
           "archived_at", "provisional_expired")


class Graph(Protocol):
    async def entry(self, project: str, fqn: str) -> dict[str, Any] | None:
        """The entry as a reader of the project sees it; None when there is none to see."""
        ...


@dataclass(frozen=True)
class GraphService:
    """The entry as graph-service gives it to a reader of the project."""

    stub: GraphServiceStub

    async def entry(self, project: str, fqn: str) -> dict[str, Any] | None:
        try:
            reply = await self.stub.get_knowledge(ProjectEntityRequest(project_id=project, fqn=fqn))
        except GRPCError as error:
            if error.status == Status.NOT_FOUND:
                return None
            raise
        return json.loads(reply.json_payload)


@dataclass
class EntryVerdict:
    was: str
    fqn: str
    differs: dict[str, dict[str, Any]] = field(default_factory=dict)
    derived: dict[str, dict[str, Any]] = field(default_factory=dict)


def _bare(fqn: str) -> str:
    return fqn.split("::", 1)[-1]


def changed_later(series_dir: Path, until: str) -> set[str]:
    """The entries (bare fqns) B's writes named in `until` and the tasks after it — the measured copy holds them as
    those writes left them."""
    tasks = load_series(series_dir)["tasks"]
    named: set[str] = set()
    for task in tasks[tasks.index(until):]:
        record = json.loads((series_dir / task / "run.json").read_text(encoding="utf-8"))
        sessions = sorted({s for c in record["calls"] for s in (c.get("sessions") or [c.get("session_id")]) if s})
        archive = max(series_dir.glob(f"{task}/transcripts-*.tgz"),
                      key=lambda p: int(p.name.split("-")[1].split(".")[0]))
        for lines in transcripts.session_files(archive, sessions).values():
            for event in replay.events_of(lines):
                if event.writes and not event.failed:
                    named |= {_bare(fqn) for fqn in replay.entries_named(event.response)}
    return named


async def judge_entry(graph: Graph, ids: replay.Ids, was: str, fqn: str) -> EntryVerdict:
    verdict = EntryVerdict(was, fqn)
    old, new = await graph.entry(ids.old_project, was), await graph.entry(ids.new_project, fqn)
    if old is None or new is None:
        verdict.differs["entry"] = {"measured": old is not None, "replayed": new is not None}
        return verdict
    for name in WRITTEN:
        if ids.rewrite(old.get(name)) != new.get(name):
            verdict.differs[name] = {"measured": ids.rewrite(old.get(name)), "replayed": new.get(name)}
    for name in DERIVED:
        if old.get(name) != new.get(name):
            verdict.derived[name] = {"measured": old.get(name), "replayed": new.get(name)}
    return verdict


async def judge(graph: Graph, ids: replay.Ids, writes: list[dict[str, str]], later: set[str]) -> dict[str, Any]:
    """Each entry the replay wrote — once, at the fqn its last write named — against the measured copy's."""
    entries = {w["was"]: w["fqn"] for w in writes}
    kept = {was: fqn for was, fqn in entries.items() if _bare(was) not in later}
    verdicts = [await judge_entry(graph, ids, was, fqn) for was, fqn in sorted(kept.items())]
    return {"entries": len(entries), "changed_later": sorted(set(entries) - set(kept)), "judged": len(verdicts),
            "written_differs": [vars(v) for v in verdicts if v.differs],
            "derived_differs": [vars(v) for v in verdicts if v.derived],
            "derived_counts": {name: sum(name in v.derived for v in verdicts) for name in DERIVED},
            "same": not any(v.differs for v in verdicts)}
