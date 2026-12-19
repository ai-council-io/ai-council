"""ListUserForges RPC tests (T1.6, ADR-024).

The servicer aggregates two state-service RPCs into a single
provider-agnostic list used by the ``Settings → Git Forges`` UI page:

* ``GetUserOAuthToken(user_id, "gitlab")`` — at most one row (GitLab
  tokens are user-scoped).
* ``ListForgeInstallations(user_id, "github")`` — N rows (user may
  install the App against personal account + multiple orgs).

Repos count comes from parsing the opaque ``repos_json`` column on
the installation row; malformed JSON is logged-and-skipped (repos=0)
rather than failing the whole list — the UI should still let the user
see and manage a misbehaving installation.
"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import grpclib
import pytest
from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.forge.v1 import ListUserForgesRequest
from ai_council_proto.ai_council.state.v1 import (
    ForgeInstallation,
    GetUserOAuthTokenRequest,
    GetUserOAuthTokenResponse,
    ListForgeInstallationsRequest,
    ListForgeInstallationsResponse,
    UserOAuthToken,
)
from ai_council_shared.forge_providers import FORGE_PROVIDERS, ConnectStyle
from forge_service.servicer import ForgeServicer

from tests.unit.test_forge_service.token_connector_doubles import NoTokenConnector

#: The forges a person connects with a credential of their own, and those connected by
#: installing the deployment's App — in the shared list's order.
_OWN_CREDENTIAL = [k for k, spec in FORGE_PROVIDERS.items() if spec.connect_style is ConnectStyle.OAUTH_CODE]
_INSTALLED = [k for k, spec in FORGE_PROVIDERS.items() if spec.connect_style is ConnectStyle.APP_INSTALLATION]

# --------------------------------------------------------------------------- #
# Fakes                                                                       #
# --------------------------------------------------------------------------- #


_USER_ID = "00000000-0000-0000-0000-00000000044a"

class _FakeConnectionsReader:
    """Structural fake for ``ForgeConnectionsReader`` Protocol.

    Records requests so tests can assert the servicer forwarded the
    user_id + provider faithfully.  Each canned response is shaped
    exactly like the production state-service stub.
    """

    def __init__(self) -> None:
        self.get_token_calls: list[tuple[str, str]] = []
        self.list_install_calls: list[tuple[str, str]] = []
        #: The token row of each forge the user holds one on; none elsewhere.
        self.tokens: dict[str, GetUserOAuthTokenResponse] = {}
        self.installations_response = ListForgeInstallationsResponse(
            installations=[],
        )
        self.get_token_exception: BaseException | None = None
        self.list_install_exception: BaseException | None = None

    async def get_user_o_auth_token(
        self, request: GetUserOAuthTokenRequest,
    ) -> GetUserOAuthTokenResponse:
        self.get_token_calls.append((request.user_id, request.provider))
        if self.get_token_exception is not None:
            raise self.get_token_exception
        return self.tokens.get(request.provider, GetUserOAuthTokenResponse(found=False))

    async def list_forge_installations(
        self, request: ListForgeInstallationsRequest,
    ) -> ListForgeInstallationsResponse:
        self.list_install_calls.append((request.user_id, request.provider))
        if self.list_install_exception is not None:
            raise self.list_install_exception
        return self.installations_response


class _NullResolver:
    """AdapterResolver that must not be called from ListUserForges.

    The RPC aggregates state-service rows only — touching the adapter
    resolver here would mean the servicer is doing forge HTTP from a
    listing endpoint, which ADR-024 explicitly forbids.
    """

    async def resolve(self, **_: object) -> object:
        raise AssertionError(
            "adapter resolver must not be called from ListUserForges",
        )


class _NullFlowProvider:
    """ListUserForges doesn't touch flow handlers — return None for
    both so an accidental call would FAILED_PRECONDITION (visible)
    rather than silently default."""

    def requested_scopes(self, provider: str, instance_url: str) -> str:  # noqa: ARG002
        raise AssertionError("not expected")

    async def get_code_flow(self, provider: str, user_id: str) -> None:  # noqa: ARG002
        return None

    async def get_code_completion_flow(self, provider: str) -> None:
        return None

    def token_connector(self) -> NoTokenConnector:
        return NoTokenConnector()

    async def get_github_flow(self) -> None:
        return None

    async def test_connection(self, *_: Any, **__: Any) -> Any:  # pragma: no cover
        raise AssertionError("unreachable")


def _servicer(reader: _FakeConnectionsReader) -> ForgeServicer:
    return ForgeServicer(
        adapter_resolver=_NullResolver(),  # type: ignore[arg-type]
        flow_provider=_NullFlowProvider(),
        connections_reader=reader,
    )


# --------------------------------------------------------------------------- #
# Test data helpers                                                           #
# --------------------------------------------------------------------------- #


def _ts(seconds: int) -> Timestamp:
    return Timestamp(seconds=seconds)


_GITLAB_TOKEN_CREATED = 1_700_000_000
_GITHUB_INSTALL_1_CREATED = 1_700_001_000
_GITHUB_INSTALL_2_CREATED = 1_700_002_000


def _gitlab_token_row() -> UserOAuthToken:
    return UserOAuthToken(
        user_id=_USER_ID,
        provider="gitlab",
        access_token_enc=b"enc-access",
        refresh_token_enc=b"enc-refresh",
        scopes=["read_api", "write_repository"],
        created_at=_ts(_GITLAB_TOKEN_CREATED),
        updated_at=_ts(_GITLAB_TOKEN_CREATED),
    )


def _github_install(
    installation_id: str,
    repos: list[dict[str, object]],
    created_at: int = _GITHUB_INSTALL_1_CREATED,
) -> ForgeInstallation:
    import json as _json
    return ForgeInstallation(
        id=f"uuid-{installation_id}",
        user_id=_USER_ID,
        provider="github",
        installation_id=installation_id,
        repos_json=_json.dumps(repos),
        created_at=_ts(created_at),
    )


# --------------------------------------------------------------------------- #
# Happy paths                                                                 #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
class TestListUserForges:
    async def test_no_connections_returns_empty_list(self) -> None:
        reader = _FakeConnectionsReader()
        servicer = _servicer(reader)

        resp = await servicer.list_user_forges(
            ListUserForgesRequest(user_id=_USER_ID),
        )

        assert list(resp.connections) == []
        # Each forge is asked the way it is connected, every one of the shared list.
        assert reader.get_token_calls == [(_USER_ID, key) for key in _OWN_CREDENTIAL]
        assert reader.list_install_calls == [(_USER_ID, key) for key in _INSTALLED]

    async def test_gitlab_only_connection(self) -> None:
        reader = _FakeConnectionsReader()
        reader.tokens["gitlab"] = GetUserOAuthTokenResponse(
            token=_gitlab_token_row(),
            found=True,
        )
        servicer = _servicer(reader)

        resp = await servicer.list_user_forges(
            ListUserForgesRequest(user_id=_USER_ID),
        )

        assert len(resp.connections) == 1
        conn = resp.connections[0]
        assert conn.provider == "gitlab"
        assert conn.installation_id == ""
        assert conn.repos_count == 0
        assert list(conn.scopes) == ["read_api", "write_repository"]
        assert conn.connected_at.seconds == _GITLAB_TOKEN_CREATED

    async def test_github_only_connections(self) -> None:
        reader = _FakeConnectionsReader()
        reader.installations_response = ListForgeInstallationsResponse(
            installations=[
                _github_install(
                    installation_id="111",
                    repos=[{"full_name": "acme/alpha"}, {"full_name": "acme/beta"}],
                    created_at=_GITHUB_INSTALL_1_CREATED,
                ),
                _github_install(
                    installation_id="222",
                    repos=[{"full_name": "acme-org/gamma"}],
                    created_at=_GITHUB_INSTALL_2_CREATED,
                ),
            ],
        )
        servicer = _servicer(reader)

        resp = await servicer.list_user_forges(
            ListUserForgesRequest(user_id=_USER_ID),
        )

        assert len(resp.connections) == 2
        first, second = resp.connections
        assert first.provider == "github"
        assert first.installation_id == "111"
        assert first.repos_count == 2
        assert list(first.scopes) == []
        assert first.connected_at.seconds == _GITHUB_INSTALL_1_CREATED
        assert second.installation_id == "222"
        assert second.repos_count == 1
        assert second.connected_at.seconds == _GITHUB_INSTALL_2_CREATED

    async def test_both_providers_gitlab_first(self) -> None:
        reader = _FakeConnectionsReader()
        reader.tokens["gitlab"] = GetUserOAuthTokenResponse(
            token=_gitlab_token_row(), found=True,
        )
        reader.installations_response = ListForgeInstallationsResponse(
            installations=[
                _github_install(
                    installation_id="111",
                    repos=[{"full_name": "acme/alpha"}],
                ),
            ],
        )
        servicer = _servicer(reader)

        resp = await servicer.list_user_forges(
            ListUserForgesRequest(user_id=_USER_ID),
        )

        # Deterministic order: the shared list's, each forge's connections in the order
        # state-service returned them.
        assert [c.provider for c in resp.connections] == ["gitlab", "github"]

    async def test_every_forge_s_connection_is_listed_in_the_shared_list_s_order(self) -> None:
        reader = _FakeConnectionsReader()
        for key in _OWN_CREDENTIAL:
            reader.tokens[key] = GetUserOAuthTokenResponse(token=_gitlab_token_row(), found=True)
        reader.installations_response = ListForgeInstallationsResponse(
            installations=[_github_install(installation_id="111", repos=[])],
        )
        resp = await _servicer(reader).list_user_forges(ListUserForgesRequest(user_id=_USER_ID))
        listed = [c.provider for c in resp.connections]
        assert listed == [key for key in FORGE_PROVIDERS if key in listed]
        assert set(listed) == set(FORGE_PROVIDERS)


# --------------------------------------------------------------------------- #
# Repos-count parsing edge cases                                              #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
class TestReposCountParsing:
    async def test_malformed_json_becomes_zero(self) -> None:
        reader = _FakeConnectionsReader()
        reader.installations_response = ListForgeInstallationsResponse(
            installations=[
                ForgeInstallation(
                    id="uuid-bad",
                    user_id=_USER_ID,
                    provider="github",
                    installation_id="999",
                    repos_json="this is not JSON",
                    created_at=_ts(_GITHUB_INSTALL_1_CREATED),
                ),
            ],
        )
        servicer = _servicer(reader)

        resp = await servicer.list_user_forges(
            ListUserForgesRequest(user_id=_USER_ID),
        )

        assert len(resp.connections) == 1
        # Malformed JSON must not drop the installation — the UI still
        # needs to let the user manage a misbehaving row.
        assert resp.connections[0].repos_count == 0
        assert resp.connections[0].installation_id == "999"

    async def test_empty_repos_json_becomes_zero(self) -> None:
        reader = _FakeConnectionsReader()
        reader.installations_response = ListForgeInstallationsResponse(
            installations=[
                ForgeInstallation(
                    id="uuid-empty",
                    user_id=_USER_ID,
                    provider="github",
                    installation_id="888",
                    repos_json="",
                    created_at=_ts(_GITHUB_INSTALL_1_CREATED),
                ),
            ],
        )
        servicer = _servicer(reader)

        resp = await servicer.list_user_forges(
            ListUserForgesRequest(user_id=_USER_ID),
        )
        assert resp.connections[0].repos_count == 0

    async def test_non_list_json_becomes_zero(self) -> None:
        reader = _FakeConnectionsReader()
        reader.installations_response = ListForgeInstallationsResponse(
            installations=[
                ForgeInstallation(
                    id="uuid-obj",
                    user_id=_USER_ID,
                    provider="github",
                    installation_id="777",
                    repos_json='{"not": "a list"}',
                    created_at=_ts(_GITHUB_INSTALL_1_CREATED),
                ),
            ],
        )
        servicer = _servicer(reader)

        resp = await servicer.list_user_forges(
            ListUserForgesRequest(user_id=_USER_ID),
        )
        assert resp.connections[0].repos_count == 0


# --------------------------------------------------------------------------- #
# Guards + errors                                                             #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
class TestGuards:
    @pytest.mark.parametrize(
        ("user_id", "message"),
        [("", "user_id is required"), ("oc44-probe", "user_id must be a UUID")],
    )
    async def test_invalid_user_id(self, user_id: str, message: str) -> None:
        reader = _FakeConnectionsReader()
        servicer = _servicer(reader)

        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.list_user_forges(ListUserForgesRequest(user_id=user_id))

        assert exc.value.status is grpclib.const.Status.INVALID_ARGUMENT
        assert exc.value.message == message
        # Nothing hits state-service when input is rejected at the seam.
        assert reader.get_token_calls == []
        assert reader.list_install_calls == []

    async def test_gitlab_fetch_failure_still_returns_github(self) -> None:
        """GitLab state-service hiccup must not hide GitHub installations.

        Each provider lookup is isolated — the UI needs to show every
        connection the user can manage, not blank out both because one
        of two RPCs transiently failed.
        """
        reader = _FakeConnectionsReader()
        reader.get_token_exception = grpclib.GRPCError(
            grpclib.const.Status.UNAVAILABLE, "state-service flap",
        )
        reader.installations_response = ListForgeInstallationsResponse(
            installations=[
                _github_install(
                    installation_id="111",
                    repos=[{"full_name": "acme/alpha"}],
                ),
            ],
        )
        servicer = _servicer(reader)

        resp = await servicer.list_user_forges(
            ListUserForgesRequest(user_id=_USER_ID),
        )

        assert [c.provider for c in resp.connections] == ["github"]
        assert resp.connections[0].installation_id == "111"

    async def test_github_fetch_failure_still_returns_gitlab(self) -> None:
        reader = _FakeConnectionsReader()
        reader.tokens["gitlab"] = GetUserOAuthTokenResponse(
            token=_gitlab_token_row(), found=True,
        )
        reader.list_install_exception = grpclib.GRPCError(
            grpclib.const.Status.UNAVAILABLE, "state-service flap",
        )
        servicer = _servicer(reader)

        resp = await servicer.list_user_forges(
            ListUserForgesRequest(user_id=_USER_ID),
        )

        assert [c.provider for c in resp.connections] == ["gitlab"]

    async def test_unconfigured_reader_raises_unavailable(self) -> None:
        """Booting forge-service without a connections reader is a
        mis-configuration — the servicer surfaces it as UNAVAILABLE
        rather than panicking with AttributeError on the first call.
        """
        servicer = ForgeServicer(
            adapter_resolver=_NullResolver(),  # type: ignore[arg-type]
            flow_provider=_NullFlowProvider(),
            connections_reader=None,
        )
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.list_user_forges(
                ListUserForgesRequest(user_id=_USER_ID),
            )
        assert exc.value.status is grpclib.const.Status.UNAVAILABLE


# --------------------------------------------------------------------------- #
# Ordering invariants                                                         #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
class TestOrdering:
    async def test_installation_order_preserved_from_reader(self) -> None:
        reader = _FakeConnectionsReader()
        reader.installations_response = ListForgeInstallationsResponse(
            installations=[
                _github_install(
                    installation_id="newer",
                    repos=[],
                    created_at=_GITHUB_INSTALL_2_CREATED,
                ),
                _github_install(
                    installation_id="older",
                    repos=[],
                    created_at=_GITHUB_INSTALL_1_CREATED,
                ),
            ],
        )
        servicer = _servicer(reader)

        resp = await servicer.list_user_forges(
            ListUserForgesRequest(user_id=_USER_ID),
        )
        # The servicer does NOT re-sort — state-service is the source
        # of truth for ordering (current impl is created_at asc, but
        # tests should exercise what the servicer guarantees, not
        # what the repo happens to return).
        assert [c.installation_id for c in resp.connections] == ["newer", "older"]


# Suppress unused import when tests don't use datetime helpers.
_ = UTC, datetime
