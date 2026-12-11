"""Rebuild B's bench copy as it stood when a task started, for a series that continues B from there (`series start
--from`): the frozen original, the accepted results of the tasks before it advanced into it one by one, and the
writes B made into Council in those tasks replayed between the advances, as they happened. B's copy is not kept per
task — after the last task it holds everything B wrote in all of them.

What B wrote is in its transcripts: every `store_knowledge`, `update_knowledge` and `batch_store_knowledge` call, its
arguments and Council's answer (the session `run.json` names, out of the task's last transcripts archive — which holds
every earlier task's session too). Replayed, the writes go the way B's went — through the client's MCP bridge, with
the client's hooks around them — in a tree standing where B's stood while it worked: the result before the task,
with the task's result over it, not committed. From that state `knowledge-tree.sh` marks an entry written over
uncommitted work, as it marked B's. The file events of B's session are given to the hooks too, in order: the branch
the bridge's writes are filed on is the one the context hook reads off the tree on them, and a write that names no files
gets the files `knowledge-provenance.sh` finds for the session's window. A call a hook refused did not run, and is
left out — the agent sent it again, and the call it sent is the one replayed (the rule of the kit's
`tools/attribute.py`). A call that ran and failed gets the hooks before it only, as the client gave it.

The copy's ids are not B's (`Ids`): an entry B created gets a new one, which the answer to its write names, and every
later write that names the entry is given the new one; the project's id and the tree's place are the copy's; and
each session is replayed under an id of its own — under B's, the window of a session's first write would reach
every file event B's session filed in Council's telemetry, before that write and after it.

What cannot come out the same, and is named rather than hidden: the entries' ids and times, the tree at each write
(it holds the task's whole result, not the part done by then), and what today's Council does with the writes — its
analysis of the accepted results and its default rules are today's.
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from ai_council_eval.dev_bench import transcripts
from ai_council_eval.dev_bench.series import load_series

MCP_PREFIX = "mcp__ai-council__"
#: B's writes into Council: what a replay repeats.
WRITES = tuple(f"{MCP_PREFIX}{tool}" for tool in ("store_knowledge", "update_knowledge", "batch_store_knowledge"))
#: The file events whose hooks put something into Council: the tree's branch (the context hook) and the session's window
#: of files (`council-hooks agent-telemetry`).
FILE_TOOLS = ("Read", "Edit", "Write", "MultiEdit", "NotebookEdit", "Bash")
#: The entry an answer is about, named in its own tag — never the neighbours an answer lists after it.
_ENTRY = re.compile(r'<knowledge_(?:stored|updated)\s+fqn=\\?"([^"\\]+)')
_HOOK_NOTICE = ("hook notice", "hook error")
#: What may follow an id that is not more of the same id.
_ID_END = r"(?![0-9A-Za-z_-])"


class ReplayStoppedError(Exception):
    """The replay cannot go on as B's writes went. What it wrote stays; `report` says how far it got."""

    def __init__(self, message: str, report: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.report = report or {}


@dataclass(frozen=True)
class Point:
    """A commit, and the bundle that carries it into a tree that lacks it (None: the tree has it already)."""

    commit: str
    bundle: Path | None


@dataclass(frozen=True)
class Event:
    tool: str
    tool_use_id: str
    tool_input: dict[str, Any]
    #: What the client handed the hooks as `tool_response`: the record's `toolUseResult`, else the result's content.
    response: object
    at: str
    #: The call ran and failed: the client ran the hooks before it and none after.
    failed: bool = False

    @property
    def writes(self) -> bool:
        return self.tool in WRITES


@dataclass(frozen=True)
class TaskWrites:
    """One task of the measured series: its session, where its work started and what was accepted, its events."""

    name: str
    session: str
    previous: Point
    accepted: Point
    #: A copy of the session's transcript, for the hooks that read it (`transcript_path`).
    transcript: Path
    events: list[Event]


def _text(content: object) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(str(b.get("text", "")) for b in content if isinstance(b, dict))
    return json.dumps(content)


def _refused(block: dict[str, Any]) -> bool:
    """An error that is a hook's notice: the call did not run."""
    return bool(block.get("is_error")) and any(word in _text(block.get("content")) for word in _HOOK_NOTICE)


def _asked(record: dict[str, Any]) -> list[tuple[str, tuple[str, dict[str, Any], str]]]:
    content = (record.get("message") or {}).get("content") or []
    return [(b["id"], (b["name"], b.get("input") or {}, str(record.get("timestamp") or "")))
            for b in content if isinstance(b, dict) and b.get("type") == "tool_use"
            and b.get("name") in WRITES + FILE_TOOLS]


def _answered(record: dict[str, Any]) -> list[dict[str, Any]]:
    content = (record.get("message") or {}).get("content")
    blocks = content if isinstance(content, list) else []
    return [b for b in blocks if isinstance(b, dict) and b.get("type") == "tool_result"]


def events_of(lines: list[str]) -> list[Event]:
    """The session's file events and Council writes, in the order they ran, each with what the hooks were handed."""
    asked: dict[str, tuple[str, dict[str, Any], str]] = {}
    out: list[Event] = []
    for record in transcripts.records(lines):
        if record.get("type") == "assistant":
            asked.update(_asked(record))
            continue
        results = _answered(record) if record.get("type") == "user" else []
        for block in results:
            call = asked.pop(str(block.get("tool_use_id")), None)
            if call is None or _refused(block):
                continue
            response = record["toolUseResult"] if len(results) == 1 and "toolUseResult" in record else block.get(
                "content")
            out.append(Event(call[0], str(block["tool_use_id"]), call[1], response, call[2],
                             failed=bool(block.get("is_error"))))
    return out


def entries_named(answer: object) -> list[str]:
    """The entries a write's answer says it wrote, in order — its own tags, never the neighbours it lists."""
    return _ENTRY.findall(_text(answer))


@dataclass
class Ids:
    """The copy's ids for the measured copy's, in every value a write carries: the project's, each entry's and the
    tree's place (`roots`: B's tree → the replay's) — and the id each of B's sessions is replayed under."""

    old_project: str
    new_project: str
    roots: dict[str, str] = field(default_factory=dict)
    fqns: dict[str, str] = field(default_factory=dict)

    def session(self, old: str) -> str:
        """A session id of the replay's own, the same for the same session of B into the same copy."""
        return str(uuid.uuid5(uuid.NAMESPACE_URL, f"kc-bench-replay:{self.new_project}:{old}"))

    def learn(self, old_answer: object, new_answer: str) -> list[tuple[str, str]]:
        """The entries B's write named against those the copy's answer names, in order — refused unless as many."""
        old, new = entries_named(old_answer), entries_named(new_answer)
        if len(old) != len(new):
            msg = f"B's write named {len(old)} entries and the copy's answer {len(new)}: {new_answer[:300]}"
            raise ReplayStoppedError(msg)
        for before, after in zip(old, new, strict=True):
            self.fqns[before] = after
            self.fqns[before.split("::", 1)[-1]] = after.split("::", 1)[-1]
        return list(zip(old, new, strict=True))

    def rewrite(self, value: Any) -> Any:  # noqa: ANN401 — a tool's arguments, any JSON value
        if isinstance(value, str):
            return self._rewrite_text(value)
        if isinstance(value, list):
            return [self.rewrite(v) for v in value]
        if isinstance(value, dict):
            return {k: self.rewrite(v) for k, v in value.items()}
        return value

    def _rewrite_text(self, text: str) -> str:
        names = self.fqns | {self.old_project: self.new_project}
        ids = "|".join(re.escape(old) for old in sorted(names, key=len, reverse=True))
        text = re.sub(f"(?:{ids}){_ID_END}", lambda m: names[m.group(0)], text)
        for old_root, new_root in self.roots.items():
            text = re.sub(f"{re.escape(old_root)}(?=/|$|[^0-9A-Za-z_.-])", new_root, text)
        return text


class Tree(Protocol):
    @property
    def path(self) -> Path: ...

    async def stand(self, at: Point, work: Point | None) -> None: ...


class Hooks(Protocol):
    async def run(self, event: str, payload: dict[str, Any]) -> list[dict[str, Any]]: ...


class Council(Protocol):
    async def call(self, tool: str, arguments: dict[str, Any]) -> str: ...


#: Into the copy: the accepted bundle and commit, analysed; answers `accepted.AdvanceReport` as a dict with `known`.
Advance = Callable[[Path, str], Awaitable[dict[str, Any]]]
#: A client's MCP connection for one session, by the id it is replayed under — opened after the session's SessionStart
#: hooks, as each of B's sessions had a client and a bridge of its own.
Connect = Callable[[str], AbstractAsyncContextManager[Council]]


async def _nothing() -> None:
    return None


@dataclass(frozen=True)
class Tools:
    tree: Tree
    hooks: Hooks
    connect: Connect
    advance: Advance
    #: After a write's hooks: until a file event can no longer fall in the second the write closed its window at.
    after_write: Callable[[], Awaitable[None]] = _nothing


@dataclass
class _Session:
    task: TaskWrites
    ids: Ids
    tools: Tools
    council: Council | None = None
    writes: list[dict[str, Any]] = field(default_factory=list)
    hook_failures: list[dict[str, Any]] = field(default_factory=list)

    def payload(self) -> dict[str, Any]:
        return {"session_id": self.ids.session(self.task.session), "transcript_path": str(self.task.transcript),
                "cwd": str(self.tools.tree.path)}

    async def hooks(self, event: str, payload: dict[str, Any]) -> None:
        self.hook_failures += await self.tools.hooks.run(event, payload)

    async def event(self, event: Event, council: Council) -> None:
        """One event as the client gave it: the hooks before, the call itself if it is a write, the hooks after."""
        payload = self.payload() | {"tool_name": event.tool, "tool_input": self.ids.rewrite(event.tool_input)}
        await self.hooks("PreToolUse", payload)
        if event.failed:
            return
        response = event.response
        if event.writes:
            response = await council.call(event.tool.removeprefix(MCP_PREFIX), payload["tool_input"])
            self.writes += [{"tool": event.tool, "at": event.at, "was": was, "fqn": fqn}
                            for was, fqn in self.ids.learn(event.response, response)]
        await self.hooks("PostToolUse", payload | {"tool_response": response})
        if event.writes:
            await self.tools.after_write()


async def _task(task: TaskWrites, ids: Ids, tools: Tools) -> dict[str, Any]:
    session = _Session(task, ids, tools)
    await tools.tree.stand(task.previous, task.accepted)
    await session.hooks("SessionStart", session.payload() | {"source": "startup"})
    async with tools.connect(ids.session(task.session)) as council:
        for event in task.events:
            await session.event(event, council)
    await tools.tree.stand(task.accepted, None)
    return {"task": task.name, "session": task.session, "replayed_as": ids.session(task.session),
            "writes": session.writes, "hook_failures": session.hook_failures}


async def replay(plan: list[TaskWrites], ids: Ids, tools: Tools, report: dict[str, Any] | None = None,
                 ) -> dict[str, Any]:
    """Each task's writes over its work, then its accepted result into the copy — stopped at a task Council did not
    take: what came after it was written over the copy as Council knew it then. Each task goes into `report` as it
    ends, so what was done is there however the replay stops."""
    report = report if report is not None else {}
    report |= {"tasks": [], "fqns": ids.fqns}
    for task in plan:
        if task.accepted.bundle is None:
            msg = f"{task.name} names no accepted bundle; the copy cannot take its result"
            raise ReplayStoppedError(msg, report)
        done = await _task(task, ids, tools)
        done["advance"] = await tools.advance(task.accepted.bundle, task.accepted.commit)
        report["tasks"].append(done)
        if not done["advance"].get("known"):
            said = " ".join(str(p) for p in (done["advance"].get("status"), done["advance"].get("error")) if p)
            msg = f"Council did not take {task.name} at {task.accepted.commit}: {said or 'no analysis'}"
            raise ReplayStoppedError(msg, report)
    return report


def _session(record: dict[str, Any], task: str) -> str:
    sessions = sorted({s for c in record["calls"] for s in (c.get("sessions") or [c.get("session_id")]) if s})
    if len(sessions) != 1:
        msg = f"the calls of {task} ran in sessions {sessions}; a replay follows one session"
        raise ReplayStoppedError(msg)
    return sessions[0]


def _main_transcript(archive: Path, session: str) -> list[str]:
    files = transcripts.session_files(archive, [session])
    if any("/subagents/" in name for name in files):
        msg = f"the session {session} in {archive} had subagents, whose file events a replay does not give the hooks"
        raise ReplayStoppedError(msg)
    main = next((lines for name, lines in files.items() if name.endswith(f"/{session}.jsonl")), None)
    if main is None:
        msg = f"{archive} holds no transcript of the session {session}"
        raise ReplayStoppedError(msg)
    return main


def _task_writes(series_dir: Path, task: str, previous: Point, work: Path) -> TaskWrites:
    record = json.loads((series_dir / task / "run.json").read_text(encoding="utf-8"))
    if "accepted" not in record:
        msg = f"{task} is not accepted in {series_dir.name}; its writes stand over no result"
        raise ReplayStoppedError(msg)
    session = _session(record, task)
    archive = max(series_dir.glob(f"{task}/transcripts-*.tgz"), key=lambda p: int(p.name.split("-")[1].split(".")[0]))
    main = _main_transcript(archive, session)
    kept = work / task / "session.jsonl"
    kept.parent.mkdir(parents=True, exist_ok=True)
    kept.write_text("\n".join(main) + "\n", encoding="utf-8")
    accepted = Point(record["accepted"]["commit"], series_dir / task / "accepted.bundle")
    return TaskWrites(task, session, previous, accepted, kept, events_of(main))


def plan_of(series_dir: Path, until: str, work: Path) -> list[TaskWrites]:
    """The tasks of the series before `until`, each over the result of the one before it."""
    series = load_series(series_dir)
    if until not in series["tasks"]:
        msg = f"{until} is not a task of the series {series['id']} ({', '.join(series['tasks'])})"
        raise ReplayStoppedError(msg)
    plan: list[TaskWrites] = []
    previous = Point(series["base"], None)
    for task in series["tasks"][:series["tasks"].index(until)]:
        plan.append(_task_writes(series_dir, task, previous, work))
        previous = plan[-1].accepted
    return plan
