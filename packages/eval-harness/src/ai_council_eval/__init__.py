"""Retrieval-quality benchmark harness (AM-8).

Deliberately outside `packages/shared`: this is measurement tooling, not code any service
runs. Shipping it in service images would put a benchmark in production.
"""

from __future__ import annotations
