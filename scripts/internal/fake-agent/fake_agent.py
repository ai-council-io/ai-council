"""A scripted workspace agent, so the e2e gate can drive a real workspace turn.

Why this exists
---------------

Everything else in the test suite proves a hop behaves as its author expected
against a double of the next hop. The workspace road had no test that crossed
those seams at all — no VM means no agent means no turn — and that is precisely
where its defects have lived. On 2026-08-20 a person answered a question card,
got a 200 and a green tick, and nothing happened: the agent had replied
"no active runner", and that sentence was thrown away one hop from them. Every
unit test was green, because every double said ``delivered=true``.

This agent is the missing half of the stack: it enrols like a real VM agent,
speaks the real ``ControlChannel`` protocol, and answers ops from a script.

What it scripts
---------------

* ``CloneRepo`` / ``FetchLocalBundle`` — succeeds without touching a disk, so a
  task reaches ``active`` in seconds instead of needing a real clone. With
  ``--stands-dir`` it instead builds a REAL git stand (see below);
* ``RunPrompt`` — emits ``session_started`` then ``question_raised`` and then
  **forgets the runner**, without terminalizing the turn and without dropping
  the connection. That is the incident's exact shape: the agent is reachable,
  the turn has no terminal row, and nothing is listening for the answer;
* ``AnswerQuestion`` / ``AnswerPermission`` — ``delivered=false`` once the
  runner has been forgotten, ``true`` while it is alive;
* ``Push`` — NOT scripted. With ``--stands-dir`` this runs the real
  ``council_agent.handlers.push`` against the real stand, through a real
  ``AgentRpcDispatcher``, so the JIT credential mint really rides the
  ControlChannel to Council and a real ``git push`` really runs. That is the
  entire point: the push road broke three times in August 2026 at seams no
  unit test crosses, and the last one (2026-08-21, an ambient ``insteadOf``
  rewriting HTTPS to SSH) is armed on purpose here via ``--arm-insteadof``;
* anything else — a polite ``RpcResponse.error``, printed to stderr so an op
  the gate did not anticipate shows up as a named gap rather than a hang.

Real stands (``--stands-dir``)
------------------------------

``CloneRepo`` builds ``<stands-dir>/task-<task_id>``: one commit on the task
branch, ``origin`` pointing at a bare upstream this process creates. The push
then has somewhere real to land, and the gate can read the upstream's ref to
prove it landed. ``--origin-ssh`` points ``origin`` at an ``ssh://`` URL and
stubs ``GIT_SSH_COMMAND`` to fail the way an unseeded ``known_hosts`` does —
the failure half of the same road. ``--stand-from <bare> --origin-url <url>``
builds the stand as a clone of a forge's repository instead, ``origin`` being
the forge's own URL, so the push travels through that forge (leg 17i).

Deliberately NOT built on ``council_agent.client``: that module carries the
whole VM runtime with it (workspace containers, git identity, toolkit updates),
and a fake that has to be configured like a real VM stops being a fake. The
protocol surface used here is small enough to be obvious, which is the point —
a harness nobody can read is a harness nobody trusts.

Usage (driven by ``scripts/internal/e2e-smoke.sh``):

    uv run python scripts/internal/fake-agent/fake_agent.py \\
        --address localhost:50100 --token "$VM_TOKEN" --vm-name smoke-vm
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from ai_council_proto.ai_council.agent.v1 import (
    AgentHeartbeat,
    AgentHello,
    AgentMessage,
    AnswerPermissionResponse,
    AnswerQuestionResponse,
    CancelTurnResponse,
    CloneRepoResponse,
    CouncilAgentServiceStub,
    CouncilMessage,
    ErrorEvent,
    FetchLocalBundleResponse,
    FilterLiveTasksRequest,
    GetDiffResponse,
    ModelTokens,
    PromptEvent,
    PushResponse,
    QuestionRaisedEvent,
    RpcRequest,
    RpcResponse,
    RunPromptResponse,
    SessionStartedEvent,
    TokenUsage,
    ToolResultEvent,
    ToolStartEvent,
    TurnCompleteEvent,
)
from council_agent.agent_rpc_dispatcher import AgentRpcDispatcher
from council_agent.handlers.get_diff import get_diff as real_get_diff
from council_agent.handlers.push import push as real_push
from grpclib.client import Channel

#: The question this agent always asks, and the id the gate answers.
QUESTION_ID = "smoke-q-1"
QUESTION_BODY = (
    '{"kind":"question","questions":[{"question":"Which field carries the '
    'audit?","header":"Field","multiSelect":false,'
    '"options":[{"label":"subscribed_users"},{"label":"a new one"}]}]}'
)

#: A fragment of the gate's FIRST user message. The brief is supposed to carry
#: the task's opening ask — that is the half a tail-only summary loses, and the
#: half that was missing on 2026-08-21 when an agent restarted on one word.
_FIRST_ASK_MARKER = "smoke turn"

_HEARTBEAT_SECONDS = 10.0


def _filler_rows() -> int:
    """How many tool PAIRS to emit before the question card.

    Default overshoots the chat's 500-row opening window on purpose: below it,
    every pagination assertion would pass against the truncating implementation
    this replaced. Lower it (``SMOKE_FILLER_ROWS``) only to make the gate
    faster, knowing what stops being covered.
    """
    try:
        return max(0, int(os.environ.get("SMOKE_FILLER_ROWS", "300")))
    except ValueError:
        return 300


def _double_terminal() -> bool:
    """Whether to end the turn twice (error superseded by a completion)."""
    return os.environ.get("SMOKE_DOUBLE_TERMINAL", "1") == "1"


def log(message: str) -> None:
    """stderr, unbuffered: the gate tails this while it waits."""
    print(f"[fake-agent] {message}", file=sys.stderr, flush=True)


@dataclass(frozen=True, slots=True)
class StandOrigin:
    """Where a real stand's ``origin`` points, and what the stand starts from.

    The default is the stand's own bare upstream over ``file://``. ``ssh`` points it at an ``ssh://``
    URL instead (the failure half of the push road). ``clone_from`` builds the stand as a clone of
    that bare repository — the task branch is one new commit on its default branch — with ``origin``
    set to ``url``: a forge serving that repository over HTTP (the scripted GitHub of leg 17i).
    """

    ssh: bool = False
    clone_from: Path | None = None
    url: str = ""


#: What the fake's turns report spending: one model, one output token.
_FAKE_SPEND = TokenUsage(reported=True, models=[ModelTokens(model="fake-model", output_tokens=1)])


class FakeAgent:
    """One scripted session. Holds the only state that matters: the runner."""

    def __init__(
        self,
        vm_name: str,
        *,
        stands_dir: Path | None = None,
        stand_repos: tuple[str, ...] = (),
        origin: StandOrigin = StandOrigin(),  # noqa: B008 — frozen, so one shared default is safe
        arm_insteadof: bool = False,
        ask_live_dir: Path | None = None,
    ) -> None:
        self.vm_name = vm_name
        #: Where the gate plants `.ask-live` to have the REAL `filter_live_tasks` op sent.
        self.ask_live_dir = ask_live_dir
        #: Non-empty builds a CONTAINER stand (ADR-046): ``task-<id>/<name>``
        #: per entry instead of one repo at the stand root. The commit-timeline
        #: leg needs it because a commit belongs to exactly ONE repository — on
        #: a single-repo stand the broken and the fixed handler answer alike,
        #: so the leg would be decorative.
        self.stand_repos = stand_repos
        #: When set, CloneRepo builds a REAL git stand here and Push runs the
        #: real handler against it. Unset keeps the old disk-free behaviour the
        #: workspace-answer leg relies on.
        self.stands_dir = stands_dir
        self.origin = origin
        self.arm_insteadof = arm_insteadof
        #: Bare upstreams keyed by task_id, so the gate can read the ref the
        #: push landed on.
        self.upstreams: dict[str, Path] = {}
        #: Reverse-direction RPC (agent → Council). The real push handler mints
        #: its credential through this, which is the whole reason it is a real
        #: dispatcher and not a stub: the mint has to actually ride the
        #: ControlChannel and be answered by a real forge-service.
        self._rpc = AgentRpcDispatcher(send=self._send_async)
        self._tasks: set[asyncio.Task[None]] = set()
        #: prompt_request_ids whose runner is still alive. A turn leaves this
        #: set the moment it raises its question — simulating a runner that
        #: died while parked, which is what the answer path has to survive.
        self._live_runners: set[str] = set()
        #: Bulk rows are manufactured once per process: the resuming turn does
        #: not need to re-inflate a transcript that is already long, and paying
        #: for it twice doubles the slowest part of the leg.
        self._filled = False
        self._outbound: asyncio.Queue[AgentMessage] = asyncio.Queue()
        self._stop = asyncio.Event()

    # -- outbound ---------------------------------------------------------

    async def _frames(self):  # noqa: ANN202 — grpclib wants a plain async iterator
        yield AgentMessage(
            hello=AgentHello(
                agent_version="fake-agent-e2e",
                vm_name=self.vm_name,
                os_arch="linux/amd64",
                reconnect_count=0,
            ),
        )
        while not self._stop.is_set():
            getter = asyncio.create_task(self._outbound.get())
            stopper = asyncio.create_task(self._stop.wait())
            done, pending = await asyncio.wait(
                {getter, stopper}, return_when=asyncio.FIRST_COMPLETED,
            )
            for task in pending:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
            if getter in done:
                yield getter.result()

    def _send(self, message: AgentMessage) -> None:
        self._outbound.put_nowait(message)

    async def _send_async(self, message: AgentMessage) -> None:
        """The shape ``AgentRpcDispatcher`` wants for its send callback."""
        self._outbound.put_nowait(message)

    async def _heartbeats(self) -> None:
        while not self._stop.is_set():
            await asyncio.sleep(_HEARTBEAT_SECONDS)
            self._send(AgentMessage(heartbeat=AgentHeartbeat()))

    # -- inbound ----------------------------------------------------------

    async def _serve_live_task_questions(self, ask_dir: Path) -> None:
        """Send the REAL ``filter_live_tasks`` op whenever the gate plants a question.

        The sweep that normally asks it lives in ``council_agent.dispatcher``, which carries the
        whole VM runtime (workspace containers, git identity, toolkit updates) — the reason this
        fake is not built on it. What the gate needs from that road is the WIRE half: the op, the
        ControlChannel, agent-gateway, state-service. That is what this sends, through the same
        ``AgentRpcDispatcher`` the real Push handler uses.

        A file trigger rather than a flag: the gate has to build its directories first and ask
        afterwards, and the real sweep is on a quarter-hourly timer.
        """
        trigger = ask_dir / ".ask-live"
        answer_path = ask_dir / ".ask-live.result"
        while not self._stop.is_set():
            if not trigger.exists():
                await asyncio.sleep(0.2)
                continue
            asked = [line.strip() for line in trigger.read_text().splitlines() if line.strip()]
            trigger.unlink(missing_ok=True)
            try:
                response = await self._rpc.call(
                    filter_live_tasks=FilterLiveTasksRequest(task_ids=asked),
                    timeout=20.0,
                )
            except Exception as exc:  # noqa: BLE001 — the verdict is what the gate reads
                answer: dict[str, object] = {"error": f"{type(exc).__name__}: {exc}"}
            else:
                payload = response.filter_live_tasks
                answer = {
                    "live": list(payload.live_task_ids) if payload is not None else [],
                    "finished": (
                        list(payload.finished_task_ids) if payload is not None else []
                    ),
                }
            answer_path.write_text(json.dumps(answer))
            log(f"filter_live_tasks asked={len(asked)} -> {answer}")

    async def run(self, address: str, token: str) -> int:
        host, _, port = address.partition(":")
        channel = Channel(host=host, port=int(port or 50100))
        stub = CouncilAgentServiceStub(channel)
        beats = asyncio.create_task(self._heartbeats())
        questions = (
            asyncio.create_task(self._serve_live_task_questions(self.ask_live_dir))
            if self.ask_live_dir is not None else None
        )
        try:
            stream = stub.control_channel(
                self._frames(),
                metadata={"authorization": f"Bearer {token}"},
                timeout=None,
            )
            async for message in stream:
                if not await self._handle(message):
                    return 1
        except Exception as exc:  # noqa: BLE001 — the gate reads stderr
            log(f"stream failed: {type(exc).__name__}: {exc}")
            return 1
        finally:
            self._stop.set()
            beats.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await beats
            if questions is not None:
                questions.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await questions
            channel.close()
        return 0

    async def _handle(self, message: CouncilMessage) -> bool:
        """Act on one Council frame. False ends the session."""
        branch = (getattr(message, "_group_current", {}) or {}).get("payload")
        if branch == "hello_ack":
            ack = message.hello_ack
            if ack is None or not ack.accepted:
                log(f"handshake rejected: {ack.reason if ack else 'no ack'}")
                return False
            log("connected")
            return True
        if branch == "agent_rpc_response":
            # Council's reply to something WE asked for (the JIT push
            # credential). It has to reach the dispatcher's waiting future.
            reply = message.agent_rpc_response
            if reply is not None:
                self._rpc.handle_response(reply)
            return True
        if branch != "rpc_request":
            return True
        request = message.rpc_request
        if request is None:
            return True
        op = (getattr(request, "_group_current", {}) or {}).get("payload") or ""
        if op == "push":
            # Off the inbound loop, deliberately. The real push handler awaits
            # a credential mint that travels back through THIS stream, so
            # answering inline would block the reader that has to deliver it —
            # a deadlock, then a timeout, then a gate failure describing the
            # wrong thing.
            task = asyncio.create_task(self._push(request))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
            return True
        if op == "get_diff":
            # The REAL handler against the REAL stand. A canned DiffResponse
            # here would make the commit-timeline leg assert on this file's
            # imagination instead of on the product.
            task = asyncio.create_task(self._get_diff(request))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
            return True
        self._send(AgentMessage(rpc_response=self._answer(request)))
        return True

    def _answer(self, request: RpcRequest) -> RpcResponse:
        op = (getattr(request, "_group_current", {}) or {}).get("payload") or ""
        log(f"op {op} (request_id={request.request_id})")

        if op == "clone_repo":
            if self.stands_dir is not None:
                clone = request.clone_repo
                stand, head = self._build_stand(
                    clone.task_id if clone else "",
                    clone.branch if clone else "main",
                )
                return RpcResponse(
                    request_id=request.request_id,
                    clone_repo=CloneRepoResponse(stand_path=str(stand), head_sha=head),
                )
            return RpcResponse(
                request_id=request.request_id,
                clone_repo=CloneRepoResponse(
                    stand_path="/home/fake/dev/task-smoke",
                    head_sha="0" * 40,
                ),
            )
        if op == "fetch_local_bundle":
            # The SAME stand as `clone_repo` above, because this is the road the
            # smoke's own project actually takes: its projects are `local://`, and
            # `task_lifecycle.py` dispatches CloneRepo only `if forge_specs`. Answering
            # here with a hard-coded path built nothing, so the commit-timeline leg
            # found no two-repo stand and took its declared skip on EVERY default run —
            # a skip that reads as a fact about the environment and is a fact about
            # this fixture, fired exactly where the defect it guards is expressible.
            if self.stands_dir is not None:
                bundle = request.fetch_local_bundle
                stand, head = self._build_stand(
                    bundle.task_id if bundle else "",
                    bundle.branch if bundle else "main",
                )
                return RpcResponse(
                    request_id=request.request_id,
                    fetch_local_bundle=FetchLocalBundleResponse(
                        stand_path=str(stand), head_sha=head,
                    ),
                )
            return RpcResponse(
                request_id=request.request_id,
                fetch_local_bundle=FetchLocalBundleResponse(
                    stand_path="/home/fake/dev/task-smoke",
                    head_sha="0" * 40,
                ),
            )
        if op == "run_prompt":
            return self._run_prompt(request)
        if op == "answer_question":
            answer = request.answer_question
            prid = answer.prompt_request_id if answer else ""
            delivered = prid in self._live_runners
            log(
                f"answer_question for {prid}: "
                + ("delivered" if delivered else "NO RUNNER — late reply ignored"),
            )
            return RpcResponse(
                request_id=request.request_id,
                answer_question=AnswerQuestionResponse(delivered=delivered),
            )
        if op == "answer_permission":
            perm = request.answer_permission
            prid = perm.prompt_request_id if perm else ""
            return RpcResponse(
                request_id=request.request_id,
                answer_permission=AnswerPermissionResponse(
                    delivered=prid in self._live_runners,
                ),
            )
        if op == "cancel_turn":
            cancel = request.cancel_turn
            prid = cancel.prompt_request_id if cancel else ""
            was_running = prid in self._live_runners
            self._live_runners.discard(prid)
            return RpcResponse(
                request_id=request.request_id,
                cancel_turn=CancelTurnResponse(was_running=was_running),
            )
        # Anything the gate did not anticipate. An error is a NAMED gap; a
        # silent drop would present as a hang minutes later with no cause.
        log(f"unscripted op {op!r} — replying with an error")
        return RpcResponse(
            request_id=request.request_id,
            error=f"fake-agent does not implement {op!r}",
        )

    # -- real git stand + real push --------------------------------------

    def _git(self, cwd: Path, *args: str) -> str:
        """Fixture git, with a hermetic identity so a bare CI box can commit."""
        result = subprocess.run(  # noqa: S603 — fixture setup, fixed argv
            ["git", *args], cwd=str(cwd), capture_output=True, text=True,
            check=False,
            env={
                **os.environ,
                "GIT_AUTHOR_NAME": "Smoke", "GIT_AUTHOR_EMAIL": "smoke@test",
                "GIT_COMMITTER_NAME": "Smoke", "GIT_COMMITTER_EMAIL": "smoke@test",
                # The stand's OWN setup must not see the armed rewrite — the
                # mine is for the push under test, not for the fixture.
                "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null",
            },
        )
        if result.returncode != 0:
            msg = f"git {args} failed: {result.stderr.strip()}"
            raise RuntimeError(msg)
        return result.stdout.strip()

    def _build_stand(self, task_id: str, branch: str) -> tuple[Path, str]:
        """A real working clone with a real ``origin`` — something to push."""
        assert self.stands_dir is not None
        if self.stand_repos:
            return self._build_container_stand(task_id, branch)
        if self.origin.clone_from is not None:
            return self._build_cloned_stand(task_id, branch, self.origin.clone_from)
        upstream =self.stands_dir / f"upstream-{task_id}.git"
        upstream.mkdir(parents=True, exist_ok=True)
        self._git(upstream, "init", "--bare", f"--initial-branch={branch}")
        self.upstreams[task_id] = upstream

        stand = self.stands_dir / f"task-{task_id}"
        stand.mkdir(parents=True, exist_ok=True)
        self._git(stand, "init", f"--initial-branch={branch}")
        (stand / "README.md").write_text("smoke\n")
        self._git(stand, "add", "README.md")
        self._git(stand, "commit", "-m", "smoke: initial")
        origin = (
            # The failure half: an ``ssh://`` origin, which is where an
            # ``insteadOf`` rewrite lands a push in production.
            "ssh://git@fake-forge.invalid/smoke/push-leg.git"
            if self.origin.ssh
            else f"file://{upstream.resolve()}"
        )
        self._git(stand, "remote", "add", "origin", origin)
        head = self._git(stand, "rev-parse", "HEAD")
        log(f"built stand {stand} (origin={origin}, head={head[:12]})")
        return stand, head

    def _build_cloned_stand(self, task_id: str, branch: str, source: Path) -> tuple[Path, str]:
        """A clone of a forge's repository with one commit of the task on its branch.

        ``source`` is the bare repository the forge serves; the push lands back in it, so the gate
        reads it as the upstream. ``origin`` is the forge's own URL, so the push travels through
        the forge and the credential the forge issued.
        """
        assert self.stands_dir is not None
        stand = self.stands_dir / f"task-{task_id}"
        self._git(self.stands_dir, "clone", "-q", str(source.resolve()), str(stand))
        self._git(stand, "checkout", "-q", "-b", branch)
        (stand / f"task-{task_id}.md").write_text(f"work of task {task_id}\n")
        self._git(stand, "add", "-A")
        self._git(stand, "commit", "-q", "-m", f"smoke: the work of task {task_id}")
        self._git(stand, "remote", "set-url", "origin", self.origin.url)
        self.upstreams[task_id] = source
        head = self._git(stand, "rev-parse", "HEAD")
        log(f"built stand {stand} from {source} (origin={self.origin.url}, head={head[:12]})")
        return stand, head

    def _build_container_stand(
        self, task_id: str, branch: str,
    ) -> tuple[Path, str]:
        """``task-<id>/<repo>`` per entry — what a multi-repo stand looks like.

        Each repo gets its own bare upstream and its own initial commit naming
        the repo, so a commit opened from the timeline can be told apart from
        every other repo's by its file path alone.
        """
        assert self.stands_dir is not None
        stand = self.stands_dir / f"task-{task_id}"
        stand.mkdir(parents=True, exist_ok=True)
        head = ""
        for name in self.stand_repos:
            upstream = self.stands_dir / f"upstream-{task_id}-{name}.git"
            upstream.mkdir(parents=True, exist_ok=True)
            self._git(upstream, "init", "--bare", f"--initial-branch={branch}")
            repo = stand / name
            repo.mkdir(parents=True, exist_ok=True)
            self._git(repo, "init", f"--initial-branch={branch}")
            (repo / f"{name}.md").write_text(f"{name}: smoke\n")
            self._git(repo, "add", "-A")
            self._git(repo, "commit", "-m", f"{name}: initial")
            self._git(repo, "remote", "add", "origin", f"file://{upstream.resolve()}")
            if not head:
                # ``compute_stand_identity`` reports the FIRST repo's HEAD, and
                # `task.base_commit` is set from it. Same rule here.
                head = self._git(repo, "rev-parse", "HEAD")
                self.upstreams[task_id] = upstream
        log(f"built container stand {stand} repos={list(self.stand_repos)} head={head[:12]}")
        return stand, head

    async def _get_diff(self, request: RpcRequest) -> None:
        """Run the REAL GetDiff handler and report whatever it says."""
        payload = request.get_diff
        if self.stands_dir is None or payload is None:
            self._send(AgentMessage(rpc_response=RpcResponse(
                request_id=request.request_id,
                error="fake-agent has no stands dir — start it with --stands-dir",
            )))
            return
        try:
            outcome = await real_get_diff(payload, work_dir=self.stands_dir)
        except Exception as exc:  # noqa: BLE001 — the gate reads this
            log(f"get_diff raised: {type(exc).__name__}: {exc}")
            self._send(AgentMessage(rpc_response=RpcResponse(
                request_id=request.request_id,
                error=f"get_diff raised {type(exc).__name__}: {exc}",
            )))
            return
        if outcome.error:
            log(f"get_diff failed: {outcome.error}")
        else:
            log(
                f"get_diff ok: commit_sha={payload.commit_sha[:12] or '-'} "
                f"files={len(outcome.response.files)}"
            )
        self._send(AgentMessage(rpc_response=RpcResponse(
            request_id=request.request_id,
            error=outcome.error,
            get_diff=outcome.response if not outcome.error else GetDiffResponse(),
        )))

    async def _push(self, request: RpcRequest) -> None:
        """Run the REAL push handler and report whatever it says."""
        payload = request.push
        if self.stands_dir is None or payload is None:
            self._send(AgentMessage(rpc_response=RpcResponse(
                request_id=request.request_id,
                error="fake-agent has no stands dir — start it with --stands-dir",
            )))
            return
        try:
            outcome = await real_push(
                payload,
                work_dir=self.stands_dir,
                agent_rpc_dispatcher=self._rpc,
            )
        except Exception as exc:  # noqa: BLE001 — the gate reads this
            log(f"push raised: {type(exc).__name__}: {exc}")
            self._send(AgentMessage(rpc_response=RpcResponse(
                request_id=request.request_id,
                error=f"push raised {type(exc).__name__}: {exc}",
            )))
            return
        if outcome.error:
            log(f"push failed: {outcome.error}")
        else:
            log(f"push landed: {outcome.response.pushed_sha[:12]}")
        self._send(AgentMessage(rpc_response=RpcResponse(
            request_id=request.request_id,
            error=outcome.error,
            push=outcome.response if not outcome.error else PushResponse(),
        )))

    def _run_prompt(self, request: RpcRequest) -> RpcResponse:
        """Raise a question, then die while parked on it.

        No ``turn_complete`` event and no disconnect: the turn gets no terminal
        chat row, so its card stays answerable — exactly the state task
        836b87d2 was in when a person answered it and nothing happened.

        The op DOES return its ``RpcResponse``, which is not a detail: without
        it the workflow would still be inside this turn's dispatch and the
        resuming turn would queue behind a turn that never ends, so the gate
        would time out on the very thing it means to observe.
        """
        run = request.run_prompt
        prid = request.request_id
        now = time.time_ns()
        self._live_runners.add(prid)
        self._send(AgentMessage(prompt_event=PromptEvent(
            request_id=prid,
            at_unix_nanos=now,
            session_started=SessionStartedEvent(session_id="fake-session"),
        )))

        # What Council sent for a turn whose session might be dead. Printed, not
        # asserted here: the gate greps this line. It is the only place the
        # WHOLE Council-side chain of the recovery brief — read the transcript,
        # compose it, put it on the wire — can be observed from outside.
        brief = (run.session_recovery_brief if run else "") or ""
        log(
            f"run_prompt brief: chars={len(brief)} "
            f"resume={(run.session_id if run else '') or '(fresh)'} "
            f"carries_first_ask={'yes' if _FIRST_ASK_MARKER in brief else 'no'}",
        )

        self._send(AgentMessage(prompt_event=PromptEvent(
            request_id=prid,
            at_unix_nanos=now + 1,
            question_raised=QuestionRaisedEvent(
                question_id=QUESTION_ID, question=QUESTION_BODY,
            ),
        )))

        # Bulk. The transcript has to outgrow the chat's opening window, or the
        # pagination assertions are testing a transcript that fits in one read
        # and would pass against the truncating version this replaced.
        #
        # PAIRS of tool events, not text: text deltas are aggregated by
        # state-service into ONE row per segment, so a thousand of them add a
        # row, not a thousand. Row count is the thing being manufactured here.
        filler = _filler_rows() if not self._filled else 0
        self._filled = True
        for i in range(filler):
            self._send(AgentMessage(prompt_event=PromptEvent(
                request_id=prid,
                at_unix_nanos=now + 2 + (i * 2),
                tool_start=ToolStartEvent(
                    tool_use_id=f"fill-{i}", tool="Read",
                    input_json=json.dumps({"file_path": f"/tmp/f{i}.txt"}),
                ),
            )))
            self._send(AgentMessage(prompt_event=PromptEvent(
                request_id=prid,
                at_unix_nanos=now + 3 + (i * 2),
                tool_result=ToolResultEvent(
                    tool_use_id=f"fill-{i}", content=f"line {i}", is_error=False,
                ),
            )))
        if filler:
            log(f"emitted {filler} filler tool pairs ({filler * 2} rows)")

        # A turn that ends TWICE, on purpose. The first terminal is an error;
        # the completion that follows supersedes it, and state-service rewrites
        # the existing row rather than appending one. That in-place rewrite is
        # invisible to a seq cursor — it happens BELOW any poller's high-water
        # mark — which is the entire reason ``change_seq`` exists and the only
        # way the gate can prove the delta read carries an edit.
        if _double_terminal():
            self._send(AgentMessage(prompt_event=PromptEvent(
                request_id=prid,
                at_unix_nanos=now + 10 + (filler * 2),
                error=ErrorEvent(
                    message="agent went quiet", code="agent_disconnected",
                ),
            )))
            self._send(AgentMessage(prompt_event=PromptEvent(
                request_id=prid,
                at_unix_nanos=now + 11 + (filler * 2),
                turn_complete=TurnCompleteEvent(session_id="fake-session", duration_ms=1, usage=_FAKE_SPEND),
            )))
            log("emitted a superseding terminal (error → turn_complete)")
        # …and the runner is gone. Everything after this point answers "nobody
        # is listening", which is the one verdict the whole gate is about.
        self._live_runners.discard(prid)
        log(f"raised {QUESTION_ID} on {prid}, then dropped the runner")
        # The turn does not terminalize: return a RunPrompt reply only when a
        # real runner finishes, which this one never does.
        return RpcResponse(
            request_id=prid,
            run_prompt=RunPromptResponse(
                # The session this turn OPENED, not the one it was asked to
                # resume. Echoing the request left Council with no session to
                # carry forward, so every later turn dispatched as if it were
                # the first — and a first turn has nothing to recover, which
                # quietly disabled the recovery path this gate is here to watch.
                session_id="fake-session",
                final_text="",
            ),
        )


def _arm_insteadof(stands_dir: Path) -> None:
    """Plant the mine from the 2026-08-21 incident in this process's git config.

    A VM installed before 2026-06 carries
    ``url.git@<host>:.insteadOf=https://<host>/`` in the ``council-agent``
    user's gitconfig, which rewrites every forge URL to SSH behind the agent's
    back. The local stand-in reroutes ``file:///`` and ``http://`` (a stand whose
    ``origin`` is a forge over HTTP) the same way, and it matches on the SHORT
    prefix — so only a full-URL identity pin can outrank it.

    ``GIT_CONFIG_GLOBAL`` on this process, because the push handler copies
    ``os.environ`` into its subprocess. That is how the real one arrives too.
    """
    cfg = stands_dir / "armed.gitconfig"
    cfg.write_text(
        '[url "file:///nonexistent-reroute-target/"]\n'
        "    insteadOf = file:///\n"
        '[url "http://nonexistent-reroute-target.invalid/"]\n'
        "    insteadOf = http://\n"
        '[url "ssh://git@nonexistent-reroute-target/"]\n'
        "    pushInsteadOf = ssh://\n",
    )
    os.environ["GIT_CONFIG_GLOBAL"] = str(cfg)
    os.environ["GIT_CONFIG_SYSTEM"] = "/dev/null"
    log(f"ARMED the insteadOf mine via {cfg}")


def parser() -> argparse.ArgumentParser:
    """The agent's command line; the gate's offline stand-in for the stream parses the same one."""
    parsed = argparse.ArgumentParser(description=__doc__)
    parsed.add_argument("--address", default="localhost:50100")
    parsed.add_argument("--token", required=True)
    parsed.add_argument("--vm-name", default="smoke-fake-vm")
    parsed.add_argument(
        "--ask-live-dir", default="",
        help="watch <dir>/.ask-live and send the REAL filter_live_tasks op for the ids in "
             "it, writing Council's answer (or the refusal) to <dir>/.ask-live.result",
    )
    _add_stand_options(parsed)
    return parsed


def _add_stand_options(parsed: argparse.ArgumentParser) -> None:
    parsed.add_argument(
        "--stands-dir", default="",
        help="build REAL git stands here and run the real Push handler",
    )
    parsed.add_argument(
        "--stand-repos", default="",
        help="comma-separated repo names — build a CONTAINER stand (ADR-046) "
             "with one git repo per name instead of a single repo at the root",
    )
    parsed.add_argument(
        "--origin-ssh", action="store_true",
        help="point origin at an ssh:// URL and stub GIT_SSH_COMMAND to fail "
             "the way an unseeded known_hosts does",
    )
    parsed.add_argument(
        "--stand-from", default="",
        help="build each stand as a clone of this bare repository, the task branch one new "
             "commit on its default branch; needs --origin-url",
    )
    parsed.add_argument(
        "--origin-url", default="",
        help="the stand's origin when it is cloned with --stand-from: the forge serving it",
    )
    parsed.add_argument(
        "--arm-insteadof", action="store_true",
        help="plant a hostile url.*.insteadOf in this process's git config",
    )


def prepare_stands(args: argparse.Namespace) -> None:
    """This process's environment for real stands: a git identity, the mine, the failing ssh."""
    if not args.stands_dir:
        return
    if bool(args.stand_from) != bool(args.origin_url):
        raise SystemExit("--stand-from and --origin-url go together")
    Path(args.stands_dir).mkdir(parents=True, exist_ok=True)
    # Identity for the real handler's own subprocesses (it copies
    # os.environ), so `git push` has an author on a bare CI box.
    os.environ.setdefault("GIT_AUTHOR_NAME", "Smoke")
    os.environ.setdefault("GIT_AUTHOR_EMAIL", "smoke@test")
    os.environ.setdefault("GIT_COMMITTER_NAME", "Smoke")
    os.environ.setdefault("GIT_COMMITTER_EMAIL", "smoke@test")
    if args.arm_insteadof:
        _arm_insteadof(Path(args.stands_dir).resolve())
    if args.origin_ssh:
        # No sshd, no network, no waiting: reproduce the exact stderr an
        # unseeded ``known_hosts`` produces under systemd.
        os.environ["GIT_SSH_COMMAND"] = (
            "sh -c 'echo Host key verification failed. >&2; exit 255'"
        )
        log("stubbed GIT_SSH_COMMAND to fail host-key verification")


def agent_from(args: argparse.Namespace) -> FakeAgent:
    """The agent the command line describes."""
    return FakeAgent(
        args.vm_name,
        stands_dir=Path(args.stands_dir).resolve() if args.stands_dir else None,
        stand_repos=tuple(
            n.strip() for n in args.stand_repos.split(",") if n.strip()
        ),
        origin=StandOrigin(
            ssh=args.origin_ssh,
            clone_from=Path(args.stand_from) if args.stand_from else None,
            url=args.origin_url,
        ),
        arm_insteadof=args.arm_insteadof,
        ask_live_dir=(
            Path(args.ask_live_dir).resolve() if args.ask_live_dir else None
        ),
    )


def main() -> int:
    args = parser().parse_args()
    prepare_stands(args)
    return asyncio.run(agent_from(args).run(args.address, args.token))


if __name__ == "__main__":
    raise SystemExit(main())
