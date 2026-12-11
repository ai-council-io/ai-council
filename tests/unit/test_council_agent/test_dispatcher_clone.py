"""Dispatcher routing test specific to ``clone_repo`` (T4.3).

The general dispatcher contract (``test_dispatcher.py``) excludes
``clone_repo`` because the op is no longer a stub. This file pins
the routing-side contract: dispatcher invokes the real handler with
its constructor-injected ``work_dir``, and forwards the handler's
outcome (success or error) into a properly-shaped ``RpcResponse``.
"""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from ai_council_proto.ai_council.agent.v1 import (
    AgentMessage,
    CloneRepoRequest,
    CloneRepoResponse,
    CouncilMessage,
    RpcRequest,
)


class _Sender:
    def __init__(self) -> None:
        self.sent: list[AgentMessage] = []

    async def __call__(self, msg: AgentMessage) -> None:
        self.sent.append(msg)


@pytest.mark.asyncio
class TestDispatcherCloneRouting:
    async def test_dispatcher_passes_work_dir_to_handler(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from council_agent.dispatcher import RpcDispatcher
        from council_agent.handlers.clone_repo import CloneRepoOutcome

        captured: dict[str, Any] = {}

        async def _fake_handler(
            request: CloneRepoRequest, *, work_dir: Path,
        ) -> CloneRepoOutcome:
            captured["work_dir"] = work_dir
            captured["task_id"] = request.task_id
            return CloneRepoOutcome(
                CloneRepoResponse(
                    stand_path=str(work_dir / f"task-{request.task_id}"),
                    head_sha="abcdef",
                ),
            )

        monkeypatch.setattr(
            "council_agent.dispatcher.clone_repo_handler",
            _fake_handler,
        )

        disp = RpcDispatcher(work_dir=tmp_path)
        sender = _Sender()
        await disp.handle(
            CouncilMessage(
                rpc_request=RpcRequest(
                    request_id="req-1",
                    clone_repo=CloneRepoRequest(
                        task_id="task-zzz",
                        canonical_url="https://example.test/repo.git",
                        branch="main",
                    ),
                ),
            ),
            sender,
        )

        assert captured["work_dir"] == tmp_path
        assert captured["task_id"] == "task-zzz"
        assert len(sender.sent) == 1
        out = sender.sent[0]
        assert out.rpc_response is not None
        assert out.rpc_response.request_id == "req-1"
        assert out.rpc_response.error == ""
        assert out.rpc_response.clone_repo is not None
        assert out.rpc_response.clone_repo.head_sha == "abcdef"

    async def test_dispatcher_propagates_handler_error(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from council_agent.dispatcher import RpcDispatcher
        from council_agent.handlers.clone_repo import CloneRepoOutcome

        async def _failing_handler(
            request: CloneRepoRequest, *, work_dir: Path,
        ) -> CloneRepoOutcome:
            _ = request, work_dir
            return CloneRepoOutcome(
                CloneRepoResponse(),
                error="git clone failed: branch not found",
            )

        monkeypatch.setattr(
            "council_agent.dispatcher.clone_repo_handler",
            _failing_handler,
        )

        disp = RpcDispatcher(work_dir=tmp_path)
        sender = _Sender()
        await disp.handle(
            CouncilMessage(
                rpc_request=RpcRequest(
                    request_id="req-err",
                    clone_repo=CloneRepoRequest(
                        task_id="task-bad",
                        canonical_url="https://example.test",
                        branch="missing",
                    ),
                ),
            ),
            sender,
        )

        assert len(sender.sent) == 1
        resp = sender.sent[0].rpc_response
        assert resp is not None
        assert resp.request_id == "req-err"
        assert "branch not found" in resp.error
        # Even on error the response oneof branch is clone_repo so Council
        # can dispatch by op type without separate request→response tracking.
        assert resp.clone_repo is not None

    async def test_dispatcher_default_work_dir(self) -> None:
        """When constructed without ``work_dir`` we get the systemd default."""
        from council_agent.dispatcher import _DEFAULT_WORK_DIR, RpcDispatcher

        disp = RpcDispatcher()
        # Private but worth pinning — operators reading the systemd unit
        # will look here for the matching value.
        assert disp._work_dir == _DEFAULT_WORK_DIR  # noqa: SLF001


@pytest.mark.asyncio
class TestDispatcherCloneSerialization:
    """The per-task clone lock: concurrent CloneRepo ops on the SAME task must
    NOT overlap (a retried dispatch would otherwise rmtree + re-clone over an
    in-flight clone, deleting its tmp_pack). Different tasks are independent."""

    @staticmethod
    def _counting_handler(state: dict[str, int]):  # noqa: ANN205
        async def _handler(request: CloneRepoRequest, *, work_dir: Path) -> Any:  # noqa: ANN401
            from council_agent.handlers.clone_repo import CloneRepoOutcome
            state["active"] += 1
            state["max_active"] = max(state["max_active"], state["active"])
            await asyncio.sleep(0.05)  # hold the clone to expose any overlap
            state["active"] -= 1
            return CloneRepoOutcome(
                CloneRepoResponse(
                    stand_path=str(work_dir / f"task-{request.task_id}"),
                    head_sha="sha",
                ),
            )
        return _handler

    def _msg(self, task_id: str, req_id: str) -> CouncilMessage:
        return CouncilMessage(
            rpc_request=RpcRequest(
                request_id=req_id,
                clone_repo=CloneRepoRequest(
                    task_id=task_id,
                    canonical_url="https://example.test/repo.git",
                    branch="main",
                ),
            ),
        )

    async def test_same_task_clones_are_serialised(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from council_agent.dispatcher import RpcDispatcher

        state = {"active": 0, "max_active": 0}
        monkeypatch.setattr(
            "council_agent.dispatcher.clone_repo_handler",
            self._counting_handler(state),
        )
        disp = RpcDispatcher(work_dir=tmp_path)
        await asyncio.gather(
            disp.handle(self._msg("task-A", "r1"), _Sender()),
            disp.handle(self._msg("task-A", "r2"), _Sender()),
        )
        assert state["max_active"] == 1, "same-task clones overlapped — lock failed"

    async def test_different_tasks_clone_concurrently(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from council_agent.dispatcher import RpcDispatcher

        state = {"active": 0, "max_active": 0}
        monkeypatch.setattr(
            "council_agent.dispatcher.clone_repo_handler",
            self._counting_handler(state),
        )
        disp = RpcDispatcher(work_dir=tmp_path)
        await asyncio.gather(
            disp.handle(self._msg("task-A", "r1"), _Sender()),
            disp.handle(self._msg("task-B", "r2"), _Sender()),
        )
        # Per-task lock — distinct tasks are NOT serialised against each other.
        assert state["max_active"] == 2
