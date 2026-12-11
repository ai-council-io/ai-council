"""Arms the never-awaited gate over the directory where the defect that
justified it is actually reproduced.

``test_grpc_clients.py::test_breaker_recovers_after_channel_heals`` drives
pybreaker's OPEN-state path, and pybreaker 1.4.1 answers a coroutine function
there by BUILDING a coroutine instead of calling the peer — see
:mod:`tests.unit.never_awaited_gate`. Without this file the gate would be armed
in two directories that merely must not regress, and absent from the one where
the production producer lives: a revert of ``breaker_precheck`` would raise the
warning again and the suite, as it ships, would stay green.

Measured before arming (2026-09-09): the directory is clean under both filters
forced — 1664 passed — so this costs nothing today and only refuses a
regression. Raised by the peer session ``ai-council-4f``.
"""

from __future__ import annotations

import pytest

from tests.unit.never_awaited_gate import arm_never_awaited_gate

# `__file__` is the gate's scope: a session hook is handed the whole run's items,
# so without it this arms every directory in the suite.
pytest_collection_modifyitems = arm_never_awaited_gate(__file__)

__all__ = ["pytest_collection_modifyitems"]


@pytest.fixture(autouse=True)
def _the_open_gateway(monkeypatch: pytest.MonkeyPatch) -> None:
    """`create_app()` here builds the open gateway, in the full tree too (ADR-230).

    The development environment installs the paid packages, so `load_extension` would hand
    `create_app` the paid gateway extension; these tests describe the open one. A test about an
    extension passes it to `create_app`, or patches `main.load_extension` itself.
    """
    from api_gateway import main

    monkeypatch.setattr(main, "load_extension", lambda _package, contract: contract())
