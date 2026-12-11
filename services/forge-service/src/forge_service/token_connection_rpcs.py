"""``ConnectWithToken`` (ADR-213).

A class of its own, mixed into `servicer.ForgeServicer` rather than written in it: that class
stands past the size limits (`tests/size_ratchet_baseline.json`), and a new RPC does not make it
longer. Thin, as every handler there: which road a forge is connected by is
`connection_roads`', and the checks before a token is stored are `token_connection`'s.
"""
from __future__ import annotations

from collections.abc import Mapping

import grpclib
from ai_council_proto.ai_council.forge.v1 import ConnectWithTokenRequest, ConnectWithTokenResponse

from forge_service.connection_roads import ConnectionRoad


class TokenConnectionRpcs:
    """The connect of a pasted token, over the servicer's roads."""

    _roads: Mapping[str, ConnectionRoad]

    async def connect_with_token(
        self, connect_with_token_request: ConnectWithTokenRequest,
    ) -> ConnectWithTokenResponse:
        req = connect_with_token_request
        road = self._roads.get(req.provider)
        if road is None:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                f"unknown provider {req.provider!r}; expected one of {sorted(self._roads)}",
            )
        return ConnectWithTokenResponse(connection=await road.connect_with_token(req))


__all__ = ["TokenConnectionRpcs"]
