"""`POST /mcp/hooks/file-context` renders what a hook delivers about one file, as its caller (HK-1.2).

The Read and edit hook used to fetch `context-for-path` and render it on the developer's machine
(`format_context.py`); now mcp-server asks the gateway with the hook's own query — the query
string of the POST, forwarded as written but for the person's redelivery window — and renders the
answer for the person's limits, which the route reads itself with the hook's token (ADR-149), and
for what only the hook knows: the channel's ceilings, how much the session was handed and what the
reader's window holds (the body). Driven
here through the server's real app and the real gateway client, with only the gateway's network
replaced, so the route, its registration, the token it forwards and the query it asks are the
product's own.

A hook reads the route's status, not its body, to choose what to say (`hook_handle_read_failure`):
404 drops its cached project silently, 401/403 is a token notice, anything else the UNAVAILABLE
banner. So every refusal keeps the status of whoever refused.

What it does not see: nginx (`test_every_hook_route_is_served_and_proxied.py`), the hook's side
(`tests/unit/test_hooks/test_the_context_hook_sends_its_reader_to_the_route.py`), and the
render's own rules (the renderer's tests in `tests/unit/test_hooks/` and the parity of HK-1.2).
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from typing import TYPE_CHECKING, Any

import httpx
import mcp_server.client as client_module
import pytest
from mcp_server.gateway_client import AsyncHTTPClient
from mcp_server.hook_delivery import route
from mcp_server.hook_delivery.file_context import (
    FileContextRequest,
    PersonLimits,
    ReportAddress,
    convention_key,
    render_file_context,
)
from mcp_server.hook_delivery.person_limits import LimitsCache
from mcp_server.hook_delivery.route import MAX_BODY_BYTES
from starlette.testclient import TestClient

from tests.scale_profile import BIG_CRM, HEADROOM, SHOWN_FQN_LONGEST_CHARS, SHOWN_TO_ONE_READER

if TYPE_CHECKING:
    import httpx2  # what the Starlette test client answers with

PID = "0b9d6c1e-3a5f-4c2e-9d7a-1f2e3d4c5b6a"
ROUTE = "/mcp/hooks/file-context"
TOKEN = "Bearer hook-token"
PROFILE = "/api/v1/profile/context-delivery"
CONTEXT = f"/api/v1/projects/{PID}/context-for-path"
#: A query the hook builds: every value a person or git can produce, a Cyrillic path and a branch
#: with `#` among them — the route must hand them to the gateway as written.
QUERY = [
    ("path", "src/Модуль #1 & co.py"), ("branch", "fix#42+x"), ("session_id", "sess-1"),
    ("agent_id", ""), ("held", "0123456789abcdef.3_fedcba9876543210.2"),
]


def _context(n_rules: int = 4, n_entries: int = 6) -> dict[str, Any]:
    return {
        "summary": "Module that holds things.",
        "conventions": [
            {"name": f"rule-{i}", "fqn": f"{PID}::convention/rule-{i}", "severity": "must",
             "description": f"Rule {i} body."}
            for i in range(n_rules)
        ],
        "knowledge": [
            {"fqn": f"{PID}::knowledge/note/{i:032x}", "title": f"Entry {i}", "type": "note",
             "content": "body " * (40 + 500 * (i % 3)), "content_hash": f"h{i}", "matched_by": ["src/x.py"]}
            for i in range(n_entries)
        ],
        "withheld": [{"fqn": f"{PID}::knowledge/decision/{9:032x}", "title": "Held one", "type": "decision"}],
        "withheld_knowledge": 1,
        "knowledge_candidates": n_entries + 3,
        "delivery_id": "delivery-1",
    }


class _Gateway:
    """The gateway's network: what it answers, and every request it was asked."""

    def __init__(self) -> None:
        self.asked: list[httpx.Request] = []
        self.answer: Callable[[httpx.Request], httpx.Response] = lambda _r: httpx.Response(200, json=_context())
        #: What `GET /profile/context-delivery` answers: the person's limits, all unset by default.
        self.limits: dict[str, object] = {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(request)
        if request.url.path == "/api/v1/projects":
            return httpx.Response(200, json={"projects": [{"id": PID, "name": "suite"}]})
        if request.url.path == PROFILE:
            return httpx.Response(200, json=self.limits)
        return self.answer(request)

    def paths(self, path: str) -> list[httpx.Request]:
        return [r for r in self.asked if r.url.path == path]


@pytest.fixture(autouse=True)
def fresh_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each test starts with no person's limits held: the route's cache lives for the process."""
    monkeypatch.setattr(route, "PERSON_LIMITS", LimitsCache())


@pytest.fixture
def gateway(monkeypatch: pytest.MonkeyPatch) -> _Gateway:
    world = _Gateway()
    gw = AsyncHTTPClient(base_url="http://gateway.test")
    gw._client = httpx.AsyncClient(base_url="http://gateway.test", transport=httpx.MockTransport(world))  # noqa: SLF001
    monkeypatch.setattr(client_module, "_client", gw)
    return world


@pytest.fixture
def http() -> Iterator[TestClient]:
    from mcp_server.server import mcp  # noqa: PLC0415 — the real registration, imported once per test

    yield TestClient(mcp.streamable_http_app())


def _post(
    http: TestClient, body: object, *, query: list[tuple[str, str]] | None = None, auth: str | None = TOKEN,
) -> httpx2.Response:
    headers = {"Authorization": auth} if auth else {}
    params = httpx.QueryParams(tuple(QUERY if query is None else query))
    return http.post(ROUTE, params=params, content=json.dumps(body), headers=headers)


def _without_clock(answer: dict[str, Any]) -> dict[str, Any]:
    report = answer.get("report")
    if isinstance(report, dict):
        answer = {**answer, "report": {k: v for k, v in report.items() if k != "occurred_at_ms"}}
    return answer


def test_the_answer_is_the_render_of_what_the_gateway_serves_for_the_hook_s_query(
    http: TestClient, gateway: _Gateway,
) -> None:
    body = {"project": PID, "budget_chars": 180_000, "inline_chars": 8_000, "place": "src/Модуль #1 & co.py"}
    answered = _post(http, body)

    assert answered.status_code == 200, answered.text
    expected = render_file_context(_context(), FileContextRequest(
        budget=180_000, total=180_000, inline=8_000, place=body["place"],
        reader=ReportAddress(session_id="sess-1", project_id=PID),
    )).to_wire()
    assert _without_clock(answered.json()) == _without_clock(
        {**expected, "session_spent": False, "person_has_limits": False})
    assert expected["text"] and expected["report"], "control: the answer renders and reports"
    assert [r.url.path for r in gateway.asked] == [PROFILE, CONTEXT]
    (asked,) = gateway.paths(CONTEXT)
    assert list(asked.url.params.multi_items()) == QUERY, "the hook's query must reach the gateway as written"
    assert all(r.headers["authorization"] == TOKEN for r in gateway.asked), (
        "the gateway must be asked as the hook's caller")


def test_the_window_the_hook_names_reaches_the_render(http: TestClient, gateway: _Gateway) -> None:
    """A reader holding every rule inside the window is sent none and records none; one holding
    none gets them all and records them; one nobody could name gets them all and records none."""
    keys = {convention_key(c): 60 for c in _context()["conventions"]}
    held = _post(http, {"project": PID, "window": {"conventions": keys, "knowledge": []}}).json()
    fresh = _post(http, {"project": PID, "window": {"conventions": {}, "knowledge": []}}).json()
    unnamed = _post(http, {"project": PID}).json()

    assert "[MUST]" not in held["text"] and held["convention_keys"] == []
    assert fresh["text"].count("[MUST]") == 4 and sorted(fresh["convention_keys"]) == sorted(keys)
    assert unnamed["text"].count("[MUST]") == 4 and unnamed["convention_keys"] == []


def test_what_the_reader_was_shown_is_not_addressed_again(http: TestClient, gateway: _Gateway) -> None:
    address = "delivered to this session earlier and not repeated; re-read it with"
    shown = [_context()["withheld"][0]["fqn"]]
    fresh = _post(http, {"project": PID, "window": {"conventions": {}, "knowledge": []}}).json()["text"]
    held = _post(http, {"project": PID, "window": {"conventions": {}, "knowledge": shown}}).json()["text"]
    assert address in fresh, "control: an address the reader was not shown is printed"
    assert address not in held


class TestThePersonsLimits:
    """The route reads the person's limits with the hook's token and holds the render to them (ADR-149)."""

    def test_a_channel_s_limit_reaches_the_render(self, http: TestClient, gateway: _Gateway) -> None:
        gateway.limits = {"file_knowledge": 0}

        answer = _post(http, {"project": PID}).json()

        assert "[Knowledge/" not in answer["text"] and "[MUST]" in answer["text"]
        assert answer["text"] == render_file_context(_context(), FileContextRequest(
            limits=PersonLimits(knowledge=0))).text
        assert answer["person_has_limits"] is True
        assert gateway.paths(PROFILE)[0].headers["authorization"] == TOKEN, "read as the hook's caller"

    def test_what_is_left_of_the_total_bounds_the_render(self, http: TestClient, gateway: _Gateway) -> None:
        gateway.limits = {"session_total": 50_000}

        answer = _post(http, {"project": PID, "spent_chars": 48_000}).json()

        assert answer["text"] == render_file_context(_context(), FileContextRequest(
            limits=PersonLimits(total_left=2000))).text
        assert answer["session_spent"] is False

    def test_a_spent_session_is_told_so_and_the_file_is_not_asked_about(
        self, http: TestClient, gateway: _Gateway,
    ) -> None:
        gateway.limits = {"session_total": 1000}

        answer = _post(http, {"project": PID, "spent_chars": 600}).json()

        assert answer["text"] == "" and answer["report"] is None and answer["session_spent"] is True
        assert gateway.paths(CONTEXT) == []

    @pytest.mark.parametrize("window", [90, 0])
    def test_the_person_s_redelivery_window_reaches_the_gateway(
        self, http: TestClient, gateway: _Gateway, window: int,
    ) -> None:
        """ADR-157: the window crosses to graph-service as a query parameter; 0 means never withhold."""
        gateway.limits = {"knowledge_redelivery_minutes": window}

        _post(http, {"project": PID}, query=[*QUERY, ("redelivery_window_minutes", "7")])

        (asked,) = gateway.paths(CONTEXT)
        assert asked.url.params.get_list("redelivery_window_minutes") == [str(window)], (
            "the person's window, and only it — a window the hook named is not the person's setting")
        assert [kv for kv in asked.url.params.multi_items() if kv[0] != "redelivery_window_minutes"] == QUERY

    def test_no_window_of_the_person_s_own_sends_none(self, http: TestClient, gateway: _Gateway) -> None:
        """The control: an absent window is the installation's, so a route that always sent one would pass above."""
        gateway.limits = {"file_knowledge": 3000}

        _post(http, {"project": PID}, query=[*QUERY, ("redelivery_window_minutes", "7")])

        (asked,) = gateway.paths(CONTEXT)
        assert "redelivery_window_minutes" not in asked.url.params


def test_the_report_names_the_hook_s_session_and_the_resolved_project(http: TestClient, gateway: _Gateway) -> None:
    by_name = _post(http, {"project": "suite"}).json()
    no_session = _post(http, {"project": PID}, query=[(k, v) for k, v in QUERY if k != "session_id"]).json()

    assert by_name["report"]["session_id"] == "sess-1"
    assert by_name["report"]["payload"]["project_id"] == PID, "the report must carry the id, not the name sent"
    assert by_name["report"]["payload"]["delivery_id"] == "delivery-1"
    assert no_session["report"] is None, "a report naming no session is an orphan row"
    assert no_session["text"], "control: the render itself did not depend on the session"


def test_a_name_nobody_can_see_is_not_found_not_an_outage(http: TestClient, gateway: _Gateway) -> None:
    answered = _post(http, {"project": "no-such-project"})

    assert answered.status_code == 404, answered.text
    assert "no-such-project" in answered.text


@pytest.mark.parametrize("status", [401, 403, 404, 422, 500])
def test_a_gateway_refusal_keeps_its_status(http: TestClient, gateway: _Gateway, status: int) -> None:
    gateway.answer = lambda _r: httpx.Response(status, json={"detail": "refused"})

    assert _post(http, {"project": PID}).status_code == status


def test_an_unreachable_gateway_is_an_outage(http: TestClient, gateway: _Gateway) -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    gateway.answer = down

    assert _post(http, {"project": PID}).status_code == 503


@pytest.mark.parametrize("served", [b"<html>proxy error</html>", b"[1, 2]", b"null"])
def test_an_answer_that_is_not_a_context_is_an_outage(http: TestClient, gateway: _Gateway, served: bytes) -> None:
    gateway.answer = lambda _r: httpx.Response(200, content=served)

    assert _post(http, {"project": PID}).status_code == 503


def test_an_empty_answer_is_nothing_to_say(http: TestClient, gateway: _Gateway) -> None:
    """The gateway answers 200 with no body for a file it knows nothing about: silence, not an outage."""
    gateway.answer = lambda _r: httpx.Response(200, content=b"")

    answered = _post(http, {"project": PID})

    assert answered.status_code == 200, answered.text
    assert answered.json()["text"] == ""


def test_without_a_token_nothing_is_asked(http: TestClient, gateway: _Gateway) -> None:
    assert _post(http, {"project": PID}, auth=None).status_code == 401
    assert gateway.asked == []


@pytest.mark.parametrize(("body", "field"), [
    ({"project": ""}, "project"),
    ({"budget_chars": 8000}, "project"),
    ({"project": PID, "budget_chars": 0}, "budget_chars"),
    ({"project": PID, "budget_chars": True}, "budget_chars"),
    ({"project": PID, "inline_chars": -1}, "inline_chars"),
    ({"project": PID, "place": 5}, "place"),
    ({"project": PID, "spent_chars": -1}, "spent_chars"),
    ({"project": PID, "limits_max_age_s": 1.5}, "limits_max_age_s"),
    ({"project": PID, "window": {"conventions": {"k": "60"}, "knowledge": []}}, "window.conventions"),
    ({"project": PID, "window": {"conventions": {}, "knowledge": [1]}}, "window.knowledge"),
    ({"project": PID, "window": ["fqn"]}, "window"),
    ([PID], "object"),
])
def test_a_malformed_body_is_refused_by_name_before_anything_is_asked(
    http: TestClient, gateway: _Gateway, body: object, field: str,
) -> None:
    answered = _post(http, body)

    assert answered.status_code == 400, answered.text
    assert field in answered.text
    assert gateway.asked == []


def test_a_window_of_ten_times_the_largest_reader_is_answered_and_honoured(
    http: TestClient, gateway: _Gateway,
) -> None:
    """The window grows with the session: every entry it was shown, every rule it holds. At ten
    times the largest measured reader the body stays inside half the route's cap, and the render
    still honours it — the address of what the reader was shown is not repeated."""
    width = SHOWN_FQN_LONGEST_CHARS - len(f"{PID}::knowledge/note/")
    shown = [f"{PID}::knowledge/note/{i:0{width}x}" for i in range(SHOWN_TO_ONE_READER * HEADROOM)]
    rules = {f"{i:032x}": 60 + i for i in range(BIG_CRM.entity_rules * HEADROOM)}
    held = _context()["withheld"][0]["fqn"]
    body = {"project": PID, "budget_chars": 180_000, "inline_chars": 8_000,
            "window": {"conventions": rules, "knowledge": [*shown, held]}}
    sent = json.dumps(body)
    assert len(sent) < MAX_BODY_BYTES // 2, f"control: the cap leaves room at ten times ({len(sent)} bytes)"

    answered = _post(http, body)

    assert answered.status_code == 200, answered.text
    text = answered.json()["text"]
    assert "1 of them were delivered to this session earlier" in text, "control: the held entry was counted"
    assert "re-read it with" not in text, "the address of what the reader was shown was repeated"
    assert answered.json()["text"].count("[MUST]") == 4, "control: rules the window does not hold arrive"


def test_a_body_past_the_cap_is_refused_with_its_size(http: TestClient, gateway: _Gateway) -> None:
    body = {"project": PID, "window": {"conventions": {}, "knowledge": ["k" * 100] * (MAX_BODY_BYTES // 100)}}
    sent = json.dumps(body)
    assert len(sent) > MAX_BODY_BYTES, "control: the body is past the cap"

    answered = http.post(ROUTE, params=httpx.QueryParams(tuple(QUERY)), content=sent, headers={"Authorization": TOKEN})

    assert answered.status_code == 413
    assert str(len(sent)) in answered.text and str(MAX_BODY_BYTES) in answered.text
    assert gateway.asked == []

