"""`POST /mcp/hooks/project-rules` renders the project's rules for a hook, as its caller (HK-1.2).

The hooks used to download the rulebook and render it on the developer's machine
(`format_project_rules.py`); now mcp-server renders it and the hook sends what only it knows —
the channel and its ceiling, how much the session was handed, the rotation's cursor and what the
reader's window holds. The person's limits the route reads itself, with the hook's token (ADR-149,
`person_limits.py`). Driven here through the server's real app and the real gateway client, with
only the gateway's network replaced, so the route, its registration, the token it forwards and the
paths it asks are the product's own.

A hook reads the route's status, not its body, to choose what to say
(`hook_handle_read_failure`): 404 drops its cached project silently, 401/403 is a token notice,
anything else the UNAVAILABLE banner. So every refusal here keeps the status of whoever refused.

What it does not see: nginx (`test_every_hook_route_is_served_and_proxied.py`), the hooks' side
(`tests/unit/test_hooks/test_the_hooks_send_their_window_to_the_rules_route.py`), and the render's
own rules (the rotation and limit tests in `tests/unit/test_hooks/`).
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from typing import TYPE_CHECKING

import httpx
import mcp_server.client as client_module
import pytest
from mcp_server.gateway_client import AsyncHTTPClient
from mcp_server.hook_delivery import route
from mcp_server.hook_delivery.person_limits import DeliveryLimits, LimitsCache
from mcp_server.hook_delivery.project_rules import RulesRequest, render_project_rules, under_limits, version_of
from mcp_server.hook_delivery.route import MAX_BODY_BYTES
from starlette.testclient import TestClient

from tests.scale_profile import HEADROOM, PROJECT_RULES_LARGEST

if TYPE_CHECKING:
    import httpx2  # what the Starlette test client answers with

PID = "0b9d6c1e-3a5f-4c2e-9d7a-1f2e3d4c5b6a"
ROUTE = "/mcp/hooks/project-rules"
TOKEN = "Bearer hook-token"
PROFILE = "/api/v1/profile/context-delivery"
SCOPE = f"/api/v1/projects/{PID}/conventions/project-scope"


def _book(n: int = 12, size: int = 900) -> list[dict[str, str]]:
    return [
        {"fqn": f"{PID}::convention/rule-{i:02d}", "name": f"rule {i}", "severity": "must",
         "description": f"R{i:02d} " + "r" * size, "content_hash": f"h{i:02d}"}
        for i in range(n)
    ]


class _Gateway:
    """The gateway's network: what it answers, and every request it was asked."""

    def __init__(self) -> None:
        self.asked: list[httpx.Request] = []
        self.answer: Callable[[httpx.Request], httpx.Response] = (
            lambda _r: httpx.Response(200, json=_book())
        )
        #: What `GET /profile/context-delivery` answers: the person's limits, all unset by default.
        self.limits: Callable[[httpx.Request], httpx.Response] = lambda _r: httpx.Response(200, json={})

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(request)
        if request.url.path == "/api/v1/projects":
            return httpx.Response(200, json={"projects": [{"id": PID, "name": "suite"}]})
        if request.url.path == PROFILE:
            return self.limits(request)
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


def _post(http: TestClient, body: object, *, auth: str | None = TOKEN) -> httpx2.Response:
    headers = {"Authorization": auth} if auth else {}
    return http.post(ROUTE, content=json.dumps(body), headers=headers)


def _body(**fields: object) -> dict[str, object]:
    """A hook's body: the prompt channel of project PID unless the test names otherwise."""
    return {"project": PID, "channel": "rules_per_prompt", **fields}


def _limits(gateway: _Gateway, **values: object) -> None:
    gateway.limits = lambda _r: httpx.Response(200, json=values)


def test_the_answer_is_the_render_of_what_the_gateway_serves_to_the_hook_s_caller(
    http: TestClient, gateway: _Gateway,
) -> None:
    answered = _post(http, _body(budget_chars=8000, cursor=""))

    assert answered.status_code == 200, answered.text
    expected = render_project_rules(_book(), RulesRequest(budget=8000, cursor="")).to_wire()
    assert answered.json() == {**expected, "session_spent": False, "person_has_limits": False,
                               "person_limit_chars": None}
    assert expected["text"] and expected["next_cursor"], "control: a rotation of 12 rules turns"
    assert [r.url.path for r in gateway.asked] == [PROFILE, SCOPE]
    assert all(r.headers["authorization"] == TOKEN for r in gateway.asked), (
        "the gateway must be asked as the hook's caller")


@pytest.mark.parametrize("disabled", [False, True])
def test_the_prompt_reports_its_session_even_with_rules_off(
    http: TestClient, gateway: _Gateway, disabled: bool,
) -> None:
    if disabled:
        _limits(gateway, rules_per_prompt=0)
    answered = _post(http, _body(session_id="first & only"))
    assert answered.status_code == 200
    (request,) = gateway.paths(SCOPE)
    assert request.url.params["session_id"] == "first & only"
    assert request.url.params.get("include_rules", "true") == ("false" if disabled else "true")
    assert bool(answered.json()["text"]) is not disabled


def test_the_window_the_hook_names_reaches_the_render(http: TestClient, gateway: _Gateway) -> None:
    """The rulebook's road: a window that holds every rule at its version gets nothing new."""
    held = {c["fqn"]: c["content_hash"] for c in _book()}
    answered = _post(http, _body(window=held))

    assert answered.status_code == 200, answered.text
    assert answered.json()["text"] == "", "a window holding every rule was sent rules again"
    assert _post(http, _body(window={})).json()["text"], "control: an empty window gets them"


def test_a_project_named_by_name_is_resolved_for_the_caller(http: TestClient, gateway: _Gateway) -> None:
    answered = _post(http, _body(project="suite"))

    assert answered.status_code == 200, answered.text
    assert [r.url.path for r in gateway.asked][-1] == SCOPE


def test_a_name_nobody_can_see_is_not_found_not_an_outage(http: TestClient, gateway: _Gateway) -> None:
    """A stale or renamed project heals silently in the hook only on 404; a 503 would raise the
    UNAVAILABLE banner on every prompt of that session."""
    answered = _post(http, _body(project="no-such-project"))

    assert answered.status_code == 404, answered.text
    assert "no-such-project" in answered.text


@pytest.mark.parametrize("status", [401, 403, 404, 500])
def test_a_gateway_refusal_keeps_its_status(http: TestClient, gateway: _Gateway, status: int) -> None:
    gateway.answer = lambda _r: httpx.Response(status, json={"detail": "refused"})

    answered = _post(http, _body())

    assert answered.status_code == status, answered.text


def test_an_unreachable_gateway_is_an_outage(http: TestClient, gateway: _Gateway) -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    gateway.answer = down

    assert _post(http, _body()).status_code == 503


def test_an_answer_that_is_not_json_is_an_outage_not_a_missing_project(
    http: TestClient, gateway: _Gateway,
) -> None:
    gateway.answer = lambda _r: httpx.Response(200, text="<html>proxy error</html>")

    assert _post(http, _body()).status_code == 503


def test_without_a_token_nothing_is_asked(http: TestClient, gateway: _Gateway) -> None:
    assert _post(http, _body(), auth=None).status_code == 401
    assert gateway.asked == []


@pytest.mark.parametrize(("body", "field"), [
    (_body(project=""), "project"),
    ({"budget_chars": 8000, "channel": "rules_per_prompt"}, "project"),
    (_body(budget_chars=0), "budget_chars"),
    (_body(budget_chars=True), "budget_chars"),
    ({"project": PID}, "channel"),
    (_body(channel="file_knowledge"), "channel"),
    (_body(session_id=["s"]), "session_id"),
    (_body(spent_chars=-1), "spent_chars"),
    (_body(limits_max_age_s="soon"), "limits_max_age_s"),
    (_body(cursor=5), "cursor"),
    (_body(window={"convention/a": 1}), "window"),
    (_body(held=["convention/a"]), "held"),
    ([PID], "object"),
])
def test_a_malformed_body_is_refused_by_name_before_anything_is_asked(
    http: TestClient, gateway: _Gateway, body: object, field: str,
) -> None:
    answered = _post(http, body)

    assert answered.status_code == 400, answered.text
    assert field in answered.text
    assert gateway.asked == []


def test_a_body_that_is_not_json_is_a_bad_request(http: TestClient, gateway: _Gateway) -> None:
    answered = http.post(ROUTE, content=b"{not json", headers={"Authorization": TOKEN})

    assert answered.status_code == 400
    assert gateway.asked == []


def test_a_window_of_ten_times_the_largest_rulebook_is_answered_with_what_changed(
    http: TestClient, gateway: _Gateway,
) -> None:
    """The window record is a row per rule; at ten times the largest measured rulebook the body
    stays well inside the route's cap and the answer is the changed rules only."""
    book = _book(PROJECT_RULES_LARGEST * HEADROOM, size=300)
    gateway.answer = lambda _r: httpx.Response(200, json=book)
    window = {c["fqn"]: version_of(c) for c in book}
    changed = [c["fqn"] for c in book[::97]]
    for fqn in changed:
        window[fqn] = "an older version"
    body = _body(channel="rulebook_at_start", budget_chars=180_000, window=window, held=dict(window))
    assert len(json.dumps(body)) < MAX_BODY_BYTES // 2, "control: the cap leaves room at ten times"

    answered = _post(http, body)

    assert answered.status_code == 200, answered.text
    text = answered.json()["text"]
    assert all(f"({fqn.split('::', 1)[1]})" in text for fqn in changed), "a changed rule did not arrive"
    assert text.count("[MUST]") == len(changed), "rules the window holds at their version arrived again"


def test_a_body_past_the_cap_is_refused_with_its_size(http: TestClient, gateway: _Gateway) -> None:
    body = _body(held={f"convention/r{i}": "v" * 64 for i in range(MAX_BODY_BYTES // 64)})
    sent = json.dumps(body)
    assert len(sent) > MAX_BODY_BYTES, "control: the body is past the cap"

    answered = http.post(ROUTE, content=sent, headers={"Authorization": TOKEN})

    assert answered.status_code == 413
    assert str(len(sent)) in answered.text and str(MAX_BODY_BYTES) in answered.text
    assert gateway.asked == []


class TestThePersonsLimits:
    """The route reads the person's limits with the hook's token and holds the channel to them (ADR-149)."""

    def test_the_channel_s_limit_bounds_the_render_and_is_named(self, http: TestClient, gateway: _Gateway) -> None:
        _limits(gateway, rules_per_prompt=2000)

        answer = _post(http, _body()).json()

        expected = under_limits(RulesRequest(), DeliveryLimits.from_profile({"rules_per_prompt": 2000}), 0)
        assert answer == expected.answer(_book())
        assert 0 < len(answer["text"]) <= 2000 and "Context delivery limits" in answer["text"]
        assert (answer["person_limit_chars"], answer["person_has_limits"]) == (2000, True)
        assert gateway.paths(PROFILE)[0].headers["authorization"] == TOKEN, "read as the hook's caller"

    def test_the_channel_the_hook_names_is_the_one_held_to_its_limit(self, http: TestClient, gateway: _Gateway) -> None:
        _limits(gateway, rulebook_at_start=0)

        prompt = _post(http, _body()).json()
        rulebook = _post(http, _body(channel="rulebook_at_start", budget_chars=180_000)).json()

        assert prompt["text"] and prompt["person_limit_chars"] is None, "control: the prompt channel is not limited"
        assert rulebook["text"] == "" and rulebook["person_limit_chars"] == 0

    def test_a_channel_switched_off_is_not_fetched(self, http: TestClient, gateway: _Gateway) -> None:
        """Nothing can be said on it, so the rulebook — up to 234 KB — is not downloaded for it."""
        _limits(gateway, rulebook_at_start=0)

        answer = _post(http, _body(channel="rulebook_at_start", budget_chars=180_000)).json()

        assert answer == {"text": "", "next_cursor": None, "versions": None, "session_spent": False,
                          "person_has_limits": True, "person_limit_chars": 0}
        assert gateway.paths(SCOPE) == []

    def test_a_spent_session_is_told_so_and_nothing_is_fetched(self, http: TestClient, gateway: _Gateway) -> None:
        _limits(gateway, session_total=3000)

        within = _post(http, _body(spent_chars=1000)).json()
        spent = _post(http, _body(spent_chars=2600)).json()

        assert within["text"] and within["session_spent"] is False and within["person_limit_chars"] == 2000
        assert spent["text"] == "" and spent["session_spent"] is True
        assert len(gateway.paths(SCOPE)) == 1, "the spent session's turn asked for no rules"

    @pytest.mark.parametrize("status", [404, 500])
    def test_an_unanswered_read_of_the_limits_is_no_limits(
        self, http: TestClient, gateway: _Gateway, status: int,
    ) -> None:
        gateway.limits = lambda _r: httpx.Response(status, json={"detail": "no"})

        answer = _post(http, _body())

        assert answer.status_code == 200, answer.text
        assert answer.json()["text"].count("[MUST]") >= 7, "the 8 000-character channel carries ~8 rules of 900"
        assert answer.json()["person_has_limits"] is False

    def test_the_limits_are_read_once_a_minute_unless_the_hook_asks_for_a_fresh_read(
        self, http: TestClient, gateway: _Gateway,
    ) -> None:
        for _ in range(3):
            _post(http, _body())
        assert len(gateway.paths(PROFILE)) == 1
        _post(http, _body(limits_max_age_s=0))
        assert len(gateway.paths(PROFILE)) == 2
