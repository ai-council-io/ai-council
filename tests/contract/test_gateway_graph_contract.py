"""Pact contract tests: api-gateway → graph-service (stub)."""

from __future__ import annotations

import pytest


@pytest.mark.skip(reason="Requires Pact setup and service implementations")
class TestGatewayGraphContract:
    def test_gateway_can_query_graph(self):
        """Verify api-gateway's expectations of graph-service are met."""
        pass

    def test_gateway_can_upsert_node(self):
        pass
