"""analysis-worker's plumbing for the shared stored-connection reader.

The rule — four outcomes, "could not read" is never "absent" — lives once in
:mod:`ai_council_plugins.providers.connection_store`, shared with scan-service.
This module only supplies analysis-worker's own state-service stub.
"""

from __future__ import annotations

from collections.abc import Iterable

from ai_council_plugins.providers.connection_store import (
    StoredConnection,
)
from ai_council_plugins.providers.connection_store import (
    read_source_connections as _read_with,
)
from ai_council_proto.ai_council.state.v1 import (
    GetSystemConfigRequest,
    GetSystemConfigResponse,
    StateServiceStub,
)
from ai_council_shared.grpc_client import close_channel_safely, create_stub

from analysis_worker.config import settings


async def read_source_connections(source_ids: Iterable[str]) -> list[StoredConnection]:
    """Read every source in ``source_ids`` over one state-service channel."""
    stub, channel = create_stub(StateServiceStub, settings.state_service_host)

    async def fetch(key: str) -> GetSystemConfigResponse:
        return await stub.get_system_config(GetSystemConfigRequest(key=key))

    try:
        return await _read_with(source_ids, fetch=fetch)
    finally:
        await close_channel_safely(channel)
