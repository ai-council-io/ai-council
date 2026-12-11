"""See :mod:`tests.unit.never_awaited_gate` and :mod:`tests.unit.gateway_double`
for what these arm and what they cannot do."""

from __future__ import annotations

from tests.unit.gateway_double import undeclared_gateway_calls_are_failures
from tests.unit.never_awaited_gate import arm_never_awaited_gate

# `__file__` is the gate's scope: a session hook is handed the whole run's items,
# so without it this arms every directory in the suite.
pytest_collection_modifyitems = arm_never_awaited_gate(__file__)

__all__ = ["pytest_collection_modifyitems", "undeclared_gateway_calls_are_failures"]
