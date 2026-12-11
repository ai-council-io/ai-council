"""Pact contract tests: api-gateway → rag-service (stub)."""

from __future__ import annotations

import pytest


@pytest.mark.skip(reason="Requires Pact setup and service implementations")
class TestGatewayRagContract:
    def test_gateway_can_query_rag(self):
        """Verify api-gateway's expectations of rag-service are met."""
        pass
