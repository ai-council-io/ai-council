"""The scripted GitHub answers what the ticket adapter reads, the way GitHub answers it (ADR-173).

Smoke leg 17g (``scripts/internal/github-tickets-leg.sh``) binds ``fake_github.py`` as a GitHub
and asserts on what reaches the project. That proves something about the product only if the fake
answers the adapter's questions the way GitHub does — a fake that answered whatever the adapter
happened to ask would let a broken adapter pass the leg. So the fake is checked against its
reader, not against its author: the REAL ``GitHubIssuesAdapter``, built by the real
``build_adapter`` (SSRF guard included), talks to the fake over HTTP.

Pinned here:

* a pasted issue link, in any case, resolves to the repository as GitHub spells it;
* the per-horizon counts the bind dialog shows — a month holds #1 and #2, the whole history #4 too,
  and the pull request is in neither;
* the listing a sweep reads from a horizon: #1 and #2, never the pull request, never #4;
* issue #2's journal names the pull request that closed it and its file, keeps the comment and
  the earlier commit, and drops the references that are the closing itself;
* the pull request's own number is not a ticket, and a wrong token is GitHub's 401 in the
  adapter's own sentence;
* GitHub's defaults hold where the client's request decides the answer: a listing that does not
  ask for every state loses the closed issue, and ``since`` is inclusive.

What it does not see: whether GitHub itself still answers this way — the fake mirrors the API as
measured on 2026-09-28 (keycloak/keycloak), and a change on GitHub's side reaches this file only
through a person reading GitHub's answer again.
"""
from __future__ import annotations

import json
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from ticketing_service.adapter import STATUS_OK, STATUS_UNAUTHORIZED, TicketAdapter, TicketSourceError
from ticketing_service.credential_resolver import TicketCredential
from ticketing_service.factory import build_adapter

from tests.free_port import free_port

REPO_ROOT = Path(__file__).resolve().parents[3]
FAKE = REPO_ROOT / "scripts" / "internal" / "fake-github" / "fake_github.py"

REPO = "smoke/tickets-fixture"
TOKEN = "github_pat_smoke_fixture_token"
#: The moment the fake dates its issues from, pinned so every horizon below is exact.
NOW = int(datetime(2026, 9, 29, 12, 0, 0, tzinfo=UTC).timestamp())
MONTH_AGO = datetime.fromtimestamp(NOW, UTC) - timedelta(days=30)


@pytest.fixture(scope="module")
def fake() -> Iterator[str]:
    """The scripted GitHub on a free port; yields its base URL."""
    port = free_port()
    proc = subprocess.Popen(
        [sys.executable, str(FAKE), "--host", "127.0.0.1", "--port", str(port),
         "--repo", REPO, "--token", TOKEN, "--now", str(NOW)],
        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
    )
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(100):
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                    break
            except OSError:
                time.sleep(0.05)
        else:
            proc.kill()
            pytest.fail(f"the scripted GitHub never listened: {proc.communicate()[1][:500]}")
        yield base
    finally:
        proc.terminate()
        proc.wait(timeout=10)


@pytest.fixture
async def adapter(fake: str) -> AsyncIterator[TicketAdapter]:
    async with httpx.AsyncClient(timeout=10) as http:
        built = build_adapter(
            "github", http=http, credential=TicketCredential(fake, TOKEN),
            allowed_internal=frozenset({"127.0.0.1"}),
        )
        assert built is not None
        yield built


def _get(url: str, token: str = TOKEN) -> tuple[int, Any]:
    request = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(request, timeout=10) as answer:  # noqa: S310 — a local fake
            return answer.status, json.loads(answer.read())
    except urllib.error.HTTPError as refused:
        return refused.code, json.loads(refused.read() or b"null")


# --- the adapter's road --------------------------------------------------------------------


async def test_an_issue_link_resolves_to_the_repository_as_github_spells_it(
    adapter: TicketAdapter, fake: str,
) -> None:
    resolved = await adapter.resolve_project(f"{fake}/SMOKE/Tickets-Fixture/issues/2")

    assert (resolved.base_url, resolved.project_identifier) == (fake, REPO)


async def test_each_horizon_counts_the_issues_it_would_bring(adapter: TicketAdapter) -> None:
    assert await adapter.count_tickets(REPO, MONTH_AGO) == 2
    assert await adapter.count_tickets(REPO, None) == 3


async def test_a_sweep_from_the_horizon_lists_the_issues_and_nothing_else(
    adapter: TicketAdapter,
) -> None:
    listing = await adapter.list_changed(REPO, MONTH_AGO)

    assert [t.external_id for t in listing.tickets] == ["2", "1"]
    # The pull request moves the cursor though it is no ticket: it is the listing's too.
    assert listing.scanned_through == datetime.fromtimestamp(NOW - 86_400, UTC)


async def test_the_whole_history_reaches_the_old_issue(adapter: TicketAdapter) -> None:
    listing = await adapter.list_changed(REPO, None)

    assert [t.external_id for t in listing.tickets] == ["4", "2", "1"]


async def test_what_closed_the_issue_reaches_its_journal(adapter: TicketAdapter, fake: str) -> None:
    ticket = await adapter.get_ticket("2", REPO)

    assert ticket is not None
    assert (ticket.status, ticket.status_is_closed, ticket.tracker) == ("Closed", True, "Bug")
    notes = [j.notes for j in ticket.journals]
    closing = next(n for n in notes if n.startswith("Closed by pull request #3"))
    assert closing.splitlines() == [
        "Closed by pull request #3 (merged 2026-09-27): Keep the second edit",
        f"{fake}/{REPO}/pull/3",
        "Files changed (1):",
        "- smoke/fix.py",
    ]
    assert "Fixed by #3." in notes
    assert any(n.startswith("Referenced by commit a11ce0ffee: Reproduce") for n in notes)
    # The closing's own echoes — the pull request's cross-reference, its merge commit — are the
    # closing line, not lines of their own.
    assert not any("Merge pull request #3" in n or n.startswith("Referenced by pull request #3")
                   for n in notes)


async def test_an_open_issue_has_no_closing_line(adapter: TicketAdapter) -> None:
    ticket = await adapter.get_ticket("1", REPO)

    assert ticket is not None
    assert (ticket.status, ticket.status_is_closed) == ("Open", False)
    assert ticket.journals == ()


async def test_the_pull_request_is_not_a_ticket(adapter: TicketAdapter) -> None:
    assert await adapter.get_ticket("3", REPO) is None


async def test_a_wrong_token_is_githubs_401_in_the_adapters_sentence(fake: str) -> None:
    async with httpx.AsyncClient(timeout=10) as http:
        wrong = build_adapter(
            "github", http=http, credential=TicketCredential(fake, "github_pat_not_the_one"),
            allowed_internal=frozenset({"127.0.0.1"}),
        )
        assert wrong is not None
        probe = await wrong.probe("")
        with pytest.raises(TicketSourceError) as refused:
            await wrong.resolve_project(f"{fake}/{REPO}")

    assert (probe.status, probe.operational) == (STATUS_UNAUTHORIZED, False)
    assert refused.value.status == STATUS_UNAUTHORIZED
    assert "fine-grained personal access token" in refused.value.message


async def test_the_right_token_passes_the_connection_test(adapter: TicketAdapter) -> None:
    assert (await adapter.probe("")).status == STATUS_OK
    assert (await adapter.probe(REPO)).status == STATUS_OK


# --- GitHub's semantics, where the client's request decides the answer ---------------------


def test_a_listing_that_does_not_ask_for_every_state_loses_the_closed_issue(fake: str) -> None:
    status, default = _get(f"{fake}/repos/{REPO}/issues")
    _, every = _get(f"{fake}/repos/{REPO}/issues?state=all&sort=updated&direction=asc")

    assert status == 200
    assert [row["number"] for row in default] == [1, 4]  # open only, newest created first
    assert [row["number"] for row in every] == [4, 2, 3, 1]


def test_since_is_inclusive(fake: str) -> None:
    _, rows = _get(
        f"{fake}/repos/{REPO}/issues?state=all&sort=updated&direction=asc"
        f"&since={datetime.fromtimestamp(NOW - 86_400, UTC):%Y-%m-%dT%H:%M:%SZ}",
    )

    assert [row["number"] for row in rows] == [1]


def test_a_repository_it_does_not_hold_is_githubs_404(fake: str) -> None:
    status, body = _get(f"{fake}/repos/smoke/elsewhere/issues")

    assert (status, body["message"]) == (404, "Not Found")


def test_an_unscripted_call_is_a_named_404(fake: str) -> None:
    status, body = _get(f"{fake}/repos/{REPO}/pulls/3")

    assert (status, body["message"]) == (404, "Not Found")
