"""The series runner of the keycloak measurement: tasks in order, a call's spend, a stop at the limit, acceptance.

The machine is a double that keeps the meaning of each step (a call writes a stream, a commit moves the head),
and the streams it hands back were written by the real client (`cli_streams/`), so a call's spend is judged
against what Claude Code reports, not against what this test believes it reports. What the VM does with the
commands is checked live, on the reference VM with a stand-in client.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
from ai_council_eval.dev_bench import own_tree, series, series_cli, vm
from ai_council_eval.dev_bench.own_tree import OwnTree
from ai_council_eval.dev_bench.project_copy import Polling
from ai_council_eval.dev_bench.series import AgentCall, CallEnd, Prepared, SeriesRefusedError, SeriesStoppedError

STREAMS = Path(__file__).parent / "cli_streams" / "background-subagent-then-resume"
#: Series A, task 5 (2026-11-03): the agent left its own review running in the background and ended its turn;
#: ten minutes later the client stopped the review. The init and the closing events of the real stream, and its err.
STOPPED_BY_CLIENT = Path(__file__).parent / "cli_streams" / "background-subagent-stopped-by-client"
BASE = "a0f30208364612f85cdbd10ac60b2394d040ff88"
LIMIT_STREAM = [
    json.dumps({"type": "system", "subtype": "init", "session_id": "recorded-session", "model": "claude-opus-5-5"}),
    json.dumps({"type": "result", "subtype": "error_during_execution", "is_error": True,
                "session_id": "recorded-session", "result": "Claude AI usage limit reached|1761868800", "num_turns": 3,
                "modelUsage": {"claude-opus-5-5": {"inputTokens": 5, "outputTokens": 9, "cacheReadInputTokens": 100,
                                                   "cacheCreationInputTokens": 50}}}),
]


@pytest.fixture(autouse=True)
def _plain_git(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


@pytest.fixture
def kit(tmp_path: Path) -> Path:
    """The experiment's data: the kit file, the wrapper of every prompt, and two tasks."""
    root = tmp_path / "kit"
    (root / "tasks").mkdir(parents=True)
    (root / "tasks" / "kit.json").write_text(json.dumps({
        "vm": "kc-bench-ref", "base": BASE, "reference_snapshot": "ref-a0f30208", "tree": "/home/dev/keycloak"}))
    (root / "tasks" / "wrapper.md").write_text("Work in /home/dev/keycloak.\n\n# #{{ticket}} — {{title}}\n\n{{body}}\n")
    for ticket, title in (("54280", "Replace reset-password"), ("52912", "Guard federated identity links")):
        (root / "tasks" / ticket).mkdir()
        (root / "tasks" / ticket / "task.json").write_text(json.dumps({"ticket": ticket, "title": title}))
        (root / "tasks" / ticket / "ticket.md").write_text(
            f"The description of #{ticket}, {{with braces}} and $dollars.\n")
    return root


class FakeMachine:
    """The VM as far as the runner uses it: each call hands back the next stream, a commit moves the head."""

    def __init__(self, streams: list[list[str]], *, end: CallEnd | None = None) -> None:
        self.streams = streams
        self.end = end or CallEnd(result="success", status=0)
        self.calls: list[AgentCall] = []
        self.prepared: list[tuple[str, bool]] = []
        self.head, self.dirty, self.commits = BASE, False, 0
        #: Whether the agent's call leaves the tree changed.
        self.changes = True
        self.bundled: list[Path] = []
        #: Every step that puts the VM somewhere, in order — what a task found the VM in is read off this.
        self.steps: list[tuple[str, ...]] = []
        #: Each material put in the VM: its path there, the sha256 of what was put, and the call it came before.
        self.materials: list[tuple[str, str, int]] = []
        #: What each reading of the Council stand answers, in turn; the last one answers from then on.
        self.stands: list[dict[str, Any]] = [{"images": {"ai-council-graph-service-1": "sha256:aaa"}}]

    async def stand(self) -> dict[str, Any]:
        return self.stands.pop(0) if len(self.stands) > 1 else self.stands[0]

    async def prepare(self, snapshot: str, council: bool) -> Prepared:
        self.prepared.append((snapshot, council))
        self.steps.append(("prepare", snapshot))
        self.head, self.dirty = BASE, False
        return Prepared(manifest={"claude_code": "2.1.312"}, claude_version="2.1.312 (Claude Code)",
                        b={"council_commit": "879fe478", "hooks_tarball_sha256_served": "08fd2090"} if council else {},
                        check="ok    everything")

    async def load_bundle(self, bundle: Path) -> None:
        self.steps.append(("load_bundle", f"{bundle.parent.name}/{bundle.name}"))

    async def position(self, commit: str) -> None:
        self.steps.append(("position", commit))
        self.head = commit

    async def save_agent_state(self, to: Path) -> None:
        to.write_bytes(b"agent-state")

    async def restore_agent_state(self, archive: Path, kind: str) -> None:
        self.steps.append(("restore_agent_state", f"{archive.parent.name}/{archive.name}", kind))

    async def put_material(self, source: Path, vm_path: str) -> None:
        self.materials.append((vm_path, hashlib.sha256(source.read_bytes()).hexdigest(), len(self.calls) + 1))

    async def start_call(self, call: AgentCall) -> None:
        self.calls.append(call)
        self.dirty = self.dirty or self.changes

    async def call_end(self, call: AgentCall) -> CallEnd | None:
        return self.end

    async def fetch_stream(self, call: AgentCall, to: Path) -> None:
        to.write_text("\n".join(self.streams[len(self.calls) - 1]) + "\n")

    async def fetch_transcripts(self, to: Path) -> None:
        to.write_bytes(b"tgz")

    async def commit(self, message: str) -> str:
        if self.dirty:
            self.commits += 1
            self.head, self.dirty = f"{self.commits:040x}", False
        return self.head

    async def bundle(self, to: Path) -> str:
        to.write_bytes(b"bundle")
        self.bundled.append(to)
        return self.head

    async def diff(self, older: str, newer: str) -> str:
        return f"diff --git a/services/X.java b/services/X.java\n+change {older[:7]}..{newer[:7]}\n"


class HostDiedError(Exception):
    """The host command that follows a call dies (a dropped session, a host out of memory); the VM goes on."""


class LostHostMachine(FakeMachine):
    """The host loses track of a call while it waits; the VM's call goes on, and answers once a host asks again."""

    def __init__(self, streams: list[list[str]]) -> None:
        super().__init__(streams)
        self.host_alive = False

    async def call_end(self, call: AgentCall) -> CallEnd | None:
        if not self.host_alive:
            raise HostDiedError
        return self.end


class StillRunningMachine(FakeMachine):
    """A call that outlasts the host's patience: the VM never says it ended."""

    async def call_end(self, call: AgentCall) -> CallEnd | None:
        return None


def _stream(name: str) -> list[str]:
    return (STREAMS / name).read_text().splitlines()


async def _no_sleep(_: float) -> None:
    return None


POLL = Polling(3_600.0, 0, _no_sleep)


def _rework(text: Path) -> series.Resume:
    return series.Resume(series.REWORK, text)


async def _start(tmp_path: Path, kit: Path, machine: FakeMachine, variant: str = "a",
                 copy: series.CopyAtStart | None = None, tasks: tuple[str, ...] = ("54280", "52912")) -> Path:
    spec = series.SeriesSpec(series_id="s1", variant=variant, kit=series.Kit.load(kit), tasks=list(tasks),
                             claude_bin="claude", max_call_s=21_600)
    await series.start_series(machine, tmp_path / "runs", spec, copy)
    return tmp_path / "runs" / "s1"


def _run(series_dir: Path, ticket: str) -> dict[str, Any]:
    return json.loads((series_dir / ticket / "run.json").read_text())


@pytest.mark.asyncio
class TestASeriesOfTasks:
    async def test_a_series_records_what_it_starts_from_and_is_started_once(self, tmp_path: Path, kit: Path) -> None:
        machine = FakeMachine([])
        series_dir = await _start(tmp_path, kit, machine)

        recorded = json.loads((series_dir / "series.json").read_text())
        assert machine.prepared == [("ref-a0f30208", False)]
        assert (recorded["variant"], recorded["snapshot"], recorded["model"], recorded["effort"]) == (
            "a", "ref-a0f30208", "claude-opus-5-5", "xhigh")
        assert recorded["claude_version"] == "2.1.312 (Claude Code)" and recorded["tasks"] == ["54280", "52912"]
        with pytest.raises(SeriesRefusedError, match="already"):
            await _start(tmp_path, kit, machine)

    async def test_a_series_records_how_the_client_logs_in_and_refuses_a_token_file_it_cannot_trust(
        self, tmp_path: Path, kit: Path,
    ) -> None:
        def spec(series_id: str, token: Path | None) -> series.SeriesSpec:
            return series.SeriesSpec(series_id=series_id, variant="a", kit=series.Kit.load(kit), tasks=["54280"],
                                     claude_bin="claude", max_call_s=21_600, token_file=token)

        token = tmp_path / "claude-oauth-token"
        machine = FakeMachine([])
        with pytest.raises(SeriesRefusedError, match="claude setup-token"):
            await series.start_series(machine, tmp_path / "runs", spec("absent", token), None)
        token.write_text("sk-ant-oat01-secret\n")
        token.chmod(0o644)
        with pytest.raises(SeriesRefusedError, match="readable by others"):
            await series.start_series(machine, tmp_path / "runs", spec("open", token), None)
        assert machine.prepared == [], "nothing is restored for a series that cannot log in"

        token.chmod(0o600)
        await series.start_series(machine, tmp_path / "runs", spec("token", token), None)
        await series.start_series(machine, tmp_path / "runs", spec("login", None), None)

        def auth(series_id: str) -> object:
            return json.loads((tmp_path / "runs" / series_id / "series.json").read_text())["auth"]

        assert auth("token") == {"kind": "token", "file": str(token)}
        assert auth("login") == {"kind": "login"}
        assert "secret" not in (tmp_path / "runs" / "token" / "series.json").read_text()

    async def test_a_series_of_a_task_the_kit_does_not_hold_is_refused_before_the_vm_is_touched(
        self, tmp_path: Path, kit: Path,
    ) -> None:
        (kit / "tasks" / "52912" / "ticket.md").unlink()
        machine = FakeMachine([])
        spec = series.SeriesSpec(series_id="s1", variant="a", kit=series.Kit.load(kit),
                                 tasks=["54280", "52912", "50740"], claude_bin="claude", max_call_s=21_600)

        lacking = r"52912 \(no ticket\.md\), 50740 \(no task\.json, no ticket\.md\)"
        with pytest.raises(SeriesRefusedError, match=lacking):
            await series.start_series(machine, tmp_path / "runs", spec, None)
        assert machine.prepared == [] and not (tmp_path / "runs" / "s1").exists()

    async def test_a_task_is_given_its_ticket_inside_the_one_wrapper_and_its_spend_is_the_client_s(
        self, tmp_path: Path, kit: Path,
    ) -> None:
        machine = FakeMachine([_stream("call-1.ndjson")])
        series_dir = await _start(tmp_path, kit, machine)

        await series.run_task(machine, series_dir, "54280", POLL)

        [call] = machine.calls
        assert (call.model, call.effort, call.resume, call.n) == ("claude-opus-5-5", "xhigh", "", 1)
        prompt = call.prompt.read_text()
        assert prompt.startswith("Work in /home/dev/keycloak.") and "{with braces} and $dollars" in prompt
        record = _run(series_dir, "54280")
        assert record["prompt_sha256"] and record["calls"][0]["session_id"] == "recorded-session"
        assert record["spend"]["total"]["cache_read_input_tokens"] == 79_473, "modelUsage of the last result"
        assert record["calls"][0]["own_spend"] == record["spend"], "a call that opened the session spent it all"

    async def test_a_rework_resumes_the_session_and_the_task_costs_the_session_not_the_sum_of_its_calls(
        self, tmp_path: Path, kit: Path,
    ) -> None:
        machine = FakeMachine([_stream("call-1.ndjson"), _stream("call-2.ndjson")])
        series_dir = await _start(tmp_path, kit, machine)
        await series.run_task(machine, series_dir, "54280", POLL)
        (tmp_path / "findings.md").write_text("The OTP removal is still guarded by manage only.")

        await series.resume_task(machine, series_dir, "54280", _rework(tmp_path / "findings.md"), POLL)

        assert machine.calls[1].resume == "recorded-session"
        assert machine.calls[1].prompt.read_text() == "The OTP removal is still guarded by manage only."
        record = _run(series_dir, "54280")
        assert record["spend"]["total"]["cache_read_input_tokens"] == 104_656
        assert record["calls"][1]["own_spend"]["total"]["cache_read_input_tokens"] == 104_656 - 79_473

    async def test_a_call_the_vm_restarted_is_named_and_stops_the_series(self, tmp_path: Path, kit: Path) -> None:
        """2026-10-30, series B: unattended-upgrades restarted the agent's service 27 minutes in; a second session
        started on the first one's half-done tree. One stream, two sessions — never one call."""
        restarted = _stream("call-1.ndjson")[:5] + [json.dumps(
            {"type": "system", "subtype": "init", "session_id": "second-session", "model": "claude-opus-5-5"})] \
            + _stream("call-1.ndjson")[5:]
        machine = FakeMachine([restarted])
        series_dir = await _start(tmp_path, kit, machine)

        with pytest.raises(SeriesStoppedError, match="restarted"):
            await series.run_task(machine, series_dir, "54280", POLL)
        call = _run(series_dir, "54280")["calls"][0]
        assert call["stop"].startswith("the call was restarted in the VM")
        assert call["sessions"] == ["recorded-session", "second-session"]

    async def test_a_third_rework_is_refused(self, tmp_path: Path, kit: Path) -> None:
        machine = FakeMachine([_stream("call-1.ndjson")] + [_stream("call-2.ndjson")] * 2)
        series_dir = await _start(tmp_path, kit, machine)
        await series.run_task(machine, series_dir, "54280", POLL)
        (tmp_path / "f.md").write_text("again")
        for _ in range(2):
            await series.resume_task(machine, series_dir, "54280", _rework(tmp_path / "f.md"), POLL)

        with pytest.raises(SeriesRefusedError, match="two reworks"):
            await series.resume_task(machine, series_dir, "54280", _rework(tmp_path / "f.md"), POLL)
        assert len(machine.calls) == 3

    async def test_a_task_does_not_start_before_the_one_before_it_is_accepted(self, tmp_path: Path, kit: Path) -> None:
        machine = FakeMachine([_stream("call-1.ndjson")])
        series_dir = await _start(tmp_path, kit, machine)

        with pytest.raises(SeriesRefusedError, match="54280 is not accepted"):
            await series.run_task(machine, series_dir, "52912", POLL)
        assert machine.calls == []

    async def test_the_account_s_limit_stops_the_series_names_how_to_go_on_and_holds_acceptance(
        self, tmp_path: Path, kit: Path,
    ) -> None:
        machine = FakeMachine([LIMIT_STREAM, _stream("call-2.ndjson")])
        series_dir = await _start(tmp_path, kit, machine)

        with pytest.raises(SeriesStoppedError, match="series continue"):
            await series.run_task(machine, series_dir, "54280", POLL)
        stopped = _run(series_dir, "54280")["calls"][0]
        assert "usage limit" in stopped["limit"]
        assert stopped["stop"].startswith("the account's limit"), "the protocol names a limit as a limit"
        with pytest.raises(SeriesRefusedError, match="stopped"):
            await series.accept_task(machine, series_dir, "54280", None)

        await series.resume_task(machine, series_dir, "54280", series.Resume(series.CONTINUE), POLL)
        assert machine.calls[1].prompt.read_text() == series.CONTINUE_TEXT and machine.calls[1].resume

    async def test_a_call_the_vm_stopped_is_named_and_stops_the_series(self, tmp_path: Path, kit: Path) -> None:
        machine = FakeMachine([_stream("call-1.ndjson")], end=CallEnd(result="timeout", status=143))
        series_dir = await _start(tmp_path, kit, machine)

        with pytest.raises(SeriesStoppedError, match="timeout"):
            await series.run_task(machine, series_dir, "54280", POLL)
        assert _run(series_dir, "54280")["calls"][0]["unit"] == {"result": "timeout", "status": 143}


def _stopped_by_client() -> tuple[list[str], dict[str, Any]]:
    """The real stream, and its result event as the client wrote it."""
    lines = (STOPPED_BY_CLIENT / "call-1.ndjson").read_text().splitlines()
    return lines, next(json.loads(line) for line in lines if json.loads(line).get("type") == "result")


@pytest.mark.asyncio
class TestAClientThatStopsTheAgentsSubagents:
    """`claude -p` stops the agent's background tasks some time after its last turn; the work they were doing for
    the agent is then cut by the client, not ended by the agent, and the protocol goes on as after any stop."""

    async def test_the_stop_is_named_holds_acceptance_and_goes_on_by_continue(self, tmp_path: Path, kit: Path) -> None:
        stream, result = _stopped_by_client()
        assert result["subagent_stats"]["killed"]["system"] == 1, "the client's own count of what it stopped"
        machine = FakeMachine([stream, _stream("call-2.ndjson")])
        series_dir = await _start(tmp_path, kit, machine)

        with pytest.raises(SeriesStoppedError, match="series continue"):
            await series.run_task(machine, series_dir, "54280", POLL)
        stopped = _run(series_dir, "54280")["calls"][0]
        assert stopped["stop"].startswith("the client stopped 1 of the agent's subagents")
        with pytest.raises(SeriesRefusedError, match="stopped"):
            await series.accept_task(machine, series_dir, "54280", None)

        await series.resume_task(machine, series_dir, "54280", series.Resume(series.CONTINUE), POLL)
        assert machine.calls[1].prompt.read_text() == series.CONTINUE_TEXT
        assert machine.calls[1].resume == result["session_id"]

    async def test_a_call_recorded_before_the_rule_is_judged_by_it(self, tmp_path: Path, kit: Path) -> None:
        """The verdict is read off what the record holds: the call recorded the day the rule was learnt, with its
        `stop` empty, is held by the rule too."""
        machine = FakeMachine([_stream("call-1.ndjson"), _stream("call-2.ndjson")])
        series_dir = await _start(tmp_path, kit, machine)
        await series.run_task(machine, series_dir, "54280", POLL)
        record = _run(series_dir, "54280")
        record["calls"][0] |= {"subagents": _stopped_by_client()[1]["subagent_stats"], "stop": ""}
        (series_dir / "54280" / "run.json").write_text(json.dumps(record))

        with pytest.raises(SeriesRefusedError, match="stopped"):
            await series.accept_task(machine, series_dir, "54280", None)
        await series.resume_task(machine, series_dir, "54280", series.Resume(series.CONTINUE), POLL)
        assert machine.calls[1].prompt.read_text() == series.CONTINUE_TEXT

    async def test_a_subagent_that_finished_or_that_the_agent_stopped_is_no_stop(
        self, tmp_path: Path, kit: Path,
    ) -> None:
        machine = FakeMachine([_stream("call-1.ndjson")])
        series_dir = await _start(tmp_path, kit, machine)
        await series.run_task(machine, series_dir, "54280", POLL)
        record = _run(series_dir, "54280")
        stats = _stopped_by_client()[1]["subagent_stats"]
        record["calls"][0] |= {"subagents": stats | {"killed": {"parent": 1, "user": 0, "system": 0}}}
        (series_dir / "54280" / "run.json").write_text(json.dumps(record))

        await series.accept_task(machine, series_dir, "54280", None)

        assert "accepted" in _run(series_dir, "54280")


@pytest.mark.asyncio
class TestAcceptance:
    async def test_the_result_is_committed_bundled_and_the_next_task_may_start(self, tmp_path: Path, kit: Path) -> None:
        machine = FakeMachine([_stream("call-1.ndjson"), _stream("call-1.ndjson")])
        series_dir = await _start(tmp_path, kit, machine)
        await series.run_task(machine, series_dir, "54280", POLL)

        await series.accept_task(machine, series_dir, "54280", None)

        accepted = _run(series_dir, "54280")["accepted"]
        assert (accepted["previous"], accepted["commit"]) == (BASE, machine.head)
        assert accepted["files"] == ["services/X.java"]
        assert (series_dir / "54280" / "accepted.bundle").exists() and (series_dir / "54280" / "diff.patch").exists()
        await series.run_task(machine, series_dir, "52912", POLL)
        assert machine.calls[-1].n == 1 and machine.calls[-1].resume == "", "a new task opens a new session"

    async def test_a_task_that_changed_nothing_is_not_accepted(self, tmp_path: Path, kit: Path) -> None:
        machine = FakeMachine([_stream("call-1.ndjson")])
        machine.changes = False
        series_dir = await _start(tmp_path, kit, machine)
        await series.run_task(machine, series_dir, "54280", POLL)

        with pytest.raises(SeriesRefusedError, match="changed nothing"):
            await series.accept_task(machine, series_dir, "54280", None)
        assert "accepted" not in _run(series_dir, "54280")


async def _accepted_first(tmp_path: Path, kit: Path, machine: FakeMachine, **start: Any) -> Path:  # noqa: ANN401
    series_dir = await _start(tmp_path, kit, machine, **start)
    await series.run_task(machine, series_dir, "54280", POLL)
    await series.accept_task(machine, series_dir, "54280", None)
    return series_dir


def _vm_steps_since_accept(machine: FakeMachine) -> list[tuple[str, ...]]:
    return machine.steps[1:]  # the first is `start`'s own prepare


LIST_WRAPPER = "Implement every issue below.\n\n# {{title}}\n\n{{body}}\n"
LIST_BODY = ("## keycloak/keycloak#50981 — Sessions show hidden clients\n\nThe first.\n\n"
             "## keycloak/keycloak#53555 — Evaluate-scopes shows hidden roles\n\nThe second.\n")


def _add_list_task(kit: Path, *, wrapper: bool = True) -> None:
    """A task that is a list of issues: it names its own wrapper, whose header is the list's title."""
    if wrapper:
        (kit / "tasks" / "wrapper-list.md").write_text(LIST_WRAPPER)
    task = kit / "tasks" / "admin-permissions"
    task.mkdir()
    (task / "task.json").write_text(json.dumps({"ticket": "admin-permissions", "title": "Two admin issues",
                                                "tickets": ["50981", "53555"], "wrapper": "wrapper-list.md"}))
    (task / "ticket.md").write_text(LIST_BODY)


class TestAListOfIssues:
    """2026-11-02: task 4 of the keycloak measurement is nine issues at once (owner: tasks of 700–1000 clean lines,
    «a list of tickets»). The one wrapper says "Implement the GitHub issue below" under `#{{ticket}} — {{title}}`,
    which is false for a list, so a task may name a wrapper of its own; a task that names none keeps the one."""

    @pytest.mark.asyncio
    async def test_a_list_is_given_every_issue_in_order_inside_the_wrapper_it_names(
        self, tmp_path: Path, kit: Path,
    ) -> None:
        _add_list_task(kit)
        machine = FakeMachine([_stream("call-1.ndjson")] * 2)
        series_dir = await _accepted_first(tmp_path, kit, machine, tasks=("54280",))

        series.extend_series(series_dir, "admin-permissions")
        await series.run_task(machine, series_dir, "admin-permissions", POLL)

        prompt = machine.calls[-1].prompt.read_text()
        assert prompt.startswith("Implement every issue below.\n\n# Two admin issues\n\n## keycloak/keycloak#50981")
        assert prompt.index("#50981") < prompt.index("#53555") and "#admin-permissions" not in prompt

    def test_a_task_that_names_no_wrapper_keeps_the_one_word_for_word(self, kit: Path) -> None:
        _add_list_task(kit)

        assert series.Kit.load(kit).prompt("54280") == (
            "Work in /home/dev/keycloak.\n\n# #54280 — Replace reset-password\n\n"
            "The description of #54280, {with braces} and $dollars.\n")

    @pytest.mark.asyncio
    async def test_a_wrapper_the_task_names_and_the_kit_lacks_is_named_before_the_vm_is_touched(
        self, tmp_path: Path, kit: Path,
    ) -> None:
        _add_list_task(kit, wrapper=False)
        machine = FakeMachine([])

        with pytest.raises(SeriesRefusedError, match=r"admin-permissions \(no wrapper-list\.md\)"):
            await _start(tmp_path, kit, machine, tasks=("54280", "admin-permissions"))
        assert machine.prepared == []


FEATURE_SPEC = "OpenID Federation 1.0\n\n1. Introduction\n"
SPEC_IN_VM = "/home/dev/specs/openid-federation-1_0.txt"


def _add_feature_task(kit: Path, *, materials: dict[str, str] | None = None, write: bool = True) -> Path:
    """A task that is a feature from a standard: the standard's text goes to the VM as a material."""
    task = kit / "tasks" / "openid-federation"
    task.mkdir()
    named = {"openid-federation-1_0.txt": SPEC_IN_VM} if materials is None else materials
    (task / "task.json").write_text(json.dumps({"ticket": "openid-federation", "title": "A realm in a federation",
                                                "materials": named}))
    (task / "ticket.md").write_text("Let a realm take part in an OpenID Federation.\n")
    if write:
        for name in named:
            (task / name).write_text(FEATURE_SPEC)
    return task


def _continue() -> series.Resume:
    return series.Resume(series.CONTINUE)


class TestATaskSMaterialsReachTheVm:
    """2026-11-03: task 5 implements OpenID Federation 1.0 with no reference solution (owner: «a feature from the
    specification, with no reference»). The agents have no network and a developer reads the standard, so its text
    is given to A and B alike, beside the tree — never in it, where it would become part of the agent's change —
    and every call of a task reads the same text."""

    @pytest.mark.asyncio
    async def test_the_materials_are_in_the_vm_before_the_task_s_call_and_on_its_record(
        self, tmp_path: Path, kit: Path,
    ) -> None:
        _add_feature_task(kit)
        machine = FakeMachine([_stream("call-1.ndjson")] * 2)
        series_dir = await _accepted_first(tmp_path, kit, machine, tasks=("54280",))
        series.extend_series(series_dir, "openid-federation")

        await series.run_task(machine, series_dir, "openid-federation", POLL)

        sha = hashlib.sha256(FEATURE_SPEC.encode()).hexdigest()
        assert machine.materials == [(SPEC_IN_VM, sha, 2)], "put before the task's own call, the series' second"
        assert _run(series_dir, "openid-federation")["materials"] == {SPEC_IN_VM: sha}

    @pytest.mark.asyncio
    async def test_the_materials_are_put_again_before_a_call_that_goes_on_after_a_stop(
        self, tmp_path: Path, kit: Path,
    ) -> None:
        _add_feature_task(kit)
        machine = FakeMachine([LIMIT_STREAM, _stream("call-1.ndjson")])
        series_dir = await _start(tmp_path, kit, machine, tasks=("openid-federation",))
        with pytest.raises(SeriesStoppedError):
            await series.run_task(machine, series_dir, "openid-federation", POLL)

        await series.resume_task(machine, series_dir, "openid-federation", _continue(), POLL)

        assert [before for _, _, before in machine.materials] == [1, 2]

    @pytest.mark.asyncio
    async def test_a_material_changed_since_the_first_call_is_refused_before_the_next(
        self, tmp_path: Path, kit: Path,
    ) -> None:
        task = _add_feature_task(kit)
        machine = FakeMachine([LIMIT_STREAM, _stream("call-1.ndjson")])
        series_dir = await _start(tmp_path, kit, machine, tasks=("openid-federation",))
        with pytest.raises(SeriesStoppedError):
            await series.run_task(machine, series_dir, "openid-federation", POLL)
        (task / "openid-federation-1_0.txt").write_text(FEATURE_SPEC + "An erratum.\n")

        with pytest.raises(SeriesRefusedError, match="changed since"):
            await series.resume_task(machine, series_dir, "openid-federation", _continue(), POLL)
        assert (len(machine.calls), len(machine.materials)) == (1, 1)

    @pytest.mark.asyncio
    async def test_a_material_the_kit_lacks_is_named_before_the_vm_is_touched(
        self, tmp_path: Path, kit: Path,
    ) -> None:
        _add_feature_task(kit, write=False)
        machine = FakeMachine([])

        with pytest.raises(SeriesRefusedError, match=r"openid-federation \(no material openid-federation-1_0\.txt\)"):
            await _start(tmp_path, kit, machine, tasks=("openid-federation",))
        assert machine.prepared == []

    @pytest.mark.parametrize(("vm_path", "why"), [("/home/dev/keycloak/docs/spec.txt", "lands in the working tree"),
                                                  ("specs/spec.txt", "has no absolute path")])
    def test_a_material_aimed_into_the_tree_or_at_no_absolute_path_is_refused(
        self, kit: Path, vm_path: str, why: str,
    ) -> None:
        _add_feature_task(kit, materials={"spec.txt": vm_path})

        assert why in series.Kit.load(kit).lacking(["openid-federation"])[0]

    @pytest.mark.asyncio
    async def test_a_task_without_materials_puts_nothing_in_the_vm_and_records_none(
        self, tmp_path: Path, kit: Path,
    ) -> None:
        machine = FakeMachine([_stream("call-1.ndjson")])
        series_dir = await _start(tmp_path, kit, machine, tasks=("54280",))

        await series.run_task(machine, series_dir, "54280", POLL)

        assert machine.materials == []
        assert "materials" not in _run(series_dir, "54280")


@pytest.mark.asyncio
class TestASeriesGoesOn:
    """2026-10-30: task 1 of both series was evaluated before task 2 — the evaluation restores the VM — and the
    runner, built for a series in one VM without a break, would have run task 2 on the base. In A the agent's
    only memory between tasks is the client's own (`~/.claude/projects/<tree>/memory/`, `~/.claude/CLAUDE.md`);
    losing it would favour B. Owner: «variant A does have Claude's memory there»."""

    async def test_a_task_added_after_the_start_is_on_record_as_added(self, tmp_path: Path, kit: Path) -> None:
        machine = FakeMachine([_stream("call-1.ndjson")] * 2)
        series_dir = await _accepted_first(tmp_path, kit, machine, tasks=("54280",))

        series.extend_series(series_dir, "52912")

        recorded = series.load_series(series_dir)
        assert recorded["tasks"] == ["54280", "52912"]
        assert [e["task"] for e in recorded["extended"]] == ["52912"]
        await series.run_task(machine, series_dir, "52912", POLL)
        assert _run(series_dir, "52912")["previous"] == _run(series_dir, "54280")["accepted"]["commit"]

    @pytest.mark.parametrize(("ticket", "refusal"), [("50740", "holds no task"), ("54280", "already a task")])
    async def test_extend_refuses_a_task_it_cannot_add(self, tmp_path: Path, kit: Path, ticket: str,
                                                       refusal: str) -> None:
        series_dir = await _accepted_first(tmp_path, kit, FakeMachine([_stream("call-1.ndjson")]), tasks=("54280",))

        with pytest.raises(SeriesRefusedError, match=refusal):
            series.extend_series(series_dir, ticket)
        assert series.load_series(series_dir)["tasks"] == ["54280"]

    async def test_extend_refuses_while_a_call_is_in_the_vm(self, tmp_path: Path, kit: Path) -> None:
        machine = LostHostMachine([_stream("call-1.ndjson")])
        series_dir = await _start(tmp_path, kit, machine, tasks=("54280",))
        with pytest.raises(HostDiedError):
            await series.run_task(machine, series_dir, "54280", POLL)

        with pytest.raises(SeriesRefusedError, match="in the VM"):
            series.extend_series(series_dir, "52912")

    async def test_without_a_break_the_next_task_finds_the_vm_as_the_one_before_left_it(
        self, tmp_path: Path, kit: Path,
    ) -> None:
        machine = FakeMachine([_stream("call-1.ndjson")] * 2)
        series_dir = await _accepted_first(tmp_path, kit, machine)
        accepted = machine.head

        await series.run_task(machine, series_dir, "52912", POLL)

        assert _vm_steps_since_accept(machine) == [], "nothing restores a VM the task before left as it is"
        assert "positioned" not in _run(series_dir, "52912")
        assert (series_dir / "54280" / "agent-state.tgz").is_file(), "acceptance keeps what the agent left off git"
        assert machine.head == accepted

    async def test_after_the_vm_was_restored_the_next_task_gets_the_tree_and_the_agent_s_memory_back(
        self, tmp_path: Path, kit: Path,
    ) -> None:
        machine = FakeMachine([_stream("call-1.ndjson")] * 2)
        series_dir = await _accepted_first(tmp_path, kit, machine)
        accepted = machine.head
        series.forget_vm(series_dir)  # what an evaluation does before it restores the VM

        await series.run_task(machine, series_dir, "52912", POLL)

        assert _vm_steps_since_accept(machine) == [
            ("prepare", "ref-a0f30208"), ("load_bundle", "54280/accepted.bundle"), ("position", accepted),
            ("restore_agent_state", "54280/agent-state.tgz", series.AGENT_STATE)]
        positioned = _run(series_dir, "52912")["positioned"]
        assert (positioned["snapshot"], positioned["commit"]) == ("ref-a0f30208", accepted)
        assert positioned["agent_state"] == "54280/agent-state.tgz"

    async def test_a_task_accepted_before_its_state_was_kept_gives_the_next_one_its_memory_from_the_transcripts(
        self, tmp_path: Path, kit: Path,
    ) -> None:
        machine = FakeMachine([_stream("call-1.ndjson")] * 2)
        series_dir = await _accepted_first(tmp_path, kit, machine)
        (series_dir / "54280" / "agent-state.tgz").unlink()
        series.forget_vm(series_dir)

        await series.run_task(machine, series_dir, "52912", POLL)

        assert machine.steps[-1] == ("restore_agent_state", "54280/transcripts-1.tgz", series.TRANSCRIPTS)
        positioned = _run(series_dir, "52912")["positioned"]
        assert positioned["agent_state"] == "54280/transcripts-1.tgz"
        assert "CLAUDE.md" in positioned["note"], "what the transcripts could not carry is named"

    async def test_a_task_whose_vm_was_restored_under_it_is_neither_resumed_nor_accepted(
        self, tmp_path: Path, kit: Path,
    ) -> None:
        machine = FakeMachine([_stream("call-1.ndjson")])
        series_dir = await _start(tmp_path, kit, machine)
        await series.run_task(machine, series_dir, "54280", POLL)
        series.forget_vm(series_dir)
        (tmp_path / "f.md").write_text("again")

        with pytest.raises(SeriesRefusedError, match="restored"):
            await series.resume_task(machine, series_dir, "54280", _rework(tmp_path / "f.md"), POLL)
        with pytest.raises(SeriesRefusedError, match="restored"):
            await series.accept_task(machine, series_dir, "54280", None)


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def copy_tree(tmp_path: Path, kit: Path) -> OwnTree:
    """The copy's own tree, analysed at its head — and the kit's base set to that head."""
    path = tmp_path / "projects" / "keycloak-bench-b"
    path.mkdir(parents=True)
    _git(path, "init", "-q", "-b", "main")
    (path / "A.java").write_text("class A {}\n")
    _git(path, "add", "A.java")
    _git(path, "-c", "user.name=b", "-c", "user.email=b@b.invalid", "commit", "-q", "-m", "base")
    tree = OwnTree("keycloak-bench-b", "token", path)
    head = _git(path, "rev-parse", "HEAD")
    own_tree.record_analysed(tree, head)
    kit_file = kit / "tasks" / "kit.json"
    kit_file.write_text(json.dumps(json.loads(kit_file.read_text()) | {"base": head}))
    return tree


def _copy(tree: OwnTree) -> series.CopyAtStart:
    return series.CopyAtStart(project_id="22222222-2222-4222-8222-222222222222", tree=tree,
                              digest={"graph": "e2918d7f"})


@pytest.mark.asyncio
class TestVariantB:
    async def test_b_starts_from_its_copy_s_snapshot_and_records_the_council_it_measures(
        self, tmp_path: Path, kit: Path, copy_tree: OwnTree,
    ) -> None:
        machine = FakeMachine([])
        series_dir = await _start(tmp_path, kit, machine, "b", _copy(copy_tree))

        recorded = json.loads((series_dir / "series.json").read_text())
        assert machine.prepared == [("b-22222222", True)]
        assert recorded["b"]["hooks_tarball_sha256_served"] == "08fd2090"
        assert recorded["copy"]["digest"] == {"graph": "e2918d7f"}

    async def test_b_without_its_copy_is_refused(self, tmp_path: Path, kit: Path) -> None:
        with pytest.raises(SeriesRefusedError, match="copy"):
            await _start(tmp_path, kit, FakeMachine([]), "b", None)

    async def test_b_whose_copy_does_not_stand_at_the_base_is_refused(
        self, tmp_path: Path, kit: Path, copy_tree: OwnTree,
    ) -> None:
        (copy_tree.path / "B.java").write_text("class B {}\n")
        _git(copy_tree.path, "add", "B.java")
        _git(copy_tree.path, "-c", "user.name=b", "-c", "user.email=b@b.invalid", "commit", "-q", "-m", "moved")
        machine = FakeMachine([])

        with pytest.raises(SeriesRefusedError, match="not at"):
            await _start(tmp_path, kit, machine, "b", _copy(copy_tree))
        assert machine.prepared == [], "refused before the VM is touched"

    async def test_b_does_not_run_a_task_while_council_does_not_know_the_result_before_it(
        self, tmp_path: Path, kit: Path, copy_tree: OwnTree,
    ) -> None:
        machine = FakeMachine([_stream("call-1.ndjson")])
        series_dir = await _start(tmp_path, kit, machine, "b", _copy(copy_tree))
        own_tree.record_analysed(copy_tree, "0" * 40)

        with pytest.raises(SeriesRefusedError, match="Council has analysed"):
            await series.run_task(machine, series_dir, "54280", POLL)
        assert machine.calls == []

    async def test_b_accepts_only_when_council_has_analysed_the_result(
        self, tmp_path: Path, kit: Path, copy_tree: OwnTree,
    ) -> None:
        machine = FakeMachine([_stream("call-1.ndjson")])
        machine.head = _git(copy_tree.path, "rev-parse", "HEAD")
        series_dir = await _start(tmp_path, kit, machine, "b", _copy(copy_tree))
        await series.run_task(machine, series_dir, "54280", POLL)
        asked: list[tuple[Path, str]] = []

        async def failed_analysis(bundle: Path, commit: str) -> dict[str, Any]:
            asked.append((bundle, commit))
            return {"status": "FAILED", "known": False, "error": "layer L3 failed"}

        with pytest.raises(SeriesStoppedError, match="layer L3 failed"):
            await series.accept_task(machine, series_dir, "54280", failed_analysis)

        assert asked == [(series_dir / "54280" / "accepted.bundle", machine.head)]
        record = _run(series_dir, "54280")
        assert "accepted" not in record and record["advance"]["status"] == "FAILED"


@pytest.mark.asyncio
class TestTheCouncilEachCallOfBReaches:
    """2026-11-05: the stand B's calls reach is the shared one, which other work rebuilds, and the owner chose not to
    freeze it for the repeats («nothing there will get in the way»). So each call of B names the Council it reached —
    the image of every running `ai-council-*` container at its start and at its end — and a change is on record,
    not stopped."""

    async def _b_call(self, tmp_path: Path, kit: Path, copy_tree: OwnTree,
                      stands: list[dict[str, Any]]) -> dict[str, Any]:
        machine = FakeMachine([_stream("call-1.ndjson")])
        machine.stands = stands
        series_dir = await _start(tmp_path, kit, machine, "b", _copy(copy_tree))
        await series.run_task(machine, series_dir, "54280", POLL)
        return _run(series_dir, "54280")["calls"][-1]

    async def test_a_call_of_b_records_the_images_at_its_start_and_end(
        self, tmp_path: Path, kit: Path, copy_tree: OwnTree,
    ) -> None:
        images = {"images": {"ai-council-graph-service-1": "sha256:aaa", "ai-council-mcp-server-1": "sha256:bbb"}}

        call = await self._b_call(tmp_path, kit, copy_tree, [images])

        assert call["stand"] == {"at_start": images, "at_end": images, "moved": []}

    async def test_a_service_rebuilt_during_the_call_is_named(
        self, tmp_path: Path, kit: Path, copy_tree: OwnTree,
    ) -> None:
        before = {"images": {"ai-council-graph-service-1": "sha256:aaa", "ai-council-mcp-server-1": "sha256:bbb"}}
        after = {"images": {"ai-council-graph-service-1": "sha256:ccc", "ai-council-mcp-server-1": "sha256:bbb"}}

        call = await self._b_call(tmp_path, kit, copy_tree, [before, after])

        assert call["stand"]["moved"] == ["ai-council-graph-service-1"]

    async def test_a_stand_that_could_not_be_read_is_unknown_not_unmoved(
        self, tmp_path: Path, kit: Path, copy_tree: OwnTree,
    ) -> None:
        unread = {"unread": "docker ps … failed (1): Cannot connect to the Docker daemon"}

        call = await self._b_call(tmp_path, kit, copy_tree, [unread])

        assert call["stand"] == {"at_start": unread, "at_end": unread, "moved": None}

    async def test_a_call_of_a_reaches_no_council_and_records_none(self, tmp_path: Path, kit: Path) -> None:
        machine = FakeMachine([_stream("call-1.ndjson")])
        series_dir = await _start(tmp_path, kit, machine)

        await series.run_task(machine, series_dir, "54280", POLL)

        assert "stand" not in _run(series_dir, "54280")["calls"][-1]


def _a_series_that_accepted(root: Path, kit: Path, *, variant: str, task: str, commit: str,
                            tasks: tuple[str, ...]) -> Path:
    """A series of `variant` that accepted `task` at `commit`, as `series accept` leaves one on disk."""
    parent = root / "p1"
    (parent / task).mkdir(parents=True)
    (parent / "series.json").write_text(json.dumps({"id": "p1", "variant": variant, "tasks": list(tasks),
                                                    "base": BASE, "kit": str(kit)}))
    (parent / task / "run.json").write_text(json.dumps({
        "ticket": task, "previous": BASE, "calls": [{"n": 1}],
        "accepted": {"previous": BASE, "commit": commit, "files": [], "at": "2026-11-04T23:14:27+00:00"}}))
    (parent / task / "accepted.bundle").write_bytes(f"the bundle of {task}".encode())
    (parent / task / "agent-state.tgz").write_bytes(f"the agent's state after {task}".encode())
    return parent


async def _continued(tmp_path: Path, kit: Path, machine: FakeMachine, parent: Path, *, task: str = "54280",
                     tasks: tuple[str, ...] = ("52912",), variant: str = "a",
                     copy: series.CopyAtStart | None = None) -> Path:
    spec = series.SeriesSpec(series_id="s2", variant=variant, kit=series.Kit.load(kit), tasks=list(tasks),
                             claude_bin="claude", max_call_s=21_600, start=series.StartPoint(parent, task))
    await series.start_series(machine, tmp_path / "runs", spec, copy)
    return tmp_path / "runs" / "s2"


@pytest.mark.asyncio
class TestASeriesThatContinuesAnother:
    """2026-11-05, the owner: repeat tasks 5–7 of both series twice, to measure how far runs of one agent on one task
    spread. A repeat starts where the measured series stood after task 4 — its accepted tree and the agent's
    memory — and every task of it starts from the snapshot, as every task 2–7 of the measured series did
    (`positioned` in all twelve records): a VM left as the task before left it would hand the next task the build
    output of the one before, which no measured task had."""

    async def test_it_records_the_result_it_continues_and_keeps_that_result_beside_it(
        self, tmp_path: Path, kit: Path,
    ) -> None:
        parent = _a_series_that_accepted(tmp_path, kit, variant="a", task="54280", commit="c" * 40,
                                         tasks=("54280", "52912"))

        fork = await _continued(tmp_path, kit, FakeMachine([]), parent)

        recorded = series.load_series(fork)
        start = recorded["start"]
        assert (start["series"], start["task"], start["commit"]) == ("p1", "54280", "c" * 40)
        for name, kept in (("bundle", "accepted.bundle"), ("agent_state", "agent-state.tgz")):
            assert start[name] == f"start/{kept}"
            assert (fork / start[name]).read_bytes() == (parent / "54280" / kept).read_bytes()
            assert start[f"{name}_sha256"] == hashlib.sha256((parent / "54280" / kept).read_bytes()).hexdigest()
        assert start["agent_state_kind"] == series.AGENT_STATE
        assert recorded["position_every_task"] is True

    async def test_its_first_task_builds_on_that_result_with_the_tree_and_the_agent_s_memory_put_back(
        self, tmp_path: Path, kit: Path,
    ) -> None:
        parent = _a_series_that_accepted(tmp_path, kit, variant="a", task="54280", commit="c" * 40,
                                         tasks=("54280", "52912"))
        machine = FakeMachine([_stream("call-1.ndjson")])
        fork = await _continued(tmp_path, kit, machine, parent)

        await series.run_task(machine, fork, "52912", POLL)

        assert _run(fork, "52912")["previous"] == "c" * 40
        assert machine.steps[1:] == [
            ("prepare", "ref-a0f30208"), ("load_bundle", "start/accepted.bundle"), ("position", "c" * 40),
            ("restore_agent_state", "start/agent-state.tgz", series.AGENT_STATE)]
        assert _run(fork, "52912")["positioned"]["agent_state"] == "start/agent-state.tgz"

    async def test_each_of_its_tasks_starts_from_the_snapshot_even_without_a_break(
        self, tmp_path: Path, kit: Path,
    ) -> None:
        _add_list_task(kit)
        parent = _a_series_that_accepted(tmp_path, kit, variant="a", task="54280", commit="c" * 40,
                                         tasks=("54280", "52912", "admin-permissions"))
        machine = FakeMachine([_stream("call-1.ndjson")] * 2)
        fork = await _continued(tmp_path, kit, machine, parent, tasks=("52912", "admin-permissions"))
        await series.run_task(machine, fork, "52912", POLL)
        await series.accept_task(machine, fork, "52912", None)
        accepted, steps = machine.head, len(machine.steps)

        await series.run_task(machine, fork, "admin-permissions", POLL)

        assert machine.steps[steps:] == [
            ("prepare", "ref-a0f30208"), ("load_bundle", "52912/accepted.bundle"), ("position", accepted),
            ("restore_agent_state", "52912/agent-state.tgz", series.AGENT_STATE)]
        assert _run(fork, "admin-permissions")["positioned"]["commit"] == accepted

    @pytest.mark.parametrize(("task", "variant", "tasks", "refusal"), [
        ("52912", "a", ("admin-permissions",), "not accepted"),
        ("54280", "b", ("52912",), "variant a"),
        ("54280", "a", ("admin-permissions",), "goes on with 52912"),
        ("54280", "a", ("54280",), "goes on with 52912"),
    ])
    async def test_a_start_the_other_series_does_not_hold_is_refused_before_the_vm_is_touched(
        self, tmp_path: Path, kit: Path, task: str, variant: str, tasks: tuple[str, ...], refusal: str,
    ) -> None:
        _add_list_task(kit)
        parent = _a_series_that_accepted(tmp_path, kit, variant="a", task="54280", commit="c" * 40,
                                         tasks=("54280", "52912", "admin-permissions"))
        machine = FakeMachine([])

        with pytest.raises(SeriesRefusedError, match=refusal):
            await _continued(tmp_path, kit, machine, parent, task=task, tasks=tasks, variant=variant)
        assert machine.prepared == [] and not (tmp_path / "runs" / "s2").exists()

    async def test_a_task_the_other_series_started_and_did_not_accept_is_no_start(
        self, tmp_path: Path, kit: Path,
    ) -> None:
        _add_list_task(kit)
        parent = _a_series_that_accepted(tmp_path, kit, variant="a", task="54280", commit="c" * 40,
                                         tasks=("54280", "52912", "admin-permissions"))
        (parent / "52912").mkdir()
        (parent / "52912" / "run.json").write_text(json.dumps({"ticket": "52912", "previous": "c" * 40,
                                                               "calls": [{"n": 1}]}))
        machine = FakeMachine([])

        with pytest.raises(SeriesRefusedError, match="not accepted"):
            await _continued(tmp_path, kit, machine, parent, task="52912", tasks=("admin-permissions",))
        assert machine.prepared == []

    async def test_a_task_is_added_to_it_only_in_the_order_the_other_series_ran_them(
        self, tmp_path: Path, kit: Path,
    ) -> None:
        _add_list_task(kit)
        parent = _a_series_that_accepted(tmp_path, kit, variant="a", task="54280", commit="c" * 40,
                                         tasks=("54280", "52912", "admin-permissions"))
        fork = await _continued(tmp_path, kit, FakeMachine([]), parent)

        with pytest.raises(SeriesRefusedError, match="goes on with admin-permissions"):
            series.extend_series(fork, "54280")
        series.extend_series(fork, "admin-permissions")

        assert series.load_series(fork)["tasks"] == ["52912", "admin-permissions"]

    async def test_b_continues_only_on_a_copy_whose_tree_holds_the_result(
        self, tmp_path: Path, kit: Path, copy_tree: OwnTree,
    ) -> None:
        parent = _a_series_that_accepted(tmp_path, kit, variant="b", task="54280", commit="c" * 40,
                                         tasks=("54280", "52912"))
        machine = FakeMachine([])

        with pytest.raises(SeriesRefusedError, match="not at"):
            await _continued(tmp_path, kit, machine, parent, variant="b", copy=_copy(copy_tree))
        assert machine.prepared == []

    async def test_b_continues_only_once_council_has_analysed_the_result(
        self, tmp_path: Path, kit: Path, copy_tree: OwnTree,
    ) -> None:
        (copy_tree.path / "B.java").write_text("class B {}\n")
        _git(copy_tree.path, "add", "B.java")
        _git(copy_tree.path, "-c", "user.name=b", "-c", "user.email=b@b.invalid", "commit", "-q", "-m", "task 1")
        accepted = _git(copy_tree.path, "rev-parse", "HEAD")
        parent = _a_series_that_accepted(tmp_path, kit, variant="b", task="54280", commit=accepted,
                                         tasks=("54280", "52912"))
        machine = FakeMachine([])

        with pytest.raises(SeriesRefusedError, match="Council has analysed"):
            await _continued(tmp_path, kit, machine, parent, variant="b", copy=_copy(copy_tree))
        assert machine.prepared == []
        own_tree.record_analysed(copy_tree, accepted)

        fork = await _continued(tmp_path, kit, machine, parent, variant="b", copy=_copy(copy_tree))

        assert machine.prepared == [("b-22222222", True)]
        assert series.load_series(fork)["start"]["commit"] == accepted

    async def test_the_command_line_starts_a_series_from_the_one_it_names(
        self, tmp_path: Path, kit: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _a_series_that_accepted(tmp_path / "runs", kit, variant="a", task="54280", commit="c" * 40,
                                tasks=("54280", "52912"))
        machine = FakeMachine([])
        monkeypatch.setattr(series_cli, "MultipassMachine", lambda **_: machine)
        parser = argparse.ArgumentParser()
        series_cli.add_series_commands(parser.add_subparsers(dest="command"))
        args = parser.parse_args(["series", "start", "--id", "s2", "--root", str(tmp_path / "runs"),
                                  "--kit", str(kit), "--variant", "a", "--tasks", "52912", "--login",
                                  "--from", "p1/54280"])

        assert await series_cli.run_series(args) == 0

        assert series.load_series(tmp_path / "runs" / "s2")["start"]["commit"] == "c" * 40


class TestAStartPoint:
    def test_it_is_a_series_under_the_root_and_one_of_its_tasks(self, tmp_path: Path) -> None:
        assert series.StartPoint.parse(tmp_path, "A-20261030/admin-permissions") == series.StartPoint(
            tmp_path / "A-20261030", "admin-permissions")

    @pytest.mark.parametrize("value", ["A-20261030", "/admin-permissions", "A-20261030/", "a/b/c"])
    def test_anything_else_is_refused(self, tmp_path: Path, value: str) -> None:
        with pytest.raises(SeriesRefusedError, match="SERIES/TASK"):
            series.StartPoint.parse(tmp_path, value)


@pytest.mark.asyncio
class TestACallTheHostLostTrackOf:
    """A call lasts hours and the host command following it may not: the work in the VM is never started over."""

    async def _lost(self, tmp_path: Path, kit: Path) -> tuple[LostHostMachine, Path]:
        machine = LostHostMachine([_stream("call-1.ndjson"), _stream("call-2.ndjson")])
        series_dir = await _start(tmp_path, kit, machine)
        with pytest.raises(HostDiedError):
            await series.run_task(machine, series_dir, "54280", POLL)
        return machine, series_dir

    async def test_the_call_is_on_record_from_its_start_and_is_never_started_again(
        self, tmp_path: Path, kit: Path,
    ) -> None:
        machine, series_dir = await self._lost(tmp_path, kit)

        calls = _run(series_dir, "54280")["calls"]
        assert [(c["kind"], c["n"], c["pending"]) for c in calls] == [("run", 1, True)]
        with pytest.raises(SeriesRefusedError, match="series follow"):
            await series.run_task(machine, series_dir, "54280", POLL)
        assert len(machine.calls) == 1, "the VM is never asked to start a call over the one it runs"

    async def test_follow_records_the_call_when_the_vm_ends_it_and_the_task_goes_on(
        self, tmp_path: Path, kit: Path,
    ) -> None:
        machine, series_dir = await self._lost(tmp_path, kit)
        machine.host_alive = True

        await series.follow_task(machine, series_dir, "54280", POLL)

        record = _run(series_dir, "54280")
        call = record["calls"][0]
        assert "pending" not in call and (call["kind"], call["session_id"]) == ("run", "recorded-session")
        assert record["spend"] == call["spend"] and call["spend"]["total"]["output_tokens"] > 0
        assert len(machine.calls) == 1, "following starts nothing"
        await series.accept_task(machine, series_dir, "54280", None)

    async def test_nothing_moves_the_task_while_its_call_is_not_on_record(self, tmp_path: Path, kit: Path) -> None:
        machine, series_dir = await self._lost(tmp_path, kit)
        text = tmp_path / "findings.md"
        text.write_text("Guard the OTP removal too.\n")

        for step in (lambda: series.resume_task(machine, series_dir, "54280", _rework(text), POLL),
                     lambda: series.resume_task(machine, series_dir, "54280", series.Resume(series.CONTINUE), POLL),
                     lambda: series.accept_task(machine, series_dir, "54280", None)):
            with pytest.raises(SeriesRefusedError, match="series follow"):
                await step()
        assert len(machine.calls) == 1 and machine.commits == 0

    async def test_follow_with_no_call_waiting_is_refused(self, tmp_path: Path, kit: Path) -> None:
        machine = FakeMachine([_stream("call-1.ndjson")])
        series_dir = await _start(tmp_path, kit, machine)

        with pytest.raises(SeriesRefusedError, match="nothing to follow"):
            await series.follow_task(machine, series_dir, "54280", POLL)
        await series.run_task(machine, series_dir, "54280", POLL)
        with pytest.raises(SeriesRefusedError, match="nothing to follow"):
            await series.follow_task(machine, series_dir, "54280", POLL)

    async def test_a_call_that_outlasts_the_host_s_wait_is_left_on_record_to_follow(
        self, tmp_path: Path, kit: Path,
    ) -> None:
        machine = StillRunningMachine([_stream("call-1.ndjson")])
        series_dir = await _start(tmp_path, kit, machine)

        with pytest.raises(SeriesStoppedError, match="series follow"):
            await series.run_task(machine, series_dir, "54280", Polling(60.0, 30.0, _no_sleep))
        assert _run(series_dir, "54280")["calls"][0]["pending"] is True


class TestTheVmNeverStartsACallOverAnother:
    """`_START` as the VM runs it, with `systemctl`, `systemd-run` and the file tools standing in on PATH."""

    def _start(self, tmp_path: Path, state: str, *, stream_written: bool) -> tuple[int, str]:
        stubs, log = tmp_path / "bin", tmp_path / "commands.log"
        stubs.mkdir()
        answers = {"systemctl": f'[ "$1" = is-active ] && echo {state}\n'}
        for name in ("systemctl", "systemd-run", "install", "rm"):
            (stubs / name).write_text(f'#!/bin/sh\necho "{name} $*" >> "{log}"\n{answers.get(name, "")}exit 0\n')
            (stubs / name).chmod(0o755)
        runs = tmp_path / "runs" / "54280"
        runs.mkdir(parents=True)
        if stream_written:
            (runs / "call-2.ndjson").write_text("{}\n")
        done = subprocess.run(
            ["bash", "-s", "--", "kc-bench-54280-2", str(runs), "2", "21600", "/home/dev/keycloak", "claude", "-p"],
            input=vm._START, capture_output=True, text=True, env={"PATH": f"{stubs}:/usr/bin:/bin"}, check=False)
        return done.returncode, log.read_text() if log.exists() else ""

    @pytest.mark.parametrize("state", ["active", "activating", "deactivating"])
    def test_a_call_still_running_is_neither_stopped_nor_started_again(self, tmp_path: Path, state: str) -> None:
        rc, commands = self._start(tmp_path, state, stream_written=False)

        assert rc != 0
        assert "systemd-run" not in commands and "systemctl stop" not in commands

    def test_a_call_whose_stream_is_written_is_not_run_again_over_it(self, tmp_path: Path) -> None:
        rc, commands = self._start(tmp_path, "inactive", stream_written=True)

        assert rc != 0 and "systemd-run" not in commands
        assert (tmp_path / "runs" / "54280" / "call-2.ndjson").read_text() == "{}\n"

    def test_a_new_call_is_started(self, tmp_path: Path) -> None:
        rc, commands = self._start(tmp_path, "inactive", stream_written=False)

        assert rc == 0 and "systemd-run --quiet --unit kc-bench-54280-2" in commands

    def test_the_call_takes_the_token_from_the_root_only_file_when_there_is_one(self, tmp_path: Path) -> None:
        _, commands = self._start(tmp_path, "inactive", stream_written=False)

        assert f"EnvironmentFile=-{vm.TOKEN_ENV}" in commands

    def test_nothing_outside_restarts_the_call_and_a_restart_could_not_overwrite_its_stream(
        self, tmp_path: Path,
    ) -> None:
        _, commands = self._start(tmp_path, "inactive", stream_written=False)

        assert "RefuseManualStop=yes" in commands, "needrestart's `systemctl restart` is refused"
        assert "StandardOutput=append:" in commands and "StandardOutput=file:" not in commands


def _bash(script: str, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["bash", "-s", "--", *args], input=script, capture_output=True, text=True, check=False)


class TestTheVmCarriesASeriesOn:
    """`_POSITION`, `_AGENT_STATE` and `_RESTORE_STATE` as the VM runs them, on a real git tree and a stand-in home."""

    def _tree(self, tmp_path: Path) -> tuple[Path, str]:
        tree = tmp_path / "home" / "keycloak"
        tree.mkdir(parents=True)
        _git(tree, "init", "-q", "-b", "main")
        (tree / "a.txt").write_text("base\n")
        _git(tree, "add", ".")
        _git(tree, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "base")
        (tree / "a.txt").write_text("accepted\n")
        _git(tree, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-am", "accepted")
        accepted = _git(tree, "rev-parse", "HEAD")
        _git(tree, "update-ref", "refs/kc-bench/series", accepted)  # what `load_bundle` leaves
        _git(tree, "reset", "-q", "--hard", "HEAD~1")  # the restored snapshot: the tree at the base
        return tree, accepted

    def test_the_tree_is_put_at_the_accepted_commit(self, tmp_path: Path) -> None:
        tree, accepted = self._tree(tmp_path)
        (tree / ".claude").mkdir()
        (tree / ".claude" / "settings.local.json").write_text("{}")  # never committed, never in the way

        done = _bash(vm._POSITION, str(tree), accepted)

        assert done.returncode == 0, done.stderr
        assert _git(tree, "rev-parse", "HEAD") == accepted and (tree / "a.txt").read_text() == "accepted\n"

    def test_a_tree_with_something_left_in_it_or_an_unknown_commit_is_refused(self, tmp_path: Path) -> None:
        tree, accepted = self._tree(tmp_path)
        (tree / "left.txt").write_text("from a run nobody accepted")

        assert _bash(vm._POSITION, str(tree), accepted).returncode != 0
        (tree / "left.txt").unlink()
        assert _bash(vm._POSITION, str(tree), "0" * 40).returncode != 0

    def test_the_agent_s_memory_outside_git_goes_out_and_comes_back_and_nothing_else(self, tmp_path: Path) -> None:
        home, name = tmp_path / "home", vm.transcripts_dir("/home/dev/keycloak")
        kept = {f".claude/projects/{name}/memory/MEMORY.md": "the agent's memory",
                f".claude/projects/{name}/s1.jsonl": "{}", ".claude/CLAUDE.md": "user memory",
                "keycloak/.claude/settings.local.json": "{}"}
        for rel, text in {**kept, ".claude/settings.json": "the snapshot's", ".m2/repo.jar": "jar"}.items():
            (home / rel).parent.mkdir(parents=True, exist_ok=True)
            (home / rel).write_text(text)
        archive = tmp_path / "agent-state.tgz"

        saved = _bash(vm._AGENT_STATE, str(home), name, str(home / "keycloak"), str(archive))
        fresh = tmp_path / "fresh"
        fresh.mkdir()
        restored = _bash(vm._RESTORE_STATE, str(fresh), "", str(archive))

        assert saved.returncode == 0 and restored.returncode == 0, saved.stderr + restored.stderr
        assert {str(p.relative_to(fresh)) for p in fresh.rglob("*") if p.is_file()} == set(kept)
        assert (fresh / ".claude/CLAUDE.md").read_text() == "user memory"

    def test_memory_from_a_transcripts_archive_comes_back_under_the_client_s_projects(self, tmp_path: Path) -> None:
        source, name = tmp_path / "projects", vm.transcripts_dir("/home/dev/keycloak")
        (source / name / "memory").mkdir(parents=True)
        (source / name / "memory" / "MEMORY.md").write_text("kept")
        archive = tmp_path / "transcripts-1.tgz"
        subprocess.run(["tar", "-C", str(source), "-czf", str(archive), f"./{name}"], check=True)
        home = tmp_path / "home"
        home.mkdir()

        done = _bash(vm._RESTORE_STATE, str(home), ".claude/projects", str(archive))

        assert done.returncode == 0, done.stderr
        assert (home / ".claude/projects" / name / "memory" / "MEMORY.md").read_text() == "kept"


class RecordingMultipass(vm.MultipassMachine):
    """`MultipassMachine` with `multipass` answered here: each command and what it was handed on stdin."""

    ran: list[tuple[list[str], bytes]]

    def __init__(self, token_file: Path | None) -> None:
        super().__init__(vm="kc-bench-ref", kit=Path("/kit"), tree="/home/dev/keycloak", token_file=token_file)
        object.__setattr__(self, "ran", [])

    async def _run(self, *argv: str, stdin: bytes = b"", env: dict[str, str] | None = None) -> str:
        self.ran.append((list(argv), stdin))
        script = stdin.decode(errors="replace")
        return "{}" if "/etc/kc-bench/" in script and "cat " in script else "2.1.312 (Claude Code)\n"


class DockerAnswers(vm.MultipassMachine):
    """`MultipassMachine` whose host commands are answered here as the host's Docker answers `docker ps` and
    `docker inspect` — or refused, as a Docker daemon that is not there refuses."""

    ran: list[list[str]]
    answers: dict[str, str]

    def __init__(self, answers: dict[str, str]) -> None:
        super().__init__(vm="kc-bench-ref", kit=Path("/kit"), tree="/home/dev/keycloak")
        object.__setattr__(self, "ran", [])
        object.__setattr__(self, "answers", answers)

    async def _run(self, *argv: str, stdin: bytes = b"", env: dict[str, str] | None = None) -> str:
        self.ran.append(list(argv))
        if argv[1] not in self.answers:
            msg = f"{' '.join(argv[:4])} … failed (1): Cannot connect to the Docker daemon"
            raise vm.MachineError(msg)
        return self.answers[argv[1]]


@pytest.mark.asyncio
class TestTheVmReadsTheStandItsCallsReach:
    async def test_each_running_council_container_is_named_with_its_image(self) -> None:
        machine = DockerAnswers({"ps": "4f1c2a\n9b8e7d\n", "inspect": (
            "/ai-council-graph-service-1\tsha256:aaa\n/ai-council-mcp-server-1\tsha256:bbb\n")})

        stand = await machine.stand()

        assert stand == {"images": {"ai-council-graph-service-1": "sha256:aaa",
                                    "ai-council-mcp-server-1": "sha256:bbb"}}
        assert machine.ran[0] == ["docker", "ps", "-q", "--filter", "name=ai-council-"]
        assert machine.ran[1][-2:] == ["4f1c2a", "9b8e7d"]

    async def test_no_running_container_is_an_empty_stand(self) -> None:
        machine = DockerAnswers({"ps": "\n"})

        assert await machine.stand() == {"images": {}}
        assert len(machine.ran) == 1, "nothing to inspect"

    async def test_a_docker_that_does_not_answer_leaves_the_stand_unread_with_why(self) -> None:
        stand = await DockerAnswers({}).stand()

        assert set(stand) == {"unread"} and "Cannot connect to the Docker daemon" in stand["unread"]


@pytest.mark.asyncio
class TestTheAgentStateLandsWhereTheClientReadsIt:
    @pytest.mark.parametrize(("kind", "under"), [(series.AGENT_STATE, ""), (series.TRANSCRIPTS, ".claude/projects")])
    async def test_each_archive_is_unpacked_where_it_was_packed_from(
        self, tmp_path: Path, kind: str, under: str,
    ) -> None:
        machine = RecordingMultipass(None)
        archive = tmp_path / "state.tgz"
        archive.write_bytes(b"tgz")

        await machine.restore_agent_state(archive, kind)

        unpack = next(argv for argv, stdin in machine.ran if stdin == vm._RESTORE_STATE.encode())
        assert unpack[-3:-1] == [vm.DEV_HOME, under]


@pytest.mark.asyncio
class TestTheTokenReachesTheVm:
    async def test_the_token_goes_in_on_stdin_after_the_restore_and_before_any_call(self, tmp_path: Path) -> None:
        token = tmp_path / "claude-oauth-token"
        token.write_text("sk-ant-oat01-secret\n")
        token.chmod(0o600)
        machine = RecordingMultipass(token)

        await machine.prepare("ref-a0f30208", council=False)
        prepared = len(machine.ran)
        await machine.start_call(AgentCall("s1", "54280", 1, tmp_path / "p.md", "", "claude", "claude-opus-5-5",
                                           "xhigh", 21_600, "/home/dev/keycloak"))

        carried = [i for i, (_, stdin) in enumerate(machine.ran) if b"sk-ant-oat01-secret" in stdin]
        restored = next(i for i, (argv, _) in enumerate(machine.ran) if argv[:2] == ["multipass", "restore"])
        started = next(i for i, (argv, _) in enumerate(machine.ran) if "kc-bench-54280-1" in argv)
        assert any(restored < i < prepared for i in carried), "there once the VM is up: `check.sh --claude` uses it"
        assert any(prepared <= i < started for i in carried), "written again before each call"
        assert all(machine.ran[i][1] == b"CLAUDE_CODE_OAUTH_TOKEN=sk-ant-oat01-secret\n" for i in carried)
        assert not any("secret" in " ".join(argv) for argv, _ in machine.ran), "never on a command line"

    async def test_a_series_that_logs_in_writes_no_token(self, tmp_path: Path) -> None:
        machine = RecordingMultipass(None)

        await machine.prepare("ref-a0f30208", council=False)

        assert not any(vm.TOKEN_ENV in stdin.decode() + " ".join(argv) for argv, stdin in machine.ran)


@pytest.mark.asyncio
class TestAMaterialLandsBesideTheTree:
    async def test_a_material_is_installed_by_root_readable_by_the_agent_at_its_path(self, tmp_path: Path) -> None:
        source = tmp_path / "openid-federation-1_0.txt"
        source.write_text(FEATURE_SPEC)
        machine = RecordingMultipass(None)

        await machine.put_material(source, SPEC_IN_VM)

        (transfer, _), (install, script) = machine.ran
        assert transfer[:3] == ["multipass", "transfer", str(source)]
        staged = transfer[3].split(":", 1)[1]
        assert install[:5] == ["multipass", "exec", "kc-bench-ref", "--", "sudo"] and "-u" not in install
        assert b'install -D -m "$3" "$1" "$2"' in script
        assert install[-3:] == [staged, SPEC_IN_VM, "644"], "world-readable, so the agent's user reads it"


@pytest.mark.asyncio
class TestTheClientWaitsForTheAgentsBackgroundTasks:
    async def test_the_call_s_service_runs_the_client_with_the_wait_that_has_no_ceiling(self, tmp_path: Path) -> None:
        """The client's own words say which variable lifts its ceiling; the call is still bounded by its service."""
        said = (STOPPED_BY_CLIENT / "call-1.err").read_text()
        assert "CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS=0 to wait indefinitely" in said
        machine = RecordingMultipass(None)
        call = AgentCall("s1", "54280", 1, tmp_path / "p.md", "", "claude", "claude-opus-5-5", "xhigh", 21_600,
                         "/home/dev/keycloak")

        await machine.start_call(call)

        start = next(argv for argv, _ in machine.ran if "kc-bench-54280-1" in argv)
        command = start[start.index("/home/dev/keycloak") + 1:]
        assert command == ["env", "CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS=0", *vm.claude_argv(call)]
        assert "21600" in start, "RuntimeMaxSec still bounds the wait"


class TestTheVmSide:
    """What `MultipassMachine` sends is held here; what the VM does with it is checked live."""

    def _call(self, resume: str = "") -> AgentCall:
        return AgentCall("s1", "54280", 2, Path("/x/prompt-2.md"), resume, "claude", "claude-opus-5-5", "xhigh",
                         21_600, "/home/dev/keycloak")

    def test_both_variants_run_the_client_one_way_and_a_resumed_call_names_its_session(self) -> None:
        argv = vm.claude_argv(self._call())
        assert argv[:2] == ["claude", "-p"] and "--resume" not in argv
        def value(flag: str) -> str:
            return argv[argv.index(flag) + 1]

        assert value("--model") == "claude-opus-5-5" and value("--effort") == "xhigh"
        assert value("--output-format") == "stream-json" and value("--permission-mode") == "bypassPermissions"
        assert "--verbose" in argv, "stream-json needs it"
        assert vm.claude_argv(self._call("recorded-session"))[-2:] == ["--resume", "recorded-session"]

    @pytest.mark.parametrize(("answer", "end"), [
        ("active", None), ("activating\n", None),
        ("inactive", CallEnd("success", 0)),
        ("failed timeout 143", CallEnd("timeout", 143)),
        ("failed exit-code 1", CallEnd("exit-code", 1)),
        ("failed signal ", CallEnd("signal", -1)),
    ])
    def test_the_service_s_state_reads_as_running_ended_or_failed_with_its_cause(
        self, answer: str, end: CallEnd | None,
    ) -> None:
        assert vm.call_end_of(answer) == end

    def test_the_client_s_project_directory_is_named_as_claude_code_names_it(self) -> None:
        assert vm.transcripts_dir("/home/dev/keycloak") == "-home-dev-keycloak"


class TestTheBenchKeepsNoWorkInTheHomeDirectory:
    """The owner, 2026-11-03: nothing of the bench is left directly in the home directory; ~/projects is its place."""

    def test_every_default_path_of_the_series_command_lies_under_projects(self) -> None:
        defaults = {name: value for name, value in vars(series_cli).items() if isinstance(value, Path)}
        assert defaults, "the series command names its default paths as module constants"
        for name, value in defaults.items():
            assert value.is_relative_to(Path.home() / "projects"), f"{name} = {value} is not under ~/projects"
