"""Tests for ``GetTaskDiff`` and ``InvalidateTaskDiff`` (T-WD-005, ADR-034).

Coverage matrix per the T-WD-005 description:
* cache hit (If-None-Match short-circuit on a Redis-resident etag)
* cache miss → agent dispatch → store + snapshot row
* If-None-Match where the etag matches the freshly-computed identity
  but Redis was cold (TTL evicted): re-warm + reply not_modified
* unknown task → NOT_FOUND
* task without vm_id → FAILED_PRECONDITION
* agent dispatch failure → UNAVAILABLE
* missing task_id → INVALID_ARGUMENT
* InvalidateTaskDiff drops every cache key for the task
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock

import grpclib
import pytest
from ai_council_proto.ai_council.agent.v1 import (
    DiffFileEntry,
    GetDiffResponse,
)
from ai_council_proto.ai_council.state.v1 import GetTaskResponse
from ai_council_proto.ai_council.state.v1 import Task as ProtoTask
from ai_council_proto.ai_council.task_workspace.v1 import (
    GetTaskDiffRequest,
    GetTaskDiffResponse,
    InvalidateTaskDiffRequest,
)
from grpclib.const import Status as GRPCStatus
from task_workspace_service.cache import DiffCache, diff_cache_key
from task_workspace_service.dispatch import GetDiffDispatchError
from task_workspace_service.servicer import TaskWorkspaceServiceImpl

# ---------------------------------------------------------------------------
# Test infrastructure
# ---------------------------------------------------------------------------


def _task(
    *,
    task_id: str = "task-uuid",
    vm_id: str = "vm-uuid",
    base_commit: str = "deadbeef",
) -> ProtoTask:
    return ProtoTask(
        id=task_id,
        user_id="user-uuid",
        project_id="proj-uuid",
        vm_id=vm_id,
        branch="feature/x",
        base_commit=base_commit,
        status="active",
    )


def _agent_response(
    *,
    diff: str = "diff body",
    head_sha: str = "abc1234",
    working_tree_hash: str = "wt5678",
    files: list[DiffFileEntry] | None = None,
) -> GetDiffResponse:
    return GetDiffResponse(
        diff=diff,
        files_changed=1,
        lines_added=3,
        lines_removed=1,
        head_sha=head_sha,
        working_tree_hash=working_tree_hash,
        files=files or [
            DiffFileEntry(
                path="src/foo.py",
                lines_added=3,
                lines_removed=1,
                is_untracked=False,
            ),
        ],
    )


@pytest.fixture
def cache_mock() -> MagicMock:
    """In-memory ``DiffCache`` substitute backed by a dict.

    Behaves like the real cache for get/set/evict_for_task; lets us
    assert the cache landed the body without standing up Redis.
    """
    store: dict[str, GetTaskDiffResponse] = {}

    async def get_diff(key: str):
        return store.get(key)

    async def set_diff(key: str, response: GetTaskDiffResponse, ttl_seconds=None):
        store[key] = response

    async def evict_for_task(task_id: str) -> int:
        prefix = f"task_workspace:{task_id}:"
        to_drop = [k for k in store if k.startswith(prefix)]
        for k in to_drop:
            del store[k]
        return len(to_drop)

    cache = MagicMock(spec=DiffCache)
    cache.get_diff = AsyncMock(side_effect=get_diff)
    cache.set_diff = AsyncMock(side_effect=set_diff)
    cache.evict_for_task = AsyncMock(side_effect=evict_for_task)
    cache._store = store  # noqa: SLF001 — escape hatch for assertions
    return cache


@pytest.fixture
def repo_mock() -> MagicMock:
    repo = MagicMock()
    repo.record_snapshot = AsyncMock(return_value="snap-uuid")
    return repo


def _state_factory(get_task_resp: GetTaskResponse | Exception):
    """Factory returning a stub whose ``get_task`` resolves once.

    Same Protocol shape ``StateStubFactory`` expects.  Pass an
    exception to simulate a state-service failure.
    """
    stub = MagicMock()
    if isinstance(get_task_resp, BaseException):
        stub.get_task = AsyncMock(side_effect=get_task_resp)
    else:
        stub.get_task = AsyncMock(return_value=get_task_resp)
    return lambda: stub


def _agent_factory(agent_resp_or_exc):
    """Factory returning a stub whose ``dispatch_to_agent`` resolves once.

    The dispatcher in ``task_workspace_service.dispatch`` builds a
    ``DispatchToAgentResponse``; the easiest path is to monkey-patch
    ``dispatch_get_diff_for_task`` itself, but we keep the stub-shape
    clean so tests can assert on the wire-level call too.  Tests use
    monkeypatch on the dispatcher when they want full control.
    """
    stub = MagicMock()
    if isinstance(agent_resp_or_exc, BaseException):
        stub.dispatch_to_agent = AsyncMock(side_effect=agent_resp_or_exc)
    else:
        stub.dispatch_to_agent = AsyncMock(return_value=agent_resp_or_exc)
    return lambda: stub


def _make_servicer(
    *,
    cache: MagicMock,
    repo: MagicMock,
    state_factory,
    monkeypatch: pytest.MonkeyPatch,
    agent_response: GetDiffResponse | None = None,
    agent_exception: Exception | None = None,
) -> TaskWorkspaceServiceImpl:
    """Build a servicer with all I/O seams mocked.

    The agent dispatcher is monkey-patched at module level rather than
    going through the gateway-stub Protocol because the dispatcher
    handles its own envelope unwrapping; tests want to assert on the
    final ``GetDiffResponse`` the servicer sees.
    """
    if agent_response is not None or agent_exception is not None:
        async def fake_dispatch(**_kwargs: object) -> GetDiffResponse:
            if agent_exception is not None:
                raise agent_exception
            assert agent_response is not None  # narrowing
            return agent_response
        monkeypatch.setattr(
            "task_workspace_service.servicer.dispatch_get_diff_for_task",
            fake_dispatch,
        )
    return TaskWorkspaceServiceImpl(
        repository=repo,
        cache=cache,
        state_stub_factory=state_factory,
    )


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestGetTaskDiffValidation:
    async def test_missing_task_id_invalid_argument(
        self, cache_mock, repo_mock,
    ) -> None:
        servicer = TaskWorkspaceServiceImpl(
            repository=repo_mock,
            cache=cache_mock,
            state_stub_factory=_state_factory(GetTaskResponse(task=_task())),
        )
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.get_task_diff(GetTaskDiffRequest(task_id=""))
        assert exc_info.value.status == GRPCStatus.INVALID_ARGUMENT


# ---------------------------------------------------------------------------
# Cache hit (If-None-Match)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestGetTaskDiffCacheHit:
    async def test_etag_hit_returns_not_modified_without_calling_state(
        self, cache_mock, repo_mock,
    ) -> None:
        # Pre-populate the cache with the body the client already has.
        etag = diff_cache_key("task-uuid", "abc1234", "wt5678")
        cached = GetTaskDiffResponse(
            raw_diff="diff body",
            files_changed=1,
            lines_added=3,
            lines_removed=1,
            head_sha="abc1234",
            working_tree_hash="wt5678",
            base_commit="deadbeef",
            etag=etag,
            not_modified=False,
        )
        cache_mock._store[etag] = cached  # noqa: SLF001
        # state-service should NEVER be called when the etag hits.
        state_factory = _state_factory(
            RuntimeError("state.get_task should not be called"),
        )
        servicer = TaskWorkspaceServiceImpl(
            repository=repo_mock,
            cache=cache_mock,
            state_stub_factory=state_factory,
        )

        resp = await servicer.get_task_diff(
            GetTaskDiffRequest(task_id="task-uuid", if_none_match=etag),
        )

        assert resp.not_modified is True
        assert resp.raw_diff == ""  # body suppressed
        assert resp.etag == etag
        assert resp.head_sha == "abc1234"
        assert resp.working_tree_hash == "wt5678"
        # Aggregates flow through so the UI keeps the badge fresh.
        assert resp.files_changed == 1
        repo_mock.record_snapshot.assert_not_awaited()


# ---------------------------------------------------------------------------
# Cache miss → agent dispatch → store + snapshot
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestGetTaskDiffCacheMiss:
    async def test_miss_dispatches_agent_and_stores(
        self, cache_mock, repo_mock, monkeypatch,
    ) -> None:
        servicer = _make_servicer(
            cache=cache_mock,
            repo=repo_mock,
            state_factory=_state_factory(GetTaskResponse(task=_task())),
            agent_response=_agent_response(),
            monkeypatch=monkeypatch,
        )

        resp = await servicer.get_task_diff(
            GetTaskDiffRequest(task_id="task-uuid", include_untracked=True),
        )

        assert resp.not_modified is False
        assert resp.raw_diff == "diff body"
        assert resp.head_sha == "abc1234"
        assert resp.working_tree_hash == "wt5678"
        # base_commit propagated from state-service when not overridden.
        assert resp.base_commit == "deadbeef"
        expected_etag = diff_cache_key("task-uuid", "abc1234", "wt5678")
        assert resp.etag == expected_etag
        # File entry shape: agent's untracked=False maps to MODIFIED.
        assert len(resp.files) == 1
        assert resp.files[0].path == "src/foo.py"
        assert resp.files[0].change_type == "MODIFIED"
        assert resp.files[0].is_untracked is False
        # Cache populated for next reader; snapshot row recorded.
        assert expected_etag in cache_mock._store  # noqa: SLF001
        repo_mock.record_snapshot.assert_awaited_once_with(
            task_id="task-uuid",
            head_sha="abc1234",
            working_tree_hash="wt5678",
        )

    async def test_caller_base_commit_overrides_task_default(
        self, cache_mock, repo_mock, monkeypatch,
    ) -> None:
        captured_kwargs: dict[str, object] = {}

        async def fake_dispatch(**kwargs: object) -> GetDiffResponse:
            captured_kwargs.update(kwargs)
            return _agent_response()

        monkeypatch.setattr(
            "task_workspace_service.servicer.dispatch_get_diff_for_task",
            fake_dispatch,
        )
        servicer = TaskWorkspaceServiceImpl(
            repository=repo_mock,
            cache=cache_mock,
            state_stub_factory=_state_factory(GetTaskResponse(task=_task())),
        )

        await servicer.get_task_diff(
            GetTaskDiffRequest(
                task_id="task-uuid",
                base_commit="caller-anchor",
            ),
        )

        # Caller-supplied base_commit beats task.base_commit (which is
        # "deadbeef" in our fixture).
        assert captured_kwargs["base_commit"] == "caller-anchor"

    async def test_untracked_entry_maps_to_added(
        self, cache_mock, repo_mock, monkeypatch,
    ) -> None:
        agent_resp = _agent_response(files=[
            DiffFileEntry(
                path="newfile.py",
                lines_added=10,
                lines_removed=0,
                is_untracked=True,
            ),
        ])
        servicer = _make_servicer(
            cache=cache_mock,
            repo=repo_mock,
            state_factory=_state_factory(GetTaskResponse(task=_task())),
            agent_response=agent_resp,
            monkeypatch=monkeypatch,
        )

        resp = await servicer.get_task_diff(
            GetTaskDiffRequest(task_id="task-uuid"),
        )

        assert resp.files[0].change_type == "ADDED"
        assert resp.files[0].is_untracked is True

    async def test_change_type_passes_through_from_agent(
        self, cache_mock, repo_mock, monkeypatch,
    ) -> None:
        # New-agent path: agent already computed change_type via
        # `git diff --name-status` and sent ADDED for a TRACKED new file
        # (committed on the task branch on top of base_commit). Servicer
        # must NOT clobber it to "MODIFIED" — that's the regression that
        # opened split mode in the workspace's Files & Commit tab.
        agent_resp = _agent_response(files=[
            DiffFileEntry(
                path="brand_new.py",
                lines_added=42,
                lines_removed=0,
                is_untracked=False,
                change_type="ADDED",
            ),
        ])
        servicer = _make_servicer(
            cache=cache_mock,
            repo=repo_mock,
            state_factory=_state_factory(GetTaskResponse(task=_task())),
            agent_response=agent_resp,
            monkeypatch=monkeypatch,
        )

        resp = await servicer.get_task_diff(
            GetTaskDiffRequest(task_id="task-uuid"),
        )

        assert resp.files[0].change_type == "ADDED"
        assert resp.files[0].is_untracked is False

    async def test_change_type_renamed_passes_through(
        self, cache_mock, repo_mock, monkeypatch,
    ) -> None:
        agent_resp = _agent_response(files=[
            DiffFileEntry(
                path="new_name.py",
                lines_added=3,
                lines_removed=2,
                is_untracked=False,
                change_type="RENAMED",
            ),
        ])
        servicer = _make_servicer(
            cache=cache_mock,
            repo=repo_mock,
            state_factory=_state_factory(GetTaskResponse(task=_task())),
            agent_response=agent_resp,
            monkeypatch=monkeypatch,
        )

        resp = await servicer.get_task_diff(
            GetTaskDiffRequest(task_id="task-uuid"),
        )

        assert resp.files[0].change_type == "RENAMED"

    async def test_change_type_deleted_passes_through(
        self, cache_mock, repo_mock, monkeypatch,
    ) -> None:
        agent_resp = _agent_response(files=[
            DiffFileEntry(
                path="dropped.py",
                lines_added=0,
                lines_removed=18,
                is_untracked=False,
                change_type="DELETED",
            ),
        ])
        servicer = _make_servicer(
            cache=cache_mock,
            repo=repo_mock,
            state_factory=_state_factory(GetTaskResponse(task=_task())),
            agent_response=agent_resp,
            monkeypatch=monkeypatch,
        )

        resp = await servicer.get_task_diff(
            GetTaskDiffRequest(task_id="task-uuid"),
        )

        assert resp.files[0].change_type == "DELETED"

    async def test_change_type_empty_falls_back_to_untracked_heuristic(
        self, cache_mock, repo_mock, monkeypatch,
    ) -> None:
        # Old-agent path (rolling deploy): change_type is empty string;
        # servicer must derive from is_untracked so behaviour matches the
        # pre-fix world while the agent rolls out.
        agent_resp = _agent_response(files=[
            DiffFileEntry(
                path="legacy.py",
                lines_added=5,
                lines_removed=0,
                is_untracked=True,
                change_type="",
            ),
            DiffFileEntry(
                path="tracked.py",
                lines_added=2,
                lines_removed=1,
                is_untracked=False,
                change_type="",
            ),
        ])
        servicer = _make_servicer(
            cache=cache_mock,
            repo=repo_mock,
            state_factory=_state_factory(GetTaskResponse(task=_task())),
            agent_response=agent_resp,
            monkeypatch=monkeypatch,
        )

        resp = await servicer.get_task_diff(
            GetTaskDiffRequest(task_id="task-uuid"),
        )

        change_types = {f.path: f.change_type for f in resp.files}
        assert change_types == {"legacy.py": "ADDED", "tracked.py": "MODIFIED"}


# ---------------------------------------------------------------------------
# If-None-Match with cold cache but matching identity
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestGetTaskDiffEtagShortCircuitAfterCacheCold:
    async def test_matching_etag_after_dispatch_suppresses_body(
        self, cache_mock, repo_mock, monkeypatch,
    ) -> None:
        # Client holds an etag whose identity is still current, but
        # Redis evicted the body (TTL).  Service dispatches to agent,
        # confirms identity matches, replies not_modified — and
        # re-warms the cache for the next reader.
        etag = diff_cache_key("task-uuid", "abc1234", "wt5678")
        servicer = _make_servicer(
            cache=cache_mock,
            repo=repo_mock,
            state_factory=_state_factory(GetTaskResponse(task=_task())),
            agent_response=_agent_response(),
            monkeypatch=monkeypatch,
        )

        resp = await servicer.get_task_diff(
            GetTaskDiffRequest(task_id="task-uuid", if_none_match=etag),
        )

        assert resp.not_modified is True
        assert resp.raw_diff == ""  # body suppressed
        # But the cache MUST be re-warmed for the next reader.
        assert etag in cache_mock._store  # noqa: SLF001
        cached = cache_mock._store[etag]  # noqa: SLF001
        assert cached.raw_diff == "diff body"


# ---------------------------------------------------------------------------
# Error mapping
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestGetTaskDiffErrors:
    async def test_unknown_task_yields_not_found(
        self, cache_mock, repo_mock,
    ) -> None:
        not_found = grpclib.GRPCError(GRPCStatus.NOT_FOUND, "task not found")
        servicer = TaskWorkspaceServiceImpl(
            repository=repo_mock,
            cache=cache_mock,
            state_stub_factory=_state_factory(not_found),
        )
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.get_task_diff(GetTaskDiffRequest(task_id="missing"))
        assert exc_info.value.status == GRPCStatus.NOT_FOUND

    async def test_state_unavailable_bubbles_as_unavailable(
        self, cache_mock, repo_mock,
    ) -> None:
        unavailable = grpclib.GRPCError(GRPCStatus.UNAVAILABLE, "state down")
        servicer = TaskWorkspaceServiceImpl(
            repository=repo_mock,
            cache=cache_mock,
            state_stub_factory=_state_factory(unavailable),
        )
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.get_task_diff(GetTaskDiffRequest(task_id="task-uuid"))
        assert exc_info.value.status == GRPCStatus.UNAVAILABLE

    async def test_task_without_vm_yields_failed_precondition(
        self, cache_mock, repo_mock,
    ) -> None:
        servicer = TaskWorkspaceServiceImpl(
            repository=repo_mock,
            cache=cache_mock,
            state_stub_factory=_state_factory(
                GetTaskResponse(task=_task(vm_id="")),
            ),
        )
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.get_task_diff(GetTaskDiffRequest(task_id="task-uuid"))
        assert exc_info.value.status == GRPCStatus.FAILED_PRECONDITION
        assert "vm_id" in (exc_info.value.message or "")

    async def test_agent_dispatch_failure_yields_unavailable(
        self, cache_mock, repo_mock, monkeypatch,
    ) -> None:
        servicer = _make_servicer(
            cache=cache_mock,
            repo=repo_mock,
            state_factory=_state_factory(GetTaskResponse(task=_task())),
            agent_exception=GetDiffDispatchError("agent UNAVAILABLE: timeout"),
            monkeypatch=monkeypatch,
        )
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.get_task_diff(GetTaskDiffRequest(task_id="task-uuid"))
        assert exc_info.value.status == GRPCStatus.UNAVAILABLE
        # The dispatcher's verbatim message rides through so the UI
        # surfaces something useful (not a stripped «UNAVAILABLE»).
        assert "agent UNAVAILABLE" in (exc_info.value.message or "")
        # No snapshot insert on failure — keeps the audit log truthful.
        repo_mock.record_snapshot.assert_not_awaited()


# ---------------------------------------------------------------------------
# InvalidateTaskDiff
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestInvalidateTaskDiff:
    async def test_drops_every_key_for_task(
        self, cache_mock, repo_mock,
    ) -> None:
        # Seed two cache entries for the task — different etags.
        etag_a = diff_cache_key("task-uuid", "sha-a", "wt-a")
        etag_b = diff_cache_key("task-uuid", "sha-b", "wt-b")
        cache_mock._store[etag_a] = GetTaskDiffResponse(etag=etag_a)  # noqa: SLF001
        cache_mock._store[etag_b] = GetTaskDiffResponse(etag=etag_b)  # noqa: SLF001
        # And one for an unrelated task that must survive.
        other_etag = diff_cache_key("other-task", "sha-x", "wt-x")
        cache_mock._store[other_etag] = GetTaskDiffResponse(etag=other_etag)  # noqa: SLF001

        servicer = TaskWorkspaceServiceImpl(
            repository=repo_mock,
            cache=cache_mock,
            state_stub_factory=_state_factory(GetTaskResponse(task=_task())),
        )
        resp = await servicer.invalidate_task_diff(
            InvalidateTaskDiffRequest(task_id="task-uuid"),
        )

        assert resp.evicted is True
        assert etag_a not in cache_mock._store  # noqa: SLF001
        assert etag_b not in cache_mock._store  # noqa: SLF001
        assert other_etag in cache_mock._store  # noqa: SLF001 — survived

    async def test_no_keys_returns_evicted_false(
        self, cache_mock, repo_mock,
    ) -> None:
        servicer = TaskWorkspaceServiceImpl(
            repository=repo_mock,
            cache=cache_mock,
            state_stub_factory=_state_factory(GetTaskResponse(task=_task())),
        )
        resp = await servicer.invalidate_task_diff(
            InvalidateTaskDiffRequest(task_id="task-uuid"),
        )
        assert resp.evicted is False

    async def test_missing_task_id_invalid_argument(
        self, cache_mock, repo_mock,
    ) -> None:
        servicer = TaskWorkspaceServiceImpl(
            repository=repo_mock,
            cache=cache_mock,
            state_stub_factory=_state_factory(GetTaskResponse(task=_task())),
        )
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.invalidate_task_diff(InvalidateTaskDiffRequest(task_id=""))
        assert exc_info.value.status == GRPCStatus.INVALID_ARGUMENT


@pytest.mark.asyncio
class TestMultiRepoAnchors:
    """ADR-046 (M5.5): repo_state anchors ride onto the agent dispatch."""

    async def test_repo_state_anchors_passed_to_dispatch(
        self, cache_mock: MagicMock, repo_mock: MagicMock,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        task = _task()
        task.repo_state_json = json.dumps({
            "api": {"base_commit": "sha-a", "base_branch": "main"},
            "web": {"base_commit": "sha-b", "base_branch": "main"},
        })
        captured: dict[str, object] = {}

        async def fake_dispatch(**kwargs: object) -> GetDiffResponse:
            captured.update(kwargs)
            return _agent_response()

        monkeypatch.setattr(
            "task_workspace_service.servicer.dispatch_get_diff_for_task",
            fake_dispatch,
        )
        servicer = TaskWorkspaceServiceImpl(
            repository=repo_mock, cache=cache_mock,
            state_stub_factory=_state_factory(GetTaskResponse(task=task)),
        )
        await servicer.get_task_diff(GetTaskDiffRequest(task_id="task-uuid"))
        anchors = json.loads(str(captured["repo_anchors_json"]))
        assert anchors == {"api": "sha-a", "web": "sha-b"}

    async def test_legacy_task_sends_empty_anchors(
        self, cache_mock: MagicMock, repo_mock: MagicMock,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        captured: dict[str, object] = {}

        async def fake_dispatch(**kwargs: object) -> GetDiffResponse:
            captured.update(kwargs)
            return _agent_response()

        monkeypatch.setattr(
            "task_workspace_service.servicer.dispatch_get_diff_for_task",
            fake_dispatch,
        )
        servicer = TaskWorkspaceServiceImpl(
            repository=repo_mock, cache=cache_mock,
            state_stub_factory=_state_factory(GetTaskResponse(task=_task())),
        )
        await servicer.get_task_diff(GetTaskDiffRequest(task_id="task-uuid"))
        assert captured["repo_anchors_json"] == ""
