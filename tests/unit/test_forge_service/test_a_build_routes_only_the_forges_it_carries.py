"""A build of forge-service routes the forges it carries and refuses the rest by name (ADR-230).

The forges are one shared list (`ai_council_shared.forge_providers`); the code that reaches
each is the build's: the open user-scoped forges plus what forge-service's extension registers
(`ForgeExtension.user_scoped_forges`), joined by `provider_table.table_with`. A forge the list
names and the build does not carry is refused with FAILED_PRECONDITION and a sentence saying it
is not part of this build — before any credential is read, so a stored credential is never
reported missing. A name the list does not know stays INVALID_ARGUMENT.

The table reaches every reader: the servicer's refusal, the factory, the flow provider, the
pasted-token connector and the resolver (through the factory). The build-wiring test gives
`build_forge_deps` a table whose one user-scoped forge is a stand-in under Bitbucket's name and
which lacks the name `gitlab`, so a reader that fell back to another table would answer
differently.

The forges a person connects with their own credential are the tests' stand-ins
(`user_scoped_stand_in`): the open table carries none, and the real ones are the paid build's.

What this does not prove: the paid extension itself. Its forges are held by the paid build's tests; here
`main.build_deps` is driven with a substituted `load_extension`, and the forge an extension
brings is a stand-in under a name the shared list carries.
"""

from __future__ import annotations

from typing import Any

import grpclib
import grpclib.const
import pytest
from ai_council_proto.ai_council.forge.v1 import ListReposRequest
from ai_council_proto.ai_council.forge.v1 import TestProviderConnectionRequest as ConnectionTestRequest
from ai_council_shared.extensions import ExtensionContractError
from cryptography.fernet import Fernet
from forge_service import main
from forge_service.bootstrap import build_forge_deps
from forge_service.config import Settings
from forge_service.extension import ForgeExtension
from forge_service.provider_table import INSTALLATION, OPEN_TABLE, ForgeTable, table_with
from forge_service.servicer import ForgeServicer
from forge_service.user_scoped import UserScopedForge

from tests.unit.test_forge_service.user_scoped_stand_in import STAND_IN, stand_in_forge, table_of

#: A forge an extension brings: a name the shared list carries and the base table does not.
_LISTED_ELSEWHERE = stand_in_forge(provider="bitbucket")
#: A base table: one user-scoped forge (the stand-in under ``gitlab``) and the installation forge.
_OPEN = table_of(STAND_IN)
#: A table that carries no ``gitlab``, so a reader that ignores the table it was given and
#: reads another answers differently.
_WITHOUT_GITLAB = table_of(_LISTED_ELSEWHERE)


class _UntouchedResolver:
    async def resolve(self, **_: Any) -> Any:
        raise AssertionError("a forge the build does not carry must not reach the resolver")


class _UntouchedFlows:
    async def test_connection(self, user_id: str, provider: str) -> Any:
        raise AssertionError(f"{provider} must be refused before the flow provider is asked")


class _RecordingResolver:
    def __init__(self) -> None:
        self.asked: list[str] = []

    async def resolve(self, **kwargs: Any) -> Any:
        self.asked.append(kwargs["provider"])
        raise RuntimeError("stop here")


def _servicer(forges: ForgeTable, resolver: Any = None) -> ForgeServicer:
    return ForgeServicer(
        adapter_resolver=resolver or _UntouchedResolver(),
        flow_provider=_UntouchedFlows(),  # type: ignore[arg-type]
        forges=forges,
    )


def _settings() -> Settings:
    return Settings(token_encryption_keys=[Fernet.generate_key().decode("ascii")])  # type: ignore[call-arg]


# ---------------------------------------------------------------------------
# The table of a build
# ---------------------------------------------------------------------------


def test_the_open_table_routes_its_user_scoped_forges_and_the_installation_forge() -> None:
    assert OPEN_TABLE.provider_keys == frozenset(OPEN_TABLE.user_scoped) | INSTALLATION
    assert "github" in OPEN_TABLE.provider_keys


def test_an_extension_adds_a_listed_forge_the_open_table_lacks() -> None:
    table = table_with((_LISTED_ELSEWHERE,), base=_OPEN)

    assert table.user_scoped["bitbucket"] is _LISTED_ELSEWHERE
    assert table.provider_keys == frozenset({"gitlab", "bitbucket", "github"})


def test_an_extension_may_not_replace_an_open_forge() -> None:
    with pytest.raises(ExtensionContractError, match="second"):
        table_with((STAND_IN,), base=_OPEN)


def test_an_extension_may_not_bring_a_forge_the_list_does_not_name() -> None:
    stranger = stand_in_forge(provider="no-such-forge")

    with pytest.raises(ExtensionContractError, match="does not name"):
        table_with((stranger,), base=_OPEN)


def test_an_extension_may_not_route_an_installation_forge_as_a_user_scoped_one() -> None:
    github_as_user_scoped = stand_in_forge(provider="github")

    no_installation = ForgeTable(user_scoped=_OPEN.user_scoped, installation=frozenset())

    with pytest.raises(ExtensionContractError, match="own credential"):
        table_with((github_as_user_scoped,), base=no_installation)


# ---------------------------------------------------------------------------
# The refusal
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_listed_forge_the_build_lacks_is_refused_by_name_before_any_credential() -> None:
    servicer = _servicer(_OPEN)

    with pytest.raises(grpclib.GRPCError) as caught:
        await servicer.list_repos(ListReposRequest(user_id="u1", provider="bitbucket"))

    assert caught.value.status is grpclib.const.Status.FAILED_PRECONDITION
    assert "Bitbucket is not part of this build of AI Council" in str(caught.value.message)


@pytest.mark.asyncio
async def test_the_connection_test_of_a_forge_the_build_lacks_is_refused_the_same_way() -> None:
    servicer = _servicer(_OPEN)

    with pytest.raises(grpclib.GRPCError) as caught:
        await servicer.test_provider_connection(ConnectionTestRequest(provider="bitbucket"))

    assert caught.value.status is grpclib.const.Status.FAILED_PRECONDITION
    assert "not part of this build" in str(caught.value.message)


@pytest.mark.asyncio
async def test_a_name_the_list_does_not_know_stays_the_callers_mistake() -> None:
    servicer = _servicer(_OPEN)

    with pytest.raises(grpclib.GRPCError) as caught:
        await servicer.list_repos(ListReposRequest(user_id="u1", provider="no-such-forge"))

    assert caught.value.status is grpclib.const.Status.INVALID_ARGUMENT


@pytest.mark.asyncio
async def test_a_forge_the_build_carries_goes_on_to_the_resolver() -> None:
    resolver = _RecordingResolver()
    servicer = _servicer(_OPEN, resolver)

    with pytest.raises(grpclib.GRPCError) as caught:
        await servicer.list_repos(ListReposRequest(user_id="u1", provider="gitlab"))

    assert resolver.asked == ["gitlab"]
    assert "not part of this build" not in str(caught.value.message)


# ---------------------------------------------------------------------------
# The table reaches every reader
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_build_forge_deps_hands_its_table_to_every_reader() -> None:
    deps = await build_forge_deps(_settings(), state_client=object(), forges=_WITHOUT_GITLAB)
    try:
        assert deps.factory.forges is _WITHOUT_GITLAB
        assert deps.flow_provider.forges is _WITHOUT_GITLAB
        assert deps.flow_provider.token_connector().forges is _WITHOUT_GITLAB
        assert deps.factory.user_forge_at("bitbucket", "https://bitbucket.example.test").edition
        with pytest.raises(KeyError):
            deps.factory.user_forge_at("gitlab", "https://gitlab.example.test")

        with pytest.raises(grpclib.GRPCError) as caught:
            await deps.servicer.list_repos(ListReposRequest(user_id="u1", provider="gitlab"))
        assert caught.value.status is grpclib.const.Status.FAILED_PRECONDITION
        assert "GitLab is not part of this build" in str(caught.value.message)
    finally:
        await deps.close()


# ---------------------------------------------------------------------------
# main asks the extension
# ---------------------------------------------------------------------------


class _Extension(ForgeExtension):
    def __init__(self, forges: tuple[UserScopedForge, ...]) -> None:
        self._forges = forges

    def user_scoped_forges(self) -> tuple[UserScopedForge, ...]:
        return self._forges


@pytest.mark.asyncio
async def test_main_builds_the_service_over_the_table_its_extension_registers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[str] = []

    def _load(package: str, contract: type) -> object:
        asked.append(package)
        assert contract is ForgeExtension
        return _Extension(())

    monkeypatch.setattr(main, "load_extension", _load)
    deps = await main.build_deps(_settings(), state_client=object())
    try:
        assert asked == ["forge_service"]
        assert deps.factory.forges.provider_keys == OPEN_TABLE.provider_keys
    finally:
        await deps.close()


@pytest.mark.asyncio
async def test_an_extension_that_breaks_its_contract_stops_the_service(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    github_as_user_scoped = stand_in_forge(provider="github")
    monkeypatch.setattr(main, "load_extension", lambda *_: _Extension((github_as_user_scoped,)))

    with pytest.raises(ExtensionContractError):
        await main.build_deps(_settings(), state_client=object())
