"""The GitHub App's installations, as GitHub lists them, beside Council's record (ADR-172).

2026-09-28, measured: the App was installed on GitHub while its Setup URL was missing
(installation 165778124 is in ``GET /app/installations``), and no ``/callback`` ever reached
Council — so Council had no ``forge_installation`` row and nobody could see why. These tests
pin the read that makes that visible: GitHub's list, each entry marked recorded or not.

Hermetic: GitHub is an ``httpx.MockTransport`` answering in the shape GitHub documents for
"List installations for the authenticated app"; state-service is a double of the two RPCs
the join uses. A real RSA key signs the App JWT, as in ``test_connection_test.py``.
"""
from __future__ import annotations

from typing import Any
from urllib.parse import parse_qs, urlparse

import grpclib
import httpx
import jwt
import pytest
from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.forge.v1 import ListAppInstallationsRequest
from ai_council_proto.ai_council.state.v1 import (
    FindForgeInstallationsRequest,
    ForgeInstallation,
    GetUserRequest,
    GetUserResponse,
    ListForgeInstallationsResponse,
    UserInfo,
)
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from forge_service.app_installations import AppInstallations
from forge_service.connection_test import (
    INSTALLATION_PAGE_SIZE,
    MAX_INSTALLATION_PAGES,
    GitHubAppInstallation,
    GitHubAppInstallations,
    GitHubAppRefusedError,
    list_github_app_installations,
)
from forge_service.servicer import ForgeServicer

from tests.unit.test_forge_service.token_connector_doubles import NoTokenConnector
from tests.unit.test_forge_service.user_scoped_stand_in import STAND_IN_TABLE


def _rsa_pem() -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("ascii")


_PEM = _rsa_pem()


def _fake_dns(_host: str) -> list[str]:
    return ["93.184.216.34"]


def _client(handler: Any) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def _installation(n: int, *, login: str = "", account_type: str = "User", **over: Any) -> dict[str, Any]:
    """One entry of ``GET /app/installations`` as GitHub documents it (fields this read uses,
    plus a few it ignores — an answer carrying more than we read must still parse)."""
    entry: dict[str, Any] = {
        "id": n,
        "account": {"login": login or f"acct-{n}", "id": 9000 + n, "type": account_type},
        "repository_selection": "all",
        "html_url": f"https://github.com/settings/installations/{n}",
        "app_id": 5107032,
        "app_slug": "ai-council-local",
        "target_type": account_type,
        "created_at": "2026-09-28T12:37:53Z",
        "updated_at": "2026-09-28T13:40:02Z",
        "suspended_at": None,
        "permissions": {"contents": "write", "metadata": "read"},
    }
    entry.update(over)
    return entry


async def _list(handler: Any, **kwargs: Any) -> GitHubAppInstallations:
    async with _client(handler) as http:
        return await list_github_app_installations(
            app_id=kwargs.pop("app_id", "5107032"),
            private_key_pem=kwargs.pop("private_key_pem", _PEM),
            api_base_url=kwargs.pop("api_base_url", "https://api.github.com"),
            http=http,
            resolver=kwargs.pop("resolver", _fake_dns),
            **kwargs,
        )


@pytest.mark.asyncio
class TestListGitHubAppInstallations:
    async def test_reads_every_page_as_the_app_itself(self) -> None:
        seen: list[httpx.Request] = []
        pages = {
            1: [_installation(n) for n in range(1, INSTALLATION_PAGE_SIZE + 1)],
            2: [_installation(1001, login="keycloak-fan", account_type="Organization")],
        }

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            query = parse_qs(urlparse(str(request.url)).query)
            assert query["per_page"] == [str(INSTALLATION_PAGE_SIZE)]
            return httpx.Response(200, json=pages[int(query["page"][0])])

        listing = await _list(handler)

        assert listing.complete is True
        assert len(listing.installations) == INSTALLATION_PAGE_SIZE + 1
        assert [urlparse(str(r.url)).path for r in seen] == ["/app/installations"] * 2
        # Signed as the App: an RS256 JWT whose issuer is the App ID.
        claims = jwt.decode(
            seen[0].headers["Authorization"].removeprefix("Bearer "),
            options={"verify_signature": False},
        )
        assert claims["iss"] == "5107032"
        last = listing.installations[-1]
        assert last == GitHubAppInstallation(
            installation_id="1001",
            account_login="keycloak-fan",
            account_type="Organization",
            repository_selection="all",
            html_url="https://github.com/settings/installations/1001",
            installed_at=1790599073,
            suspended=False,
        )

    async def test_a_full_last_page_under_the_cap_says_the_list_may_go_on(self) -> None:
        calls = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            page = int(parse_qs(urlparse(str(request.url)).query)["page"][0])
            start = (page - 1) * INSTALLATION_PAGE_SIZE
            return httpx.Response(
                200, json=[_installation(start + n) for n in range(1, INSTALLATION_PAGE_SIZE + 1)],
            )

        listing = await _list(handler)

        assert calls == MAX_INSTALLATION_PAGES
        assert len(listing.installations) == MAX_INSTALLATION_PAGES * INSTALLATION_PAGE_SIZE
        assert listing.complete is False

    async def test_a_suspended_installation_says_so(self) -> None:
        listing = await _list(lambda _r: httpx.Response(
            200, json=[_installation(7, suspended_at="2026-09-20T10:00:00Z")],
        ))
        assert listing.installations[0].suspended is True

    async def test_rejected_credentials_are_named_for_the_person_who_fixes_them(self) -> None:
        with pytest.raises(GitHubAppRefusedError) as exc:
            await _list(lambda _r: httpx.Response(401, json={"message": "Bad credentials"}))
        assert "401" in str(exc.value)
        assert "private key" in str(exc.value).lower()

    async def test_a_github_server_error_is_github_not_answering_not_a_bad_app(self) -> None:
        # 5xx is GitHub's side: the caller answers "try again", never "fix your App".
        with pytest.raises(httpx.HTTPStatusError):
            await _list(lambda _r: httpx.Response(502))

    async def test_an_answer_that_is_not_a_list_is_refused_with_what_came(self) -> None:
        with pytest.raises(GitHubAppRefusedError) as exc:
            await _list(lambda _r: httpx.Response(200, json={"message": "Not Found"}))
        assert "installations" in str(exc.value)

    async def test_an_internal_address_is_refused_before_a_key_is_signed(self) -> None:
        def handler(_r: httpx.Request) -> httpx.Response:  # pragma: no cover
            raise AssertionError("must not reach the network for a refused address")

        with pytest.raises(GitHubAppRefusedError) as exc:
            await _list(
                handler,
                api_base_url="http://neo4j:7474",
                private_key_pem="not a key",
                resolver=lambda _h: ["172.20.0.5"],
            )
        # The ADDRESS refused it: had the key been signed first, the refusal would name the key.
        assert "172.20.0.5" in str(exc.value)
        assert "private key" not in str(exc.value).lower()

    async def test_a_key_that_does_not_sign_is_a_credential_error(self) -> None:
        def handler(_r: httpx.Request) -> httpx.Response:  # pragma: no cover
            raise AssertionError("must not reach the network with an unsignable key")

        with pytest.raises(GitHubAppRefusedError) as exc:
            await _list(handler, private_key_pem="-----BEGIN NONSENSE-----")
        assert "private key" in str(exc.value).lower()


# ---------------------------------------------------------------------------------------------
# The servicer: GitHub's list beside Council's record.
# ---------------------------------------------------------------------------------------------


class _Listing:
    """The App's installations as the flow provider would read them."""

    def __init__(self, result: GitHubAppInstallations | None | BaseException) -> None:
        self.result = result

    async def list_github_installations(self) -> GitHubAppInstallations | None:
        if isinstance(self.result, BaseException):
            raise self.result
        return self.result


class _Ledger:
    """state-service's two RPCs the join reads — FindForgeInstallations and GetUser."""

    def __init__(
        self,
        recorded: dict[str, str],
        emails: dict[str, str],
        *,
        find_fails: BaseException | None = None,
        user_fails: BaseException | None = None,
    ) -> None:
        self.recorded = recorded
        self.emails = emails
        self.find_fails = find_fails
        self.user_fails = user_fails
        self.find_calls: list[FindForgeInstallationsRequest] = []

    async def find_forge_installations(
        self, request: FindForgeInstallationsRequest,
    ) -> ListForgeInstallationsResponse:
        self.find_calls.append(request)
        if self.find_fails is not None:
            raise self.find_fails
        return ListForgeInstallationsResponse(installations=[
            ForgeInstallation(
                id=f"row-{iid}", user_id=self.recorded[iid], provider=request.provider,
                installation_id=iid, repos_json="[]", created_at=Timestamp(seconds=1),
            )
            for iid in request.installation_ids if iid in self.recorded
        ])

    async def get_user(self, request: GetUserRequest) -> GetUserResponse:
        if self.user_fails is not None:
            raise self.user_fails
        return GetUserResponse(user=UserInfo(id=request.id, email=self.emails[request.id]))


class _NoResolver:
    async def resolve(self, **_: Any) -> Any:  # pragma: no cover
        raise AssertionError("listing installations resolves no adapter")


class _NoFlows:
    def requested_scopes(self, provider: str, instance_url: str) -> str:  # noqa: ARG002
        raise AssertionError("not expected")

    async def get_code_flow(self, provider: str, user_id: str) -> Any:  # pragma: no cover
        return None

    async def get_code_completion_flow(self, provider: str) -> Any:  # pragma: no cover
        return None

    def token_connector(self) -> NoTokenConnector:
        return NoTokenConnector()

    async def get_github_flow(self) -> Any:  # pragma: no cover
        return None

    async def test_connection(self, *_: Any, **__: Any) -> Any:  # pragma: no cover
        raise AssertionError("not called")


def _servicer(listing: _Listing, ledger: _Ledger | None) -> ForgeServicer:
    return ForgeServicer(
        adapter_resolver=_NoResolver(),
        flow_provider=_NoFlows(),
        installations=None if ledger is None else AppInstallations(listing=listing, ledger=ledger),
        forges=STAND_IN_TABLE,
    )


def _github(*installations: GitHubAppInstallation, complete: bool = True) -> GitHubAppInstallations:
    return GitHubAppInstallations(installations=list(installations), complete=complete)


def _gh(iid: str, login: str) -> GitHubAppInstallation:
    return GitHubAppInstallation(
        installation_id=iid, account_login=login, account_type="User",
        repository_selection="selected", html_url=f"https://github.com/settings/installations/{iid}",
        installed_at=1790599073, suspended=False,
    )


@pytest.mark.asyncio
class TestListAppInstallations:
    async def test_marks_each_installation_recorded_or_not_and_names_whom_for(self) -> None:
        ledger = _Ledger(recorded={"165778124": "u-a"}, emails={"u-a": "admin@ai-council.local"})
        servicer = _servicer(_Listing(_github(_gh("165778124", "wirbi"), _gh("170000001", "acme"))), ledger)

        resp = await servicer.list_app_installations(ListAppInstallationsRequest(provider="github"))

        assert resp.complete is True
        by_id = {i.installation_id: i for i in resp.installations}
        assert by_id["165778124"].recorded is True
        assert by_id["165778124"].recorded_for_user_id == "u-a"
        assert by_id["165778124"].recorded_for_email == "admin@ai-council.local"
        assert by_id["170000001"].recorded is False
        assert by_id["170000001"].recorded_for_user_id == ""
        assert by_id["170000001"].account_login == "acme"
        assert by_id["170000001"].html_url.endswith("/170000001")
        assert ledger.find_calls[0].provider == "github"

    async def test_a_partial_github_list_stays_partial(self) -> None:
        servicer = _servicer(_Listing(_github(_gh("1", "a"), complete=False)), _Ledger({}, {}))
        resp = await servicer.list_app_installations(ListAppInstallationsRequest(provider="github"))
        assert resp.complete is False

    async def test_never_asks_state_service_about_more_ids_than_it_accepts(self) -> None:
        # The bound is state-service's own cap, read from state-service: a slice sized by
        # forge-service's constant alone would pass this test whatever that constant said.
        from state_service.connection_rpcs import FIND_FORGE_INSTALLATIONS_MAX

        count = 2 * FIND_FORGE_INSTALLATIONS_MAX + 3
        many = [_gh(str(n), f"a{n}") for n in range(count)]
        ledger = _Ledger({"7": "u-a"}, {"u-a": "a@x.test"})
        servicer = _servicer(_Listing(_github(*many)), ledger)

        resp = await servicer.list_app_installations(ListAppInstallationsRequest(provider="github"))

        assert len(resp.installations) == count
        assert all(len(c.installation_ids) <= FIND_FORGE_INSTALLATIONS_MAX for c in ledger.find_calls)
        asked = [iid for c in ledger.find_calls for iid in c.installation_ids]
        assert sorted(asked) == sorted(str(n) for n in range(count))
        assert [i.installation_id for i in resp.installations if i.recorded] == ["7"]

    async def test_a_forge_connected_with_the_user_s_own_credential_has_no_app_installations(self) -> None:
        servicer = _servicer(_Listing(_github()), _Ledger({}, {}))
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.list_app_installations(ListAppInstallationsRequest(provider="gitlab"))
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_an_app_not_configured_says_where_to_configure_it(self) -> None:
        servicer = _servicer(_Listing(None), _Ledger({}, {}))
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.list_app_installations(ListAppInstallationsRequest(provider="github"))
        assert exc.value.status == grpclib.const.Status.FAILED_PRECONDITION
        assert "Settings" in str(exc.value.message)

    async def test_github_refusing_the_app_is_its_sentence(self) -> None:
        refusal = GitHubAppRefusedError("GitHub rejected the App credentials (HTTP 401).")
        servicer = _servicer(_Listing(refusal), _Ledger({}, {}))
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.list_app_installations(ListAppInstallationsRequest(provider="github"))
        assert exc.value.status == grpclib.const.Status.FAILED_PRECONDITION
        assert "401" in str(exc.value.message)

    async def test_github_not_answering_is_unavailable(self) -> None:
        servicer = _servicer(_Listing(httpx.ConnectError("boom")), _Ledger({}, {}))
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.list_app_installations(ListAppInstallationsRequest(provider="github"))
        assert exc.value.status == grpclib.const.Status.UNAVAILABLE

    async def test_an_unreadable_record_returns_no_list_rather_than_false_marks(self) -> None:
        # "Not recorded" read off a ledger that did not answer would be a lie about every row.
        ledger = _Ledger({}, {}, find_fails=grpclib.GRPCError(grpclib.const.Status.UNAVAILABLE, "down"))
        servicer = _servicer(_Listing(_github(_gh("1", "a"))), ledger)
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.list_app_installations(ListAppInstallationsRequest(provider="github"))
        assert exc.value.status == grpclib.const.Status.UNAVAILABLE
        assert "state-service" in str(exc.value.message)

    async def test_a_user_that_cannot_be_named_keeps_the_record(self) -> None:
        ledger = _Ledger(
            recorded={"1": "u-gone"}, emails={},
            user_fails=grpclib.GRPCError(grpclib.const.Status.NOT_FOUND, "no such user"),
        )
        servicer = _servicer(_Listing(_github(_gh("1", "a"))), ledger)

        resp = await servicer.list_app_installations(ListAppInstallationsRequest(provider="github"))

        row = resp.installations[0]
        assert row.recorded is True
        assert row.recorded_for_user_id == "u-gone"
        assert row.recorded_for_email == ""

    async def test_not_wired_is_named(self) -> None:
        servicer = _servicer(_Listing(_github(_gh("1", "a"))), None)
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.list_app_installations(ListAppInstallationsRequest(provider="github"))
        assert exc.value.status == grpclib.const.Status.UNAVAILABLE
