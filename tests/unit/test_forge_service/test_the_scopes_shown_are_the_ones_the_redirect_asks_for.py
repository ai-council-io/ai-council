"""What a person is told to grant is what the authorize redirect asks for (ADR-213, ADR-230).

The settings card lists the scopes to tick on the OAuth application a person registers on
their forge. ``GetRequestedScopes`` answers from the forge's own OAuth dialect at that
instance — the object the authorize link is built from — so the card and the redirect cannot
disagree, and a forge the build adds brings its answer with it. A copy kept elsewhere (the
gateway kept one per forge, by name) would know only the forges written into it.
"""
from __future__ import annotations

from dataclasses import replace
from typing import Any
from urllib.parse import parse_qs, urlparse

import grpclib
import pytest
from ai_council_proto.ai_council.forge.v1 import GetRequestedScopesRequest
from ai_council_proto.ai_council.state.v1 import (
    CreateOAuthStateResponse,
    ForgeCredentialEntry,
    GetForgeCredentialRequest,
    GetForgeCredentialResponse,
)
from cryptography.fernet import Fernet
from forge_service.config import Settings
from forge_service.credential_resolver import ForgeCredentialResolver
from forge_service.crypto import TokenCipher
from forge_service.flow_provider import OAuthFlowProvider
from forge_service.forge_build import ForgeBuild
from forge_service.provider_table import OPEN_TABLE, ForgeTable, table_with
from forge_service.servicer import ForgeServicer
from forge_service.user_scoped import ForgeEdition

from tests.unit.test_forge_service.user_scoped_stand_in import (
    stand_in_edition,
    stand_in_forge,
    table_of,
)

_SCOPES = "read_api write_repository"

#: A build whose forge connected with the user's own application is the tests' stand-in,
#: asking for ``_SCOPES``.
_WITH_A_USER_SCOPED_FORGE = table_of(stand_in_forge(edition=stand_in_edition(scope=_SCOPES)))


class _Credentials:
    """One user's OAuth application on their forge, as state-service returns it."""

    async def get_forge_credential(
        self, get_forge_credential_request: GetForgeCredentialRequest,
    ) -> GetForgeCredentialResponse:
        req = get_forge_credential_request
        return GetForgeCredentialResponse(
            found=True,
            entry=ForgeCredentialEntry(
                forge_revision="fixture-version",
                user_id=req.user_id, provider=req.provider, client_id="cid", has_secret=True,
                base_url="https://gitlab.example.test", auth_method="oauth_app",
            ),
            client_secret="secret",
        )


class _State:
    """Takes the CSRF state an authorize start stores; nothing else is expected."""

    async def create_o_auth_state(self, *args: Any, **kwargs: Any) -> Any:  # noqa: ARG002
        return CreateOAuthStateResponse()


async def _no_repos(_installation_id: str) -> str:
    return "[]"


def _flows(forges: ForgeTable) -> OAuthFlowProvider:
    settings = Settings(  # type: ignore[call-arg]
        token_encryption_keys=[Fernet.generate_key().decode("ascii")],
    )

    async def no_config(_key: str) -> str | None:
        return None

    return OAuthFlowProvider(
        build=ForgeBuild(settings=settings, forges=forges),
        cipher=TokenCipher([Fernet.generate_key()]),
        state_client=_State(),  # type: ignore[arg-type]
        system_config=no_config,
        credential_resolver=ForgeCredentialResolver(state_client=_Credentials()),
        repos_fetcher=_no_repos,
    )


class _NoAdapters:
    async def resolve(self, **_: Any) -> Any:
        raise AssertionError("no adapter is built to answer which scopes a forge asks for")


def _servicer(forges: ForgeTable = _WITH_A_USER_SCOPED_FORGE) -> tuple[ForgeServicer, OAuthFlowProvider]:
    flows = _flows(forges)
    return ForgeServicer(adapter_resolver=_NoAdapters(), flow_provider=flows, forges=forges), flows


def _edition_asking(scope: str, seen: list[str]) -> ForgeEdition:
    """The stand-in's edition under Bitbucket's name with a scope of its own, which records the
    instance it was asked at."""

    def api_base_url(_settings: Settings, instance_url: str) -> str:
        seen.append(instance_url)
        return instance_url

    return replace(stand_in_edition(provider="bitbucket", scope=scope), api_base_url=api_base_url)


@pytest.mark.asyncio
async def test_the_scopes_shown_are_the_scope_of_the_authorize_link(monkeypatch: pytest.MonkeyPatch) -> None:
    """The same door: the card's answer equals the ``scope=`` the forge is sent."""
    monkeypatch.setattr("ai_council_shared.outbound_url._default_resolver", lambda _host: ["93.184.216.34"])
    servicer, flows = _servicer()
    try:
        flow = await flows.get_code_flow("gitlab", "u-1")
        assert flow is not None
        start = await flow.start_flow("u-1", "", "https://council.example.test/callback")
        (sent,) = parse_qs(urlparse(start.authorize_url).query)["scope"]

        answer = await servicer.get_requested_scopes(GetRequestedScopesRequest(
            provider="gitlab", instance_url="https://gitlab.example.test",
        ))
    finally:
        await flows.close()

    assert answer.scopes == sent == _SCOPES


@pytest.mark.asyncio
async def test_an_app_installation_asks_for_no_scopes() -> None:
    """A GitHub App's permissions are set on the App itself; its install link asks for none."""
    servicer, flows = _servicer()
    try:
        answer = await servicer.get_requested_scopes(GetRequestedScopesRequest(provider="github"))
    finally:
        await flows.close()
    assert answer.scopes == ""


@pytest.mark.asyncio
async def test_a_forge_an_extension_brings_answers_with_its_own_dialect() -> None:
    seen: list[str] = []
    stand_in = stand_in_forge(provider="bitbucket", edition=_edition_asking("stand-in:read", seen))
    servicer, flows = _servicer(table_with((stand_in,), base=OPEN_TABLE))
    try:
        answer = await servicer.get_requested_scopes(GetRequestedScopesRequest(
            provider="bitbucket", instance_url="https://bb.example.test/",
        ))
    finally:
        await flows.close()
    assert answer.scopes == "stand-in:read"
    assert seen == ["https://bb.example.test"]


@pytest.mark.asyncio
async def test_no_instance_is_the_forge_s_default_instance() -> None:
    """A card with no address yet is read at the address the shared list gives the forge."""
    seen: list[str] = []
    stand_in = stand_in_forge(provider="bitbucket", edition=_edition_asking("stand-in:read", seen))
    servicer, flows = _servicer(table_with((stand_in,), base=OPEN_TABLE))
    try:
        await servicer.get_requested_scopes(GetRequestedScopesRequest(provider="bitbucket"))
    finally:
        await flows.close()
    assert seen == ["https://bitbucket.org"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("provider", "status", "says"), [
    ("bitbucket", grpclib.Status.FAILED_PRECONDITION, "not part of this build"),
    ("no-such-forge", grpclib.Status.INVALID_ARGUMENT, "unknown provider"),
])
async def test_a_forge_this_build_does_not_carry_is_refused_by_name(
    provider: str, status: grpclib.Status, says: str,
) -> None:
    servicer, flows = _servicer()
    try:
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.get_requested_scopes(GetRequestedScopesRequest(provider=provider))
    finally:
        await flows.close()
    assert exc.value.status == status
    assert says in str(exc.value.message)
