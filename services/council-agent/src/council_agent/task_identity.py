"""Whom a workspace task acts as on this agent: its owner, never the machine (RN-3.1, RN-D20).

Several people's tasks may run on one agent, and everything a task does in Council must be its
owner's: its MCP calls, its hooks' readings and writes, its commits and pushes. The agent asks
Council once per task, when it starts the task's claude, for the task's identity
(``request_task_identity``): the owner's Council token, ended by Council when the task closes,
and the owner's name and address for git. Everything that acts for the task is handed that and
nothing of the machine's:

* the task's MCP config — this agent's own config re-rendered with the owner's token, one copy
  per task (:meth:`TaskIdentities.write_mcp_config`; the container copy is rendered by the
  dispatcher from the same token);
* the environment of the task's claude — ``AI_COUNCIL_API_TOKEN`` for its hooks and the git
  author and committer (:meth:`TaskIdentity.environment`);
* the commit bar's commit, and the push credential request (which names the task).

What it does not do:

* Fall back to the machine. A task whose identity Council did not give is refused in words
  (:class:`TaskIdentityUnavailableError`); the machine's token stays the agent's own channel.
* Verify the token. Council minted it and the api-gateway judges it; the agent only carries it.
* Hide one task's token from another on the local agent: there tasks are processes of one system
  user (RN-D15), and anything one task can read, its neighbour can.
* Renew the token inside a running claude. Council ends it when the task closes; its 30-day
  expiry is a backstop. A renewed identity reaches the next claude this agent starts.
"""

from __future__ import annotations

import contextlib
import os
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import structlog
from ai_council_proto.ai_council.agent.v1 import (
    AgentMessage,
    ErrorEvent,
    PromptEvent,
    RequestTaskIdentityRequest,
    RpcResponse,
)

from council_agent import work_dir_layout as layout
from council_agent.agent_rpc_dispatcher import AgentRpcDispatcher, AgentRpcError, AgentRpcTimeoutError
from council_agent.client import _current_oneof
from council_agent.mcp_config import task_mcp_config

if TYPE_CHECKING:
    from ai_council_proto.ai_council.agent.v1 import RunPromptRequest
    from claude_bridge.claude_code_runner import ExecTarget

logger = structlog.get_logger(__name__)

#: The variable the convention hooks read their Council key from before their ``config.json``
#: (the chat bridge sets the same one for a dialog's user).
HOOK_TOKEN_ENV = "AI_COUNCIL_API_TOKEN"

#: Beside this agent's own MCP config, outside the work dir — where every name is read as a
#: task's stand or home (ADR-092) — and outside every task container's mounts.
TASK_MCP_DIRNAME = "task-mcp"

_ASK_TIMEOUT_SECONDS = 30.0
#: Ask again when the identity Council gave is this close to its backstop expiry.
_RENEW_WITHIN_SECONDS = 24 * 3600
_TASK_MCP_MODE = 0o600

Environment = Callable[[], Mapping[str, str]]


class TaskIdentityUnavailableError(RuntimeError):
    """The task has no owner identity on this agent; the sentence says why, for a person."""


@dataclass(frozen=True)
class TaskIdentity:
    """A task's owner as Council vouched for it."""

    token: str
    git_name: str
    git_email: str
    expires_at: float

    def environment(self) -> dict[str, str]:
        """What a process acting for the task is started with."""
        return {
            HOOK_TOKEN_ENV: self.token,
            "GIT_AUTHOR_NAME": self.git_name,
            "GIT_AUTHOR_EMAIL": self.git_email,
            "GIT_COMMITTER_NAME": self.git_name,
            "GIT_COMMITTER_EMAIL": self.git_email,
        }


@dataclass(frozen=True)
class TaskProcess:
    """How a task's claude is started: where it runs (a Model B container, or the host when
    ``exec_target`` is None) and the environment that makes it act as the task's owner."""

    exec_target: ExecTarget | None = None
    environment: Environment | None = None


@dataclass(frozen=True)
class ActingAs:
    """What a claude started beside the task's worker (the mentor) is given to act as the owner."""

    mcp_config_path: str
    environment: Environment | None = None


#: The chat's error-bubble code for a turn the agent refused because nobody vouched for its owner.
TURN_REFUSED_CODE = "task_identity_unavailable"


async def refuse_turn(send: Callable[[AgentMessage], Awaitable[None]], request_id: str, sentence: str) -> RpcResponse:
    """End a turn that did not start, in words the person reads.

    Both channels, as ``run_prompt`` does for its own failures: the streamed ``ErrorEvent`` is what
    agent-gateway records as the turn's terminal row in the chat history — an error carried by the
    reply alone is only logged by the workflow — and the reply's ``error`` is what the dispatch sees.
    """
    await send(AgentMessage(prompt_event=PromptEvent(
        request_id=request_id, at_unix_nanos=time.time_ns(),
        error=ErrorEvent(message=sentence, code=TURN_REFUSED_CODE),
    )))
    return RpcResponse(request_id=request_id, error=sentence)


def _refused(task_id: str, cause: str) -> TaskIdentityUnavailableError:
    return TaskIdentityUnavailableError(
        f"Council did not give task {task_id} its owner's identity ({cause}). "
        "A task never acts as the machine it runs on, so nothing was done for it; try again once Council answers.",
    )


async def fetch_task_identity(dispatcher: AgentRpcDispatcher | None, task_id: str) -> TaskIdentity:
    """Ask Council whom ``task_id`` acts as; raise :class:`TaskIdentityUnavailableError` if it will not say."""
    if dispatcher is None:
        raise _refused(task_id, "this agent has no connection to Council right now")
    try:
        response = await dispatcher.call(
            request_task_identity=RequestTaskIdentityRequest(task_id=task_id), timeout=_ASK_TIMEOUT_SECONDS,
        )
    except AgentRpcError as exc:
        raise _refused(task_id, f"Council said: {exc}") from exc
    except AgentRpcTimeoutError as exc:
        raise _refused(task_id, f"Council did not answer within {_ASK_TIMEOUT_SECONDS:.0f} s") from exc
    answer = response.request_task_identity if _current_oneof(response, "payload") == "request_task_identity" else None
    if answer is None or not answer.token:
        raise _refused(task_id, "Council answered without a token")
    return TaskIdentity(
        token=answer.token, git_name=answer.git_author_name, git_email=answer.git_author_email,
        expires_at=float(answer.expires_at.seconds),
    )


class TaskIdentities:
    """Each task's owner identity on this agent: asked of Council once per task, kept while it lives.

    ``council`` provides the dispatcher of the CURRENT stream to Council: it is read at every ask,
    because that stream is replaced on every reconnect, and it may be set after construction.
    ``agent_mcp_config`` is this agent's own MCP config, the source every task's copy is rendered from.
    """

    def __init__(
        self, council: Callable[[], AgentRpcDispatcher | None] | None, agent_mcp_config: str, work_dir: Path,
    ) -> None:
        self.council = council
        self.agent_mcp_config = agent_mcp_config
        self._source = Path(agent_mcp_config) if agent_mcp_config else None
        self._work_dir = work_dir
        self._known: dict[str, TaskIdentity] = {}

    async def acquire(self, task_id: str) -> TaskIdentity:
        known = self._known.get(task_id)
        if known is not None and known.expires_at - time.time() > _RENEW_WITHIN_SECONDS:
            return known
        identity = await fetch_task_identity(self.council() if self.council is not None else None, task_id)
        self._known[task_id] = identity
        logger.info("task identity: Council vouched for the task's owner", task_id=task_id)
        return identity

    def token_of(self, task_id: str) -> str:
        """The owner's token, or "" while Council has not vouched for the task (never the machine's)."""
        known = self._known.get(task_id)
        return known.token if known is not None else ""

    def environment_of(self, task_id: str) -> Environment:
        """The task's environment, read when a process is started — raises if nobody vouched for it."""

        def environment() -> dict[str, str]:
            known = self._known.get(task_id)
            if known is None:
                msg = f"task {task_id} has no owner identity on this agent: its claude is not started as the machine"
                raise TaskIdentityUnavailableError(msg)
            return known.environment()

        return environment

    def mcp_config_path(self, task_id: str) -> Path | None:
        """Where the task's host-side MCP config lives, or None when this agent has no MCP config."""
        if self._source is None:
            return None
        return self._source.parent / TASK_MCP_DIRNAME / f"{task_id}.json"

    def acting_as(self, task_id: str) -> ActingAs:
        path = self.mcp_config_path(task_id)
        return ActingAs(mcp_config_path=str(path) if path else "", environment=self.environment_of(task_id))

    def write_mcp_config(self, task_id: str) -> str:
        """Render the task's host-side MCP config with its owner's token; return its path, or "".

        "" when this agent has no MCP config to render from. Written whole and renamed into place:
        no container mounts it, and a host process opens it fresh.
        """
        path = self.mcp_config_path(task_id)
        if path is None or self._source is None or not self._source.exists():
            return ""
        worktree = str(layout.stand_path(self._work_dir, task_id))
        text = task_mcp_config(self._source.read_text(encoding="utf-8"), task_id=task_id, worktree=worktree,
                               token=self.token_of(task_id))
        path.parent.mkdir(mode=0o700, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, _TASK_MCP_MODE)
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            out.write(text)
        os.chmod(tmp, _TASK_MCP_MODE)  # the open's mode applies only to a file it creates, and under the umask
        tmp.replace(path)
        return str(path)

    async def prepare_turn(self, request: RunPromptRequest, *, in_container: bool) -> str:
        """Make a turn act as its task's owner; return the sentence that refuses it, or "".

        The worker reads ``request.mcp_config_path``: on the host the task's own config; in a
        task container the agent's path, over which the container mounts the task's own copy.
        """
        try:
            await self.acquire(request.task_id)
            own = self.write_mcp_config(request.task_id)
        except TaskIdentityUnavailableError as exc:
            return str(exc)
        except (OSError, ValueError) as exc:
            logger.warning(
                "task identity: could not write the task's MCP config", task_id=request.task_id, exc_info=True,
            )
            return f"The agent could not write task {request.task_id}'s MCP config ({exc}); the task did not start."
        if in_container and self._source is not None and self._source.exists():
            request.mcp_config_path = str(self._source)
        elif own:
            request.mcp_config_path = own
        return ""

    def forget(self, task_id: str) -> None:
        """Drop what this agent held for a task that is gone."""
        self._known.pop(task_id, None)
        path = self.mcp_config_path(task_id)
        if path is not None:
            with contextlib.suppress(FileNotFoundError):
                path.unlink()


__all__ = [
    "HOOK_TOKEN_ENV",
    "TASK_MCP_DIRNAME",
    "TURN_REFUSED_CODE",
    "ActingAs",
    "TaskIdentities",
    "TaskIdentity",
    "TaskIdentityUnavailableError",
    "TaskProcess",
    "fetch_task_identity",
    "refuse_turn",
]
