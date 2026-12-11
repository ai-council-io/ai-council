"""The guarded chokepoints stay guarded (AM-1.6.c-2).

A user-supplied URL enters a service at one place per integration, and that place
is where it gets checked. Everything downstream — a forge's client, such as
`github/client.py` — receives an address that was already judged, which is why
those modules are legitimately unguarded and must not be made to re-check.

## Why this is not a broad "every module must call the guard" gate

That gate was measured before being written. Deriving "modules that build an
outgoing request from a `base_url`" produces 22 candidates, and most are correct
as they are: they take an already-validated URL from a chokepoint, or they talk to
internal infrastructure on purpose (the mermaid sidecar, the api-gateway, the
telemetry service). A gate firing on all 22 would be answered by adding 20
exemptions, and an exemption list that long is the trap this project has a
convention against — it stops being a decision and becomes a reflex.

So this pins the two things that are actually load-bearing: the chokepoints keep
their check, and the deliberate exemption keeps its stated reason.

## The rule this encodes, which is the real deliverable of item 116

Whether an outgoing URL needs the guard is decided by **who supplies it**, not by
the fact that it is fetched:

* **Per-user or per-project credential** — any authenticated user chooses the
  address. Reaching inside the network gains them something they do not have, so
  it is guarded. This is the forge `base_url` and the ticketing `base_url`.
* **Platform super-admin configuration whose target is internal by design** — the
  analysis-source URL (SonarQube) is provisioned by the paid stack as
  `http://sonarqube:9000`. Guarding it would break the turnkey install in order to
  protect against the one person who already owns the deployment. Deliberately
  exempt.
* **A fixed internal peer** — the mermaid sidecar, state-service, the gateway.
  Not user-supplied at all, so there is nothing to guard.
"""

from __future__ import annotations

from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]

#: The places a user-supplied URL first enters a service. Each must consult the
#: guard, and each is here because a user — not an operator — chooses the address.
CHOKEPOINTS = {
    "services/forge-service/src/forge_service/connection_test.py": (
        "probes a forge at a per-user base_url (forge_credential.base_url, ADR-062)"
    ),
    "services/ticketing-service/src/ticketing_service/factory.py": (
        "builds a ticket adapter for a per-user base_url (TicketCredential)"
    ),
    "services/forge-service/src/forge_service/token_connection.py": (
        "checks a pasted token at the instance a person names (ConnectWithToken, ADR-213)"
    ),
}


@pytest.mark.parametrize("path", sorted(CHOKEPOINTS))
def test_the_chokepoint_still_consults_the_guard(path: str) -> None:
    source = (REPO / path).read_text(encoding="utf-8")

    assert "outbound_url" in source, (
        f"{path} no longer imports the SSRF guard, and it {CHOKEPOINTS[path]}. "
        f"Removing the check here re-opens the whole integration, because every "
        f"module downstream trusts that this one already judged the address."
    )
    assert ("assert_fetchable" in source) or ("check_outbound_url" in source), (
        f"{path} imports the guard module but never calls it"
    )


@pytest.mark.parametrize("path", sorted(CHOKEPOINTS))
def test_the_chokepoint_checks_before_it_fetches(path: str) -> None:
    """A refusal issued after the request has already leaked the answer.

    The probe reports 200 / 401 / connection-error distinguishably, so the order
    is the whole protection, not a detail.
    """
    source = (REPO / path).read_text(encoding="utf-8")
    guard_at = min(
        (source.index(name) for name in ("assert_fetchable(", "check_outbound_url(")
         if name in source),
        default=-1,
    )
    assert guard_at >= 0

    for fetch in ("await http.get(", "await self._http.get(", "adapter_class("):
        if fetch in source:
            assert guard_at < source.index(fetch), (
                f"{path} performs {fetch!r} before consulting the guard"
            )


def test_every_service_that_consults_the_guard_receives_the_operators_allowlist() -> None:
    """An operator opens an internal forge or tracker through one variable — for every
    service that judges such an address, or the opening is a promise to some of them.

    The guard reads `AI_COUNCIL_OUTBOUND_ALLOWED_INTERNAL` from the process environment when
    a call site passes no allowlist of its own. A service whose compose entry does not pass
    the variable therefore refuses every internal address whatever the operator wrote:
    until 2026-09-29 ticketing-service was that service, so a Redmine or a GitHub Enterprise
    on a private network could not be bound as a ticket source while the same address,
    opened in the same `.env`, worked as a forge.

    The services are derived from the source (any call of the guard), not listed, so a
    service that starts to judge addresses later is held here without anyone remembering.
    """
    import yaml

    guard_calls = ("assert_fetchable(", "check_outbound_url(")
    services = sorted({
        path.relative_to(REPO / "services").parts[0]
        for path in (REPO / "services").glob("*/src/**/*.py")
        if any(call in path.read_text(encoding="utf-8") for call in guard_calls)
    })
    assert "ticketing-service" in services and "forge-service" in services, services

    compose = yaml.safe_load((REPO / "infrastructure/docker-compose.yml").read_text())
    missing = [
        service for service in services
        if "AI_COUNCIL_OUTBOUND_ALLOWED_INTERNAL"
        not in (compose["services"].get(service, {}).get("environment") or {})
    ]
    assert not missing, (
        f"{missing} judge user-supplied addresses but their compose entries do not pass "
        "AI_COUNCIL_OUTBOUND_ALLOWED_INTERNAL: an internal address the operator opened stays "
        "refused there. Add `AI_COUNCIL_OUTBOUND_ALLOWED_INTERNAL: "
        "${AI_COUNCIL_OUTBOUND_ALLOWED_INTERNAL:-}` to each."
    )
