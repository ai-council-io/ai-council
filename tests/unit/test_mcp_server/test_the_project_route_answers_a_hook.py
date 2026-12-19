"""`GET /mcp/hooks/project` names the project a hook's directory belongs to (HK-1.2, step 5).

The hooks used to download every project the caller can see and match the directory's name on the
developer's machine (a `python3 -c` inside `hook_resolve_project`). Now the hook sends the name and
the digest of its checkout's `origin`, and mcp-server matches them against the same listing the hook
used to read — `GET /api/v1/projects?all_companies=true` asked with the hook's own token — so what a
person can see is decided where it always was, by the gateway.

The rules are the hook's, unchanged, with one added after the exact id: the checkout's `origin`
names one visible repository. A directory's name is whatever somebody called the folder; the remote
is what git says the checkout is.

Driven through the server's real app and the real gateway client, with only the gateway's network
replaced. What it does not see: the hook's side
(`tests/unit/test_hooks/test_a_directory_resolves_through_the_project_route.py`), nginx
(`test_every_hook_route_is_served_and_proxied.py`).
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import TYPE_CHECKING

import httpx
import mcp_server.client as client_module
import pytest
from ai_council_shared.repo_identity import identity_digest, repository_identity
from mcp_server.gateway_client import AsyncHTTPClient
from mcp_server.hook_delivery.project_lookup import Found, lookup
from starlette.testclient import TestClient

if TYPE_CHECKING:
    import httpx2  # what the Starlette test client answers with

ROUTE = "/mcp/hooks/project"
TOKEN = "Bearer hook-token"
LISTING = "/api/v1/projects"

A = "11111111-2222-3333-4444-555555555555"
B = "22222222-3333-4444-5555-666666666666"
C = "33333333-4444-5555-6666-777777777777"


def _repo(name: str, url: str = "", local_path: str | None = None) -> dict[str, object]:
    return {"name": name, "canonical_url": url, "local_path": local_path}


def _digest(url: str) -> str:
    return identity_digest(repository_identity(url))


#: Three visible projects: one single-repository, one with two repositories, one whose name contains
#: another's. The URLs are deliberately unlike the names, so a rule matching by name cannot stand in
#: for the remote rule, and the remote rule cannot stand in for a name rule.
PROJECTS: list[dict[str, object]] = [
    {"id": A, "name": "billing", "repository_url": "https://forge.example.com/team/payments-core",
     "repositories": [_repo("payments-core", "https://forge.example.com/team/payments-core.git")]},
    {"id": B, "name": "Suite", "repository_url": "",
     "repositories": [_repo("suite-api", "git@forge.example.com:team/suite-api.git", "/srv/checkouts/api"),
                      _repo("suite-web", "https://forge.example.com/team/suite-web")]},
    {"id": C, "name": "billing-reports", "repository_url": "/clones/" + C, "repositories": []},
]


@pytest.mark.parametrize(
    ("name", "remote", "expected"),
    [
        # The hook's own rules, unchanged.
        (A, "", Found(A, "", "id")),
        (A.upper(), "", Found(A, "", "id")),
        ("billing", "", Found(A, "", "name")),
        ("SUITE", "", Found(B, "", "name")),
        ("payments-core", "", Found(A, "", "repository_url")),
        (C, "", Found(C, "", "id")),
        ("suite-web", "", Found(B, "suite-web", "repository")),
        ("api", "", Found(B, "suite-api", "repository")),
        ("reports", "", Found(C, "", "partial")),
        ("bill", "", None),  # two partial hits: no guess
        ("", "", None),
        ("nobody", "", None),
        # The remote: a checkout of payments-core in a folder named after something else.
        ("whatever", _digest("https://forge.example.com/team/payments-core"), Found(A, "", "remote")),
        # A remote outranks the folder's name: this checkout IS suite-web, whatever the folder says.
        ("billing", _digest("ssh://git@forge.example.com/team/suite-web.git"), Found(B, "suite-web", "remote")),
        # Spelled as git's scp form, with the repository a project of several: the prefix is named.
        ("x", _digest("git@forge.example.com:team/suite-api"), Found(B, "suite-api", "remote")),
        # A remote nobody owns leaves the name to decide.
        ("billing", _digest("https://elsewhere.example.org/team/other"), Found(A, "", "name")),
        # An exact id outranks the remote: a folder named by an id was named on purpose.
        (C, _digest("https://forge.example.com/team/suite-web"), Found(C, "", "id")),
    ],
)
def test_the_rules_answer_in_their_order(name: str, remote: str, expected: Found | None) -> None:
    assert lookup(PROJECTS, name, remote) == expected


def test_an_id_outranks_a_project_named_after_it() -> None:
    """When one project is NAMED another's id, the id wins. The listing spans every company the
    caller can reach (ADR-041), and a wrong project here writes one tenant's knowledge into another's
    (`knowledge/decision/1b0ad09c964e493a98268a5acd60c94f`)."""
    impostor = {"id": "55555555-6666-7777-8888-999999999999", "name": A, "repositories": []}

    assert lookup([impostor, *PROJECTS], A, "") == Found(A, "", "id")


def test_a_remote_two_projects_hold_decides_nothing() -> None:
    """`canonical_url` is unique in one installation, but a listing can still carry one repository
    twice under two spellings (`.git` or not, a case): two projects is no answer, and the name rules
    then speak as they always did."""
    twice = [*PROJECTS, {"id": "44444444-5555-6666-7777-888888888888", "name": "mirror",
                         "repositories": [_repo("mirror", "https://FORGE.example.com/team/payments-core")]}]
    remote = _digest("https://forge.example.com/team/payments-core")

    assert lookup(twice, "mirror", remote) == Found("44444444-5555-6666-7777-888888888888", "", "name")
    assert lookup(twice, "unrelated", remote) is None


def test_a_single_repository_project_found_by_remote_needs_no_prefix() -> None:
    """ADR-046: a path starts with the repository's name only inside a project of several. The
    name rule for a single-repository project has always answered without a prefix, and the remote
    rule answers the same project the same way."""
    remote = _digest("https://forge.example.com/team/payments-core")

    assert lookup(PROJECTS, "x", remote) == Found(A, "", "remote")
    assert lookup(PROJECTS, "billing", "") == Found(A, "", "name"), "control: the name rule agrees"


class _Gateway:
    """The gateway's network: the listing it serves, and every request it was asked."""

    def __init__(self) -> None:
        self.asked: list[httpx.Request] = []
        self.answer: Callable[[httpx.Request], httpx.Response] = (
            lambda _r: httpx.Response(200, json={"projects": PROJECTS, "total": len(PROJECTS)})
        )

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(request)
        return self.answer(request)


@pytest.fixture
def gateway(monkeypatch: pytest.MonkeyPatch) -> _Gateway:
    world = _Gateway()
    gw = AsyncHTTPClient(base_url="http://gateway.test")
    gw._client = httpx.AsyncClient(base_url="http://gateway.test", transport=httpx.MockTransport(world))  # noqa: SLF001
    monkeypatch.setattr(client_module, "_client", gw)
    return world


@pytest.fixture
def http() -> Iterator[TestClient]:
    from mcp_server.server import mcp  # noqa: PLC0415 — the real registration

    yield TestClient(mcp.streamable_http_app())


def _get(http: TestClient, *, auth: str | None = TOKEN, **params: str) -> httpx2.Response:
    headers = {"Authorization": auth} if auth else {}
    return http.get(ROUTE, params=params, headers=headers)


def test_the_answer_names_the_project_the_hook_s_caller_can_see(http: TestClient, gateway: _Gateway) -> None:
    answered = _get(http, name="api", remote="")

    assert answered.status_code == 200, answered.text
    assert answered.json() == {"project_id": B, "repository": "suite-api", "matched_by": "repository"}
    assert [(r.url.path, r.url.params.get("all_companies")) for r in gateway.asked] == [(LISTING, "true")], (
        "the listing is the one the hook used to read: everything the caller can reach")
    assert gateway.asked[0].headers["authorization"] == TOKEN, "the gateway must be asked as the hook's caller"


def test_the_remote_reaches_the_rules(http: TestClient, gateway: _Gateway) -> None:
    answered = _get(http, name="billing", remote=_digest("https://forge.example.com/team/suite-web"))

    assert answered.json() == {"project_id": B, "repository": "suite-web", "matched_by": "remote"}


def test_a_directory_nobody_can_see_is_a_404_saying_so(http: TestClient, gateway: _Gateway) -> None:
    answered = _get(http, name="nobody", remote="")

    assert answered.status_code == 404
    assert answered.json()["code"] == "no_visible_project_match"
    assert "nobody" in answered.text and "visible" in answered.text


def test_a_name_is_matched_as_the_machine_spelled_it(http: TestClient, gateway: _Gateway) -> None:
    """A folder's name may carry spaces; the hook's matcher never stripped them, nor does the route."""
    gateway.answer = lambda _r: httpx.Response(200, json={"projects": [
        {"id": A, "name": " billing", "repositories": []}, {"id": B, "name": "billing", "repositories": []}]})

    assert _get(http, name=" billing").json()["project_id"] == A
    assert _get(http, name="billing").json()["project_id"] == B


def test_no_name_is_a_400(http: TestClient, gateway: _Gateway) -> None:
    assert _get(http, remote="").status_code == 400
    assert not gateway.asked, "nothing to match: the gateway is not asked"


def test_no_credential_is_a_401_before_the_gateway(http: TestClient, gateway: _Gateway) -> None:
    assert _get(http, auth=None, name="billing").status_code == 401
    assert not gateway.asked


@pytest.mark.parametrize("status", [401, 403, 404])
def test_a_refused_listing_keeps_the_gateway_s_status(http: TestClient, gateway: _Gateway, status: int) -> None:
    gateway.answer = lambda _r: httpx.Response(status, json={"detail": "no"})

    answered = _get(http, name="billing")

    assert answered.status_code == status
    assert "no_visible_project_match" not in answered.text


def test_an_outage_is_a_503(http: TestClient, gateway: _Gateway) -> None:
    def down(_r: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    gateway.answer = down

    assert _get(http, name="billing").status_code == 503


def test_a_listing_that_is_not_one_is_a_503(http: TestClient, gateway: _Gateway) -> None:
    gateway.answer = lambda _r: httpx.Response(200, json=["not", "a", "listing"])

    assert _get(http, name="billing").status_code == 503
