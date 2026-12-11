"""GitHub issues through the TicketingServicer, down to the proto the poll reads (ADR-173/174).

Drives servicer -> factory -> GitHubIssuesAdapter -> client with ONLY the GitHub HTTP API
and the credential resolver mocked. What is pinned is the WIRE: every field the adapter
produces for GitHub — the listing's ``scanned_through``, the ticket's
``tracker_lifecycle``, the horizon counts — must survive the servicer's translation, or the
orchestrator reads a default where the tracker said something.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import cast
from unittest.mock import MagicMock

import grpclib
import httpx
import pytest
from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.state.v1 import StateServiceStub
from ai_council_proto.ai_council.ticketing.v1 import (
    GetTicketRequest,
    ListChangedTicketsRequest,
    ResolveProjectRequest,
)
from ai_council_shared import outbound_url
from ai_council_shared.forge import GITHUB_API_BASE_URL
from ticketing_service.config import Settings
from ticketing_service.credential_resolver import TicketCredential
from ticketing_service.github import GitHubIssuesAdapter
from ticketing_service.servicer import TicketingServicer

REPO = "keycloak/keycloak"
Handler = Callable[[httpx.Request], httpx.Response]


@pytest.fixture(autouse=True)
def _deterministic_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(outbound_url, "_default_resolver", lambda _host: ["140.82.121.6"])


class _Resolver:
    async def resolve(self, user_id: str, provider: str) -> TicketCredential | None:
        assert provider == "github"
        return TicketCredential(GITHUB_API_BASE_URL, "github_pat_SECRET")


def _servicer(handler: Handler) -> TicketingServicer:
    return TicketingServicer(
        settings=Settings(),
        state_client=cast(StateServiceStub, MagicMock()),
        resolver=_Resolver(),
        http=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )


def _issue(number: int, updated: str, **over: object) -> dict[str, object]:
    return {
        "number": number, "title": f"Issue {number}", "body": "", "state": "open",
        "state_reason": None, "labels": [], "user": {"login": "r"},
        "html_url": f"https://github.com/{REPO}/issues/{number}",
        "created_at": updated, "updated_at": updated, "comments": 0, **over,
    }


async def test_the_listing_carries_how_far_it_read_past_the_pull_requests() -> None:
    def github(req: httpx.Request) -> httpx.Response:
        assert req.url.path == f"/repos/{REPO}/issues"
        return httpx.Response(200, json=[
            _issue(1, "2026-09-01T10:00:00Z"),
            _issue(2, "2026-09-01T11:00:00Z", pull_request={"url": "x"}),
        ])

    resp = await _servicer(github).list_changed_tickets(
        ListChangedTicketsRequest(
            user_id="u", provider="github", project_identifier=REPO, limit=50,
        ),
    )
    assert [t.external_id for t in resp.tickets] == ["1"]
    # 2026-09-01T11:00:00Z — the pull request, beyond the only ticket.
    assert resp.scanned_through.seconds == 1_788_260_400
    # Which reading answered: the sweep re-reads the records an older one wrote.
    assert resp.reading_version == GitHubIssuesAdapter.reading_version > 0


#: What GitHub's GraphQL timeline said about issue #7: closed as not planned by a person.
_CLOSED_BY_HAND = {"data": {"repository": {"issue": {
    "closings": {"nodes": [{
        "__typename": "ClosedEvent", "createdAt": "2026-09-01T09:59:00Z",
        "stateReason": "NOT_PLANNED", "actor": {"login": "stianst"}, "closer": None,
    }]},
    "references": {"nodes": []},
}}}}


async def test_a_ticket_reaches_the_wire_with_the_trackers_own_standing() -> None:
    def github(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/graphql":
            return httpx.Response(200, json=_CLOSED_BY_HAND)
        assert req.url.path == f"/repos/{REPO}/issues/7"
        return httpx.Response(200, json=_issue(
            7, "2026-09-01T10:00:00Z", state="closed", state_reason="not_planned",
        ))

    resp = await _servicer(github).get_ticket(
        GetTicketRequest(user_id="u", provider="github", external_id="7", project_identifier=REPO),
    )
    assert resp.found
    assert (resp.ticket.status, resp.ticket.status_id, resp.ticket.status_is_closed,
            resp.ticket.tracker_lifecycle) == ("Closed as not planned", 3, True, "rejected")
    # What closed it travels as a journal entry, and the reading that saw it is named.
    (closing,) = resp.ticket.journals
    assert (closing.author, list(closing.changes)) == (
        "stianst", ["status: Open -> Closed as not planned"],
    )
    assert "GitHub names no pull request or commit that closed it" in closing.notes
    assert resp.ticket.reading_version == GitHubIssuesAdapter.reading_version > 0


async def test_a_number_without_its_repository_is_the_callers_mistake() -> None:
    with pytest.raises(grpclib.GRPCError) as exc:
        await _servicer(lambda req: httpx.Response(500)).get_ticket(
            GetTicketRequest(user_id="u", provider="github", external_id="7"),
        )
    assert exc.value.status == grpclib.Status.INVALID_ARGUMENT


async def test_resolving_a_link_counts_each_horizon_in_the_order_asked() -> None:
    answers = {"updated:>=2026-06-28T00:00:00Z": 2522, "updated:>=2026-08-28T00:00:00Z": 1177}

    def github(req: httpx.Request) -> httpx.Response:
        if req.url.path == f"/repos/{REPO}":
            return httpx.Response(200, json={"full_name": REPO, "has_issues": True})
        if req.url.path == f"/repos/{REPO}/issues":
            return httpx.Response(200, json=[_issue(1, "2026-09-01T10:00:00Z")])
        if req.url.path == "/search/issues":
            query = req.url.params["q"]
            for qualifier, count in answers.items():
                if qualifier in query:
                    return httpx.Response(200, json={"total_count": count, "incomplete_results": False})
            # The whole history: GitHub's search is not available for it on this token.
            return httpx.Response(403, json={"message": "forbidden"})
        return httpx.Response(404, json={})

    resp = await _servicer(github).resolve_project(ResolveProjectRequest(
        user_id="u", provider="github", project_url=f"https://github.com/{REPO}",
        count_since=[
            Timestamp(seconds=1_787_875_200),  # 2026-08-28
            Timestamp(seconds=1_782_604_800),  # 2026-06-28
            Timestamp(),                        # the whole history
        ],
    ))
    assert (resp.base_url, resp.project_identifier) == (GITHUB_API_BASE_URL, REPO)
    assert [(c.since.seconds, c.tickets, c.known) for c in resp.counts] == [
        (1_787_875_200, 1177, True),
        (1_782_604_800, 2522, True),
        (0, 0, False),  # unknown — never a zero that reads as "nothing to import"
    ]


async def test_no_horizon_asked_means_no_count_asked() -> None:
    seen: list[str] = []

    def github(req: httpx.Request) -> httpx.Response:
        seen.append(req.url.path)
        if req.url.path == f"/repos/{REPO}":
            return httpx.Response(200, json={"full_name": REPO, "has_issues": True})
        return httpx.Response(200, json=[])

    resp = await _servicer(github).resolve_project(ResolveProjectRequest(
        user_id="u", provider="github", project_url=REPO,
    ))
    assert resp.counts == []
    assert "/search/issues" not in seen
