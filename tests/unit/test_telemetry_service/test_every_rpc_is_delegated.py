"""Every telemetry RPC must be wired through the composite servicer.

`TelemetryServicer` implements `TelemetryServiceBase` by delegating each RPC BY NAME to
one of four handler classes. Adding a handler method without adding the delegating
method leaves the RPC genuinely absent — the base class answers UNIMPLEMENTED — while
everything around it looks healthy.

That is not hypothetical. AM-2.3.b shipped exactly this defect: the handler for
`RollupKnowledgeAccess` existed, the Temporal schedule was created, the startup log said
so, and the first fire failed. It was caught only because someone triggered the schedule
by hand instead of trusting the log, and the entry written afterwards says the lesson
plainly: a creation log line proves a schedule exists, never that what it starts can run.

The expectation is derived from the generated proto base, not restated here, so an RPC
added next year is covered without anyone remembering this file.
"""

from __future__ import annotations

import inspect

import pytest
from ai_council_proto.ai_council.telemetry.v1 import TelemetryServiceBase
from ai_council_telemetry.servicer import TelemetryServicer


def _rpc_names() -> list[str]:
    """The service's RPCs, as the generated base declares them."""
    return sorted(
        name
        for name, member in vars(TelemetryServiceBase).items()
        if not name.startswith("_") and inspect.iscoroutinefunction(member)
    )


def test_the_rpc_roster_is_not_empty() -> None:
    """A parametrised gate over an empty roster is a green test that checks nothing."""
    assert len(_rpc_names()) > 10, (
        "the proto base exposes almost no coroutines — the introspection below is "
        "looking at the wrong thing and would pass no matter what the servicer does"
    )


@pytest.mark.parametrize("rpc_name", _rpc_names())
def test_the_servicer_delegates_the_rpc(rpc_name: str) -> None:
    assert rpc_name in vars(TelemetryServicer), (
        f"{rpc_name} is declared in the proto but has no delegating method on "
        f"TelemetryServicer, so the base class will answer UNIMPLEMENTED. A handler "
        f"method alone does not make an RPC exist."
    )
