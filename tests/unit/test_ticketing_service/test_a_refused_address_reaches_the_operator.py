"""The guard's sentence must survive the trip out of ticketing-service.

## What the operator actually saw

2026-09-10, `ticket-source-poll`, three sweeps out of four:

    {"status": "UNREACHABLE", "errors": ["Internal Server Error"], "ok": false}

while the service's own log carried the whole truth one layer down:

    OutboundUrlRefusedError: could not resolve 'redmine.example.net' ([Errno -3] Try again)

`build_adapter_of` raises, nothing catches it, grpclib turns an uncaught exception into
`UNKNOWN / Internal server error`, and the orchestrator faithfully records that. The
operator is handed the one sentence that names nothing and points nowhere — the exact
shape the project's `carry-the-cause-into-the-user-visible-failure-record` MUST
forbids, and the shape that made this take a log dive to diagnose.

Both halves matter and they are different:

* a REFUSED address is the caller's to fix — `FAILED_PRECONDITION`, and the sentence
  names the host, what it resolved to, and the env var that would permit it;
* an UNRESOLVED address is ours and transient — `UNAVAILABLE`, so a retry is the
  obvious reading rather than a configuration hunt.

Neither may be `UNKNOWN`: that status is for what we did not anticipate, and reaching
it should be a surprise.
"""
from __future__ import annotations

from typing import Any

import grpclib
import pytest
from ai_council_proto.ai_council.ticketing.v1 import (
    GetTicketRequest,
    ListChangedTicketsRequest,
)
from ai_council_proto.ai_council.ticketing.v1 import (
    TestConnectionRequest as ConnectionRequest,  # avoid pytest Test* collection
)
from ai_council_shared.outbound_url import (
    OutboundUrlRefusedError,
    OutboundUrlUnresolvedError,
)
from ticketing_service.credential_resolver import TicketCredential
from ticketing_service.servicer import TicketingServicer

_REFUSED = (
    "'neo4j' resolves to 172.30.1.5, an internal address, and the server does not "
    "fetch internal addresses by default. If this host is genuinely yours … add it "
    "to AI_COUNCIL_OUTBOUND_ALLOWED_INTERNAL"
)
_UNRESOLVED = (
    "could not resolve 'redmine.example.net' right now ([Errno -3] Try again). This is a "
    "TEMPORARY name-resolution failure …"
)


class _Resolver:
    # The resolver's own dataclass, not a lookalike: a field the servicer reads off it
    # (``account`` since Jira) cannot be missing here while present in production.
    async def resolve(self, _user_id: str, _provider: str) -> TicketCredential:
        return TicketCredential(base_url="https://rm.example.test", api_key="k")


def _servicer(
    raises: BaseException, monkeypatch: pytest.MonkeyPatch,
) -> TicketingServicer:
    """A servicer whose adapter factory refuses, exactly as the live guard does.

    `build_adapter_of` is patched where the servicer LOOKS IT UP, not where it is
    defined: `_adapter_for` calls the name bound in this module, so patching the
    factory module would leave that binding pointing at the real one and the test
    would pass against code that never ran.
    """
    svc = TicketingServicer(
        settings=object(),  # type: ignore[arg-type]
        state_client=object(),  # type: ignore[arg-type]
        resolver=_Resolver(),  # type: ignore[arg-type]
        http=object(),  # type: ignore[arg-type]
    )

    def _build(*_a: Any, **_k: Any) -> Any:
        raise raises

    monkeypatch.setattr("ticketing_service.servicer.build_adapter_of", _build)
    return svc


_CALLS = [
    (
        "list_changed_tickets",
        lambda: ListChangedTicketsRequest(
            user_id="u", provider="github", project_identifier="p",
        ),
    ),
    ("get_ticket", lambda: GetTicketRequest(
        user_id="u", provider="github", external_id="1",
    )),
    ("test_connection", lambda: ConnectionRequest(
        user_id="u", provider="github", project_identifier="p",
    )),
]


@pytest.mark.parametrize(("method", "make_request"), _CALLS)
@pytest.mark.asyncio
async def test_a_refused_address_travels_as_a_named_precondition(
    method: str, make_request: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every entry point, because the guard sits on the path each of them takes.

    Parametrised rather than written once: `_adapter_for` is shared, so a fix applied
    to one caller looks complete while the other two keep answering
    `Internal Server Error`.
    """
    svc = _servicer(OutboundUrlRefusedError(_REFUSED), monkeypatch)

    with pytest.raises(grpclib.GRPCError) as caught:
        await getattr(svc, method)(make_request())

    assert caught.value.status is grpclib.Status.FAILED_PRECONDITION, (
        f"{method} answered {caught.value.status}; a refused address is the caller's "
        "to fix and must not arrive as an anonymous server fault"
    )
    assert "AI_COUNCIL_OUTBOUND_ALLOWED_INTERNAL" in (caught.value.message or ""), (
        "the guard's own sentence — which names the host, what it resolved to and "
        "the env var that permits it — did not survive the hop; the operator gets "
        f"{caught.value.message!r}"
    )


@pytest.mark.parametrize(("method", "make_request"), _CALLS)
@pytest.mark.asyncio
async def test_a_temporary_resolver_outage_travels_as_unavailable(
    method: str, make_request: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The discriminating case: the same exception family, the opposite instruction.

    This is the one that actually fired in production. If both mapped to
    FAILED_PRECONDITION the operator would still be sent to check a correct URL —
    the fix would look done and change nothing about the sweep they were reading.
    """
    svc = _servicer(OutboundUrlUnresolvedError(_UNRESOLVED), monkeypatch)

    with pytest.raises(grpclib.GRPCError) as caught:
        await getattr(svc, method)(make_request())

    assert caught.value.status is grpclib.Status.UNAVAILABLE, (
        f"{method} answered {caught.value.status}; a resolver that did not answer is "
        "our transient outage, and calling it a precondition sends the operator to "
        "fix an address that was never wrong"
    )
    assert "redmine.example.net" in (caught.value.message or "")
    assert "TEMPORARY" in (caught.value.message or "")
