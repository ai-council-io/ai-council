"""Tests for ``task_mr_poll`` activities (T1.9.b, ADR-024)."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from ai_council_proto.ai_council.forge.v1 import (
    ForgeMergeRequest,
    ForgeMrState,
    GetMrStateResponse,
)
from ai_council_proto.ai_council.state.v1 import (
    ListTasksForPollResponse,
    SetTaskMrResponse,
    SubmittedTaskForPoll,
)
from orchestrator_service.activities.task_mr_poll import (
    SubmittedTaskToPoll,
    list_submitted_tasks_for_poll,
    poll_task_mr_state,
    set_task_mr_after_poll,
)


def _patch_state_stub(attr: str, response_or_exc: object):
    mock_stub = AsyncMock()
    target = getattr(mock_stub, attr)
    if isinstance(response_or_exc, BaseException):
        target.side_effect = response_or_exc
    else:
        target.return_value = response_or_exc
    mock_channel = MagicMock()
    return (
        patch(
            "orchestrator_service.activities.task_mr_poll.create_stub",
            return_value=(mock_stub, mock_channel),
        ),
        mock_stub,
        mock_channel,
    )


def _patch_forge_stub(response_or_exc: object):
    mock_stub = AsyncMock()
    if isinstance(response_or_exc, BaseException):
        mock_stub.get_mr_state = AsyncMock(side_effect=response_or_exc)
    else:
        mock_stub.get_mr_state = AsyncMock(return_value=response_or_exc)
    mock_channel = MagicMock()
    return (
        patch(
            "orchestrator_service.activities.task_mr_poll.create_stub",
            return_value=(mock_stub, mock_channel),
        ),
        mock_stub,
        mock_channel,
    )


def _patch_settings():
    return patch(
        "orchestrator_service.activities.task_mr_poll.settings",
        MagicMock(
            state_service_host="state-service:50054",
            forge_service_host="forge-service:50059",
        ),
    )


# --------------------------- list_submitted_tasks_for_poll ---------------------------


@pytest.mark.asyncio
class TestListSubmittedTasksForPoll:
    async def test_empty_response(self) -> None:
        patcher, _stub, ch = _patch_state_stub(
            "list_tasks_for_poll",
            ListTasksForPollResponse(tasks=[]),
        )
        with patcher, _patch_settings():
            out = await list_submitted_tasks_for_poll()
        assert out == []
        ch.close.assert_called_once()

    async def test_projects_each_proto_row_onto_dataclass(self) -> None:
        patcher, stub, _ch = _patch_state_stub(
            "list_tasks_for_poll",
            ListTasksForPollResponse(
                tasks=[
                    SubmittedTaskForPoll(
                        task_id="t-1",
                        user_id="u-1",
                        provider="gitlab",
                        provider_repo_id="acme/alpha",
                        mr_provider_id="42",
                        mr_state="open",
                    ),
                    SubmittedTaskForPoll(
                        task_id="t-2",
                        user_id="u-2",
                        provider="github",
                        provider_repo_id="acme/beta",
                        mr_provider_id="101",
                        mr_state="open",
                    ),
                ],
            ),
        )
        with patcher, _patch_settings():
            out = await list_submitted_tasks_for_poll()
        assert [t.task_id for t in out] == ["t-1", "t-2"]
        assert out[0].provider == "gitlab"
        assert out[1].mr_provider_id == "101"
        # Only the "submitted" filter is sent; the RPC rejects empty
        # filters, and this activity is the only caller, so the contract
        # is locked here.
        req = stub.list_tasks_for_poll.await_args.args[0]
        assert list(req.status_filter) == ["submitted"]


# --------------------------- poll_task_mr_state ---------------------------


def _task(state: str = "open") -> SubmittedTaskToPoll:
    return SubmittedTaskToPoll(
        task_id="t-1",
        user_id="u-1",
        provider="gitlab",
        provider_repo_id="acme/alpha",
        mr_provider_id="42",
        mr_state=state,
    )


def _mr_response(state: ForgeMrState) -> GetMrStateResponse:
    return GetMrStateResponse(
        mr=ForgeMergeRequest(
            provider_mr_id="42",
            number=42,
            title="title",
            description="",
            source_branch="feat/x",
            target_branch="main",
            state=state,
            web_url="https://gitlab.com/acme/alpha/-/merge_requests/42",
        ),
    )


@pytest.mark.asyncio
class TestPollTaskMrState:
    async def test_state_change_detected(self) -> None:
        patcher, stub, ch = _patch_forge_stub(_mr_response(ForgeMrState.MERGED))
        with patcher, _patch_settings():
            result = await poll_task_mr_state(_task("open"))
        assert result.task_id == "t-1"
        assert result.previous_state == "open"
        assert result.new_state == "merged"
        assert result.state_changed is True
        assert result.error == ""
        req = stub.get_mr_state.await_args.args[0]
        assert req.user_id == "u-1"
        assert req.provider == "gitlab"
        assert req.provider_repo_id == "acme/alpha"
        assert req.provider_mr_id == "42"
        ch.close.assert_called_once()

    async def test_no_change_when_state_unchanged(self) -> None:
        patcher, _stub, _ch = _patch_forge_stub(_mr_response(ForgeMrState.OPEN))
        with patcher, _patch_settings():
            result = await poll_task_mr_state(_task("open"))
        assert result.new_state == "open"
        assert result.state_changed is False

    async def test_closed_transition_also_surfaced(self) -> None:
        # Closed/locked transitions don't trigger the mr_merged signal,
        # but they still count as state changes for telemetry + column
        # refresh.
        patcher, _stub, _ch = _patch_forge_stub(_mr_response(ForgeMrState.CLOSED))
        with patcher, _patch_settings():
            result = await poll_task_mr_state(_task("open"))
        assert result.new_state == "closed"
        assert result.state_changed is True

    async def test_unspecified_state_treated_as_no_change(self) -> None:
        # Defensive: an adapter that returns UNSPECIFIED (enum default)
        # must not overwrite the stored state with empty.
        patcher, _stub, _ch = _patch_forge_stub(
            _mr_response(ForgeMrState.UNSPECIFIED),
        )
        with patcher, _patch_settings():
            result = await poll_task_mr_state(_task("open"))
        assert result.new_state == ""
        assert result.state_changed is False

    async def test_forge_outage_swallowed(self) -> None:
        patcher, _stub, ch = _patch_forge_stub(ConnectionError("forge 503"))
        with patcher, _patch_settings(), patch(
            "orchestrator_service.activities.task_mr_poll.logger",
        ) as mock_logger:
            result = await poll_task_mr_state(_task("open"))
        assert result.state_changed is False
        assert result.new_state == ""
        assert "forge 503" in result.error
        assert mock_logger.warning.called
        ch.close.assert_called_once()


# --------------------------- set_task_mr_after_poll ---------------------------


@pytest.mark.asyncio
class TestSetTaskMrAfterPoll:
    async def test_forwards_state_and_timestamp(self) -> None:
        patcher, stub, ch = _patch_state_stub(
            "set_task_mr",
            SetTaskMrResponse(updated=True),
        )
        with patcher, _patch_settings():
            ok = await set_task_mr_after_poll("t-1", "merged", 1_700_000_000)
        assert ok is True
        ch.close.assert_called_once()
        req = stub.set_task_mr.await_args.args[0]
        assert req.task_id == "t-1"
        assert req.mr_state == "merged"
        assert req.mr_last_polled_at == 1_700_000_000

    async def test_empty_state_only_stamps_timestamp(self) -> None:
        # SetTaskMR treats empty strings as "leave unchanged" — when the
        # sweep wants to touch only mr_last_polled_at (no-change poll),
        # we send mr_state="".
        patcher, stub, _ch = _patch_state_stub(
            "set_task_mr",
            SetTaskMrResponse(updated=True),
        )
        with patcher, _patch_settings():
            await set_task_mr_after_poll("t-1", "", 1_700_000_000)
        req = stub.set_task_mr.await_args.args[0]
        assert req.mr_state == ""
        assert req.mr_last_polled_at == 1_700_000_000

    async def test_deletion_race_returns_false(self) -> None:
        patcher, _stub, _ch = _patch_state_stub(
            "set_task_mr",
            SetTaskMrResponse(updated=False),
        )
        with patcher, _patch_settings():
            ok = await set_task_mr_after_poll("t-gone", "merged", 1_700_000_000)
        assert ok is False

    async def test_grpc_error_propagates(self) -> None:
        # State-service is source of truth — transient failures should
        # retry, so the activity must not swallow them.
        patcher, _stub, _ch = _patch_state_stub(
            "set_task_mr",
            RuntimeError("state down"),
        )
        with patcher, _patch_settings(), pytest.raises(
            RuntimeError, match="state down",
        ):
            await set_task_mr_after_poll("t-1", "merged", 1)
