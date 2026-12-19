"""Tests for ForgeService.GetProvidersStatus (T1.11.d, ADR-024).

The answer names the forges THIS build carries (ADR-230): the settings page draws a card per
named forge, so a forge the shared list names and the build lacks is not offered at all. A
build whose extension registers a forge names it too — the control that the filter reads the
build's table, not a list of its own.
"""
from __future__ import annotations

from typing import Any

import pytest
from ai_council_proto.ai_council.forge.v1 import GetProvidersStatusRequest
from ai_council_shared.forge_providers import FORGE_PROVIDERS, ConnectStyle
from forge_service.provider_table import OPEN_TABLE, ForgeTable, table_with
from forge_service.servicer import ForgeServicer
from grpclib import GRPCError
from grpclib.const import Status

from tests.unit.test_forge_service.token_connector_doubles import NoTokenConnector
from tests.unit.test_forge_service.user_scoped_stand_in import STAND_IN_TABLE, stand_in_forge

_USER_ID = "00000000-0000-0000-0000-00000000044a"

class _FakeGitLabFlow:
    """Stand-in satisfying ``CodeFlowLike`` for the type checker; the
    methods are unreachable from GetProvidersStatus."""

    async def start_flow(self, *_: Any, **__: Any) -> Any:  # pragma: no cover
        raise AssertionError("unreachable")

    async def complete_flow(self, *_: Any, **__: Any) -> Any:  # pragma: no cover
        raise AssertionError("unreachable")

    async def disconnect(self, *_: Any, **__: Any) -> Any:  # pragma: no cover
        raise AssertionError("unreachable")


class _FakeGitHubFlow:
    async def start_flow(self, *_: Any, **__: Any) -> Any:  # pragma: no cover
        raise AssertionError("unreachable")

    async def complete_flow(self, *_: Any, **__: Any) -> Any:  # pragma: no cover
        raise AssertionError("unreachable")

    async def disconnect(self, *_: Any, **__: Any) -> Any:  # pragma: no cover
        raise AssertionError("unreachable")


class _FakeFlowProvider:
    def requested_scopes(self, provider: str, instance_url: str) -> str:  # noqa: ARG002
        raise AssertionError("not expected")

    def __init__(self, *, gitlab_present: bool, github_present: bool) -> None:
        self._gitlab: _FakeGitLabFlow | None = (
            _FakeGitLabFlow() if gitlab_present else None
        )
        self._github: _FakeGitHubFlow | None = (
            _FakeGitHubFlow() if github_present else None
        )

    async def get_code_flow(self, provider: str, user_id: str) -> _FakeGitLabFlow | None:  # noqa: ARG002
        return self._gitlab

    async def get_code_completion_flow(self, provider: str) -> _FakeGitLabFlow | None:
        return self._gitlab

    def token_connector(self) -> NoTokenConnector:
        return NoTokenConnector()

    async def get_github_flow(self) -> _FakeGitHubFlow | None:
        return self._github

    async def test_connection(self, *_: Any, **__: Any) -> Any:  # pragma: no cover
        raise AssertionError("unreachable")


class _PerUserFlowProvider:
    """GitLab configured only for a specific user_id — exercises the
    per-user status path (M3)."""

    def requested_scopes(self, provider: str, instance_url: str) -> str:  # noqa: ARG002
        raise AssertionError("not expected")

    def __init__(self, *, configured_user: str) -> None:
        self._configured_user = configured_user

    async def get_code_flow(self, provider: str, user_id: str) -> _FakeGitLabFlow | None:
        return _FakeGitLabFlow() if user_id == self._configured_user else None

    async def get_code_completion_flow(self, provider: str) -> _FakeGitLabFlow | None:  # pragma: no cover
        return None

    def token_connector(self) -> NoTokenConnector:
        return NoTokenConnector()

    async def get_github_flow(self) -> None:
        return None

    async def test_connection(self, *_: Any, **__: Any) -> Any:  # pragma: no cover
        raise AssertionError("unreachable")


class _FakeResolver:
    async def resolve(self, **_: Any) -> Any:  # pragma: no cover
        raise AssertionError("GetProvidersStatus must not touch resolver")


#: A forge an extension brings: a name the shared list carries and the open table does not.
#: It is the tests' stand-in under that name; no reader looks past its name.
_LISTED_ELSEWHERE = stand_in_forge(provider="bitbucket")


def _servicer(*, gitlab: bool, github: bool, forges: ForgeTable = OPEN_TABLE) -> ForgeServicer:
    return ForgeServicer(
        adapter_resolver=_FakeResolver(),
        flow_provider=_FakeFlowProvider(gitlab_present=gitlab, github_present=github),
        forges=forges,
    )


def _expected(*, own: bool, app: bool, forges: ForgeTable = OPEN_TABLE) -> dict[str, bool]:
    """Every forge the build carries: those connected with the user's own credential are
    configured as ``own`` says, those connected by an App installation as ``app`` says."""
    return {
        key: own if spec.connect_style is ConnectStyle.OAUTH_CODE else app
        for key, spec in FORGE_PROVIDERS.items()
        if key in forges.provider_keys
    }


@pytest.mark.asyncio
class TestGetProvidersStatus:
    @pytest.mark.parametrize(
        ("user_id", "message"),
        [("", "user_id is required"), ("oc44-probe", "user_id must be a UUID")],
    )
    async def test_invalid_user_id(self, user_id: str, message: str) -> None:
        servicer = _servicer(gitlab=True, github=True)
        with pytest.raises(GRPCError) as exc:
            await servicer.get_providers_status(GetProvidersStatusRequest(user_id=user_id))
        assert exc.value.status is Status.INVALID_ARGUMENT
        assert exc.value.message == message

    @pytest.mark.parametrize(("own", "app"), [(True, True), (False, False), (True, False), (False, True)])
    async def test_each_forge_answers_through_its_own_road(self, own: bool, app: bool) -> None:  # noqa: FBT001
        servicer = _servicer(gitlab=own, github=app)
        resp = await servicer.get_providers_status(GetProvidersStatusRequest(user_id=_USER_ID))
        assert {p.provider: p.configured for p in resp.providers} == _expected(own=own, app=app)

    async def test_response_shape_stable(self) -> None:
        """One entry per forge of the build, in the shared list's order — a client may iterate it."""
        servicer = _servicer(gitlab=True, github=True)
        resp = await servicer.get_providers_status(GetProvidersStatusRequest(user_id=_USER_ID))
        assert [p.provider for p in resp.providers] == [
            key for key in FORGE_PROVIDERS if key in OPEN_TABLE.provider_keys
        ]

    async def test_a_listed_forge_the_build_does_not_carry_is_not_named(self) -> None:
        assert "bitbucket" in FORGE_PROVIDERS, "the case needs a listed forge outside the open table"
        assert "bitbucket" not in OPEN_TABLE.provider_keys, "the open table carries Bitbucket again"
        resp = await _servicer(gitlab=True, github=True).get_providers_status(
            GetProvidersStatusRequest(user_id=_USER_ID),
        )
        assert "bitbucket" not in [p.provider for p in resp.providers]

    async def test_a_forge_the_extension_registers_is_named(self) -> None:
        forges = table_with((_LISTED_ELSEWHERE,), base=OPEN_TABLE)
        resp = await _servicer(gitlab=True, github=False, forges=forges).get_providers_status(
            GetProvidersStatusRequest(user_id=_USER_ID),
        )
        assert {p.provider: p.configured for p in resp.providers} == _expected(
            own=True, app=False, forges=forges,
        )
        assert "bitbucket" in [p.provider for p in resp.providers]

    async def test_a_user_scoped_forge_is_configured_per_user(self) -> None:
        """M3: a user WITH creds sees the forge configured; another user
        WITHOUT sees it unconfigured — from the same servicer."""
        servicer = ForgeServicer(
            adapter_resolver=_FakeResolver(),
            flow_provider=_PerUserFlowProvider(configured_user=_USER_ID),
            forges=STAND_IN_TABLE,
        )
        yes = await servicer.get_providers_status(
            GetProvidersStatusRequest(user_id=_USER_ID.upper()),
        )
        no = await servicer.get_providers_status(
            GetProvidersStatusRequest(user_id="00000000-0000-0000-0000-00000000044b"),
        )
        assert {p.provider: p.configured for p in yes.providers}["gitlab"] is True
        assert {p.provider: p.configured for p in no.providers}["gitlab"] is False
