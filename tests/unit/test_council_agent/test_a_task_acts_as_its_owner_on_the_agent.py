"""On the agent, a task acts as its OWNER, never as the machine it runs on (RN-3.1, RN-D20).

A task's claude reaches Council three ways, and before RN-3.1 every one of them carried the
machine's identity:

* its MCP config — a copy of the agent's own, whose ``Authorization`` is the machine's token;
* its hooks — which read ``AI_COUNCIL_API_TOKEN`` and otherwise fall back to the machine key in
  the hooks' ``config.json``;
* its commits — signed by the installer's ``AI Council Agent (<host>)``.

Now the agent asks Council, when it starts a task's claude, for that task's identity
(``request_task_identity``) and hands it to everything that acts for the task: the worker, the
mentor beside it, the commit bar and the push. If Council does not answer, the turn is refused
in words — the machine's identity is never the fallback.

Council here is the real agent-gateway handler behind the real agent-side dispatcher
(``tests/unit/task_identity_council.py``); the token is checked with the real validator.
"""

from __future__ import annotations

import ast
import asyncio
import json
import stat
import subprocess
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import pytest
from ai_council_proto.ai_council.agent.v1 import (
    AgentMessage,
    AgentRpcResponse,
    CommitRequest,
    CouncilMessage,
    RequestPushCredentialResponse,
    RpcRequest,
    RunPromptRequest,
    RunPromptResponse,
)
from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_shared.auth import validate_jwt
from claude_bridge.claude_code_runner import ClaudeCodeRunner
from claude_bridge.config import BridgeSettings
from council_agent import work_dir_layout as layout
from council_agent.agent_rpc_dispatcher import AgentRpcDispatcher
from council_agent.client import _current_oneof
from council_agent.dispatcher import RpcDispatcher
from council_agent.fetch_push_credential import fetch_push_credential
from council_agent.mentor_supervisor import build_mentor_session_ask
from council_agent.runner_factory import build_runner_for_workspace
from council_agent.task_identity import TaskIdentityUnavailableError, TaskProcess, fetch_task_identity
from council_agent.turn.context import RunPromptOutcome

from tests.unit.task_identity_council import (
    MACHINE_TOKEN,
    OWNER,
    OWNER_EMAIL,
    OWNER_NAME,
    SECRET,
    Council,
)

_IDENTITY_ENV = (
    "AI_COUNCIL_API_TOKEN", "GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL",
)


def _agent_mcp(tmp_path: Path) -> Path:
    """The agent's own MCP config, as ``reconcile_mcp_config`` leaves it: the machine's token."""
    path = tmp_path / "agent" / "mcp.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"mcpServers": {
        "ai-council": {"type": "http", "url": "http://localhost:8090/mcp",
                       "headers": {"Authorization": f"Bearer {MACHINE_TOKEN}"}},
        "playwright": {"command": "playwright-mcp"},
    }}))
    return path


def _dispatcher(tmp_path: Path, council: Council | None, *, mode: str = "host") -> RpcDispatcher:
    return RpcDispatcher(
        work_dir=tmp_path / "dev",
        mcp_config_path=str(_agent_mcp(tmp_path)),
        agent_rpc_dispatcher_provider=(lambda: council.dispatcher) if council else None,
        workspace_container_mode=mode,
        mentor_live=True,
    )


def _authorization(path: str | Path) -> str | None:
    entry = json.loads(Path(path).read_text())["mcpServers"]["ai-council"]
    return entry.get("headers", {}).get("Authorization")


def _owner_of(authorization: str | None) -> str:
    assert authorization is not None and authorization.startswith("Bearer ")
    auth = validate_jwt(authorization.removeprefix("Bearer "), SECRET)
    assert auth.task_id == "t1", "the gateway ends this token when its task closes"
    return auth.user_id


def _error(message: AgentMessage) -> str:
    """The error of the terminal frame a dispatched operation ends with."""
    assert message.rpc_response is not None
    return message.rpc_response.error


class _Sender:
    def __init__(self) -> None:
        self.sent: list[AgentMessage] = []

    async def __call__(self, msg: AgentMessage) -> None:
        self.sent.append(msg)


class _Turn:
    """``run_prompt_handler`` standing in: records what the turn was handed."""

    def __init__(self) -> None:
        self.request: RunPromptRequest | None = None
        self.runner_provider: Callable[..., Any] | None = None

    async def __call__(self, request: RunPromptRequest, **kwargs: object) -> RunPromptOutcome:
        self.request = request
        self.runner_provider = kwargs["runner_provider"]  # type: ignore[assignment]
        return RunPromptOutcome(RunPromptResponse(session_id="s"))


async def _run_turn(disp: RpcDispatcher, monkeypatch: pytest.MonkeyPatch) -> tuple[_Turn, AgentMessage]:
    turn, sent = await _run_turn_sent(disp, monkeypatch)
    return turn, sent[-1]


async def _run_turn_sent(disp: RpcDispatcher, monkeypatch: pytest.MonkeyPatch) -> tuple[_Turn, list[AgentMessage]]:
    turn = _Turn()
    monkeypatch.setattr("council_agent.dispatcher.run_prompt_handler", turn)
    sender = _Sender()
    await disp.handle(
        CouncilMessage(rpc_request=RpcRequest(
            request_id="p1",
            run_prompt=RunPromptRequest(task_id="t1", message="hi", provider="claude-code",
                                        mcp_config_path="/orchestrator/default/mcp.json"),
        )),
        sender,
    )
    return turn, sender.sent


# --- asking Council ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_council_answers_for_the_task_s_owner() -> None:
    council = Council()

    identity = await fetch_task_identity(council.dispatcher, "t1")

    asked = council.asked[0].request_task_identity
    assert asked is not None
    assert asked.task_id == "t1"
    auth = validate_jwt(identity.token, SECRET)
    assert (auth.user_id, auth.task_id) == (OWNER, "t1")
    assert identity.environment() == {
        "AI_COUNCIL_API_TOKEN": identity.token,
        "GIT_AUTHOR_NAME": OWNER_NAME, "GIT_AUTHOR_EMAIL": OWNER_EMAIL,
        "GIT_COMMITTER_NAME": OWNER_NAME, "GIT_COMMITTER_EMAIL": OWNER_EMAIL,
    }


@pytest.mark.asyncio
async def test_a_refusal_carries_council_s_own_words() -> None:
    with pytest.raises(TaskIdentityUnavailableError, match="vm-other") as refused:
        await fetch_task_identity(Council(task_vm="vm-other").dispatcher, "t1")

    assert "machine" in str(refused.value), "the sentence says why the task is not run as the machine"


@pytest.mark.asyncio
async def test_no_connection_and_no_answer_are_said_apart() -> None:
    with pytest.raises(TaskIdentityUnavailableError, match="no connection"):
        await fetch_task_identity(None, "t1")
    with pytest.raises(TaskIdentityUnavailableError, match="did not answer"):
        await fetch_task_identity(Council(silent=True).dispatcher, "t1")


# --- the turn -----------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_turn_on_the_host_reads_a_config_that_speaks_for_the_owner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    disp = _dispatcher(tmp_path, Council())

    turn, terminal = await _run_turn(disp, monkeypatch)

    assert _error(terminal) == ""
    assert turn.request is not None
    own = Path(turn.request.mcp_config_path)
    assert own != tmp_path / "agent" / "mcp.json", "the agent's own config speaks for the machine"
    assert _owner_of(_authorization(own)) == OWNER
    assert not own.is_relative_to(tmp_path / "dev"), "every name in the work dir is read as a stand or a home"
    assert stat.S_IMODE(own.stat().st_mode) == 0o600, "it holds the owner's token"
    headers = json.loads(own.read_text())["mcpServers"]["ai-council"]["headers"]
    assert headers["X-AI-Council-Session-ID"] == "t1", "the host worker names its task too (ADR-098)"
    assert "localhost" in json.loads(own.read_text())["mcpServers"]["ai-council"]["url"], (
        "a host process dials the host's own address — no container egress rewrite"
    )


@pytest.mark.asyncio
async def test_council_reached_through_the_late_bound_provider_vouches_for_the_turn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``main`` builds the dispatcher before the stream exists and hands the provider over later."""
    disp = _dispatcher(tmp_path, None)
    council = Council()
    disp.set_agent_rpc_dispatcher_provider(lambda: council.dispatcher)

    turn, terminal = await _run_turn(disp, monkeypatch)

    assert _error(terminal) == ""
    assert turn.request is not None
    assert _owner_of(_authorization(turn.request.mcp_config_path)) == OWNER


@pytest.mark.asyncio
async def test_a_turn_council_will_not_vouch_for_does_not_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    disp = _dispatcher(tmp_path, Council(task_vm="vm-other"))

    turn, sent = await _run_turn_sent(disp, monkeypatch)

    assert turn.request is None, "the worker never started"
    assert "vm-other" in _error(sent[-1])
    assert "machine" in _error(sent[-1])
    bubbles = [m.prompt_event.error.message for m in sent if _current_oneof(m, "payload") == "prompt_event"
               and m.prompt_event is not None and _current_oneof(m.prompt_event, "payload") == "error"
               and m.prompt_event.error is not None]
    assert bubbles == [_error(sent[-1])], (
        "the person reads it in the chat: agent-gateway records a turn's ErrorEvent as its terminal row, while the "
        "workflow only logs an error that arrives in the reply alone"
    )


@pytest.mark.asyncio
async def test_without_council_a_turn_is_refused_not_run_as_the_machine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    turn, terminal = await _run_turn(_dispatcher(tmp_path, None), monkeypatch)

    assert turn.request is None
    assert "no connection" in _error(terminal)


@pytest.mark.asyncio
async def test_the_task_s_claude_is_started_as_the_owner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    disp = _dispatcher(tmp_path, Council())
    turn, _ = await _run_turn(disp, monkeypatch)
    assert turn.runner_provider is not None

    runner = turn.runner_provider(task_id="t1", provider="claude-code", model="", settings=BridgeSettings())

    env = runner._spawn_environment()  # noqa: SLF001 — what the spawned process receives
    assert validate_jwt(env["AI_COUNCIL_API_TOKEN"], SECRET).user_id == OWNER, "the hooks speak as the owner"
    assert (env["GIT_AUTHOR_NAME"], env["GIT_COMMITTER_EMAIL"]) == (OWNER_NAME, OWNER_EMAIL)


def test_a_claude_nobody_vouched_for_is_not_started(tmp_path: Path) -> None:
    disp = _dispatcher(tmp_path, Council())
    runner = disp.get_or_create_task_runner(task_id="t1", provider="claude-code", model="", settings=BridgeSettings())
    assert isinstance(runner, ClaudeCodeRunner)

    with pytest.raises(TaskIdentityUnavailableError, match="t1"):
        runner._spawn_environment()  # noqa: SLF001


@pytest.mark.asyncio
async def test_in_a_task_container_the_identity_rides_in_by_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    disp = _dispatcher(tmp_path, Council(), mode="sysbox")
    rendered: list[str] = []

    async def _container(task_id: str) -> None:
        rendered.append(disp._render_container_mcp(task_id, worktree=str(layout.stand_path(tmp_path / "dev", task_id))))  # noqa: SLF001

    monkeypatch.setattr(disp, "ensure_container_for_turn", _container)
    turn, terminal = await _run_turn(disp, monkeypatch)

    assert _error(terminal) == ""
    assert turn.request is not None and turn.request.mcp_config_path == str(tmp_path / "agent" / "mcp.json"), (
        "the worker reads the agent's path, over which its container mounts the task's own copy"
    )
    assert _owner_of(_authorization(rendered[0])) == OWNER, "the container is ensured after the identity is known"
    runner = turn.runner_provider(task_id="t1", provider="claude-code", model="", settings=BridgeSettings())  # type: ignore[misc]
    argv, _ = runner._wrap_exec(["claude"], cwd="/w")  # noqa: SLF001
    passed = [argv[i + 1] for i, flag in enumerate(argv) if flag == "-e"]
    assert set(_IDENTITY_ENV) <= set(passed), "docker exec hands the container only what it names"
    assert "IS_SANDBOX=1" in passed, "control: the sandbox marker is still passed"
    token = runner._spawn_environment()["AI_COUNCIL_API_TOKEN"]  # noqa: SLF001
    assert all(token not in part for part in argv), "a value rides in docker's environment, never on its argv"


def test_a_container_config_rendered_before_the_identity_carries_no_credential(tmp_path: Path) -> None:
    disp = _dispatcher(tmp_path, Council(), mode="sysbox")

    rendered = disp._render_container_mcp("t1", worktree=str(layout.stand_path(tmp_path / "dev", "t1")))  # noqa: SLF001

    assert _authorization(rendered) is None, "a stand set up at clone time must not carry the machine's token"


# --- the mentor -------------------------------------------------------------------------------


class _Runner:
    def __init__(self, seen: dict[str, Any]) -> None:
        self._seen = seen

    async def run_turn(self, **kwargs: object):  # noqa: ANN201
        self._seen["mcp_config_path"] = kwargs["mcp_config_path"]
        yield {"type": "session_started", "session_id": "m1"}
        yield {"type": "text_delta", "text": "ON-TRACK"}


@pytest.mark.parametrize("mode", ["host", "sysbox"])
@pytest.mark.asyncio
async def test_the_mentor_acts_as_the_owner_too(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str) -> None:
    disp = _dispatcher(tmp_path, Council(), mode=mode)
    monkeypatch.setattr(disp, "ensure_container_for_turn", _no_container)
    await _run_turn(disp, monkeypatch)
    holder = disp._mentor_holder_for("t1")  # noqa: SLF001
    assert holder is not None and holder.acting_as is not None
    seen: dict[str, Any] = {}

    def _builder(**kwargs: Any) -> tuple[_Runner, None]:  # noqa: ANN401
        seen["environment"] = kwargs["process"].environment
        return _Runner(seen), None

    ask = build_mentor_session_ask(
        provider="claude-code", model="", settings=object(), acting_as=holder.acting_as,
        project_path="/p", runner_builder=_builder,
    )
    await ask("", "watch")

    assert _owner_of(_authorization(seen["mcp_config_path"])) == OWNER, "the mentor's MCP speaks for the owner"
    assert validate_jwt(seen["environment"]()["AI_COUNCIL_API_TOKEN"], SECRET).user_id == OWNER


async def _no_container(task_id: str) -> None:  # noqa: ARG001
    return None


class _Spawned(Exception):  # noqa: N818 — a control-flow sentinel, not an error
    pass


@pytest.mark.asyncio
async def test_the_mentor_s_own_claude_is_spawned_as_the_owner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The mentor's runner is built the way ``build_mentor_session_ask`` builds it (read-only,
    ``dev_mode=False``) and the environment it was given reaches the process it spawns — before
    RN-3.1 the factory had no way to hand one over, so the mentor's hooks spoke as the machine."""
    runner, _ = build_runner_for_workspace(
        provider="claude-code", model="", settings=BridgeSettings(claude_token_autorefresh_enabled=False),
        dev_mode=False, process=TaskProcess(environment=lambda: {"AI_COUNCIL_API_TOKEN": "owner-token"}),
    )
    seen: dict[str, Any] = {}

    async def _capture(*argv: Any, **kwargs: Any) -> Any:  # noqa: ANN401
        seen["env"] = kwargs.get("env")
        raise _Spawned

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _capture)
    with pytest.raises(_Spawned):
        async for _ in runner.run_turn(
            message="watch", project_path=str(tmp_path), session_id=None, mcp_config_path="",
        ):
            pass

    assert seen["env"]["AI_COUNCIL_API_TOKEN"] == "owner-token"


def test_every_mentor_holder_the_agent_makes_knows_whom_it_acts_as() -> None:
    """A holder made without ``acting_as`` lets the mentor fall back to the turn's path — in a task
    container, the agent's own config. The constructions are read off the agent's source."""
    src = Path(__file__).parents[3] / "services" / "council-agent" / "src" / "council_agent"
    bare = [
        f"{path.name}:{node.lineno}"
        for path in sorted(src.rglob("*.py"))
        for node in ast.walk(ast.parse(path.read_text()))
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "MentorSupervisorHolder"
        and not node.args and not node.keywords
    ]
    made = sum(
        1 for path in sorted(src.rglob("*.py")) for node in ast.walk(ast.parse(path.read_text()))
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "MentorSupervisorHolder"
    )

    assert made >= 2, "control: the dispatcher makes holders in two places"
    assert bare == [], f"mentor holders that do not know whom they act as: {bare}"


# --- commit and push --------------------------------------------------------------------------


def _git(*args: str, cwd: Path) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def _stand(tmp_path: Path) -> Path:
    stand = layout.stand_path(tmp_path / "dev", "t1")
    stand.mkdir(parents=True)
    _git("init", "-q", cwd=stand)
    _git("config", "user.name", "AI Council Agent (vm-a)", cwd=stand)
    _git("config", "user.email", "council-agent@vm-a.local", cwd=stand)
    (stand / "a.txt").write_text("one\n")
    _git("add", "-A", cwd=stand)
    _git("commit", "-qm", "base", cwd=stand)
    (stand / "a.txt").write_text("two\n")
    return stand


async def _commit(disp: RpcDispatcher) -> AgentMessage:
    sender = _Sender()
    await disp.handle(
        CouncilMessage(rpc_request=RpcRequest(request_id="c1", commit=CommitRequest(task_id="t1", message="change"))),
        sender,
    )
    return sender.sent[-1]


@pytest.mark.asyncio
async def test_the_commit_bar_signs_as_the_task_s_owner(tmp_path: Path) -> None:
    stand = _stand(tmp_path)

    terminal = await _commit(_dispatcher(tmp_path, Council()))

    assert _error(terminal) == ""
    signed = _git("log", "-1", "--format=%an|%ae|%cn|%ce", cwd=stand)
    assert signed == f"{OWNER_NAME}|{OWNER_EMAIL}|{OWNER_NAME}|{OWNER_EMAIL}", "author and committer are the owner"


@pytest.mark.asyncio
async def test_a_commit_council_will_not_vouch_for_is_not_made_as_the_machine(tmp_path: Path) -> None:
    stand = _stand(tmp_path)

    terminal = await _commit(_dispatcher(tmp_path, Council(silent=True)))

    assert "did not answer" in _error(terminal)
    assert _git("log", "-1", "--format=%s", cwd=stand) == "base", "nothing was committed"


@pytest.mark.asyncio
async def test_a_push_names_its_task_so_council_pushes_as_the_owner() -> None:
    frames: list[AgentMessage] = []

    async def _send(message: AgentMessage) -> None:
        frames.append(message)
        assert message.agent_rpc_request is not None
        disp.handle_response(AgentRpcResponse(
            request_id=message.agent_rpc_request.request_id,
            request_push_credential=RequestPushCredentialResponse(
                username="oauth2", token="t", expires_at=Timestamp(seconds=1),
            ),
        ))

    disp = AgentRpcDispatcher(send=_send)
    await fetch_push_credential(dispatcher=disp, provider="github", provider_repo_id="o/r", task_id="t1")

    pushed = frames[0].agent_rpc_request
    assert pushed is not None and pushed.request_push_credential is not None
    assert pushed.request_push_credential.task_id == "t1"


# --- teardown and the gate --------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_deleted_task_leaves_no_identity_behind(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    disp = _dispatcher(tmp_path, Council())
    turn, _ = await _run_turn(disp, monkeypatch)
    assert turn.request is not None
    own = Path(turn.request.mcp_config_path)
    holder = disp._mentor_holder_for("t1")  # noqa: SLF001
    assert holder is not None and holder.acting_as is not None
    environment = holder.acting_as.environment
    assert environment is not None

    await disp._teardown_task_session("t1")  # noqa: SLF001

    assert not own.exists()
    with pytest.raises(TaskIdentityUnavailableError):
        environment()


@pytest.mark.parametrize("mode", ["host", "sysbox"])
@pytest.mark.asyncio
async def test_the_machine_s_token_reaches_nothing_a_task_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str,
) -> None:
    """Every file the agent writes for a task, and the environment its claude gets, is searched
    for the machine's credential — the population is what the agent wrote, not a list of paths."""
    disp = _dispatcher(tmp_path, Council(), mode=mode)

    async def _container(task_id: str) -> None:
        disp._render_container_mcp(task_id, worktree=str(layout.stand_path(tmp_path / "dev", task_id)))  # noqa: SLF001

    monkeypatch.setattr(disp, "ensure_container_for_turn", _container)
    turn, _ = await _run_turn(disp, monkeypatch)
    assert turn.runner_provider is not None
    runner = turn.runner_provider(task_id="t1", provider="claude-code", model="", settings=BridgeSettings())
    env = runner._spawn_environment()  # noqa: SLF001

    written = [p for p in tmp_path.rglob("*") if p.is_file() and p != tmp_path / "agent" / "mcp.json"]
    assert written, "control: the agent wrote the task's configs"
    carrying = [str(p.relative_to(tmp_path)) for p in written if MACHINE_TOKEN in p.read_text(errors="replace")]
    assert carrying == [], f"files a task reads that carry the machine's token: {carrying}"
    assert not [k for k, v in env.items() if MACHINE_TOKEN in v], "the machine's token in a task's environment"
    assert _identity_values(env) == {OWNER_NAME, OWNER_EMAIL, env["AI_COUNCIL_API_TOKEN"]}


def _identity_values(env: Mapping[str, str]) -> set[str]:
    return {env[name] for name in _IDENTITY_ENV}
