"""Tests for resolve_authors_to_emails activity (P0.3.c).

The activity maps author UUIDs → emails in one gRPC round-trip via
state-service's BatchGetUsers. Per export-format §4.authors, resolution
failures degrade to ``email=""`` in the envelope — the activity returns an
empty mapping for the offending IDs (or an empty dict on gRPC failure) so
the convention/knowledge mutation itself is never blocked.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from ai_council_proto.ai_council.state.v1 import (
    BatchGetUsersResponse,
    UserInfo,
)
from orchestrator_service.activities.resolve_authors import resolve_authors_to_emails


def _user(uid: str, email: str) -> UserInfo:
    return UserInfo(id=uid, email=email, name=email.split("@", 1)[0])


def _patch_batch_get_users(response_or_exc: object):
    mock_stub = AsyncMock()
    if isinstance(response_or_exc, BaseException):
        mock_stub.batch_get_users = AsyncMock(side_effect=response_or_exc)
    else:
        mock_stub.batch_get_users = AsyncMock(return_value=response_or_exc)
    mock_channel = MagicMock()
    return (
        patch(
            "orchestrator_service.activities.resolve_authors.create_stub",
            return_value=(mock_stub, mock_channel),
        ),
        mock_stub,
        mock_channel,
    )


@pytest.mark.asyncio
class TestResolveAuthors:
    async def test_empty_input_skips_rpc_and_returns_empty(self) -> None:
        patcher, stub, ch = _patch_batch_get_users(
            BatchGetUsersResponse(users=[]),
        )
        with patcher:
            result = await resolve_authors_to_emails([])
        assert result == {}
        stub.batch_get_users.assert_not_awaited()
        ch.close.assert_not_called()

    async def test_happy_path_maps_uuid_to_email(self) -> None:
        patcher, stub, ch = _patch_batch_get_users(
            BatchGetUsersResponse(
                users=[
                    _user("u1", "a@example.com"),
                    _user("u2", "b@example.com"),
                ],
            ),
        )
        with patcher, patch(
            "orchestrator_service.activities.resolve_authors.settings",
        ) as mock_settings:
            mock_settings.state_service_host = "state-service:50054"
            result = await resolve_authors_to_emails(["u1", "u2"])

        assert result == {"u1": "a@example.com", "u2": "b@example.com"}
        ch.close.assert_called_once()
        req = stub.batch_get_users.await_args.args[0]
        assert list(req.ids) == ["u1", "u2"]

    async def test_partial_miss_omits_unresolved_ids(self) -> None:
        """Missing user IDs drop out of the result dict.

        ``envelope.py::build_export_envelope`` fills ``email=""`` for any
        author UUID absent from the resolver output, so the activity itself
        must not fabricate entries.
        """
        patcher, *_ = _patch_batch_get_users(
            BatchGetUsersResponse(users=[_user("u1", "a@example.com")]),
        )
        with patcher, patch(
            "orchestrator_service.activities.resolve_authors.settings",
        ) as mock_settings:
            mock_settings.state_service_host = "state-service:50054"
            result = await resolve_authors_to_emails(["u1", "u-missing"])

        assert result == {"u1": "a@example.com"}
        assert "u-missing" not in result

    async def test_grpc_failure_degrades_to_empty_dict(self) -> None:
        """gRPC transport failures must not block the triggering mutation.

        Spec §4.authors: resolution failures → envelope emits
        ``email=""`` entries — never a workflow-level error. The activity
        swallows the exception after logging a warning.
        """
        patcher, _stub, ch = _patch_batch_get_users(ConnectionError("grpc down"))
        with patcher, patch(
            "orchestrator_service.activities.resolve_authors.settings",
        ) as mock_settings, patch(
            "orchestrator_service.activities.resolve_authors.logger",
        ) as mock_logger:
            mock_settings.state_service_host = "state-service:50054"
            result = await resolve_authors_to_emails(["u1", "u2"])

        assert result == {}
        ch.close.assert_called_once()
        # The cause travels with its traceback: a refusal of the request (defect f11e9d32,
        # ``invalid UUID 'curator'``) is not an unreachable service and must not read as one.
        mock_logger.warning.assert_called_once()
        assert mock_logger.warning.call_args.kwargs.get("exc_info") is True
        assert "unreachable" not in mock_logger.warning.call_args.args[0]

    async def test_deduplicates_before_rpc(self) -> None:
        patcher, stub, _ch = _patch_batch_get_users(
            BatchGetUsersResponse(users=[_user("u1", "a@example.com")]),
        )
        with patcher, patch(
            "orchestrator_service.activities.resolve_authors.settings",
        ) as mock_settings:
            mock_settings.state_service_host = "state-service:50054"
            result = await resolve_authors_to_emails(["u1", "u1", "u1"])

        assert result == {"u1": "a@example.com"}
        forwarded = list(stub.batch_get_users.await_args.args[0].ids)
        assert forwarded == ["u1"]
