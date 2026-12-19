"""Source checks for the ticketing factory and delivery of the outbound allowlist.

Forge clients are exercised through the open and EE registration tests.
Operator-managed internal analysis sources and fixed internal peers are outside this gate.
"""

from __future__ import annotations

from pathlib import Path

REPO = Path(__file__).resolve().parents[3]

GUARD_CALLS = ("assert_fetchable(", "check_outbound_url(", "resolve_outbound_url(")
TICKETING_FACTORY = "services/ticketing-service/src/ticketing_service/factory.py"


def test_ticketing_factory_consults_the_guard_before_building_an_adapter() -> None:
    source = (REPO / TICKETING_FACTORY).read_text(encoding="utf-8")
    assert "outbound_url" in source
    checks = [source.index(call) for call in GUARD_CALLS if call in source]
    assert checks, "The ticketing factory must check user-supplied addresses"
    assert min(checks) < source.index("adapter_class(")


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

    services = sorted({
        path.relative_to(REPO / "services").parts[0]
        for path in (REPO / "services").glob("*/src/**/*.py")
        if any(call in path.read_text(encoding="utf-8") for call in GUARD_CALLS)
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
