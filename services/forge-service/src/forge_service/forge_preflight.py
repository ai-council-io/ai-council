"""DNS and outbound policy only. Does not connect, test TLS, proxies or credentials."""

from __future__ import annotations

import asyncio
import base64
import sys
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from urllib.parse import urlsplit

from ai_council_proto.ai_council.forge.v1 import (
    CheckForgeDestinationsResponse,
    ForgeDestinationCheck,
)
from ai_council_proto.ai_council.state.v1 import ForgeDestination, ListForgeDestinationsResponse
from ai_council_shared.extensions import load_extension
from ai_council_shared.forge_destination import forge_origin
from ai_council_shared.outbound_url import (
    OutboundUrlRefusedError,
    OutboundUrlUnresolvedError,
    resolve_outbound_url,
)

from forge_service.config import settings
from forge_service.extension import ForgeExtension
from forge_service.forge_build import ForgeBuild
from forge_service.provider_table import table_with

_MAX_HOSTS = 16_384
_PARALLEL = 16
_Target = tuple[str, str, str]


def _targets(build: ForgeBuild, row: ForgeDestination) -> set[_Target]:
    web, _ = forge_origin(row.origin)
    instance = build.user_forge_at(row.provider, web)
    fixed = instance.edition.fixed_web_url
    if fixed and forge_origin(fixed) != (web, row.path_digest):
        raise ValueError("Unexpected web base")
    api, _ = forge_origin(instance.api_base_url)
    return {(row.provider, "web", web), (row.provider, "api", api)}


async def _verdict(origin: str) -> tuple[str, str]:
    try:
        await resolve_outbound_url(origin)
    except OutboundUrlUnresolvedError:
        return "dns_temporary", ""
    except OutboundUrlRefusedError as exc:
        if exc.code in {"metadata", "internal"}:
            return exc.code, exc.address
        return "dns_invalid", ""
    return "allowed", ""


def _collect(
    build: ForgeBuild, row: ForgeDestination, targets: dict[str, set[_Target]], issues: set[str],
) -> None:
    try:
        for target in _targets(build, row):
            host = urlsplit(target[2]).hostname
            if not host or (len(targets) >= _MAX_HOSTS and host not in targets):
                issues.add("inventory_limit")
                return
            targets.setdefault(host, set()).add(target)
    except (KeyError, ValueError, RuntimeError):
        issues.add("invalid_configuration")


async def _inventory(
    build: ForgeBuild, pages: AsyncIterator[ListForgeDestinationsResponse], issues: set[str],
) -> dict[str, set[_Target]]:
    targets: dict[str, set[_Target]] = {}
    expected = 1
    last = False
    async for page in pages:
        if last or page.sequence != expected:
            issues.add("inventory_incomplete")
            break
        last = page.last
        expected += 1
        issues.update(page.issues)
        for row in page.destinations:
            _collect(build, row, targets, issues)
    if not last:
        issues.add("inventory_incomplete")
    return targets


async def diagnose(
    build: ForgeBuild, pages: AsyncIterator[ListForgeDestinationsResponse],
) -> CheckForgeDestinationsResponse:
    issues: set[str] = set()
    checks: list[ForgeDestinationCheck] = []
    try:
        async with asyncio.timeout(35):
            targets = await _inventory(build, pages, issues)
            hosts = sorted(targets)
            for start in range(0, len(hosts), _PARALLEL):
                batch = hosts[start:start + _PARALLEL]
                verdicts = await asyncio.gather(*(_verdict(min(targets[h])[2]) for h in batch))
                for host, (verdict, refused_ip) in zip(batch, verdicts, strict=True):
                    for provider, role in sorted({(p, r) for p, r, _ in targets[host]}):
                        checks.append(ForgeDestinationCheck(
                            provider=provider, role=role, host=host, verdict=verdict, refused_ip=refused_ip,
                        ))
    except TimeoutError:
        issues.add("timeout")
    complete = not issues and all(not row.verdict.startswith("dns_") for row in checks)
    return CheckForgeDestinationsResponse(
        checked_at=datetime.now(UTC).isoformat(), complete=complete, issues=sorted(issues), checks=checks,
    )


async def _stdin_pages() -> AsyncIterator[ListForgeDestinationsResponse]:
    for line in sys.stdin.buffer:
        yield ListForgeDestinationsResponse().parse(base64.b64decode(line.strip(), validate=True))


def _command() -> int:
    extension = load_extension("forge_service", ForgeExtension)
    build = ForgeBuild(settings, table_with(extension.user_scoped_forges()))
    report = asyncio.run(diagnose(build, _stdin_pages()))
    print(report.checked_at, "complete" if report.complete else "INCOMPLETE", *report.issues)
    for check in report.checks:
        print(check.provider, check.role, check.host, check.verdict, check.refused_ip)
    if report.complete and not report.checks:
        print("No saved user forge addresses.")
    if any(row.verdict == "internal" for row in report.checks):
        print("For trusted internal hosts only, set AI_COUNCIL_OUTBOUND_ALLOWED_INTERNAL and retry.")
    if any(row.verdict == "metadata" for row in report.checks):
        print("Metadata addresses are always blocked. Correct the destination.")
    if not report.complete:
        print("Check saved addresses, legacy migration, configuration and DNS, then retry.")
        return 2
    # Exit 1 is also how Docker reports failure to start the module.
    return 10 if any(row.verdict != "allowed" for row in report.checks) else 0


if __name__ == "__main__":
    try:
        sys.exit(_command())
    except Exception:
        sys.exit("Forge check incomplete. Check the inventory, forge configuration and DNS.")
