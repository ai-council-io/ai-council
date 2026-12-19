"""Rebuilding B's bench copy at the start of a task: B's own writes into Council, replayed between the advances.

The transcripts the tests read are in the shape the client writes (`tool_use` in an assistant record, its
`tool_result` and `toolUseResult` in the next user record), with answers in the shape Council gave B (a string
holding `{"result": "<knowledge_stored fqn=…>…"}`, measured on B3-20261030 task 1). The tree is real git; the hooks
and the MCP bridge are scripts that answer as the real ones do and write down what they were handed.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import threading
from collections.abc import AsyncIterator, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from ai_council_eval.dev_bench import replay, replay_check, replay_cli, replay_host

from tests.council_hooks_program import install_at, program
from tests.hook_invocation_gate import fixture_isolated

REPO = Path(__file__).resolve().parents[3]
OLD = "c930facc-68ef-4330-be87-7e7659cff691"
NEW = "5a5a5a5a-1111-4222-8333-444444444444"


def _use(uid: str, name: str, tool_input: dict[str, Any], at: str = "2026-10-30T12:40:00.000Z") -> dict[str, Any]:
    return {"type": "assistant", "timestamp": at,
            "message": {"content": [{"type": "tool_use", "id": uid, "name": name, "input": tool_input}]}}


def _result(uid: str, content: str, *, error: bool = False, tool_use_result: object = None) -> dict[str, Any]:
    record: dict[str, Any] = {"type": "user", "timestamp": "2026-10-30T12:40:01.000Z", "message": {
        "content": [{"type": "tool_result", "tool_use_id": uid, "content": content, "is_error": error}]}}
    if tool_use_result is not None:
        record["toolUseResult"] = tool_use_result
    return record


def _stored(fqn: str, neighbour: str = "") -> str:
    """Council's answer to a write, as B's transcript holds it — neighbours of the same type named after it."""
    tail = f'\n  <existing fqn="{neighbour}"/>' if neighbour else ""
    return json.dumps({"result": f'<knowledge_stored fqn="{fqn}" linked_count="3" upserted="false">'
                                 f'\n  "T" stored.{tail}'})


REFUSAL = "PreToolUse:Bash hook error: [AI Council hook notice — not Bash output] KB-first gate: Bash was not run"


def _session(*records: dict[str, Any]) -> list[str]:
    return [json.dumps(r) for r in records]


class TestTheEventsOfASession:
    def test_file_events_and_council_writes_come_in_order_with_their_answers(self) -> None:
        read_result = {"type": "text", "file": {"filePath": "/home/dev/keycloak/A.java", "content": "class A {}"}}
        stored = _stored(f"{OLD}::knowledge/note/aaa")
        lines = _session(
            _use("r1", "Read", {"file_path": "/home/dev/keycloak/A.java"}),
            _result("r1", "1\tclass A {}", tool_use_result=read_result),
            _use("w1", "mcp__ai-council__store_knowledge", {"project": OLD, "title": "T", "content": "C"}),
            _result("w1", stored, tool_use_result=stored),
            _use("q1", "mcp__ai-council__list_knowledge", {"project": OLD}),
            _result("q1", "[]"),
        )

        events = replay.events_of(lines)

        assert [(e.tool, e.tool_use_id) for e in events] == [("Read", "r1"),
                                                              ("mcp__ai-council__store_knowledge", "w1")]
        assert events[0].response == read_result, "the hooks are handed what the client hands them"
        assert events[1].writes and not events[0].writes

    def test_a_call_a_hook_refused_did_not_run_and_is_left_out(self) -> None:
        lines = _session(_use("b1", "Bash", {"command": "cat A.java"}), _result("b1", REFUSAL, error=True),
                         _use("b2", "Bash", {"command": "cat A.java"}), _result("b2", "class A {}"))

        assert [e.tool_use_id for e in replay.events_of(lines)] == ["b2"]

    def test_a_call_that_ran_and_failed_is_kept_as_failed(self) -> None:
        lines = _session(_use("b1", "Bash", {"command": "mvn -q test"}), _result("b1", "Exit code 1", error=True),
                         _use("b2", "Bash", {"command": "ls"}), _result("b2", "A.java"))

        assert [(e.tool_use_id, e.failed) for e in replay.events_of(lines)] == [("b1", True), ("b2", False)]


class TestTheIdsOfTheCopy:
    def test_an_answer_names_the_entry_it_wrote_and_not_its_neighbours(self) -> None:
        ids = replay.Ids(OLD, NEW)

        ids.learn(_stored(f"{OLD}::knowledge/note/aaa", f"{OLD}::knowledge/note/zzz"),
                  _stored(f"{NEW}::knowledge/note/bbb", f"{NEW}::knowledge/note/yyy"))

        assert ids.fqns == {f"{OLD}::knowledge/note/aaa": f"{NEW}::knowledge/note/bbb",
                            "knowledge/note/aaa": "knowledge/note/bbb"}

    def test_a_write_s_arguments_name_the_copy_and_the_entries_written_in_it(self) -> None:
        ids = replay.Ids(OLD, NEW)
        ids.learn(_stored(f"{OLD}::knowledge/note/aaa"), _stored(f"{NEW}::knowledge/note/bbb"))

        rewritten = ids.rewrite({"fqn": f"{OLD}::knowledge/note/aaa", "project": OLD, "cited_files": ["A.java"],
                                 "append_content": "see knowledge/note/aaa and knowledge/note/ccc", "n": 3})

        assert rewritten == {"fqn": f"{NEW}::knowledge/note/bbb", "project": NEW, "cited_files": ["A.java"],
                             "append_content": "see knowledge/note/bbb and knowledge/note/ccc", "n": 3}

    def test_an_id_is_rewritten_whole_and_the_tree_s_place_is_the_replay_s(self) -> None:
        ids = replay.Ids(OLD, NEW, roots={"/home/dev/keycloak": "/srv/replay/keycloak"})
        ids.learn(_stored(f"{OLD}::knowledge/note/aaa"), _stored(f"{NEW}::knowledge/note/bbb"))

        rewritten = ids.rewrite({"command": "cd /home/dev/keycloak && sed -i s/a/b/ /home/dev/keycloak/A.java",
                                 "file_path": "/home/dev/keycloak-old/B.java",
                                 "content": "knowledge/note/aaab is another entry; knowledge/note/aaa is this one"})

        assert rewritten == {"command": "cd /srv/replay/keycloak && sed -i s/a/b/ /srv/replay/keycloak/A.java",
                             "file_path": "/home/dev/keycloak-old/B.java",
                             "content": "knowledge/note/aaab is another entry; knowledge/note/bbb is this one"}

    def test_a_session_is_replayed_under_an_id_of_its_own_the_same_each_time(self) -> None:
        ids = replay.Ids(OLD, NEW)

        assert ids.session("e4036e53") == replay.Ids(OLD, NEW).session("e4036e53") != "e4036e53", (
            "under B's id the window of a session's first write would reach every file event B's session filed")
        assert ids.session("e4036e53") != replay.Ids(OLD, "another-copy").session("e4036e53")

    def test_an_answer_that_names_another_number_of_entries_is_refused(self) -> None:
        with pytest.raises(replay.ReplayStoppedError, match="named 1 entries"):
            replay.Ids(OLD, NEW).learn(_stored(f"{OLD}::knowledge/note/aaa"), json.dumps({"result": "no entry"}))


class FakeTree:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.stood: list[tuple[str, str | None]] = []

    async def stand(self, at: replay.Point, work: replay.Point | None) -> None:
        self.stood.append((at.commit, work.commit if work else None))


class FakeHooks:
    def __init__(self, log: list[str] | None = None) -> None:
        self.ran: list[tuple[str, dict[str, Any]]] = []
        self.log = log if log is not None else []

    async def run(self, event: str, payload: dict[str, Any]) -> list[dict[str, Any]]:
        self.ran.append((event, payload))
        self.log.append(f"{event} {payload.get('tool_name', payload.get('source'))}")
        return []


class FakeCouncil:
    """Council's answers in the copy: a new id for every entry stored, the same id for an entry updated."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def call(self, tool: str, arguments: dict[str, Any]) -> str:
        self.calls.append((tool, arguments))
        if tool == "store_knowledge":
            return _stored(f"{NEW}::knowledge/note/new{len(self.calls)}")
        return json.dumps({"result": f'<knowledge_updated fqn="{arguments["fqn"]}">'})


def _connect(council: FakeCouncil, log: list[str] | None = None) -> replay.Connect:
    @contextlib.asynccontextmanager
    async def connect(session: str) -> AsyncIterator[FakeCouncil]:
        (log if log is not None else []).append(f"connect {session}")
        yield council

    return connect


def _task(tmp_path: Path, name: str, previous: str, accepted: str, events: list[replay.Event]) -> replay.TaskWrites:
    return replay.TaskWrites(name=name, session=f"session-{name}", previous=replay.Point(previous, None),
                             accepted=replay.Point(accepted, tmp_path / name / "accepted.bundle"),
                             transcript=tmp_path / name / "session.jsonl", events=events)


def _event(uid: str, tool: str, tool_input: dict[str, Any], response: object, *, failed: bool = False,
           ) -> replay.Event:
    return replay.Event(tool=tool, tool_use_id=uid, tool_input=tool_input, response=response,
                        at="2026-10-30T12:40:00.000Z", failed=failed)


async def _taken(bundle: Path, commit: str) -> dict[str, Any]:
    return {"known": True, "status": "COMPLETED"}


@pytest.mark.asyncio
class TestTheReplay:
    def _plan(self, tmp_path: Path) -> list[replay.TaskWrites]:
        first = [_event("r1", "Read", {"file_path": "/home/dev/keycloak/A.java"}, {"type": "text"}),
                 _event("w1", "mcp__ai-council__store_knowledge", {"project": OLD, "title": "T"},
                        _stored(f"{OLD}::knowledge/note/aaa"))]
        second = [_event("w2", "mcp__ai-council__update_knowledge",
                         {"fqn": f"{OLD}::knowledge/note/aaa", "append_content": "more"},
                         json.dumps({"result": f'<knowledge_updated fqn="{OLD}::knowledge/note/aaa">'}))]
        return [_task(tmp_path, "t1", "base", "c1", first), _task(tmp_path, "t2", "c1", "c2", second)]

    async def test_each_task_s_writes_stand_over_its_work_and_the_copy_advances_after_them(
        self, tmp_path: Path,
    ) -> None:
        tree, hooks, council, advanced = FakeTree(tmp_path / "keycloak"), FakeHooks(), FakeCouncil(), []

        async def advance(bundle: Path, commit: str) -> dict[str, Any]:
            advanced.append((bundle.parent.name, commit, len(council.calls)))
            return {"known": True, "status": "COMPLETED"}

        report = await replay.replay(self._plan(tmp_path), replay.Ids(OLD, NEW),
                                     replay.Tools(tree, hooks, _connect(council), advance))

        assert tree.stood == [("base", "c1"), ("c1", None), ("c1", "c2"), ("c2", None)]
        assert advanced == [("t1", "c1", 1), ("t2", "c2", 2)], "a task's writes, then its advance"
        assert council.calls[1] == ("update_knowledge", {"fqn": f"{NEW}::knowledge/note/new1",
                                                         "append_content": "more"})
        assert [w["fqn"] for t in report["tasks"] for w in t["writes"]] == [
            f"{NEW}::knowledge/note/new1", f"{NEW}::knowledge/note/new1"]

    async def test_the_hooks_are_handed_what_the_client_handed_them_around_each_event(self, tmp_path: Path) -> None:
        tree, log, council = FakeTree(tmp_path / "keycloak"), [], FakeCouncil()
        hooks = FakeHooks(log)
        ids = replay.Ids(OLD, NEW)

        await replay.replay(self._plan(tmp_path)[:1], ids, replay.Tools(tree, hooks, _connect(council, log), _taken))

        assert log == ["SessionStart startup", f"connect {ids.session('session-t1')}",
                       "PreToolUse Read", "PostToolUse Read",
                       "PreToolUse mcp__ai-council__store_knowledge", "PostToolUse mcp__ai-council__store_knowledge"], (
            "the session's marker is written before its bridge starts, as the client starts both")
        post_write = hooks.ran[-1][1]
        assert post_write["tool_response"] == _stored(f"{NEW}::knowledge/note/new1"), "the copy's answer, not B's"
        assert post_write["tool_input"]["project"] == NEW
        assert post_write["session_id"] == ids.session("session-t1") and post_write["cwd"] == str(tmp_path / "keycloak")
        assert post_write["transcript_path"] == str(tmp_path / "t1" / "session.jsonl")

    async def test_a_call_that_failed_gets_the_hooks_before_it_and_is_not_written(self, tmp_path: Path) -> None:
        tree, hooks, council = FakeTree(tmp_path / "keycloak"), FakeHooks(), FakeCouncil()
        events = [_event("w0", "mcp__ai-council__store_knowledge", {"project": OLD}, "Error: timed out", failed=True),
                  _event("b1", "Bash", {"command": "mvn -q test"}, "Exit code 1", failed=True)]

        await replay.replay([_task(tmp_path, "t1", "base", "c1", events)], replay.Ids(OLD, NEW),
                            replay.Tools(tree, hooks, _connect(council), _taken))

        assert hooks.log == ["SessionStart startup", "PreToolUse mcp__ai-council__store_knowledge", "PreToolUse Bash"]
        assert council.calls == []

    async def test_after_each_write_the_replay_waits_before_the_next_event(self, tmp_path: Path) -> None:
        log: list[str] = []
        hooks, council = FakeHooks(log), FakeCouncil()

        async def after_write() -> None:
            log.append("next second")

        tools = replay.Tools(FakeTree(tmp_path / "keycloak"), hooks, _connect(council), _taken, after_write)
        await replay.replay(self._plan(tmp_path), replay.Ids(OLD, NEW), tools)

        assert [entry for entry in log if "knowledge" in entry or entry == "next second"] == [
            "PreToolUse mcp__ai-council__store_knowledge", "PostToolUse mcp__ai-council__store_knowledge",
            "next second",
            "PreToolUse mcp__ai-council__update_knowledge", "PostToolUse mcp__ai-council__update_knowledge",
            "next second"]

    async def test_what_was_done_stays_in_the_caller_s_report_however_the_replay_stops(self, tmp_path: Path) -> None:
        advanced: list[str] = []

        async def advance(bundle: Path, commit: str) -> dict[str, Any]:
            advanced.append(commit)
            if len(advanced) == 2:
                msg = "the orchestrator went away"
                raise RuntimeError(msg)
            return {"known": True}

        report: dict[str, Any] = {"series": "B3"}
        tools = replay.Tools(FakeTree(tmp_path / "keycloak"), FakeHooks(), _connect(FakeCouncil()), advance)
        with pytest.raises(RuntimeError, match="went away"):
            await replay.replay(self._plan(tmp_path), replay.Ids(OLD, NEW), tools, report)

        assert report["series"] == "B3" and [t["task"] for t in report["tasks"]] == ["t1"]

    async def test_a_task_council_did_not_take_stops_the_replay_before_the_next(self, tmp_path: Path) -> None:
        tree, council = FakeTree(tmp_path / "keycloak"), FakeCouncil()

        async def advance(bundle: Path, commit: str) -> dict[str, Any]:
            return {"known": False, "status": "FAILED", "error": "layer L3 failed"}

        with pytest.raises(replay.ReplayStoppedError, match="t1.*layer L3 failed"):
            await replay.replay(self._plan(tmp_path), replay.Ids(OLD, NEW),
                                replay.Tools(tree, FakeHooks(), _connect(council), advance))
        assert len(council.calls) == 1, "nothing of t2 was written"


def _archive(path: Path, files: dict[str, list[str]]) -> None:
    with tarfile.open(path, "w:gz") as tar:
        for name, lines in files.items():
            data = ("\n".join(lines) + "\n").encode()
            info = tarfile.TarInfo(f"./-home-dev-keycloak/{name}")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))


def _series(tmp_path: Path, sessions: dict[str, list[str]], subagents: tuple[str, ...] = ()) -> Path:
    """A series of B as the runner leaves it: each task accepted, its session in its last transcripts archive —
    beside the sessions of the tasks before it, as the client keeps them all in one directory."""
    root = tmp_path / "B3"
    tasks = list(sessions)
    root.mkdir()
    (root / "series.json").write_text(json.dumps({"id": "B3", "variant": "b", "base": "base", "tasks": tasks}))
    previous: str = "base"
    kept: dict[str, list[str]] = {}
    for i, task in enumerate(tasks):
        (root / task).mkdir()
        kept[f"s{task}.jsonl"] = [json.dumps(_use(f"w{task}", "mcp__ai-council__store_knowledge", {"project": OLD})),
                                  json.dumps(_result(f"w{task}", _stored(f"{OLD}::knowledge/note/{task}")))]
        if task in subagents:
            kept[f"s{task}/subagents/agent-a1.jsonl"] = [json.dumps(_use("r9", "Read", {"file_path": "/x"}))]
        (root / task / "run.json").write_text(json.dumps({
            "ticket": task, "previous": previous, "calls": [{"n": 1, "sessions": sessions[task]}],
            "accepted": {"previous": previous, "commit": f"c{i}"}}))
        _archive(root / task / "transcripts-1.tgz", dict(kept))
        previous = f"c{i}"
    return root


class TestThePlan:
    def test_the_tasks_before_the_one_to_start_from_each_with_its_own_session_s_events(self, tmp_path: Path) -> None:
        root = _series(tmp_path, {"t1": ["st1"], "t2": ["st2"], "t3": ["st3"]})

        plan = replay.plan_of(root, "t3", tmp_path / "work")

        assert [(t.name, t.session, t.previous.commit, t.accepted.commit) for t in plan] == [
            ("t1", "st1", "base", "c0"), ("t2", "st2", "c0", "c1")]
        assert [e.tool_use_id for e in plan[1].events] == ["wt2"], "t1's session in t2's archive is not t2's"
        assert plan[1].transcript == tmp_path / "work" / "t2" / "session.jsonl"
        assert json.loads(plan[1].transcript.read_text().splitlines()[0])["message"]["content"][0]["id"] == "wt2"

    def test_a_task_whose_calls_ran_in_two_sessions_is_refused(self, tmp_path: Path) -> None:
        root = _series(tmp_path, {"t1": ["st1", "other"], "t2": ["st2"]})

        with pytest.raises(replay.ReplayStoppedError, match="sessions"):
            replay.plan_of(root, "t2", tmp_path / "work")

    def test_a_session_with_subagents_is_refused(self, tmp_path: Path) -> None:
        root = _series(tmp_path, {"t1": ["st1"], "t2": ["st2"]}, subagents=("t1",))

        with pytest.raises(replay.ReplayStoppedError, match="subagents"):
            replay.plan_of(root, "t2", tmp_path / "work")

    def test_a_task_the_series_does_not_hold_is_refused(self, tmp_path: Path) -> None:
        root = _series(tmp_path, {"t1": ["st1"]})

        with pytest.raises(replay.ReplayStoppedError, match="not a task"):
            replay.plan_of(root, "t9", tmp_path / "work")


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(cwd), "-c", "user.name=b", "-c", "user.email=b@b.invalid", *args],
                          check=True, capture_output=True, text=True).stdout.strip()


def _status(cwd: Path) -> list[tuple[str, str]]:
    """`git status --porcelain` as (code, path): the code's leading space is part of it."""
    out = subprocess.run(["git", "-C", str(cwd), "status", "--porcelain"], check=True, capture_output=True,
                         text=True).stdout
    return sorted((line[:2], line[3:]) for line in out.splitlines())


@pytest.fixture(autouse=True)
def _plain_git(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


def _origin(tmp_path: Path) -> tuple[Path, str, str, str]:
    """A repository with a base and two tasks' results, each in a bundle from the base, as the runner keeps them:
    task 2 changes a file, adds a binary one and removes one."""
    origin = tmp_path / "origin"
    origin.mkdir()
    _git(origin, "init", "-q", "-b", "main")
    (origin / "A.java").write_text("class A {}\n")
    (origin / "Gone.java").write_text("class Gone {}\n")
    _git(origin, "add", ".")
    _git(origin, "commit", "-q", "-m", "base")
    base = _git(origin, "rev-parse", "HEAD")
    (origin / "A.java").write_text("class A { int one; }\n")
    _git(origin, "commit", "-q", "-am", "task 1")
    first = _git(origin, "rev-parse", "HEAD")
    _git(origin, "bundle", "create", str(tmp_path / "t1.bundle"), f"{base}..HEAD")
    (origin / "A.java").write_text("class A { int one; int two; }\n")
    (origin / "B.bin").write_bytes(bytes(range(256)))
    _git(origin, "rm", "-q", "Gone.java")
    _git(origin, "add", ".")
    _git(origin, "commit", "-q", "-m", "task 2")
    second = _git(origin, "rev-parse", "HEAD")
    _git(origin, "bundle", "create", str(tmp_path / "t2.bundle"), f"{base}..HEAD")
    _git(origin, "reset", "-q", "--hard", base)
    return origin, base, first, second


@pytest.mark.asyncio
class TestTheTreeTheWritesStandIn:
    async def test_it_stands_at_a_result_with_the_next_task_s_work_not_committed_on_main(
        self, tmp_path: Path,
    ) -> None:
        origin, _, first, second = _origin(tmp_path)
        tree = await replay_host.GitTree.at(origin, tmp_path / "keycloak")

        await tree.stand(replay.Point(first, tmp_path / "t1.bundle"), replay.Point(second, tmp_path / "t2.bundle"))

        assert _git(tree.path, "rev-parse", "HEAD") == first
        assert _git(tree.path, "rev-parse", "--abbrev-ref", "HEAD") == "main"
        assert _status(tree.path) == [(" D", "Gone.java"), (" M", "A.java"), ("??", "B.bin")], (
            "the work as the agent left it: changed, gone and new, nothing staged")
        assert (tree.path / "B.bin").read_bytes() == bytes(range(256)), "a binary file comes too"
        await tree.stand(replay.Point(second, None), None)
        assert _git(tree.path, "rev-parse", "HEAD") == second
        assert _status(tree.path) == [], "a task's result alone: nothing left over"

    async def test_work_the_files_cannot_show_is_refused(self, tmp_path: Path) -> None:
        origin, base, _, _ = _origin(tmp_path)
        (origin / ".gitignore").write_text("*.log\n")
        (origin / "kept.log").write_text("forced in\n")
        _git(origin, "add", ".gitignore")
        _git(origin, "add", "--force", "kept.log")
        _git(origin, "commit", "-q", "-m", "a file git ignores, committed anyway")
        forced = _git(origin, "rev-parse", "HEAD")
        tree = await replay_host.GitTree.at(origin, tmp_path / "keycloak")

        with pytest.raises(replay.ReplayStoppedError, match="holds the tree"):
            await tree.stand(replay.Point(base, None), replay.Point(forced, None))

    async def test_a_tree_the_replay_did_not_make_is_refused(self, tmp_path: Path) -> None:
        origin, *_ = _origin(tmp_path)
        _git(tmp_path, "clone", "-q", str(origin), str(tmp_path / "keycloak"))
        (tmp_path / "keycloak" / "A.java").write_text("somebody's work\n")

        with pytest.raises(replay.ReplayStoppedError, match="not a tree a replay made"):
            await replay_host.GitTree.at(origin, tmp_path / "keycloak")
        assert (tmp_path / "keycloak" / "A.java").read_text() == "somebody's work\n"


RECORDING_HOOK = """#!/bin/bash
{ printf '%s|%s|%s|%s|%s|%s|%s|%s|%s\\n' "$(basename "$0")" "$HOME" "$AI_COUNCIL_STATE_ROOT" "$(pwd)" \\
    "$(env | cut -d= -f1 | sort | tr '\\n' ' ')" "$CLAUDE_PID" "$AI_COUNCIL_API_TOKEN" "$CLAUDE_PROJECT_DIR" \\
    "$CLAUDE_CODE_SESSION_ID"; cat; echo; } >> "$HOME/hooks.log"
"""
DETACHING_HOOK = """#!/bin/bash
cat >/dev/null
setsid nohup bash -c 'sleep 1; echo "detached work done" >> "$HOME/hooks.log"' >/dev/null 2>&1 &
disown
exit 0
"""
REFUSING_HOOK = """#!/bin/bash
cat >/dev/null
echo "KB-first gate: Read was not run" >&2
exit 2
"""


def _hooks_home(tmp_path: Path, scripts: dict[str, str], settings: dict[str, Any]) -> replay_host.ReplayHome:
    hooks_dir = tmp_path / "home" / ".claude" / "hooks"
    hooks_dir.mkdir(parents=True)
    for name, text in scripts.items():
        (hooks_dir / name).write_text(text)
        (hooks_dir / name).chmod(0o755)
    (tmp_path / "home" / ".claude" / "settings.json").write_text(json.dumps({
        "env": {"AI_COUNCIL_API_TOKEN": "the-copy-s-key"}, "hooks": settings}))
    (tmp_path / "keycloak").mkdir()
    return replay_host.ReplayHome(tmp_path / "home", tmp_path / "run")


def _registered(hooks_dir: Path, *names: str, timeout: int = 10) -> list[dict[str, Any]]:
    return [{"type": "command", "command": str(hooks_dir / name), "timeout": timeout} for name in names]


#: The hook program as the replay's home keeps it; a stand-in whose first field is the subcommand it ran.
PROGRAM = Path("ai-council-bin") / "council-hooks"


def _on_program(hooks_dir: Path, *subcommands: str, timeout: int = 10) -> list[dict[str, Any]]:
    """Hooks on the program as the installer registers them for Claude Code: `command` + `args`, no shell."""
    return [{"type": "command", "command": str(hooks_dir / PROGRAM), "args": ["--agent", "claude-code", sub],
             "timeout": timeout} for sub in subcommands]


def _place_program(hooks_dir: Path, text: str) -> None:
    """A stand-in for the program running ``text``; asked where it keeps things or which hooks it carries
    (the hook-invocation gate asks), it is the real program."""
    real = f'case "$1" in places|describe) exec "{program()}" "$@";; esac\n'
    (hooks_dir / PROGRAM).parent.mkdir(parents=True, exist_ok=True)
    (hooks_dir / PROGRAM).write_text(text.replace("\n", "\n" + real, 1))
    (hooks_dir / PROGRAM).chmod(0o755)


WRITES_MATCHER = "mcp__ai-council__store_knowledge|mcp__ai-council__update_knowledge"


@pytest.mark.asyncio
class TestTheHooksThatPutSomethingIntoCouncil:
    async def test_only_council_s_hooks_matching_the_tool_run_with_the_client_s_payload(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        hooks_dir = tmp_path / "home" / ".claude" / "hooks"
        home = _hooks_home(tmp_path, {}, {
            "PostToolUse": [{"matcher": WRITES_MATCHER,
                             "hooks": [*_on_program(hooks_dir, "knowledge-tree"),
                                       *_on_program(hooks_dir, "kb-marker")]},
                            {"matcher": WRITES_MATCHER, "hooks": _on_program(hooks_dir, "knowledge-provenance")}],
            "PreToolUse": [{"matcher": "Write|Edit|MultiEdit|Bash|Read",
                            "hooks": _on_program(hooks_dir, "context")}]})
        _place_program(hooks_dir, RECORDING_HOOK.replace('"$(basename "$0")"', '"$3"'))
        monkeypatch.setenv("AI_COUNCIL_API_TOKEN", "the-owner-s-own-key")
        monkeypatch.setenv("AI_COUNCIL_PROJECT_NAME", "the-owner-s-project")
        monkeypatch.setenv("CLAUDE_PID", "1")
        hooks = replay_host.HookRunner(home, tmp_path / "keycloak")

        failed = await hooks.run("PostToolUse", {"tool_name": "mcp__ai-council__store_knowledge", "session_id": "s1"})
        failed += await hooks.run("PostToolUse", {"tool_name": "Read", "session_id": "s1"})

        lines = (home.home / "hooks.log").read_text().splitlines()
        ran = [line.split("|") for line in lines if "|" in line]
        assert sorted(r[0] for r in ran) == ["knowledge-provenance", "knowledge-tree"], (
            "kb-marker opens a gate for an agent; a replay has none")
        assert ran[0][1:4] == [str(home.home), str(tmp_path / "run" / "state"), str(tmp_path / "keycloak")]
        assert ran[0][6] == "the-copy-s-key", "the key the client's settings give its hooks, not the caller's"
        assert "AI_COUNCIL_PROJECT_NAME" not in ran[0][4].split(), "nothing of the caller's reaches them"
        assert ran[0][5] == str(os.getpid()), "the replay is their client, not whoever started it"
        assert ran[0][7:] == [str(tmp_path / "keycloak"), "s1"], "the project directory and the session, as given"
        assert json.loads(lines[1]) == {"tool_name": "mcp__ai-council__store_knowledge", "session_id": "s1",
                                        "hook_event_name": "PostToolUse"}
        assert failed == []

    async def test_a_hook_on_the_program_runs_as_the_installer_registers_it(self, tmp_path: Path) -> None:
        """The program's hooks are registered as `command` + `args`, no shell (HK-D7): the hook is the
        subcommand, and it runs with its arguments — a replay that read only the command's file ran
        none of them, or ran the program bare."""
        hooks_dir = tmp_path / "home" / ".claude" / "hooks"
        home = _hooks_home(tmp_path, {}, {
            "PostToolUse": [{"matcher": "Read|Edit|Write|MultiEdit|Bash",
                             "hooks": _on_program(hooks_dir, "agent-telemetry", "reanalyze", timeout=5)}]})
        _place_program(hooks_dir, '#!/bin/bash\n{ printf "%s\\n" "$*"; cat; echo; } >> "$HOME/hooks.log"\n')
        hooks = replay_host.HookRunner(home, tmp_path / "keycloak")

        assert [h.name for h in hooks.hooks("PostToolUse", "Read")] == ["council-hooks agent-telemetry"]
        failed = await hooks.run("PostToolUse", {"tool_name": "Read", "session_id": "s1"})

        lines = (home.home / "hooks.log").read_text().splitlines()
        assert lines[0] == "--agent claude-code agent-telemetry", lines
        assert json.loads(lines[1]) == {"tool_name": "Read", "session_id": "s1", "hook_event_name": "PostToolUse"}
        assert failed == []

    async def test_a_run_returns_only_when_the_work_its_hooks_left_behind_is_done(self, tmp_path: Path) -> None:
        hooks_dir = tmp_path / "home" / ".claude" / "hooks"
        home = _hooks_home(tmp_path, {}, {
            "PostToolUse": [{"matcher": WRITES_MATCHER, "hooks": _on_program(hooks_dir, "knowledge-tree")}]})
        _place_program(hooks_dir, DETACHING_HOOK)

        failed = await replay_host.HookRunner(home, tmp_path / "keycloak").run(
            "PostToolUse", {"tool_name": "mcp__ai-council__store_knowledge", "session_id": "s1"})

        assert failed == []
        assert "detached work done" in (home.home / "hooks.log").read_text(), (
            "the knowledge-tree hook reads the tree in a process it leaves behind; the tree must not move before it")

    async def test_an_event_without_hooks_skips_the_process_scan(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        hooks = replay_host.HookRunner(_hooks_home(tmp_path, {}, {}), tmp_path / "keycloak")
        monkeypatch.setattr(replay_host, "_carrying", lambda _: pytest.fail("no hook could have left a child"))

        assert await hooks.run("PostToolUse", {"tool_name": "Read", "session_id": "s1"}) == []

    async def test_one_empty_scan_during_exec_does_not_end_the_wait(self, monkeypatch: pytest.MonkeyPatch) -> None:
        scans = iter([[], [42], [], [42], [], []])
        monkeypatch.setattr(replay_host, "_carrying", lambda _: next(scans, []))

        await replay_host._left_behind_done("run")

        assert list(scans) == [], "each sighting of the child invalidates the previous empty scan"

    async def test_a_child_seen_on_recheck_is_subject_to_the_same_deadline(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        scans = iter([[], [42]])
        monkeypatch.setattr(replay_host, "_carrying", lambda _: next(scans))

        with pytest.raises(replay.ReplayStoppedError, match=r"processes \[42\]"):
            await replay_host._left_behind_done("run", wait_s=0)

    async def test_a_hook_that_refuses_or_fails_is_reported(self, tmp_path: Path) -> None:
        hooks_dir = tmp_path / "home" / ".claude" / "hooks"
        home = _hooks_home(tmp_path, {}, {
            "PreToolUse": [{"matcher": "Read", "hooks": _on_program(hooks_dir, "session-marker")}]})
        _place_program(hooks_dir, REFUSING_HOOK)

        failed = await replay_host.HookRunner(home, tmp_path / "keycloak").run(
            "PreToolUse", {"tool_name": "Read", "session_id": "s1"})

        assert failed == [{"hook": "council-hooks session-marker", "event": "PreToolUse", "subject": "Read", "exit": 2,
                           "said": "KB-first gate: Read was not run"}]



def test_every_place_the_hooks_keep_off_home_is_the_replay_s_own() -> None:
    assert set(fixture_isolated()) <= set(replay_host.PRIVATE_PLACES), (
        "a place the hooks keep outside HOME and the replay does not move is shared with whoever starts it")


FAKE_BRIDGE = r"""
import json, os, sys
for line in sys.stdin:
    msg = json.loads(line)
    if "id" not in msg:
        continue
    if msg["method"] == "initialize":
        with open(os.path.join(os.path.dirname(__file__), "seen.json"), "w") as seen:
            json.dump({"cwd": os.getcwd(), "env": sorted(os.environ),
                       "token": os.environ.get("AI_COUNCIL_MCP_TOKEN")}, seen)
        result = {"protocolVersion": msg["params"]["protocolVersion"], "capabilities": {}, "serverInfo": {"name": "x"}}
    else:
        args = msg["params"]["arguments"]
        text = '<knowledge_stored fqn="%s::knowledge/note/n1">' % args["project"]
        if args.get("refused"):
            result = {"content": [{"type": "text", "text": "Error: the entry was not stored"}], "isError": True}
        elif args.get("structured"):
            result = {"content": [{"type": "text", "text": text}], "structuredContent": {"result": text}}
        else:
            result = {"content": [{"type": "text", "text": json.dumps({"result": text})}]}
    print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result}), flush=True)
"""


@pytest.mark.asyncio
class TestTheClientsMcpBridge:
    def _home(self, tmp_path: Path, server: dict[str, Any]) -> replay_host.ReplayHome:
        (tmp_path / "home").mkdir()
        (tmp_path / "home" / ".claude.json").write_text(json.dumps({"mcpServers": {"ai-council": server}}))
        (tmp_path / "keycloak").mkdir()
        return replay_host.ReplayHome(tmp_path / "home", tmp_path / "run")

    def _stdio(self, tmp_path: Path) -> replay_host.ReplayHome:
        (tmp_path / "bridge").mkdir()
        (tmp_path / "bridge" / "bridge.py").write_text(FAKE_BRIDGE)
        return self._home(tmp_path, {"type": "stdio", "command": sys.executable,
                                     "args": [str(tmp_path / "bridge" / "bridge.py")],
                                     "env": {"AI_COUNCIL_MCP_TOKEN": "the-copy-s-key"}})

    def _marker(self, home: replay_host.ReplayHome, session: str) -> None:
        markers = home.place("AI_COUNCIL_SESSION_MARKER_DIR")
        markers.mkdir(parents=True)
        (markers / str(os.getpid())).write_text(f"{session}\nboot:1\n")

    async def test_a_write_goes_through_the_bridge_the_client_registered_in_the_tree(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        home = self._stdio(tmp_path)
        self._marker(home, "s-replayed")
        monkeypatch.setenv("AI_COUNCIL_API_TOKEN", "the-owner-s-own-key")

        async with replay_host.BridgeCouncil.opened(home, tmp_path / "keycloak", "s-replayed") as council:
            answer = await council.call("store_knowledge", {"project": NEW, "title": "T"})
            structured = await council.call("store_knowledge", {"project": NEW, "structured": True})

        stored = f'<knowledge_stored fqn="{NEW}::knowledge/note/n1">'
        assert answer == json.dumps({"result": stored})
        assert json.loads(structured) == {"result": stored}, "the structured answer, as the client hands it on"
        seen = json.loads((tmp_path / "bridge" / "seen.json").read_text())
        assert seen["cwd"] == str(tmp_path / "keycloak"), "the bridge names the tree it was started in"
        assert seen["token"] == "the-copy-s-key" and "AI_COUNCIL_API_TOKEN" not in seen["env"]

    async def test_a_write_council_refused_stops_the_replay_with_its_words(self, tmp_path: Path) -> None:
        home = self._stdio(tmp_path)
        self._marker(home, "s1")

        async with replay_host.BridgeCouncil.opened(home, tmp_path / "keycloak", "s1") as council:
            with pytest.raises(replay.ReplayStoppedError, match="the entry was not stored"):
                await council.call("store_knowledge", {"project": NEW, "refused": True})

    async def test_a_session_the_marker_does_not_name_for_the_replay_is_refused(self, tmp_path: Path) -> None:
        home = self._stdio(tmp_path)
        self._marker(home, "another-session")

        with pytest.raises(replay.ReplayStoppedError, match="Claude Code client"):
            async with replay_host.BridgeCouncil.opened(home, tmp_path / "keycloak", "s1"):
                pass

    async def test_a_client_registered_over_http_is_refused(self, tmp_path: Path) -> None:
        home = self._home(tmp_path, {"type": "http", "url": "http://localhost/mcp"})

        with pytest.raises(replay.ReplayStoppedError, match="bridge"):
            async with replay_host.BridgeCouncil.opened(home, tmp_path / "keycloak", "s1"):
                pass


class _Gateway(BaseHTTPRequestHandler):
    """The gateway as the hooks ask it about a project: 200 for the copy, asked with the copy's key."""

    def do_GET(self) -> None:
        ok = self.path == f"/api/v1/projects/{NEW}" and self.headers.get("Authorization") == "Bearer the-copy-s-key"
        self.send_response(200 if ok else 401)
        self.end_headers()

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 — the base class's own name
        return


@pytest.fixture
def gateway() -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Gateway)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    thread.join()


def _installed_hooks(tmp_path: Path, config: dict[str, Any], env: dict[str, str]) -> replay_host.ReplayHome:
    """The repository's own hook package and the hook program, installed in a home of the test's with this
    `config.json`, and the client's settings carrying `env` as the installer leaves it."""
    hooks = tmp_path / "home" / ".claude" / "hooks" / "ai-council-conventions"
    shutil.copytree(REPO / "scripts" / "hooks" / "ai-council-conventions", hooks,
                    ignore=shutil.ignore_patterns("__pycache__", "config.json"))
    (hooks / "config.json").write_text(json.dumps(config))
    install_at(hooks.parent)
    (tmp_path / "home" / ".claude" / "settings.json").write_text(json.dumps({"env": env, "hooks": {}}))
    (tmp_path / "keycloak").mkdir()
    return replay_host.ReplayHome(tmp_path / "home", tmp_path / "run")


@pytest.mark.asyncio
class TestWhatTheHooksReach:
    async def test_the_hooks_place_the_tree_by_its_directory_and_reach_the_copy_with_its_key(
        self, tmp_path: Path, gateway: str, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        home = _installed_hooks(tmp_path, {"projects": {"keycloak": NEW}, "self_update_enabled": False},
                                {"AI_COUNCIL_API_TOKEN": "the-copy-s-key", "AI_COUNCIL_URL": gateway})
        monkeypatch.setenv("AI_COUNCIL_API_TOKEN", "the-owner-s-own-key")

        assert await replay_host.hooks_reach(home, tmp_path / "keycloak") == replay_host.HooksReach(NEW, "200")

    async def test_hooks_without_the_key_in_the_client_s_settings_are_refused_by_the_gateway(
        self, tmp_path: Path, gateway: str,
    ) -> None:
        home = _installed_hooks(tmp_path, {"projects": {"keycloak": NEW}, "self_update_enabled": False},
                                {"AI_COUNCIL_URL": gateway})

        assert await replay_host.hooks_reach(home, tmp_path / "keycloak") == replay_host.HooksReach(NEW, "401"), (
            "the first replay of R0: the key lived only in settings.json, the hooks had none, no branch was filed")

    async def test_a_tree_the_config_names_for_another_project_is_placed_there(
        self, tmp_path: Path, gateway: str,
    ) -> None:
        home = _installed_hooks(tmp_path, {"projects": {"keycloak": OLD}, "self_update_enabled": False},
                                {"AI_COUNCIL_API_TOKEN": "the-copy-s-key", "AI_COUNCIL_URL": gateway})

        assert (await replay_host.hooks_reach(home, tmp_path / "keycloak")).project == OLD


class TestThePreflight:
    def test_the_copy_placed_reached_and_listed_alone_passes(self) -> None:
        replay_cli.judge_preflight(replay.Ids(OLD, NEW), replay_host.HooksReach(NEW, "200"),
                                   f'<project id="{NEW}" name="keycloak-bench-r0"/>')

    @pytest.mark.parametrize(("reach", "listed", "said"), [
        (replay_host.HooksReach(OLD, "200"), f'<project id="{NEW}"/>', "place the tree in"),
        (replay_host.HooksReach("", "000"), f'<project id="{NEW}"/>', "no project"),
        (replay_host.HooksReach(NEW, "401"), f'<project id="{NEW}"/>', "unknown branch"),
        (replay_host.HooksReach(NEW, "200"), f'<project id="{NEW}"/><project id="{OLD}"/>', "not the measured"),
        (replay_host.HooksReach(NEW, "200"), "<projects/>", "must see the copy"),
    ])
    def test_anything_else_is_refused_before_the_first_write(
        self, reach: replay_host.HooksReach, listed: str, said: str,
    ) -> None:
        with pytest.raises(replay.ReplayStoppedError, match=said):
            replay_cli.judge_preflight(replay.Ids(OLD, NEW), reach, listed)


class FakeGraph:
    """Entries by project, as graph-service's GetKnowledge gives them to a reader."""

    def __init__(self, entries: dict[tuple[str, str], dict[str, Any]]) -> None:
        self.entries = entries

    async def entry(self, project: str, fqn: str) -> dict[str, Any] | None:
        return self.entries.get((project, fqn))


def _written(project: str, entry: str, **changed: object) -> dict[str, Any]:
    """An entry in the shape GetKnowledge gives it (measured on c930facc's bdb75e01 2026-11-05)."""
    return {"fqn": f"{project}::knowledge/note/aaa", "title": "Admin permissions", "type": "note",
            "content": f"see {project}::knowledge/note/{entry}", "format": "markdown", "tags": ["fgap"],
            "affected_patterns": ["UserPermissionsV2"], "cited_files": ["services/A.java"], "basis": "cited",
            "source": "session", "author_ids": ["bench-user"], "branches": ["main"],
            "branch_keys": [f"repo-of-{project}\tmain"], "created_at": f"made in {project}",
            "uncommitted": {"state": "landed", "over": "eab3812b", "files": ["keycloak-bench/services/A.java"]},
            "pattern_bindings": [{"pattern": "UserPermissionsV2", "matched": 2, "verdict": "linked"}],
            "linked_count": 2, "validation_state": "valid", "recorded": True} | changed


def _graph(measured: dict[str, Any], replayed: dict[str, Any]) -> FakeGraph:
    return FakeGraph({(OLD, f"{OLD}::knowledge/note/aaa"): measured, (NEW, f"{NEW}::knowledge/note/bbb"): replayed})


def _ids() -> replay.Ids:
    ids = replay.Ids(OLD, NEW)
    ids.fqns = {f"{OLD}::knowledge/note/zzz": f"{NEW}::knowledge/note/yyy", "knowledge/note/zzz": "knowledge/note/yyy"}
    return ids


WRITES = [{"was": f"{OLD}::knowledge/note/aaa", "fqn": f"{NEW}::knowledge/note/bbb"}]


@pytest.mark.asyncio
class TestTheReplayBesideTheMeasuredCopy:
    async def test_an_entry_written_the_same_reads_the_same_in_the_copy_s_ids(self) -> None:
        graph = _graph(_written(OLD, "zzz"), _written(NEW, "yyy"))

        verdict = await replay_check.judge(graph, _ids(), WRITES, set())

        assert verdict["same"] and verdict["judged"] == 1 and verdict["written_differs"] == []
        assert verdict["derived_differs"] == [], "a copy's own repository id and times are neither field kind"

    async def test_a_written_field_that_differs_is_the_replay_s_failure(self) -> None:
        graph = _graph(_written(OLD, "zzz"), _written(NEW, "yyy", branches=[]))

        verdict = await replay_check.judge(graph, _ids(), WRITES, set())

        assert not verdict["same"]
        assert verdict["written_differs"][0]["differs"] == {"branches": {"measured": ["main"], "replayed": []}}

    async def test_what_council_worked_out_since_is_reported_and_not_judged(self) -> None:
        later = [{"pattern": "UserPermissionsV2", "matched": 5, "verdict": "linked"}]
        graph = _graph(_written(OLD, "zzz", pattern_bindings=later, linked_count=5), _written(NEW, "yyy"))

        verdict = await replay_check.judge(graph, _ids(), WRITES, set())

        assert verdict["same"], "the measured copy's code went on through later tasks"
        assert sorted(verdict["derived_differs"][0]["derived"]) == ["linked_count", "pattern_bindings"]
        assert verdict["derived_counts"]["linked_count"] == 1

    async def test_an_entry_a_later_task_changed_is_named_and_left_out(self) -> None:
        graph = _graph(_written(OLD, "zzz", title="changed in task 6"), _written(NEW, "yyy"))

        verdict = await replay_check.judge(graph, _ids(), WRITES, {"knowledge/note/aaa"})

        assert verdict["same"] and verdict["judged"] == 0
        assert verdict["changed_later"] == [f"{OLD}::knowledge/note/aaa"]

    async def test_an_entry_missing_from_the_replayed_copy_differs(self) -> None:
        graph = FakeGraph({(OLD, f"{OLD}::knowledge/note/aaa"): _written(OLD, "zzz")})

        verdict = await replay_check.judge(graph, _ids(), WRITES, set())

        assert not verdict["same"]
        assert verdict["written_differs"][0]["differs"] == {"entry": {"measured": True, "replayed": False}}


def test_the_entries_b_wrote_from_a_task_on_are_those_its_answers_named(tmp_path: Path) -> None:
    root = _series(tmp_path, {"t1": ["st1"], "t2": ["st2"], "t3": ["st3"]})

    assert replay_check.changed_later(root, "t2") == {"knowledge/note/t2", "knowledge/note/t3"}
