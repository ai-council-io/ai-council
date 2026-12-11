"""A per-user ticket URL is the same exposure as a per-user forge URL (AM-1.6.c-2).

`TicketCredential.base_url` is resolved per user from state-service, so any
authenticated user chooses an address that ticketing-service then fetches with
their API key attached. That is the trust boundary the forge probe had, and it
gets the same guard.

The check sits in `build_adapter_of` on purpose (`build_adapter` reaches it too). It is the
one place every adapter passes through, an extension's included, so a ticket system added
later inherits the guard without its author having to know it exists. Putting the check in each
adapter instead would make correctness depend on each new provider
remembering, which is the failure mode this project already has a rule against.

Note what is deliberately NOT guarded, because the distinction is the whole point:
the analysis-source URL (SonarQube) is settable only by the platform super-admin
and is *supposed* to point at internal infrastructure — the bundled
`http://sonarqube:9000` that the paid stack provisions. Guarding it would break the
turnkey install to protect against the one person who already owns the deployment.
The question is never "is this URL fetched" but "who supplies it, and does
reaching inside gain them anything they do not already have".
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from ticketing_service.credential_resolver import TicketCredential
from ticketing_service.factory import build_adapter


def _resolver(mapping: dict[str, list[str]]):
    def resolve(host: str) -> list[str]:
        if host not in mapping:
            msg = f"unknown host {host}"
            raise OSError(msg)
        return mapping[host]

    return resolve


INTERNAL = _resolver({"neo4j": ["172.18.0.5"], "github.internal": ["10.1.2.3"]})
PUBLIC = _resolver({"tickets.example.com": ["93.184.216.34"]})


def test_an_internal_ticket_url_is_refused() -> None:
    with pytest.raises(Exception) as exc:  # noqa: PT011 — the type is asserted below
        build_adapter(
            "github",
            http=MagicMock(), credential=TicketCredential("http://neo4j:7474", "k"),
            resolver=INTERNAL,
        )

    assert "OutboundUrlRefused" in type(exc.value).__name__


def test_the_refusal_names_the_address_and_the_way_to_permit_it() -> None:
    with pytest.raises(Exception) as exc:  # noqa: PT011
        build_adapter(
            "github",
            http=MagicMock(), credential=TicketCredential("https://github.internal", "k"),
            resolver=INTERNAL,
        )

    message = str(exc.value)
    assert "10.1.2.3" in message
    assert "AI_COUNCIL_OUTBOUND_ALLOWED_INTERNAL" in message


def test_an_allowlisted_internal_tracker_is_built() -> None:
    """GitHub Enterprise on a private network is a normal deployment."""
    adapter = build_adapter(
        "github",
        http=MagicMock(), credential=TicketCredential("https://github.internal", "k"),
        resolver=INTERNAL,
        allowed_internal=frozenset({"10.0.0.0/8"}),
    )

    assert adapter is not None


def test_a_public_tracker_is_built() -> None:
    adapter = build_adapter(
        "github",
        http=MagicMock(), credential=TicketCredential("https://tickets.example.com", "k"),
        resolver=PUBLIC,
    )

    assert adapter is not None


def test_an_unknown_provider_is_still_refused_before_the_url_is_judged() -> None:
    """Order matters: an unknown provider must not depend on DNS to be rejected.

    Judging the URL first would make an unknown provider's answer depend on
    whether its address happened to resolve — a confusing failure for a plain
    configuration mistake.
    """
    assert (
        build_adapter(
            "youtrack", http=MagicMock(), credential=TicketCredential("http://neo4j:7474", "k"),
            resolver=INTERNAL,
        )
        is None
    )
