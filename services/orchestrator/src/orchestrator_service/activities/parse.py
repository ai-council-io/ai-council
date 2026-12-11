from __future__ import annotations

import logging
from typing import Any

from ai_council_proto.ai_council.parser.v1 import (
    ParseProjectRequest,
    ParserServiceStub,
)
from ai_council_shared.grpc_client import close_channel_safely, create_stub
from ai_council_shared.pacing import Paced
from temporalio import activity

from orchestrator_service.config import settings
from orchestrator_service.failure_messages import exception_said

logger = logging.getLogger(__name__)

#: How often a parse heartbeats at most. Once per streamed file overflowed the SDK's local
#: heartbeat queue (1 000) on a stream that never let the loop yield — the review load world's
#: 5 640 small files, ``asyncio.QueueFull`` in one second (ADR-169, `ai_council_shared.pacing`).
PARSE_BEAT_EVERY_S = 1.0


@activity.defn
async def parse_project(
    project_id: str,
    repository_url: str,
    languages: list[str],
) -> dict[str, Any]:
    """Activity: parse a project via parser-service.

    If *languages* is empty, the parser-service will receive an empty list
    and is expected to auto-detect languages from file extensions.
    """
    logger.info(
        "Starting parsing: project=%s, repo=%s, languages=%s",
        project_id, repository_url, languages,
    )

    # timeout=None: ParseProject is a long-lived server-streaming RPC (one
    # ParseProjectResponse per file over a whole tree) — a stub-level deadline
    # would cut the stream short. The activity is bounded by its own heartbeat
    # + Temporal start_to_close instead.
    stub, channel = create_stub(
        ParserServiceStub, settings.parser_service_host, timeout=None,
    )
    try:
        activity.heartbeat("Parsing started")
        beat = Paced(activity.heartbeat, every=PARSE_BEAT_EVERY_S)

        file_count = 0
        errors: list[str] = []
        async for response in stub.parse_project(
            ParseProjectRequest(
                project_path=repository_url,
                project_id=project_id,
                languages=languages,
            )
        ):
            file_count += 1
            if response.error_message:
                errors.append(response.error_message)
            beat(f"Parsing: {file_count} files")

        logger.info("Parsing completed for project %s: %d files", project_id, file_count)
        return {
            "success": True,
            "project_id": project_id,
            "file_count": file_count,
            "errors": errors,
        }
    except Exception as exc:
        logger.exception("Error parsing project %s", project_id)
        return {
            "success": False,
            "project_id": project_id,
            "error": exception_said(exc),
        }
    finally:
        await close_channel_safely(channel)
