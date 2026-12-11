"""Tests for orchestrator activities — grpclib-based, no grpcio."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from ai_council_shared.grpc_client import deadline_for_budget
from orchestrator_service.activities.notify import publish_event
from orchestrator_service.activities.parse import parse_project
from orchestrator_service.activities.rebind_conventions import (
    REBIND_ACTIVITY_BUDGET_S,
    rebind_conventions,
)
from orchestrator_service.activities.rebind_knowledge import rebind_knowledge
from orchestrator_service.activities.update_progress import (
    create_analysis_job,
    update_job_progress,
)

from tests.unit.grpc_stub_seam import fake_create_stub


class TestActivitiesImport:
    """Verify activities are importable without grpcio."""

    def test_parse_project_importable(self) -> None:
        assert callable(parse_project)

    def test_publish_event_importable(self) -> None:
        assert callable(publish_event)

    def test_update_job_progress_importable(self) -> None:
        assert callable(update_job_progress)


class TestActivitiesNoGrpcio:
    """Verify grpcio is NOT imported in activities."""

    def test_parse_has_no_grpcio(self) -> None:
        import inspect
        source = inspect.getsource(parse_project)
        assert "import grpc\n" not in source
        assert "grpc.aio" not in source


# --- update_progress activity ---

class TestUpdateJobProgress:
    @pytest.mark.asyncio
    async def test_update_job_progress_success(self) -> None:
        mock_stub = AsyncMock()
        mock_stub.update_job_status = AsyncMock()
        mock_channel = MagicMock()
        mock_channel.close = MagicMock()

        with (
            patch(
                "orchestrator_service.activities.update_progress.create_stub",
                side_effect=fake_create_stub(
                    StateServiceStub=mock_stub,
                    channel=mock_channel,
                ),
            ),
        ):
            result = await update_job_progress(
                "job-123", "running", "analyzing", 0.5
            )

        assert result["success"] is True
        assert result["job_id"] == "job-123"
        mock_stub.update_job_status.assert_called_once()
        mock_channel.close.assert_called_once()

    @pytest.mark.asyncio
    async def test_update_job_progress_failure(self) -> None:
        mock_stub = AsyncMock()
        mock_stub.update_job_status = AsyncMock(side_effect=Exception("connection refused"))
        mock_channel = MagicMock()
        mock_channel.close = MagicMock()

        with (
            patch(
                "orchestrator_service.activities.update_progress.create_stub",
                side_effect=fake_create_stub(
                    StateServiceStub=mock_stub,
                    channel=mock_channel,
                ),
            ),
        ):
            result = await update_job_progress(
                "job-123", "running", "analyzing", 0.5
            )

        assert result["success"] is False
        assert "connection refused" in result["error"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("notices", "sent"),
        [
            (None, None),  # every running update: the job's notices are left as they are
            ([], []),  # a final update with nothing to say CLEARS what an earlier attempt left
            (["Knowledge bindings refreshed for 3 of 10 entries"],
             ["Knowledge bindings refreshed for 3 of 10 entries"]),
        ],
    )
    async def test_notices_travel_as_replace_or_not_at_all(
        self, notices: list[str] | None, sent: list[str] | None,
    ) -> None:
        """"No notices" and "not told" are two requests, and the wire keeps them apart.

        A running update must not wipe what the final one wrote on an earlier attempt, and the
        final one must be able to say "none" — so absence and an empty list may not collapse.
        """
        mock_stub = AsyncMock()
        mock_channel = MagicMock()
        with patch(
            "orchestrator_service.activities.update_progress.create_stub",
            side_effect=fake_create_stub(StateServiceStub=mock_stub, channel=mock_channel),
        ):
            await update_job_progress("job-1", "completed", "", 1.0, "", "", notices)

        request = mock_stub.update_job_status.await_args.args[0]
        if sent is None:
            assert request.notices is None
        else:
            assert request.notices is not None
            assert list(request.notices.items) == sent
        # Through the wire, not only the object: presence has to survive serialisation.
        decoded = type(request)().parse(bytes(request))
        assert (decoded.notices is None) is (sent is None)

    @staticmethod
    async def _write_through(side_effect: list[object]) -> tuple[dict[str, object], AsyncMock, MagicMock]:
        mock_stub = AsyncMock()
        mock_stub.update_job_status = AsyncMock(side_effect=side_effect)
        mock_channel = MagicMock()
        mock_channel.close = MagicMock()
        with patch(
            "orchestrator_service.activities.update_progress.create_stub",
            side_effect=fake_create_stub(StateServiceStub=mock_stub, channel=mock_channel),
        ):
            result = await update_job_progress("job-123", "completed", "", 1.0)
        return result, mock_stub, mock_channel

    @pytest.mark.asyncio
    async def test_a_restarting_state_service_does_not_lose_the_update(self) -> None:
        """The terminal write of an analysis must survive a state-service restart.

        2026-09-28 on the stand: an analysis finished three seconds after state-service was
        restarted, its `completed` write was refused, and the job row stayed `ANALYZING 89 %`
        while the workflow had ended. A refused connection is a peer coming back up; the write
        is asked again on a fresh channel, because the dead one would refuse forever.
        """
        refused = ConnectionRefusedError(111, "Connect call failed")
        result, stub, channel = await self._write_through([refused, refused, None])
        assert result["success"] is True, result
        assert stub.update_job_status.await_count == 3
        assert channel.close.call_count == 3, "every attempt opens and closes its own channel"

    @pytest.mark.asyncio
    async def test_a_state_service_that_stays_down_is_given_up_on_in_bounded_time(self) -> None:
        """Errors stay data: a peer that does not come back ends in `success: False` after the
        declared attempts — never a raise, which would fail the analysis over a progress row."""
        refused = ConnectionRefusedError(111, "Connect call failed")
        result, stub, _ = await self._write_through([refused] * 10)
        assert result["success"] is False
        assert stub.update_job_status.await_count == 4

    @pytest.mark.asyncio
    async def test_a_refusal_by_the_server_is_not_asked_again(self) -> None:
        """Control: only a transport failure or a server fault is retried — an answer about the
        request (NOT_FOUND: no such job) is final, and asking again changes nothing."""
        from grpclib.const import Status
        from grpclib.exceptions import GRPCError

        result, stub, _ = await self._write_through([GRPCError(Status.NOT_FOUND, "no job")])
        assert result["success"] is False
        assert stub.update_job_status.await_count == 1


# --- create_analysis_job activity ---

class TestCreateAnalysisJob:
    @pytest.mark.asyncio
    async def test_create_analysis_job_returns_new_job_id(self) -> None:
        mock_stub = AsyncMock()
        mock_stub.create_job = AsyncMock(
            return_value=MagicMock(job=MagicMock(id="job-777")),
        )
        mock_channel = MagicMock()
        mock_channel.close = MagicMock()

        with (
            patch(
                "orchestrator_service.activities.update_progress.create_stub",
                side_effect=fake_create_stub(
                    StateServiceStub=mock_stub,
                    channel=mock_channel,
                ),
            ),
        ):
            job_id = await create_analysis_job("proj-1")

        assert job_id == "job-777"
        assert mock_stub.create_job.call_args[0][0].project_id == "proj-1"
        mock_channel.close.assert_called_once()

    @pytest.mark.asyncio
    async def test_create_analysis_job_failure_returns_empty(self) -> None:
        mock_stub = AsyncMock()
        mock_stub.create_job = AsyncMock(side_effect=Exception("connection refused"))
        mock_channel = MagicMock()
        mock_channel.close = MagicMock()

        with (
            patch(
                "orchestrator_service.activities.update_progress.create_stub",
                side_effect=fake_create_stub(
                    StateServiceStub=mock_stub,
                    channel=mock_channel,
                ),
            ),
        ):
            job_id = await create_analysis_job("proj-1")

        assert job_id == ""
        mock_channel.close.assert_called_once()


# --- publish_event activity (with NATS mock) ---

class TestPublishEvent:
    @pytest.mark.asyncio
    async def test_publish_event_success(self) -> None:
        mock_nc = AsyncMock()
        mock_nc.publish = AsyncMock()
        mock_nc.drain = AsyncMock()
        mock_nc.is_connected = True
        mock_nc.close = AsyncMock()

        with patch("orchestrator_service.activities.notify.nats") as mock_nats:
            mock_nats.connect = AsyncMock(return_value=mock_nc)
            result = await publish_event("p1", "completed", [])

        assert result["success"] is True
        assert result["subject"] == "ai-council.analysis.completed"
        mock_nc.publish.assert_called_once()

    @pytest.mark.asyncio
    async def test_publish_event_nats_unavailable(self) -> None:
        with patch("orchestrator_service.activities.notify.nats") as mock_nats:
            mock_nats.connect = AsyncMock(side_effect=Exception("connection refused"))
            result = await publish_event("p1", "completed", [])

        # Should still return success (NATS is non-critical)
        assert result["success"] is True
        assert "warning" in result

    @pytest.mark.asyncio
    async def test_publish_event_payload(self) -> None:
        mock_nc = AsyncMock()
        mock_nc.publish = AsyncMock()
        mock_nc.drain = AsyncMock()
        mock_nc.is_connected = True
        mock_nc.close = AsyncMock()

        with patch("orchestrator_service.activities.notify.nats") as mock_nats:
            mock_nats.connect = AsyncMock(return_value=mock_nc)
            result = await publish_event("p1", "failed", ["error1"])

        assert result["payload"]["project_id"] == "p1"
        assert result["payload"]["event_type"] == "failed"
        assert result["payload"]["errors"] == ["error1"]


class TestRebindConventions:
    """Tests for rebind_conventions activity."""

    def test_importable(self) -> None:
        assert callable(rebind_conventions)

    @pytest.mark.asyncio
    async def test_parses_graph_service_host(self) -> None:
        """Should pass settings.graph_service_host to create_stub."""
        from ai_council_proto.ai_council.graph.v1 import GraphServiceStub

        mock_resp = MagicMock()
        mock_resp.json_payload = '{"conventions_processed": 3, "total_bindings": 10}'

        mock_stub = AsyncMock()
        mock_stub.rebind_conventions = AsyncMock(return_value=mock_resp)
        mock_channel = MagicMock()

        with (
            patch(
                "orchestrator_service.activities.rebind_conventions.create_stub",
                return_value=(mock_stub, mock_channel),
            ) as mock_create_stub,
            patch("orchestrator_service.activities.rebind_conventions.settings") as mock_settings,
        ):
            mock_settings.graph_service_host = "graph-service:50052"

            result = await rebind_conventions("project-123")

        mock_create_stub.assert_called_once_with(
            GraphServiceStub, "graph-service:50052",
            timeout=deadline_for_budget(REBIND_ACTIVITY_BUDGET_S),
        )
        assert result == {"conventions_processed": 3, "total_bindings": 10}
        mock_channel.close.assert_called_once()

    @pytest.mark.asyncio
    # The subject IS the swallow: the activity is asked to report zeros when
    # graph-service is down, and it logs the non-critical line while doing so.
    @pytest.mark.expects_swallowed_step
    async def test_returns_zeros_on_failure(self) -> None:
        """Should return zero counts when gRPC call fails."""
        mock_stub = AsyncMock()
        mock_stub.rebind_conventions = AsyncMock(
            side_effect=ConnectionError("unavailable"),
        )
        mock_channel = MagicMock()

        with (
            patch(
                "orchestrator_service.activities.rebind_conventions.create_stub",
                return_value=(mock_stub, mock_channel),
            ),
            patch("orchestrator_service.activities.rebind_conventions.settings") as mock_settings,
        ):
            mock_settings.graph_service_host = "graph-service:50052"

            result = await rebind_conventions("project-123")

        assert result == {"conventions_processed": 0, "total_bindings": 0}


class TestRebindKnowledge:
    """Tests for rebind_knowledge activity."""

    def test_importable(self) -> None:
        assert callable(rebind_knowledge)

    @pytest.mark.asyncio
    async def test_parses_graph_service_host(self) -> None:
        """Should pass settings.graph_service_host to create_stub."""
        from ai_council_proto.ai_council.graph.v1 import GraphServiceStub

        mock_resp = MagicMock()
        mock_resp.json_payload = '{"entries_processed": 5, "total_links": 12}'

        mock_stub = AsyncMock()
        mock_stub.rebind_knowledge = AsyncMock(return_value=mock_resp)
        mock_channel = MagicMock()

        with (
            patch(
                "orchestrator_service.activities.rebind_knowledge.create_stub",
                return_value=(mock_stub, mock_channel),
            ) as mock_create_stub,
            patch("orchestrator_service.activities.rebind_knowledge.settings") as mock_settings,
        ):
            mock_settings.graph_service_host = "graph-service:50052"

            result = await rebind_knowledge("project-123")

        mock_create_stub.assert_called_once_with(
            GraphServiceStub, "graph-service:50052",
            timeout=deadline_for_budget(REBIND_ACTIVITY_BUDGET_S),
        )
        assert result == {"entries_processed": 5, "total_links": 12}
        mock_channel.close.assert_called_once()

    @pytest.mark.asyncio
    # The subject IS the swallow: the activity is asked to report zeros when
    # graph-service is down, and it logs the non-critical line while doing so.
    @pytest.mark.expects_swallowed_step
    async def test_returns_zeros_on_failure(self) -> None:
        """Should return zero counts when gRPC call fails."""
        mock_stub = AsyncMock()
        mock_stub.rebind_knowledge = AsyncMock(
            side_effect=ConnectionError("unavailable"),
        )
        mock_channel = MagicMock()

        with (
            patch(
                "orchestrator_service.activities.rebind_knowledge.create_stub",
                return_value=(mock_stub, mock_channel),
            ),
            patch("orchestrator_service.activities.rebind_knowledge.settings") as mock_settings,
        ):
            mock_settings.graph_service_host = "graph-service:50052"

            result = await rebind_knowledge("project-123")

        assert result == {"entries_processed": 0, "total_links": 0}
