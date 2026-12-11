"""Per-op handler implementations for council-agent (T4.3+, ADR-025).

Each handler is a pure async function that takes its proto request type
plus dependency-injected paths/settings and returns a tuple of
``(response, error_message)``. The dispatcher composes the
``RpcResponse`` envelope around the handler's output.

This split keeps op bodies independently testable (mock subprocess,
mock filesystem) and decouples them from betterproto's oneof envelope
plumbing in the dispatcher itself.
"""
from __future__ import annotations
