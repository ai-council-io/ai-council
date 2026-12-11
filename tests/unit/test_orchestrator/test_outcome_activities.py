"""Tests for outcome-related activities (phase 0.D).

Pattern: mock gRPC stubs and verify activity logic.
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from orchestrator_service.activities.outcomes import (
    check_files_touched_again,
    compute_smell_delta,
    find_closed_sessions_without_outcome,
    store_session_outcome,
    update_rework_rate,
)


class TestFindClosedSessionsWithoutOutcome:
    """Tests for the find_closed_sessions_without_outcome activity."""

    def test_importable(self) -> None:
        assert callable(find_closed_sessions_without_outcome)

    @pytest.mark.asyncio
    async def test_returns_sessions_from_telemetry_service(self) -> None:
        """Should call ListClosedSessionsWithoutOutcome and return dicts."""
        from ai_council_proto.ai_council.common.v1 import Timestamp
        from ai_council_proto.ai_council.telemetry.v1 import (
            ClosedSessionSummary,
            ListClosedSessionsWithoutOutcomeResponse,
        )

        mock_stub = AsyncMock()
        mock_stub.list_closed_sessions_without_outcome = AsyncMock(
            return_value=ListClosedSessionsWithoutOutcomeResponse(
                sessions=[
                    ClosedSessionSummary(
                        session_id="sess-1",
                        project_id="proj-1",
                        user_id="user-1",
                        started_at=Timestamp(seconds=1000000),
                        ended_at=Timestamp(seconds=1001000),
                        last_activity_at=Timestamp(seconds=1000900),
                        edited_files=["src/main.py", "src/utils.py"],
                    ),
                    ClosedSessionSummary(
                        session_id="sess-2",
                        project_id="proj-1",
                        user_id="user-2",
                        started_at=Timestamp(seconds=1002000),
                        ended_at=Timestamp(seconds=1003000),
                        last_activity_at=Timestamp(seconds=1002800),
                        edited_files=[],
                    ),
                ],
            ),
        )
        mock_channel = MagicMock()
        mock_channel.close = MagicMock()

        with (
            patch(
                "orchestrator_service.activities.outcomes.create_stub",
                return_value=(mock_stub, mock_channel),
            ) as mock_create_stub,
            patch(
                "orchestrator_service.activities.outcomes.settings",
            ) as mock_settings,
        ):
            mock_settings.telemetry_service_host = "telemetry-service:50058"
            result = await find_closed_sessions_without_outcome(50)

        from ai_council_proto.ai_council.telemetry.v1 import TelemetryServiceStub
        mock_create_stub.assert_called_once_with(TelemetryServiceStub, "telemetry-service:50058")
        assert len(result) == 2
        assert result[0]["session_id"] == "sess-1"
        assert result[0]["edited_files"] == ["src/main.py", "src/utils.py"]
        assert result[1]["session_id"] == "sess-2"
        assert result[1]["edited_files"] == []
        mock_channel.close.assert_called_once()

    @pytest.mark.asyncio
    async def test_raises_on_grpc_failure(self) -> None:
        """Should propagate exceptions from the gRPC call."""
        mock_channel = MagicMock()
        mock_channel.close = MagicMock()
        mock_stub = AsyncMock()
        mock_stub.list_closed_sessions_without_outcome = AsyncMock(
            side_effect=ConnectionError("unavailable"),
        )

        with (
            patch(
                "orchestrator_service.activities.outcomes.create_stub",
                return_value=(mock_stub, mock_channel),
            ),
            patch("orchestrator_service.activities.outcomes.settings") as mock_settings,
        ):
            mock_settings.telemetry_service_host = "telemetry-service:50058"
            with pytest.raises(ConnectionError, match="unavailable"):
                await find_closed_sessions_without_outcome(10)

        mock_channel.close.assert_called_once()


class TestComputeSmellDelta:
    """Tests for the compute_smell_delta activity."""

    def test_importable(self) -> None:
        assert callable(compute_smell_delta)

    @pytest.mark.asyncio
    async def test_returns_correct_delta(self) -> None:
        """Attribute smells to a session by file_path against the real
        GetSmells payload shape: ``{"smells": [{file_path, affected_entities,
        entity_fqn}], ...}``. Regression for the bug where the activity read
        a non-existent ``affected_entity`` key while iterating the wrapper
        dict as a list, making the delta silently always zero.
        """
        import json

        from ai_council_proto.ai_council.graph.v1 import DomainJsonResponse

        smells_payload = {
            "smells": [
                {
                    "type": "large_file",
                    "file_path": "src/main.py",
                    "affected_entities": [{"fqn": "pkg::file/src/main.py", "name": "main.py"}],
                    "entity_fqn": "pkg::file/src/main.py",
                },
                {
                    "type": "long_method",
                    "file_path": "src/utils.py",
                    "affected_entities": [
                        {"fqn": "pkg::function/src.utils.helper", "name": "helper"},
                    ],
                    "entity_fqn": "pkg::function/src.utils.helper",
                },
                {
                    # On a file the session did NOT edit → must be excluded.
                    "type": "god_class",
                    "file_path": "src/other.py",
                    "affected_entities": [{"fqn": "pkg::class/src.other.Other", "name": "Other"}],
                    "entity_fqn": "pkg::class/src.other.Other",
                },
            ],
            "total": 3,
            "by_severity": {"medium": 3},
        }

        mock_stub = AsyncMock()
        mock_stub.get_smells = AsyncMock(
            return_value=DomainJsonResponse(json_payload=json.dumps(smells_payload)),
        )
        mock_channel = MagicMock()
        mock_channel.close = MagicMock()

        with (
            patch(
                "orchestrator_service.activities.outcomes.create_stub",
                return_value=(mock_stub, mock_channel),
            ),
            patch("orchestrator_service.activities.outcomes.settings") as mock_settings,
        ):
            mock_settings.graph_service_host = "graph-service:50052"
            result = await compute_smell_delta(
                "proj-1",
                ["src/main.py", "src/utils.py"],
            )

        assert result["smells_before"] == 0
        # Two smells on the two edited files; the god_class on src/other.py
        # (not edited) is excluded.
        assert result["smells_after"] == 2
        assert set(result["smells_introduced_fqns"]) == {
            "pkg::file/src/main.py",
            "pkg::function/src.utils.helper",
        }
        assert result["smells_resolved_fqns"] == []
        mock_channel.close.assert_called_once()

    @pytest.mark.asyncio
    async def test_returns_zero_on_failure(self) -> None:
        """Should return zero delta when graph-service is unavailable."""
        mock_channel = MagicMock()
        mock_channel.close = MagicMock()
        mock_stub = AsyncMock()
        mock_stub.get_smells = AsyncMock(
            side_effect=ConnectionError("unavailable"),
        )

        with (
            patch(
                "orchestrator_service.activities.outcomes.create_stub",
                return_value=(mock_stub, mock_channel),
            ),
            patch("orchestrator_service.activities.outcomes.settings") as mock_settings,
        ):
            mock_settings.graph_service_host = "graph-service:50052"
            result = await compute_smell_delta("proj-1", ["src/main.py"])

        assert result["smells_before"] == 0
        assert result["smells_after"] == 0
        assert result["smells_introduced_fqns"] == []

    @pytest.mark.asyncio
    async def test_empty_smells_response(self) -> None:
        """Should handle empty smells list gracefully."""
        from ai_council_proto.ai_council.graph.v1 import DomainJsonResponse

        mock_stub = AsyncMock()
        mock_stub.get_smells = AsyncMock(
            return_value=DomainJsonResponse(
                json_payload='{"smells": [], "total": 0, "by_severity": {}}',
            ),
        )
        mock_channel = MagicMock()
        mock_channel.close = MagicMock()

        with (
            patch(
                "orchestrator_service.activities.outcomes.create_stub",
                return_value=(mock_stub, mock_channel),
            ),
            patch("orchestrator_service.activities.outcomes.settings") as mock_settings,
        ):
            mock_settings.graph_service_host = "graph-service:50052"
            result = await compute_smell_delta("proj-1", ["src/main.py"])

        assert result["smells_after"] == 0


class TestStoreSessionOutcome:
    """Tests for the store_session_outcome activity."""

    def test_importable(self) -> None:
        assert callable(store_session_outcome)

    @pytest.mark.asyncio
    async def test_calls_telemetry_service_correctly(self) -> None:
        """Should call StoreSessionOutcome with the correct proto."""
        mock_stub = AsyncMock()
        mock_stub.store_session_outcome = AsyncMock()
        mock_channel = MagicMock()
        mock_channel.close = MagicMock()

        outcome = {
            "session_id": "sess-1",
            "smells_before": 0,
            "smells_after": 3,
            "smells_introduced_fqns": ["smell-1", "smell-2", "smell-3"],
            "smells_resolved_fqns": [],
            "reanalysis_duration_ms": 5000,
        }

        with (
            patch(
                "orchestrator_service.activities.outcomes.create_stub",
                return_value=(mock_stub, mock_channel),
            ),
            patch("orchestrator_service.activities.outcomes.settings") as mock_settings,
        ):
            mock_settings.telemetry_service_host = "telemetry-service:50058"
            await store_session_outcome(outcome)

        mock_stub.store_session_outcome.assert_called_once()
        call_args = mock_stub.store_session_outcome.call_args
        request = call_args.args[0]
        assert request.outcome.session_id == "sess-1"
        assert request.outcome.smells_after == 3
        mock_channel.close.assert_called_once()

    @pytest.mark.asyncio
    async def test_raises_on_failure(self) -> None:
        """Should propagate exceptions from telemetry-service."""
        mock_channel = MagicMock()
        mock_channel.close = MagicMock()
        mock_stub = AsyncMock()
        mock_stub.store_session_outcome = AsyncMock(
            side_effect=ConnectionError("unavailable"),
        )

        with (
            patch(
                "orchestrator_service.activities.outcomes.create_stub",
                return_value=(mock_stub, mock_channel),
            ),
            patch("orchestrator_service.activities.outcomes.settings") as mock_settings,
        ):
            mock_settings.telemetry_service_host = "telemetry-service:50058"
            with pytest.raises(ConnectionError, match="unavailable"):
                await store_session_outcome({"session_id": "sess-1"})

        mock_channel.close.assert_called_once()


class TestCheckFilesTouchedAgain:
    """Tests for the check_files_touched_again activity."""

    def test_importable(self) -> None:
        assert callable(check_files_touched_again)

    @pytest.mark.asyncio
    async def test_returns_touched_files(self) -> None:
        """Should return files that were edited by another session."""
        from ai_council_proto.ai_council.telemetry.v1 import (
            FindFileEditsAfterSessionResponse,
        )

        mock_stub = AsyncMock()
        mock_stub.find_file_edits_after_session = AsyncMock(
            return_value=FindFileEditsAfterSessionResponse(
                files_touched=["src/main.py"],
            ),
        )
        mock_channel = MagicMock()
        mock_channel.close = MagicMock()

        with (
            patch(
                "orchestrator_service.activities.outcomes.create_stub",
                return_value=(mock_stub, mock_channel),
            ),
            patch("orchestrator_service.activities.outcomes.settings") as mock_settings,
        ):
            mock_settings.telemetry_service_host = "telemetry-service:50058"
            result = await check_files_touched_again(
                "sess-1",
                ["src/main.py", "src/utils.py"],
                "2026-04-09T10:00:00+00:00",
                "2026-04-10T10:00:00+00:00",
            )

        assert result == ["src/main.py"]
        mock_channel.close.assert_called_once()


class TestUpdateReworkRate:
    """Tests for the update_rework_rate activity."""

    def test_importable(self) -> None:
        assert callable(update_rework_rate)

    @pytest.mark.asyncio
    async def test_stores_rework_rate(self) -> None:
        """Should call StoreSessionOutcome with rework fields."""
        mock_stub = AsyncMock()
        mock_stub.store_session_outcome = AsyncMock()
        mock_channel = MagicMock()
        mock_channel.close = MagicMock()

        with (
            patch(
                "orchestrator_service.activities.outcomes.create_stub",
                return_value=(mock_stub, mock_channel),
            ),
            patch("orchestrator_service.activities.outcomes.settings") as mock_settings,
        ):
            mock_settings.telemetry_service_host = "telemetry-service:50058"
            await update_rework_rate(
                "sess-1",
                ["src/main.py"],
                2,
            )

        mock_stub.store_session_outcome.assert_called_once()
        call_args = mock_stub.store_session_outcome.call_args
        request = call_args.args[0]
        assert request.outcome.session_id == "sess-1"
        assert request.outcome.rework_rate == 0.5
        assert list(request.outcome.files_touched_again_24_h) == ["src/main.py"]
        mock_channel.close.assert_called_once()
