"""A resolver that could not answer says nothing about the address it was asked about.

## The live failure this comes from

`ticket-source-poll` refused the `northwind-dwh` Redmine source on three sweeps out of
four, 2026-09-10, with `status: UNREACHABLE` and the operator-facing sentence
`Internal Server Error`. The real cause, from the ticketing-service log:

    OutboundUrlRefusedError: could not resolve 'redmine.example.net' ([Errno -3] Try again)

Errno -3 is `EAI_AGAIN` — "temporary failure in name resolution". The proof that it
was temporary sits in the SAME log, two lines above and one line below: httpx
resolved that exact host and got `HTTP/1.1 200 OK` both times.

## Two defects, both ours, and this file pins the first

1. **A transient resolver outage was reported as a refused address.** Refusing is
   correct — no evidence means no permission, and that is deliberate (see the
   guard's docstring). Reporting it as the SAME KIND of thing as "this host resolves
   to 10.0.0.1 and internal addresses are not fetched" is not: one is a policy
   decision about an address, the other is our own resolver failing for a second.
   The project's readiness convention names this exactly — *a distinguishable
   non-answer is not a failure; classify them apart, or the fix for a false green is
   a false red*. This was the false red.

2. The cause was destroyed on the way out of ticketing-service — pinned by
   `tests/unit/test_ticketing_service/test_a_refused_address_reaches_the_operator.py`.

Fail-closed is UNCHANGED by either fix: a name that will not resolve is still not
fetched. What changes is that the caller can tell "retry in a minute" from "your
configuration points somewhere we refuse", and the operator reads the difference.
"""
from __future__ import annotations

import socket

import pytest
from ai_council_shared.outbound_url import (
    OutboundUrlRefusedError,
    OutboundUrlUnresolvedError,
    assert_fetchable,
    check_outbound_url,
)


def _raises(exc: BaseException):  # noqa: ANN202
    def _resolver(_host: str) -> list[str]:
        raise exc

    return _resolver


_TEMPORARY = socket.gaierror(socket.EAI_AGAIN, "Temporary failure in name resolution")
#: The permanent counterpart, and the control for every assertion below: without it
#: a fix that called EVERY resolver failure temporary would pass this file.
_PERMANENT = socket.gaierror(socket.EAI_NONAME, "Name or service not known")


def test_a_temporary_resolver_failure_still_refuses_the_fetch() -> None:
    """Fail-closed is not what changes. This is the half that must NOT move.

    The guard's whole contract is that an address it could not evaluate is not
    fetched. A "fix" that let a `Try again` through would turn a one-second DNS
    hiccup into the one hole this module exists to close.
    """
    ok, reason = check_outbound_url(
        "https://rm.example.test/issues.json", resolver=_raises(_TEMPORARY),
    )

    assert ok is False
    assert "rm.example.test" in reason


def test_a_temporary_failure_is_raised_as_its_own_type() -> None:
    """So a caller can answer "retry" instead of "your address is rejected"."""
    with pytest.raises(OutboundUrlUnresolvedError) as caught:
        assert_fetchable(
            "https://rm.example.test/issues.json", resolver=_raises(_TEMPORARY),
        )

    assert "temporar" in caught.value.reason.lower(), (
        "the reason must say the resolver failed temporarily; an operator reading "
        "it decides whether to change configuration or to wait, and those are "
        f"opposite actions. Got: {caught.value.reason!r}"
    )


def test_the_new_type_is_still_a_refusal_so_no_caller_fails_open() -> None:
    """The load-bearing half of the design.

    Every existing site catches `OutboundUrlRefusedError`. If the temporary case
    were a sibling rather than a subclass, each of those sites would stop catching
    it — and an uncaught exception in a fetch path fails OPEN in exactly the places
    this guard protects.
    """
    assert issubclass(OutboundUrlUnresolvedError, OutboundUrlRefusedError)

    with pytest.raises(OutboundUrlRefusedError):
        assert_fetchable(
            "https://rm.example.test/issues.json", resolver=_raises(_TEMPORARY),
        )


def test_a_permanent_resolution_failure_is_not_dressed_as_temporary() -> None:
    """The control. Without it, "everything is temporary" passes every test above.

    `EAI_NONAME` means the name does not exist. Telling an operator to retry that
    forever is the mirror-image lie of the one being fixed here.
    """
    with pytest.raises(OutboundUrlRefusedError) as caught:
        assert_fetchable(
            "https://nope.example.test/issues.json", resolver=_raises(_PERMANENT),
        )

    assert not isinstance(caught.value, OutboundUrlUnresolvedError), (
        "a name that does not exist was classified as a temporary outage; the "
        "operator would be told to wait for a host that is never coming back"
    )


def test_a_policy_refusal_is_not_dressed_as_a_resolver_outage() -> None:
    """The second control, on the other axis: an internal address is a DECISION.

    It must keep its own sentence — the one naming the allowlist — because the
    action it asks for (add the host to `AI_COUNCIL_OUTBOUND_ALLOWED_INTERNAL`) is
    not "retry".
    """
    with pytest.raises(OutboundUrlRefusedError) as caught:
        assert_fetchable(
            "https://internal.example.test/x",
            resolver=lambda _host: ["10.1.2.3"],
            allowed_internal=[],
        )

    assert not isinstance(caught.value, OutboundUrlUnresolvedError)
    assert "AI_COUNCIL_OUTBOUND_ALLOWED_INTERNAL" in caught.value.reason
