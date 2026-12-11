"""Combined build + stream activity for ``provider=local`` workspace tasks (ADR-033).

Replaces the two-activity sequence (``build_local_bundle`` then
``dispatch_streaming_to_agent``) the original ADR-033 plan called for.
The two-step shape had a fatal retry bug: the dispatch step's ``finally``
unconditionally unlinked the bundle file, so any transient transport
failure on attempt 1 left attempts 2-3 of the configured retry policy
hitting an empty path → workflow abandoned on the first blip.

Combining both into a single activity ties the bundle's lifecycle to
the consuming dispatch.  Each retry rebuilds the bundle from the host
working tree (the authoritative source — Council never persisted the
prior attempt's bundle, and the working tree is presumed stable for
the lifetime of one task creation).  Any individual activity attempt
either succeeds, or fails after cleaning up its own bundle, with no
state leaking between retries.

Wire shape stays the same as the prior dispatch activity: leading
``DispatchStreamingFrame.request`` carrying the ``RpcRequest`` envelope,
followed by ``DispatchStreamingFrame.chunk`` frames carrying 1 MiB
slices of the bundle, terminated by ``chunk{eof=true}``.  agent-gateway
forwards each chunk as ``CouncilMessage(bundle_chunk=...)`` onto the
agent's reverse-connect stream.

Errors-as-data: agent-side failures ride in ``RpcResponse.error``
exactly like the unary ``dispatch_to_agent``.  Bundle-build failures
(bad branch, corrupt repo) become activity-level failures that the
workflow translates to ``abandoned`` — they are NOT retried because a
retry would just rebuild the same broken bundle.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Final

from ai_council_proto.ai_council.agent.v1 import RpcRequest
from ai_council_proto.ai_council.agent_gateway.v1 import (
    AgentGatewayServiceStub,
    DispatchStreamingChunk,
    DispatchStreamingFrame,
    DispatchStreamingRequest,
)
from ai_council_shared.grpc_client import close_channel_safely, create_stub
from pydantic import ValidationError
from temporalio import activity

from orchestrator_service.activities.build_local_bundle import (
    BuildLocalBundleResult,
    build_local_bundle,
)
from orchestrator_service.activities.dispatch_agent import (
    DispatchToAgentResult,
)
from orchestrator_service.config import settings

logger = logging.getLogger(__name__)


# 1 MiB per gRPC frame — well under the default 4 MiB max-message size,
# leaves headroom for proto envelope overhead, and matches the "small
# enough not to hold a whole bundle in RAM, large enough not to spam
# the wire" sweet spot.
_CHUNK_BYTES: Final[int] = 1 * 1024 * 1024

# Heartbeat cadence — same as the unary dispatch activity.  Streaming a
# multi-hundred-MB bundle is the longest single-RPC operation in the
# task lifecycle path; heartbeats keep Temporal from killing us mid-flight.
_HEARTBEAT_INTERVAL_SECONDS: Final[float] = 5.0


@activity.defn
async def dispatch_local_bundle(
    vm_id: str,
    rpc_request_json: str,
    repository_url: str,
    branch: str,
    agent_timeout_seconds: int = 0,
) -> DispatchToAgentResult:
    """Build a git bundle of ``<repository_url>@<branch>`` and stream it to the agent.

    ``rpc_request_json`` MUST decode to an ``RpcRequest`` whose oneof is
    ``fetch_local_bundle``.  The activity does not enforce the branch —
    proto already does, and the agent's handler match arm rejects
    anything else.

    Each attempt:
    1. Validate inputs + that ``repository_url`` is under
       ``settings.projects_dir``.
    2. Run ``git bundle create`` into a fresh tempfile.
    3. Open the gateway client-stream, ship leading frame + 1 MiB chunks
       + EOF, await the agent's terminal ``RpcResponse``.
    4. Unconditionally unlink the tempfile in ``finally``.

    On retry the entire sequence runs again — including a fresh
    ``git bundle create`` — so a transient transport failure does not
    permanently kill the task.
    """
    if not vm_id:
        raise ValueError("vm_id is required")
    if not rpc_request_json:
        raise ValueError("rpc_request_json is required")
    if not repository_url:
        raise ValueError("repository_url is required")
    if not branch:
        raise ValueError("branch is required")

    try:
        payload = json.loads(rpc_request_json)
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise ValueError(f"invalid rpc_request_json: {exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError("invalid rpc_request_json: expected JSON object")
    try:
        rpc_request = RpcRequest.from_dict(payload)
    except ValidationError as exc:
        raise ValueError(f"invalid rpc_request_json: {exc}") from exc
    if not rpc_request.request_id:
        raise ValueError(
            "rpc_request_json.request_id is required — caller must mint a "
            "unique id before dispatch (T3.6.d contract)",
        )

    repo_path = Path(repository_url).resolve()
    try:
        repo_path.relative_to(settings.projects_dir.resolve())
    except ValueError as exc:
        raise ValueError(
            f"repository_url {repository_url!r} resolves outside "
            f"projects_dir {settings.projects_dir}",
        ) from exc
    if not repo_path.exists():
        raise ValueError(
            f"repository directory does not exist: {repo_path} — "
            "check projects_dir mount",
        )

    bundle_path = ""
    # timeout=None: DispatchStreamingToAgent is a client-streaming upload of a
    # whole git bundle (chunked) — a stub-level deadline would abort a large /
    # slow upload mid-flight. The activity heartbeats during the upload and is
    # bounded by Temporal's start_to_close instead.
    stub, channel = create_stub(
        AgentGatewayServiceStub, settings.agent_gateway_host, timeout=None,
    )
    heartbeater = asyncio.create_task(_heartbeat_loop(rpc_request.request_id))
    try:
        bundle: BuildLocalBundleResult = await build_local_bundle(
            repo_path, branch,
        )
        if bundle.error:
            # Bundle-build failures are operator-environment issues
            # (branch missing, repo corrupt, shallow clone, disk full).
            # Rebuilding on retry would surface the same error.  Returned
            # as data so the workflow abandons the task with this message —
            # in ``council_error``: nothing was sent, the agent did not fail.
            return DispatchToAgentResult(
                rpc_response_json="", error="",
                council_error=f"bundle build: {bundle.error}",
            )
        bundle_path = bundle.bundle_path
        logger.info(
            "dispatch_local_bundle: built bundle for %s branch=%s "
            "size=%d head=%s",
            repo_path, branch, bundle.size_bytes, bundle.head_sha,
        )

        async def frame_iter() -> AsyncIterator[DispatchStreamingFrame]:
            yield DispatchStreamingFrame(
                request=DispatchStreamingRequest(
                    vm_id=vm_id,
                    rpc_request=rpc_request,
                    timeout_seconds=agent_timeout_seconds,
                ),
            )
            try:
                with open(bundle_path, "rb") as fh:
                    while True:
                        data = fh.read(_CHUNK_BYTES)
                        if not data:
                            break
                        yield DispatchStreamingFrame(
                            chunk=DispatchStreamingChunk(data=data),
                        )
            except OSError as exc:
                yield DispatchStreamingFrame(
                    chunk=DispatchStreamingChunk(
                        eof=True,
                        error=f"council-side bundle read failed: {exc}",
                    ),
                )
                return
            yield DispatchStreamingFrame(
                chunk=DispatchStreamingChunk(eof=True),
            )

        resp = await stub.dispatch_streaming_to_agent(frame_iter())
    finally:
        heartbeater.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await heartbeater
        await close_channel_safely(channel)
        if bundle_path:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(bundle_path)

    rpc_response = resp.rpc_response
    return DispatchToAgentResult(
        rpc_response_json=rpc_response.to_json(),
        error=rpc_response.error,
    )


async def _heartbeat_loop(request_id: str) -> None:
    """Emit ``activity.heartbeat()`` while the streaming dispatch awaits.

    Mirror of ``dispatch_agent._heartbeat_loop`` — kept as a sibling
    rather than DRY'd out because the two activities have independent
    lifecycles and any future divergence (e.g. richer streaming
    heartbeat payload with bytes-shipped progress) belongs here, not
    at the unary surface.
    """
    try:
        while True:
            await asyncio.sleep(_HEARTBEAT_INTERVAL_SECONDS)
            try:
                activity.heartbeat(request_id)
            except Exception:  # noqa: BLE001
                logger.debug(
                    "activity.heartbeat() failed; continuing",
                    extra={"request_id": request_id},
                )
    except asyncio.CancelledError:
        raise
