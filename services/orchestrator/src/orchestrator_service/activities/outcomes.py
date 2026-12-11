"""Temporal activities for session outcome evaluation.

Phase 0.D activities used by ``EvaluateSessionOutcomesWorkflow`` and
``CheckReworkAfter24hWorkflow``. Each activity creates a short-lived
gRPC channel, calls the target service, and closes the channel —
following the same pattern as ``parse.py`` and ``rebind_conventions.py``.
"""
from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from typing import Any

from ai_council_shared.grpc_client import close_channel_safely, create_stub
from ai_council_shared.rework import rework_rate
from temporalio import activity

from orchestrator_service.config import settings

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Data transfer objects
# ---------------------------------------------------------------------------


@dataclass
class SessionInfo:
    """Closed session returned by find_closed_sessions_without_outcome."""

    session_id: str
    project_id: str
    user_id: str
    edited_files: list[str] = field(default_factory=list)
    last_activity_at: str = ""  # ISO-8601 string for Temporal serialisation
    ended_at: str = ""


@dataclass
class SmellDelta:
    """Result of compute_smell_delta — counts and FQN lists."""

    smells_before: int = 0
    smells_after: int = 0
    smells_introduced_fqns: list[str] = field(default_factory=list)
    smells_resolved_fqns: list[str] = field(default_factory=list)


@dataclass
class SessionOutcomeData:
    """Data to store as a session outcome via telemetry-service."""

    session_id: str
    smells_before: int = 0
    smells_after: int = 0
    smells_introduced_fqns: list[str] = field(default_factory=list)
    smells_resolved_fqns: list[str] = field(default_factory=list)
    reanalysis_duration_ms: int = 0


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


# ---------------------------------------------------------------------------
# Activities
# ---------------------------------------------------------------------------


@activity.defn
async def find_closed_sessions_without_outcome(
    max_sessions: int = 50,
) -> list[dict[str, Any]]:
    """Query telemetry-service for closed sessions missing an outcome.

    Returns a list of dicts (JSON-serialisable for Temporal) representing
    ``SessionInfo`` objects.
    """
    from ai_council_proto.ai_council.telemetry.v1 import (
        ListClosedSessionsWithoutOutcomeRequest,
        TelemetryServiceStub,
    )

    stub, channel = create_stub(TelemetryServiceStub, settings.telemetry_service_host)
    try:
        response = await stub.list_closed_sessions_without_outcome(
            ListClosedSessionsWithoutOutcomeRequest(max_sessions=max_sessions),
        )
        result: list[dict[str, Any]] = []
        for s in response.sessions:
            info = SessionInfo(
                session_id=s.session_id,
                project_id=s.project_id,
                user_id=s.user_id,
                edited_files=list(s.edited_files),
                last_activity_at=(
                    datetime.fromtimestamp(s.last_activity_at.seconds, tz=UTC).isoformat()
                    if s.last_activity_at and s.last_activity_at.seconds
                    else ""
                ),
                ended_at=(
                    datetime.fromtimestamp(s.ended_at.seconds, tz=UTC).isoformat()
                    if s.ended_at and s.ended_at.seconds
                    else ""
                ),
            )
            result.append(asdict(info))
        logger.info("Found %d closed sessions without outcome", len(result))
        return result
    except Exception:
        logger.exception("Failed to find closed sessions without outcome")
        raise
    finally:
        await close_channel_safely(channel)



@activity.defn
async def compute_smell_delta(
    project_id: str,
    edited_fqns: list[str],
) -> dict[str, Any]:
    """Query graph-service for smells on the edited files' FQNs.

    Since we do not have a pre-session snapshot, we use the v1
    approximation: ``smells_before=0``, ``smells_after=count`` for the
    first evaluation. The FQN lists are populated from the current
    graph state after reanalysis.

    Uses ``GetSmells`` which returns all project smells as JSON, then
    filters to those whose ``affected_entity`` matches ``edited_fqns``.
    """
    from ai_council_proto.ai_council.graph.v1 import (
        GraphServiceStub,
        ProjectRequest,
    )

    stub, channel = create_stub(GraphServiceStub, settings.graph_service_host)
    try:
        response = await stub.get_smells(
            ProjectRequest(project_id=project_id),
        )
        payload = json.loads(response.json_payload) if response.json_payload else {}
        # GetSmells returns {"smells": [...], "total": ..., "by_severity": ...}.
        # Tolerate a bare list too for forward/backward compatibility.
        smells_list = (
            payload.get("smells", [])
            if isinstance(payload, dict)
            else list(payload or [])
        )

        # ``edited_fqns`` is actually the set of file paths the session
        # edited (client_hook_event file_edit payloads, relative to project
        # root). ArchSmell.file_path is stored in the same relative form, so
        # attribute a smell to this session by matching on file_path. Its
        # affected entity FQNs (DETECTED_IN edges, else entity_fqn) are the
        # introduced set. (Previously this read a non-existent
        # ``affected_entity`` key while iterating the wrapper dict as if it
        # were a list, so the delta was silently always zero.)
        edited_paths = set(edited_fqns)
        matching_fqns: list[str] = []
        smells_on_edited_files = 0
        for smell in smells_list:
            if not isinstance(smell, dict):
                continue
            smell_path = smell.get("file_path") or ""
            if not smell_path or smell_path not in edited_paths:
                continue
            smells_on_edited_files += 1
            entities = smell.get("affected_entities") or []
            fqns = [e["fqn"] for e in entities if isinstance(e, dict) and e.get("fqn")]
            if not fqns and smell.get("entity_fqn"):
                fqns = [str(smell["entity_fqn"])]
            matching_fqns.extend(fqns)

        delta = SmellDelta(
            smells_before=0,
            smells_after=smells_on_edited_files,
            smells_introduced_fqns=sorted(set(matching_fqns)),
            smells_resolved_fqns=[],
        )
        logger.info(
            "Smell delta for project %s: %d smells on %d edited file(s)",
            project_id,
            smells_on_edited_files,
            len(edited_paths),
        )
        return asdict(delta)
    except Exception:
        logger.exception("Failed to compute smell delta for project %s", project_id)
        # Return zero delta on failure — non-fatal for the workflow
        return asdict(SmellDelta())
    finally:
        await close_channel_safely(channel)


@activity.defn
async def store_session_outcome(outcome: dict[str, Any]) -> None:
    """Store a session outcome via telemetry-service gRPC.

    ``outcome`` is a dict with keys matching ``SessionOutcome`` proto
    fields.
    """
    from ai_council_proto.ai_council.common.v1 import Timestamp
    from ai_council_proto.ai_council.telemetry.v1 import (
        SessionOutcome,
        StoreSessionOutcomeRequest,
        TelemetryServiceStub,
    )

    stub, channel = create_stub(TelemetryServiceStub, settings.telemetry_service_host)
    try:
        now = datetime.now(UTC)
        proto_outcome = SessionOutcome(
            session_id=str(outcome.get("session_id", "")),
            smells_before=int(outcome.get("smells_before", 0)),
            smells_after=int(outcome.get("smells_after", 0)),
            smells_introduced_fqns=list(outcome.get("smells_introduced_fqns") or []),
            smells_resolved_fqns=list(outcome.get("smells_resolved_fqns") or []),
            reanalysis_duration_ms=int(outcome.get("reanalysis_duration_ms", 0)),
            measured_at=Timestamp(seconds=int(now.timestamp())),
        )
        await stub.store_session_outcome(
            StoreSessionOutcomeRequest(outcome=proto_outcome),
        )
        logger.info(
            "Stored session outcome: session_id=%s",
            outcome.get("session_id"),
        )
    except Exception:
        logger.exception(
            "Failed to store session outcome: session_id=%s",
            outcome.get("session_id"),
        )
        raise
    finally:
        await close_channel_safely(channel)


@activity.defn
async def check_files_touched_again(
    session_id: str,
    edited_files: list[str],
    after_timestamp: str,
    before_timestamp: str,
) -> list[str]:
    """Check if any of the edited files were touched again after the session.

    Queries telemetry-service for file_edit events in the time window,
    excluding edits from the same session.
    """
    from ai_council_proto.ai_council.common.v1 import Timestamp
    from ai_council_proto.ai_council.telemetry.v1 import (
        FindFileEditsAfterSessionRequest,
        TelemetryServiceStub,
    )

    after_dt = datetime.fromisoformat(after_timestamp)
    before_dt = datetime.fromisoformat(before_timestamp)

    stub, channel = create_stub(TelemetryServiceStub, settings.telemetry_service_host)
    try:
        response = await stub.find_file_edits_after_session(
            FindFileEditsAfterSessionRequest(
                file_paths=edited_files,
                after=Timestamp(seconds=int(after_dt.timestamp())),
                before=Timestamp(seconds=int(before_dt.timestamp())),
                exclude_session_id=session_id,
            ),
        )
        files = list(response.files_touched)
        logger.info(
            "Rework check for session %s: %d/%d files touched again",
            session_id,
            len(files),
            len(edited_files),
        )
        return files
    except Exception:
        logger.exception(
            "Failed to check files touched again for session %s",
            session_id,
        )
        raise
    finally:
        await close_channel_safely(channel)


# The columns `update_rework_rate` writes, named once beside the code that writes them.
# `measured_at` and `session_id` travel on every outcome write and are not listed here.
REWORK_WRITE_FIELDS = (
    "files_touched_again_24h",
    "rework_rate",
    "rework_denominator",
)


@activity.defn
async def update_rework_rate(
    session_id: str,
    files_touched_again: list[str],
    total_files: int,
) -> None:
    """Update a session outcome with rework rate information.

    Re-stores the outcome with ``files_touched_again_24h`` and
    ``rework_rate`` populated.
    """
    from ai_council_proto.ai_council.common.v1 import Timestamp
    from ai_council_proto.ai_council.telemetry.v1 import (
        SessionOutcome,
        StoreSessionOutcomeRequest,
        TelemetryServiceStub,
    )

    rate = rework_rate(len(files_touched_again), total_files)

    stub, channel = create_stub(TelemetryServiceStub, settings.telemetry_service_host)
    try:
        now = datetime.now(UTC)
        # A PARTIAL write, and it has to say so. This message carries four fields and
        # proto3 defaults for the other fourteen — smells_after=0, total_mcp_calls=0 and
        # the rest — which the receiver cannot tell from measurements. Without the mask its
        # upsert writes those defaults over the smell delta the evaluation stored 24 hours
        # earlier, which is exactly how long ago that was.
        proto_outcome = SessionOutcome(
            session_id=session_id,
            files_touched_again_24_h=files_touched_again,
            # None travels: the column is nullable so that "not measurable" is storable,
            # and 0.0 is the healthiest value this metric can take.
            rework_rate=rate,
            rework_denominator=total_files,
            measured_at=Timestamp(seconds=int(now.timestamp())),
        )
        await stub.store_session_outcome(
            StoreSessionOutcomeRequest(
                outcome=proto_outcome,
                write_fields=list(REWORK_WRITE_FIELDS),
            ),
        )
        logger.info(
            "Updated rework rate for session %s: %s (%d/%d files)",
            session_id,
            "not measurable" if rate is None else f"{rate:.2f}",
            len(files_touched_again),
            total_files,
        )
    except Exception:
        logger.exception(
            "Failed to update rework rate for session %s",
            session_id,
        )
        raise
    finally:
        await close_channel_safely(channel)
