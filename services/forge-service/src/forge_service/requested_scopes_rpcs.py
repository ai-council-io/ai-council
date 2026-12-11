"""``GetRequestedScopes`` (ADR-213, ADR-230).

A class of its own, mixed into `servicer.ForgeServicer` rather than written in it: that class
stands past the size limits (`tests/size_ratchet_baseline.json`), and a new RPC does not make it
longer. Thin, as every handler there: which road a forge is connected by is `connection_roads`',
and what a road asks for is its forge's OAuth dialect.
"""
from __future__ import annotations

from collections.abc import Mapping

from ai_council_proto.ai_council.forge.v1 import (
    GetRequestedScopesRequest,
    GetRequestedScopesResponse,
)

from forge_service.connection_roads import ConnectionRoad
from forge_service.provider_table import ForgeTable


class RequestedScopesRpcs:
    """What a person is told to grant on the application they register, over the servicer's roads."""

    _roads: Mapping[str, ConnectionRoad]
    _forges: ForgeTable

    async def get_requested_scopes(
        self, get_requested_scopes_request: GetRequestedScopesRequest,
    ) -> GetRequestedScopesResponse:
        req = get_requested_scopes_request
        self._forges.refuse_unless_carried(req.provider)
        return GetRequestedScopesResponse(scopes=self._roads[req.provider].requested_scopes(req.instance_url))


__all__ = ["RequestedScopesRpcs"]
