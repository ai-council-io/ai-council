"""Tests for the combined ``dispatch_local_bundle`` activity (ADR-033 review fix).

Replaces the old ``test_dispatch_streaming_to_agent_activity.py``.
Critical retry-fix: each invocation rebuilds the bundle from the
host working tree, so a transport failure on attempt 1 does not
starve attempts 2-3.

Strategy:
- Real ``git`` binary, real on-disk repo, real ``git bundle create``
  inside the activity.
- Mock the agent-gateway gRPC stub: capture all streaming frames it
  receives, return a synthetic ``DispatchToAgentResponse``.
- Verify wire shape (leading frame + chunk frames + EOF), bundle
  contents, and tempfile cleanup.
"""
from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from ai_council_proto.ai_council.agent.v1 import (
    FetchLocalBundleRequest,
    FetchLocalBundleResponse,
    RpcRequest,
    RpcResponse,
)
from ai_council_proto.ai_council.agent_gateway.v1 import (
    DispatchStreamingFrame,
    DispatchToAgentResponse,
)
from orchestrator_service.activities.dispatch_local_bundle import (
    dispatch_local_bundle,
)


def _run_git(cwd: Path, *args: str, env: dict[str, str] | None = None) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, **(env or {})},
    )
    assert result.returncode == 0, (
        f"git {args} failed: stdout={result.stdout!r} stderr={result.stderr!r}"
    )
    return result.stdout.strip()


@pytest.fixture
def projects_dir(tmp_path: Path) -> Iterator[Path]:
    """Patch ``settings.projects_dir`` + ``agent_gateway_host`` to test values."""
    with patch(
        "orchestrator_service.activities.dispatch_local_bundle.settings",
        MagicMock(
            projects_dir=tmp_path,
            agent_gateway_host="agent-gateway:50101",
        ),
    ):
        yield tmp_path


def _seed_repo(parent: Path, name: str = "p1") -> tuple[Path, str]:
    repo = parent / name
    repo.mkdir()
    git_env = {
        "GIT_AUTHOR_NAME": "T", "GIT_AUTHOR_EMAIL": "t@e.test",
        "GIT_COMMITTER_NAME": "T", "GIT_COMMITTER_EMAIL": "t@e.test",
        "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null",
    }
    _run_git(repo, "init", "--initial-branch=main", env=git_env)
    (repo / "x.txt").write_text("hi\n")
    _run_git(repo, "add", "x.txt", env=git_env)
    _run_git(repo, "commit", "-m", "initial", env=git_env)
    head = _run_git(repo, "rev-parse", "HEAD", env=git_env)
    return repo, head


def _build_request_json() -> str:
    return RpcRequest(
        request_id="req-1",
        fetch_local_bundle=FetchLocalBundleRequest(task_id="t1", branch="main"),
    ).to_json()


@pytest.mark.asyncio
class TestGuards:
    async def test_empty_vm_id(self, projects_dir: Path) -> None:
        with pytest.raises(ValueError, match="vm_id"):
            await dispatch_local_bundle("", _build_request_json(), "/projects/p1", "main")

    async def test_empty_repository_url(self, projects_dir: Path) -> None:
        with pytest.raises(ValueError, match="repository_url"):
            await dispatch_local_bundle("vm1", _build_request_json(), "", "main")

    async def test_path_traversal(self, projects_dir: Path) -> None:
        with pytest.raises(ValueError, match="resolves outside"):
            await dispatch_local_bundle(
                "vm1", _build_request_json(), "/etc", "main",
            )

    async def test_missing_directory(self, projects_dir: Path) -> None:
        ghost = projects_dir / "ghost"
        with pytest.raises(ValueError, match="does not exist"):
            await dispatch_local_bundle(
                "vm1", _build_request_json(), str(ghost), "main",
            )


@pytest.mark.asyncio
class TestBuildAndStream:
    async def test_builds_bundle_streams_chunks_unlinks(
        self, projects_dir: Path,
    ) -> None:
        repo, head = _seed_repo(projects_dir)

        captured: list[DispatchStreamingFrame] = []

        async def _fake_dispatch(frame_iter):  # noqa: ANN001
            async for frame in frame_iter:
                captured.append(frame)
            return DispatchToAgentResponse(
                rpc_response=RpcResponse(
                    request_id="req-1",
                    fetch_local_bundle=FetchLocalBundleResponse(
                        stand_path="/p", head_sha=head,
                    ),
                ),
            )

        mock_stub = MagicMock()
        mock_stub.dispatch_streaming_to_agent = _fake_dispatch
        mock_channel = MagicMock()

        # Snapshot tempfile dir contents before; assert no new bundle leaks.
        bundles_before = {p for p in os.listdir("/tmp") if p.startswith("ai-council-bundle-")}

        with patch(
            "orchestrator_service.activities.dispatch_local_bundle.create_stub",
            return_value=(mock_stub, mock_channel),
        ):
            result = await dispatch_local_bundle(
                "vm1", _build_request_json(), str(repo), "main", 0,
            )

        bundles_after = {p for p in os.listdir("/tmp") if p.startswith("ai-council-bundle-")}
        leaked = bundles_after - bundles_before
        assert not leaked, f"bundle file leaked: {leaked}"

        mock_channel.close.assert_called_once()
        assert result.error == ""
        decoded = RpcResponse.from_dict(json.loads(result.rpc_response_json))
        assert decoded.fetch_local_bundle is not None
        assert decoded.fetch_local_bundle.head_sha == head

        # Leading + chunk frames + EOF.
        assert len(captured) >= 2
        first = captured[0]
        assert first.request is not None
        assert first.request.vm_id == "vm1"
        # Last frame must be eof.
        last = captured[-1]
        assert last.chunk is not None
        assert last.chunk.eof is True
        # Reassemble bytes and verify it parses as a git bundle.
        assembled = b""
        for frame in captured[1:]:
            if frame.chunk is not None and frame.chunk.data:
                assembled += frame.chunk.data
        assert assembled.startswith(b"# v2 git bundle\n") or \
            assembled.startswith(b"# v3 git bundle\n")

    async def test_bundle_build_failure_returns_error_no_dispatch(
        self, projects_dir: Path,
    ) -> None:
        """When ``git bundle create`` fails, activity short-circuits before stream."""
        repo, _ = _seed_repo(projects_dir)
        # Use a request asking for a branch that doesn't exist.
        bad_request = RpcRequest(
            request_id="req-1",
            fetch_local_bundle=FetchLocalBundleRequest(
                task_id="t1", branch="nonexistent",
            ),
        ).to_json()

        called = False

        async def _fake_dispatch(frame_iter):  # noqa: ANN001
            nonlocal called
            called = True
            async for _ in frame_iter:
                pass
            return DispatchToAgentResponse()

        mock_stub = MagicMock()
        mock_stub.dispatch_streaming_to_agent = _fake_dispatch
        mock_channel = MagicMock()
        with patch(
            "orchestrator_service.activities.dispatch_local_bundle.create_stub",
            return_value=(mock_stub, mock_channel),
        ):
            result = await dispatch_local_bundle(
                "vm1", bad_request, str(repo), "nonexistent", 0,
            )

        assert called is False, "stream should not open when bundle build fails"
        # Council refused before anything reached the agent: the refusal is
        # Council's own, never the field the agent's reply travels in.
        assert result.error == ""
        assert "bundle build" in result.council_error
        assert "unknown branch" in result.council_error
        mock_channel.close.assert_called_once()
