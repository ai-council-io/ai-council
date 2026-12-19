"""Platform-wide DNS diagnostics. The gateway authorizes the platform administrator."""

from __future__ import annotations

import logging

from ai_council_proto.ai_council.forge.v1 import (
    CheckForgeDestinationsRequest,
    CheckForgeDestinationsResponse,
)
from ai_council_proto.ai_council.state.v1 import ListForgeDestinationsRequest, StateServiceStub
from ai_council_shared.grpc_client import close_channel_safely, create_stub
from grpclib import GRPCError, Status
from grpclib.exceptions import StreamTerminatedError

from forge_service.config import settings
from forge_service.forge_build import ForgeBuild
from forge_service.forge_preflight import diagnose
from forge_service.provider_table import ForgeTable

logger = logging.getLogger(__name__)


class ForgePreflightRpcs:
    _forges: ForgeTable

    async def check_forge_destinations(
        self, _request: CheckForgeDestinationsRequest,
    ) -> CheckForgeDestinationsResponse:
        state, channel = create_stub(
            StateServiceStub, f"{settings.state_service_host}:{settings.state_service_port}", timeout=None,
        )
        try:
            pages = state.list_forge_destinations(ListForgeDestinationsRequest())
            return await diagnose(ForgeBuild(settings, self._forges), pages)
        except (OSError, GRPCError, StreamTerminatedError) as exc:
            logger.warning("ListForgeDestinations call to state-service failed", exc_info=True)
            raise GRPCError(Status.UNAVAILABLE, "Forge inventory unavailable") from exc
        finally:
            await close_channel_safely(channel)
