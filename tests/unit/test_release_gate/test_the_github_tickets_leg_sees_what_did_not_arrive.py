"""Smoke leg 17g must go red when GitHub issues do not arrive as bound (ADR-173, ADR-174).

The REAL leg (``scripts/internal/github-tickets-leg.sh``) is ``source``-d under the smoke's
``set -euo pipefail`` and driven against two stubs. They stand in for the TRANSPORT and the
containers only — what reads GitHub is the product's own code, imported by the stub API:

    the outbound guard      ticketing_service.factory.build_adapter (assert_fetchable), fed the
                            allowlist the stub docker says ticketing-service holds right now
    read a link, count      GitHubIssuesAdapter.resolve_project / count_tickets
    list and read issues    GitHubIssuesAdapter.list_changed / get_ticket (the timeline included)
    the GitHub              the real scripted one (``fake_github.py``), started by the leg itself

and the stub docker (shared with leg 17h's test, ``tracker_leg_stubs.py``) keeps
ticketing-service's state — its allowlist, its configuration hash, its container id — in a file, so
recreating it with a value is what changes that value, and the stub API's guard refuses the
scripted GitHub until the leg has opened it. The stub "sweep" is the stub docker's answer to
``temporal workflow result``: it asks the stub API to sync the binding the workflow input names,
from that binding's horizon.

So the ``right`` world is the road as the product walks it, and each other world breaks it in ONE
place:

    counts-unknown   the tracker's counts come back unknown              -> bound
    link-spelling    the binding keeps the link's spelling, not GitHub's -> bound
    nothing-synced   the sweep writes nothing                            -> synced (the rest NOT verified)
    sweep-fails      the sweep workflow fails                            -> synced
    pr-as-ticket     the pull request becomes a ticket                   -> not-a-pr
    no-horizon       the sweep ignores the binding's horizon             -> horizon
    no-timeline      the ticket loses what closed it                     -> closer-in-journal
    search-ignored   the listing answers the newest page, whatever is asked -> found-by-number
    restore-fails    putting ticketing-service back fails                -> closed-again
    restore-not-taken  ... or "succeeds" and leaves the address open     -> closed-again

and the declared skips — the switch, a container that cannot reach the host, an orchestrator whose
sweep does not take named bindings, a ticketing-service that differs from its configuration or its
image, a recreate that does not take — each decided before anything is created, and, once the leg
has touched ticketing-service, never without putting it back.
"""
from __future__ import annotations

import re
import socket
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.unit.test_release_gate.tracker_leg_stubs import (
    OPERATOR,
    VAR,
    TrackerWorld,
    fake_is_down,
)

REPO = Path(__file__).resolve().parents[3]
LEG = REPO / "scripts" / "internal" / "github-tickets-leg.sh"
#: The road this leg shares with the Jira leg (17h): preflight, open/close, identity, sweep, drop.
LIB = REPO / "scripts" / "internal" / "tracker-leg-lib.sh"
GRPC_SERVER = REPO / "packages" / "shared" / "src" / "ai_council_shared" / "grpc_server.py"

LEG_TOKEN = "leg-token"

_STUB_API = r'''
import asyncio, json, os, re, sys, uuid
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import httpx
from ai_council_shared.outbound_url import OutboundUrlRefusedError, allowed_internal_from_env
from ai_council_shared.repo_link import GITHUB_LINKS, parse_repo_link
from ticketing_service.adapter import (
    STATUS_FORBIDDEN, STATUS_INVALID_LINK, STATUS_NOT_FOUND, STATUS_OTHER_INSTANCE,
    STATUS_UNAUTHORIZED, TicketSourceError,
)
from ticketing_service.credential_resolver import TicketCredential
from ticketing_service.factory import build_adapter
from ticketing_service.github.timeline import READER

MODE = os.environ["STUB_MODE"]
CALLS = os.environ["STUB_CALLS"]
DOCKER_STATE = os.environ["STUB_DOCKER_STATE"]
VAR = "AI_COUNCIL_OUTBOUND_ALLOWED_INTERNAL"
STATE = {"credentials": None, "projects": {}}
_HTTP = {STATUS_UNAUTHORIZED: 412, STATUS_FORBIDDEN: 412, STATUS_NOT_FOUND: 404,
         STATUS_INVALID_LINK: 400, STATUS_OTHER_INSTANCE: 400}


class ToTheHost(httpx.AsyncBaseTransport):
    """ticketing-service reaches the gate's host as host.docker.internal; this process is on it.
    The Host header keeps the name, so the scripted GitHub answers with the links it would give."""

    def __init__(self):
        self._inner = httpx.AsyncHTTPTransport()

    async def handle_async_request(self, request):
        if request.url.host == "host.docker.internal":
            request.url = request.url.copy_with(host="127.0.0.1")
        return await self._inner.handle_async_request(request)

    async def aclose(self):
        await self._inner.aclose()


def allowlist():
    """What the running ticketing-service holds — the stub docker's record of it."""
    with open(DOCKER_STATE) as fh:
        env = json.load(fh)["ticketing_env"]
    return allowed_internal_from_env({VAR: env or ""})


def with_adapter(work):
    async def run():
        creds = STATE["credentials"]
        async with httpx.AsyncClient(transport=ToTheHost(), timeout=10) as http:
            adapter = build_adapter(
                "github", http=http, credential=TicketCredential(creds["base_url"], creds["api_key"]),
                allowed_internal=allowlist(), resolver=lambda host: ["172.30.0.1"],
            )
            return await work(adapter)
    return asyncio.run(run())


def refusal(exc):
    if isinstance(exc, OutboundUrlRefusedError):
        return 412, {"detail": str(exc)}
    if isinstance(exc, TicketSourceError):
        return _HTTP.get(exc.status, 503), {"detail": exc.message}
    raise exc


def resolve(url, since):
    async def work(adapter):
        resolved = await adapter.resolve_project(url)
        identifier = resolved.project_identifier
        if MODE == "link-spelling":
            identifier = parse_repo_link(GITHUB_LINKS, url).path
        counts = []
        for moment in since:
            horizon = datetime.fromtimestamp(moment, UTC) if moment else None
            tickets = None if MODE == "counts-unknown" else await adapter.count_tickets(identifier, horizon)
            counts.append({"since": moment or None, "tickets": tickets})
        return {"base_url": resolved.base_url, "project_identifier": identifier, "counts": counts}
    try:
        return 200, with_adapter(work)
    except (OutboundUrlRefusedError, TicketSourceError) as exc:
        return refusal(exc)


def sweep(inp):
    project = STATE["projects"][inp["project_id"]]
    written = 0
    for source_id in inp["source_ids"]:
        source = project["sources"][source_id]
        horizon = source["import_since"]
        since = None if MODE == "no-horizon" or not horizon else datetime.fromtimestamp(horizon, UTC)

        async def work(adapter):
            listing = await adapter.list_changed(source["project_identifier"], since)
            numbers = [t.external_id for t in listing.tickets]
            if MODE == "pr-as-ticket":
                numbers.append("3")
            if MODE == "nothing-synced":
                numbers = []
            out = []
            for number in numbers:
                ticket = await adapter.get_ticket(number, source["project_identifier"])
                if ticket is None:
                    out.append({"external_id": number, "subject": "a pull request", "journals": []})
                    continue
                journals = [
                    j for j in ticket.journals
                    if not (MODE == "no-timeline"
                            and (j.changes or j.author == READER or j.notes.startswith("Referenced")))
                ]
                out.append({
                    "external_id": ticket.external_id, "subject": ticket.subject,
                    "status": ticket.status,
                    "journals": [{"author": j.author, "notes": j.notes, "changes": list(j.changes),
                                  "created_on": j.created_on.isoformat()} for j in journals],
                })
            return out

        for ticket in with_adapter(work):
            project["tickets"][ticket["external_id"]] = ticket
            written += 1
    return {"sources_considered": len(inp["source_ids"]), "sources_with_changes": 1 if written else 0,
            "tickets_written": written, "tickets_distilled": 0, "tickets_failed": 0,
            "tickets_marked_stale": 0, "failed_source_ids": None}


def listing(tickets, query):
    """The tickets route as ADR-203 made it: a page, its total, a number or text search.

    Newest first — here the last written, which is all the leg needs: it judges which issue a page
    of one leaves out, not which one GitHub moved last. The ``search-ignored`` world answers like
    the route before ADR-203: the newest ``limit``, whatever was asked for.
    """
    rows = list(reversed(list(tickets.values())))
    typed = (query.get("q") or [""])[0].strip()
    number = re.fullmatch(r"#?(\d+)", typed)
    if MODE != "search-ignored":
        if number:
            n = number.group(1)
            rows = sorted(
                (t for t in rows if t["external_id"].startswith(n)),
                key=lambda t: t["external_id"] != n,
            )
        elif typed:
            rows = [t for t in rows if typed.lower() in t["subject"].lower()]
    limit = int((query.get("limit") or ["200"])[0])
    offset = int((query.get("offset") or ["0"])[0])
    page = rows[offset:offset + limit]
    body = {"tickets": [{"external_id": t["external_id"], "subject": t["subject"]} for t in page]}
    if MODE != "search-ignored":
        body.update(total=len(rows), offset=offset, limit=limit,
                    has_more=offset + len(page) < len(rows), statuses=[])
    return body


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _answer(self, code, payload=None):
        body = json.dumps(payload if payload is not None else {}).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _record(self, body, **extra):
        token = (self.headers.get("Authorization") or "").removeprefix("Bearer ") or "-"
        with open(CALLS, "a") as fh:
            fh.write(json.dumps({"method": self.command, "path": urlparse(self.path).path,
                                 "query": urlparse(self.path).query, "token": token,
                                 "body": body, **extra}) + "\n")

    def _body(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        return json.loads(raw) if raw else {}

    def do_POST(self):
        body = self._body()
        path = urlparse(self.path).path
        parts = [p for p in path.split("/") if p]
        if path == "/_stub/sweep":
            project = STATE["projects"][body["project_id"]]
            enabled = {sid: project["sources"][sid]["enabled"] for sid in body["source_ids"]}
            self._record(body, enabled_at_sweep=enabled)
            return self._answer(200, sweep(body))
        self._record(body)
        if path == "/api/v1/admin/users":
            return self._answer(201, {"id": "leg-user", "email": body.get("email")})
        if path == "/api/v1/auth/login":
            return self._answer(200, {"access_token": "LEG_TOKEN"})
        if path == "/api/v1/auth/ticketing/github/credentials/test":
            try:
                verdict = with_adapter(lambda adapter: adapter.probe(""))
            except OutboundUrlRefusedError as exc:
                return self._answer(*refusal(exc))
            return self._answer(200, {"status": verdict.status, "operational": verdict.operational,
                                      "message": verdict.message})
        if path == "/api/v1/projects":
            pid = str(uuid.uuid4())
            STATE["projects"][pid] = {"name": body["name"], "sources": {}, "tickets": {}}
            return self._answer(201, {"id": pid, "name": body["name"]})
        if parts[:3] == ["api", "v1", "projects"] and parts[4:] == ["ticket-sources"]:
            code, resolved = resolve(body["project_url"], [])
            if code != 200:
                return self._answer(code, resolved)
            sid = str(uuid.uuid4())
            source = {"id": sid, "project_id": parts[3], "provider": body["provider"],
                      "base_url": resolved["base_url"], "project_identifier": resolved["project_identifier"],
                      "enabled": True, "import_since": body.get("import_since")}
            STATE["projects"][parts[3]]["sources"][sid] = source
            return self._answer(200, source)
        return self._answer(404, {"detail": "unscripted"})

    def do_PUT(self):
        body = self._body()
        self._record(body)
        if urlparse(self.path).path == "/api/v1/auth/ticketing/github/credentials":
            STATE["credentials"] = body
            return self._answer(200, {"configured": True, "base_url": body["base_url"], "has_key": True})
        return self._answer(404, {"detail": "unscripted"})

    def do_GET(self):
        self._record(None)
        url = urlparse(self.path)
        query = parse_qs(url.query)
        parts = [p for p in url.path.split("/") if p]
        if url.path == "/api/v1/auth/ticketing/github/credentials":
            creds = STATE["credentials"]
            return self._answer(200, {"configured": bool(creds),
                                      "base_url": (creds or {}).get("base_url", ""),
                                      "has_key": bool(creds)})
        if parts[:3] == ["api", "v1", "projects"] and parts[4:] == ["ticket-sources", "resolve"]:
            return self._answer(*resolve(query["url"][0], [int(s) for s in query.get("since", [])]))
        if parts[:3] == ["api", "v1", "projects"] and parts[4:] == ["tickets"]:
            return self._answer(200, listing(STATE["projects"][parts[3]]["tickets"], query))
        if parts[:3] == ["api", "v1", "projects"] and len(parts) == 6 and parts[4] == "tickets":
            ticket = STATE["projects"][parts[3]]["tickets"].get(parts[5])
            if ticket is None:
                return self._answer(404, {"detail": "Ticket not found"})
            return self._answer(200, ticket)
        return self._answer(404, {"detail": "unscripted"})

    def do_PATCH(self):
        body = self._body()
        self._record(body)
        parts = [p for p in urlparse(self.path).path.split("/") if p]
        if parts[:3] == ["api", "v1", "projects"] and parts[4:5] == ["ticket-sources"]:
            STATE["projects"][parts[3]]["sources"][parts[5]]["enabled"] = body["enabled"]
            return self._answer(200, {"updated": True})
        return self._answer(200, {"id": "leg-user", "is_active": False})

    def do_DELETE(self):
        self._record(self._body())
        path = urlparse(self.path).path
        if path == "/api/v1/auth/ticketing/github/credentials":
            STATE["credentials"] = None
            return self._answer(200, {"deleted": True})
        # ADR-180: the product answers a deletion 202 — started, not done.
        return self._answer(202, {"kind": "delete", "started": True})


server = ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), Handler)
print("listening", flush=True)
server.serve_forever()
'''.replace("LEG_TOKEN", LEG_TOKEN)

_SETTINGS = {
    "SMOKE_GITHUB_TICKETS_START_TIMEOUT": "5",
    "SMOKE_GITHUB_TICKETS_SWEEP_TIMEOUT": "60",
    "GITHUB_TICKETS_FAKE_PORT": "{fake_port}",
}


@pytest.fixture
def world(tmp_path: Path, request: pytest.FixtureRequest) -> Iterator[TrackerWorld]:
    param = getattr(request, "param", "right")
    mode, options = (param, {}) if isinstance(param, str) else param
    stub = TrackerWorld(
        tmp_path, mode, stub_api=_STUB_API, leg=LEG, call="github_tickets_leg",
        settings=_SETTINGS, **options,
    )
    try:
        yield stub
    finally:
        stub.close()


_MARKERS = (
    "bound", "synced", "not-a-pr", "horizon", "closer-in-journal", "found-by-number", "closed-again",
)


def _only_red(out: str, *red: str) -> None:
    """``red`` markers FAIL and every other marker PASSes — red from a neighbour reads the same."""
    for marker in _MARKERS:
        verdict = "FAIL" if marker in red else "PASS"
        assert f"{verdict}  github-tickets[{marker}]" in out, (marker, out)


def _stopped_after(out: str, marker: str) -> None:
    """``marker`` FAILs, the ones after it on the road never PASS, and the stand is put back."""
    assert f"FAIL  github-tickets[{marker}]" in out, out
    for later in _MARKERS[_MARKERS.index(marker) + 1:-1]:
        assert f"PASS  github-tickets[{later}]" not in out, (later, out)
    assert "PASS  github-tickets[closed-again]" in out, out
    assert "exit=0" in out, out


# --- the road as the product walks it ------------------------------------------------------


@pytest.mark.parametrize("world", ["right"], indirect=True)
def test_the_product_road_passes_and_the_leg_leaves_the_stand_as_it_found_it(world: TrackerWorld) -> None:
    out = world.run()
    _only_red(out)
    assert "TOTALS pass=7 fail=0 warn=0" in out and "exit=0" in out, out

    # Opened for its minutes, and put back: two recreates, the second with what it found.
    assert world.ups() == ["host.docker.internal", ""], world.ups()
    assert world.docker()["ticketing_env"] == "", world.docker()

    calls = world.recorded()
    saved = next(c for c in calls if c["method"] == "PUT")
    assert saved["body"]["base_url"] == f"http://host.docker.internal:{world.fake_port}", saved
    resolved = next(c for c in calls if c["path"].endswith("/ticket-sources/resolve"))
    # The link a person pastes spells the repository otherwise than GitHub does.
    assert re.search(r"%2FSmoke%2FTickets-[0-9A-F]+%2Fissues%2F2", resolved["query"]), resolved
    assert "since=0" in resolved["query"], resolved
    bound = next(c for c in calls if c["method"] == "POST" and c["path"].endswith("/ticket-sources"))
    assert bound["body"]["provider"] == "github" and bound["body"]["import_since"], bound

    # The sweep names the binding, does not distil, and meets it switched off — the schedule
    # leaves a disabled binding alone.
    started = world.docker()["workflow_input"]
    swept = next(c for c in calls if c["path"] == "/_stub/sweep")
    assert started == {"project_id": swept["body"]["project_id"],
                       "source_ids": swept["body"]["source_ids"], "distill": False}, started
    assert list(swept["enabled_at_sweep"].values()) == [False], swept

    project = next(c for c in calls if c["method"] == "POST" and c["path"] == "/api/v1/projects")
    deleted = [c for c in calls if c["method"] == "DELETE" and c["path"].startswith("/api/v1/projects/")]
    assert deleted and deleted[0]["body"] == {"confirm_name": project["body"]["name"]}, deleted
    assert any(c["method"] == "DELETE" and c["path"] == "/api/v1/auth/ticketing/github/credentials"
               for c in calls), calls
    # The operator is used for exactly two admin-only calls: minting the leg's user and retiring it.
    as_operator = sorted(f"{c['method']} {c['path']}" for c in calls if c["token"] == OPERATOR)
    assert as_operator == ["PATCH /api/v1/admin/users/leg-user", "POST /api/v1/admin/users"], as_operator
    assert fake_is_down(world.fake_port), "the leg left its scripted GitHub running"


@pytest.mark.parametrize("world", [("right", {"prior": "10.0.0.0/8"})], indirect=True)
def test_an_operators_allowlist_is_extended_and_given_back_not_replaced(world: TrackerWorld) -> None:
    out = world.run()
    _only_red(out)
    assert world.ups() == ["10.0.0.0/8,host.docker.internal", "10.0.0.0/8"], world.ups()
    assert world.docker()["ticketing_env"] == "10.0.0.0/8", world.docker()


# --- each world broken in one place ---------------------------------------------------------


@pytest.mark.parametrize("world", ["counts-unknown"], indirect=True)
def test_counts_github_did_not_give_redden_bound(world: TrackerWorld) -> None:
    out = world.run()
    _stopped_after(out, "bound")
    assert "FAIL  github-tickets[bound]" in out, out
    assert "'None' is a count GitHub did not give" in out, out


@pytest.mark.parametrize("world", ["link-spelling"], indirect=True)
def test_a_binding_in_the_links_spelling_reddens_bound(world: TrackerWorld) -> None:
    out = world.run()
    _stopped_after(out, "bound")
    assert "FAIL  github-tickets[bound]" in out, out
    assert re.search(r"resolved to Smoke/Tickets-[0-9A-F]+ ", out), out


@pytest.mark.parametrize("world", ["nothing-synced"], indirect=True)
def test_a_sweep_that_wrote_nothing_reddens_synced_and_judges_nothing_after_it(world: TrackerWorld) -> None:
    """On a sweep that wrote nothing, "#3 and #4 are absent" holds for every version, broken or
    not — so they are NOT verified rather than passed."""
    out = world.run()
    _stopped_after(out, "synced")
    assert "FAIL  github-tickets[synced]" in out, out
    assert "PASS  github-tickets[bound]" in out, out
    assert (
        "WARN  github-tickets[not-a-pr], [horizon], [closer-in-journal] and [found-by-number] "
        "NOT verified"
    ) in out, out
    assert "TOTALS pass=2 fail=1 warn=1" in out, out


@pytest.mark.parametrize("world", ["sweep-fails"], indirect=True)
def test_a_sweep_that_failed_reddens_synced_with_its_cause(world: TrackerWorld) -> None:
    out = world.run()
    _stopped_after(out, "synced")
    assert "FAIL  github-tickets[synced]" in out, out
    assert "ended FAILED: ticket-source binding has no owner" in out, out


@pytest.mark.parametrize("world", ["pr-as-ticket"], indirect=True)
def test_a_pull_request_become_a_ticket_reddens_not_a_pr(world: TrackerWorld) -> None:
    out = world.run()
    _only_red(out, "not-a-pr")
    assert "FAIL  github-tickets[not-a-pr]" in out, out
    assert "pull request #3 became a ticket" in out, out


@pytest.mark.parametrize("world", ["no-horizon"], indirect=True)
def test_an_ignored_horizon_reddens_horizon(world: TrackerWorld) -> None:
    out = world.run()
    _only_red(out, "horizon")
    assert "FAIL  github-tickets[horizon]" in out, out
    assert "issue #4, changed 400 days ago, was imported" in out, out


@pytest.mark.parametrize("world", ["no-timeline"], indirect=True)
def test_a_journal_without_what_closed_the_issue_reddens_closer_in_journal(world: TrackerWorld) -> None:
    out = world.run()
    _only_red(out, "closer-in-journal")
    assert "FAIL  github-tickets[closer-in-journal]" in out, out
    assert "Fixed by #3." in out, out  # names what the journal holds instead


@pytest.mark.parametrize("world", ["search-ignored"], indirect=True)
def test_a_listing_that_reaches_only_its_newest_page_reddens_found_by_number(world: TrackerWorld) -> None:
    """The Tickets route before ADR-203: the newest ``limit`` tickets, no total, no search."""
    out = world.run()
    _only_red(out, "found-by-number")
    # The literal the smoke marker gate reads coverage from — an f-string in `_only_red` is invisible to it.
    assert "FAIL  github-tickets[found-by-number]" in out, out
    assert "the page reaches only what it lists" in out, out


@pytest.mark.parametrize("world", ["restore-fails"], indirect=True)
def test_a_stand_left_open_reddens_closed_again_and_says_how_to_close_it(world: TrackerWorld) -> None:
    out = world.run()
    _only_red(out, "closed-again")
    assert "FAIL  github-tickets[closed-again]" in out, out
    assert "was NOT put back" in out, out
    assert f"{VAR}='' docker compose -p ai-council --project-directory /stub/infrastructure" in out, out
    assert world.docker()["ticketing_env"] == "host.docker.internal", "the world must leave it open"


@pytest.mark.parametrize("world", ["restore-not-taken"], indirect=True)
def test_a_way_back_that_did_not_take_reddens_closed_again(world: TrackerWorld) -> None:
    """The recreate answered 0 and the container still holds the opened value: judged by what the
    container holds, not by what the command answered."""
    out = world.run()
    _only_red(out, "closed-again")
    assert "FAIL  github-tickets[closed-again]" in out, out
    assert f"holds {VAR}='host.docker.internal'" in out, out
    assert f"before the leg it held {VAR}=''" in out, out


# --- declared skips, and the way back once ticketing-service was touched --------------------


@pytest.mark.parametrize("world", ["open-refused", "open-not-taken"], indirect=True)
def test_an_open_that_did_not_take_is_a_skip_and_the_way_back_is_still_taken(world: TrackerWorld) -> None:
    out = world.run()
    assert "WARN  github-tickets NOT checked:" in out and "the road was not driven" in out, out
    assert "PASS  github-tickets[closed-again]" in out, out
    assert "TOTALS pass=1 fail=0 warn=1" in out, out
    assert len(world.ups()) == 2 and world.ups()[1] == "", world.ups()
    assert world.recorded() == [], "nothing is created on a stand that could not be opened"


@pytest.mark.parametrize(
    ("world", "reason"),
    [
        (("right", {"resolves": []}), "cannot resolve host.docker.internal"),
        (("old-orchestrator", {}), "does not take named bindings"),
        (("right", {"label_hash": "drifted"}), "differs from its compose configuration"),
        (("right", {"tagged": "sha256:" + "b" * 64}), "its tag names"),
        (("right", {"prior": None}), "runs without AI_COUNCIL_OUTBOUND_ALLOWED_INTERNAL"),
        (("right", {"containers": {"ticketing-service": "tick-0", "orchestrator": "orch-0"}}),
         "no temporal container"),
    ],
    indirect=["world"],
)
def test_a_stand_the_leg_must_not_touch_is_a_declared_skip(world: TrackerWorld, reason: str) -> None:
    out = world.run()
    assert "WARN  github-tickets NOT checked:" in out and reason in out, out
    assert "TOTALS pass=0 fail=0 warn=1" in out, out
    assert world.ups() == [], "a skip must be decided before ticketing-service is recreated"
    assert world.recorded() == [], "a skip must be decided before anything is created"
    assert "workflow_input" not in world.docker()


@pytest.mark.parametrize("world", ["right"], indirect=True)
def test_a_scripted_github_that_cannot_start_says_why(world: TrackerWorld) -> None:
    """The cause of a failed start is the LAST line of the fake's output — Python prints the
    exception under its traceback. The leg printed the first 200 bytes, which end inside the
    traceback, and the one time it happened (a port taken under pytest-xdist, KC-2.25) the
    warning said that GitHub never started and not why."""
    with socket.socket() as taken:
        taken.bind(("0.0.0.0", world.fake_port))  # noqa: S104 — where the fake binds
        taken.listen(1)
        out = world.run()
    assert "WARN  github-tickets NOT checked: the scripted GitHub never started" in out, out
    assert "Address already in use" in out, out
    assert world.ups() == [], "nothing on the stand is touched when the leg cannot start"


@pytest.mark.parametrize("world", ["right"], indirect=True)
def test_the_switch_is_a_declared_skip(world: TrackerWorld) -> None:
    """A SKIP, not a WARN: the whole-smoke fixture switches this leg off, and its degradation
    scenarios assert an exact warning count."""
    out = world.run(SMOKE_GITHUB_TICKETS_LEG="0")
    assert "SKIP  github-tickets leg (SMOKE_GITHUB_TICKETS_LEG=0)" in out, out
    assert "NOT verified" in out, out
    assert "TOTALS pass=0 fail=0 warn=0" in out, out
    assert world.docker()["calls"] == [] and world.recorded() == []


def test_the_line_the_leg_waits_for_is_the_one_the_service_prints() -> None:
    """Derived from the producer: reworded, the live leg would wait out every recreate and call a
    healthy ticketing-service one that never started."""
    wanted = re.search(r'^_TL_SERVING="([^"]+)"', LIB.read_text(encoding="utf-8"), re.MULTILINE)
    assert wanted, "the tracker legs' library must name the line it waits for"
    # The leg matches the START of the line, so the format string must start with it; what the
    # service appends after the address (the startup objects frozen, ADR-190) does not matter.
    assert f'"{wanted.group(1)} on %s:%d' in GRPC_SERVER.read_text(encoding="utf-8")
