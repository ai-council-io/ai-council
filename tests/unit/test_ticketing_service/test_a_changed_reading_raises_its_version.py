"""A reading that changes what a ticket says raises its ``reading_version`` (ADR-173).

The sweep reads a ticket when its ``updated_on`` moves (ADR-056), so a reading that starts to
see more — GitHub's closing events, 2026-09-28 — reaches only tickets that change after it
ships, unless the records an older reading wrote are read again. That re-read is keyed by the
adapter's ``reading_version``; forget to raise it and nothing says so: the tickets already
synced keep the old reading for good, and every test stays green.

So each adapter reads one fixed ticket through its REAL reading here, and the fingerprint is
pinned per version. A change to the reading that moves the fingerprint fails with the
sentence to act on: raise ``reading_version``, then record the new fingerprint under the new
version. The fixtures exercise every part of each reading — comments, journal details,
relations, closings, reopenings, references — so a part that changes moves the number.

What it cannot see: a change to a part of the reading its fixture does not carry, and a
reading that changes what a ticket says WITHOUT moving the fingerprint (display metadata is
outside ``ticket_content_hash`` by design — re-reading for it would re-distill nothing).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

import httpx
import pytest
from ai_council_shared import outbound_url
from ticketing_service.adapter import Ticket
from ticketing_service.credential_resolver import TicketCredential
from ticketing_service.factory import OPEN_ADAPTERS, build_adapter

REPO = "keycloak/keycloak"

#: provider -> {reading_version: the fingerprint of that provider's fixture ticket}.
#: A new reading adds a line; the lines of older readings stay, as the record of what each
#: version read.
READINGS: dict[str, dict[int, str]] = {
    "github": {
        1: "de0f99462a43027ecebb7919b855d89537a9bc3b0dcc7c9b2b96d19d0ea5859b",
    },
}


@pytest.fixture(autouse=True)
def _deterministic_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(outbound_url, "_default_resolver", lambda _host: ["140.82.121.6"])


async def _read(provider: str, base_url: str, answer: Callable[[httpx.Request], httpx.Response],
                external_id: str, project: str) -> Ticket:
    http = httpx.AsyncClient(transport=httpx.MockTransport(answer))
    adapter = build_adapter(provider, http=http, credential=TicketCredential(base_url, "key"))
    assert adapter is not None
    ticket = await adapter.get_ticket(external_id, project)
    assert ticket is not None
    return ticket


# --- GitHub: an issue, its comments, and what closed, reopened and referenced it ---

_GITHUB_ISSUE = {
    "number": 52074, "title": "Flaky test PasskeysUsernameFormTest", "body": "Fails on CI",
    "state": "closed", "state_reason": "completed", "labels": [{"name": "kind/bug"}],
    "assignee": None, "assignees": [], "user": {"login": "reporter"},
    "html_url": f"https://github.com/{REPO}/issues/52074",
    "created_at": "2026-08-26T11:54:31Z", "updated_at": "2026-09-17T13:05:03Z",
    "closed_at": "2026-09-04T10:41:38Z", "comments": 1,
}
_GITHUB_COMMENTS = [
    {"user": {"login": "ahus1"}, "body": "Still flaky on Chrome", "created_at": "2026-09-02T12:47:00Z"},
]
_GITHUB_TIMELINE = {"data": {"repository": {"issue": {
    "closings": {"nodes": [
        {"__typename": "ClosedEvent", "createdAt": "2026-08-27T14:36:59Z",
         "stateReason": "COMPLETED", "actor": {"login": "ahus1"},
         "closer": {"__typename": "PullRequest", "number": 52077,
                    "title": "Stabilize flaky test PasskeysUsernameFormTest",
                    "url": f"https://github.com/{REPO}/pull/52077", "merged": True,
                    "mergedAt": "2026-08-27T14:36:58Z", "repository": {"nameWithOwner": REPO},
                    "mergeCommit": {"oid": "7974e7a98994e8ecd5f477934838a8151b996254"},
                    "files": {"totalCount": 4, "nodes": [
                        {"path": "test-framework/ui/src/main/java/org/keycloak/testframework/ui/page/LoginPage.java"},
                    ]}}},
        {"__typename": "ReopenedEvent", "createdAt": "2026-09-02T12:47:50Z", "actor": {"login": "ahus1"}},
        {"__typename": "ClosedEvent", "createdAt": "2026-09-04T10:41:39Z",
         "stateReason": "COMPLETED", "actor": {"login": "ahus1"}, "closer": None},
    ]},
    "references": {"nodes": [
        {"__typename": "ReferencedEvent", "createdAt": "2026-09-01T09:10:34Z",
         "isCrossRepository": False, "actor": {"login": "ahus1"},
         "commit": {"oid": "b0320060696d7394f5b5e0466f66056b7d21b13b",
                    "messageHeadline": "Stabilize test PasskeysUsernameFormTest",
                    "url": f"https://github.com/{REPO}/commit/b0320060696d7394f5b5e0466f66056b7d21b13b"}},
        {"__typename": "CrossReferencedEvent", "createdAt": "2026-09-03T08:00:00Z",
         "isCrossRepository": False, "willCloseTarget": True, "actor": {"login": "ahus1"},
         "source": {"__typename": "PullRequest", "number": 52316, "title": "Wait for the error",
                    "url": f"https://github.com/{REPO}/pull/52316", "merged": False,
                    "mergedAt": None, "state": "OPEN"}},
    ]},
}}}}


def _github(req: httpx.Request) -> httpx.Response:
    path = req.url.path
    if path == "/graphql":
        return httpx.Response(200, json=_GITHUB_TIMELINE)
    if path.endswith("/issues/52074/comments"):
        return httpx.Response(200, json=_GITHUB_COMMENTS)
    if path.endswith("/issues/52074"):
        return httpx.Response(200, json=_GITHUB_ISSUE)
    return httpx.Response(404, json={})


async def _read_github() -> Ticket:
    return await _read("github", "https://api.github.com", _github, "52074", REPO)


#: One reading per provider the service drives. A provider added to the factory without a
#: fixture here fails below by name.
_FIXTURES: dict[str, Callable[[], Awaitable[Ticket]]] = {
    "github": _read_github,
}


def test_every_provider_the_service_drives_has_a_reading_here() -> None:
    assert set(_FIXTURES) == set(OPEN_ADAPTERS), (
        "a ticket provider without a fixture here can change its reading unseen — add one"
    )
    assert set(READINGS) == set(OPEN_ADAPTERS)


@pytest.mark.parametrize("provider", sorted(OPEN_ADAPTERS))
async def test_the_fingerprint_of_this_reading_is_the_one_its_version_recorded(
    provider: str,
) -> None:
    version = OPEN_ADAPTERS[provider].reading_version
    ticket: Any = await _FIXTURES[provider]()
    recorded = READINGS[provider].get(version)
    assert recorded is not None, (
        f"{provider} reading_version {version} has no recorded fingerprint: record "
        f"{ticket.fingerprint!r} under {version} in READINGS"
    )
    assert ticket.fingerprint == recorded, (
        f"the {provider} reading changed what its fixture ticket says (fingerprint "
        f"{recorded[:12]}… -> {ticket.fingerprint[:12]}…) under the same reading_version "
        f"{version}. Raise {provider}'s reading_version so the tickets an older reading "
        f"synced are read again, then record {ticket.fingerprint!r} under the new version"
    )
