"""OAuth RPC servicer tests (T1.5.e.vi.b, ADR-024).

Complements ``test_servicer.py`` (T1.5.e.v) which covers the 7 adapter
RPCs.  Here we test the 3 OAuth-flow RPCs:

* ``StartOAuthFlow`` — dispatches to GitLab or GitHub flow handler
* ``CompleteOAuthFlow`` — GitLab uses ``code``, GitHub uses
  ``installation_id`` (single RPC, provider-dispatch — decision
  documented in T1.5.e.iv.b.2 knowledge entry)
* ``DisconnectForge`` — GitLab by ``user_id``, GitHub by
  ``installation_id``

Flow handlers are injected as test doubles (`_FakeGitLabFlow`,
`_FakeGitHubFlow`) so we don't exercise HTTP or state-service paths
— those are covered by `test_github_app_install_flow.py` here and by
the paid build's tests for its forges.
"""
from __future__ import annotations

from typing import Any

import grpclib
import pytest
from ai_council_proto.ai_council.forge.v1 import (
    CompleteOAuthFlowRequest,
    DisconnectForgeRequest,
    StartOAuthFlowRequest,
)
from forge_service.oauth import CompleteFlowResult, StartFlowResult
from forge_service.servicer import ForgeServicer

from tests.unit.test_forge_service.token_connector_doubles import NoTokenConnector
from tests.unit.test_forge_service.user_scoped_stand_in import STAND_IN_TABLE

# --------------------------------------------------------------------------- #
# Fakes                                                                       #
# --------------------------------------------------------------------------- #


class _FakeGitLabFlow:
    def __init__(self) -> None:
        # M-redirect: GitLab start/complete now carry the api-gateway-derived
        # redirect_uri; the tuples record it so tests can assert it is threaded.
        self.start_calls: list[tuple[str, str, str]] = []
        self.complete_calls: list[tuple[str, str, str]] = []
        self.disconnect_calls: list[str] = []
        self.start_return = StartFlowResult(
            authorize_url="https://gitlab.example/oauth/authorize?state=abc",
            state="abc",
        )
        self.complete_return = CompleteFlowResult(user_id="u-1", next_url="")
        self.disconnect_return = True
        self.start_exception: BaseException | None = None
        self.complete_exception: BaseException | None = None
        self.disconnect_exception: BaseException | None = None

    async def start_flow(
        self, user_id: str, next_url: str, redirect_uri: str,
    ) -> StartFlowResult:
        self.start_calls.append((user_id, next_url, redirect_uri))
        if self.start_exception is not None:
            raise self.start_exception
        return self.start_return

    async def complete_flow(
        self, state: str, code: str, redirect_uri: str,
    ) -> CompleteFlowResult:
        self.complete_calls.append((state, code, redirect_uri))
        if self.complete_exception is not None:
            raise self.complete_exception
        return self.complete_return

    async def disconnect(self, user_id: str) -> bool:
        self.disconnect_calls.append(user_id)
        if self.disconnect_exception is not None:
            raise self.disconnect_exception
        return self.disconnect_return


class _FakeGitHubFlow:
    def __init__(self) -> None:
        self.start_calls: list[tuple[str, str]] = []
        self.complete_calls: list[tuple[str, str]] = []
        self.disconnect_calls: list[str] = []
        self.start_return = StartFlowResult(
            authorize_url="https://github.com/apps/acme/installations/new?state=xyz",
            state="xyz",
        )
        self.complete_return = CompleteFlowResult(user_id="u-1", next_url="")
        self.disconnect_return = True
        self.start_exception: BaseException | None = None
        self.complete_exception: BaseException | None = None
        self.disconnect_exception: BaseException | None = None

    async def start_flow(self, user_id: str, next_url: str) -> StartFlowResult:
        self.start_calls.append((user_id, next_url))
        if self.start_exception is not None:
            raise self.start_exception
        return self.start_return

    async def complete_flow(
        self, state: str, installation_id: str,
    ) -> CompleteFlowResult:
        self.complete_calls.append((state, installation_id))
        if self.complete_exception is not None:
            raise self.complete_exception
        return self.complete_return

    async def disconnect(self, installation_id: str) -> bool:
        self.disconnect_calls.append(installation_id)
        if self.disconnect_exception is not None:
            raise self.disconnect_exception
        return self.disconnect_return


class _FakeResolver:
    async def resolve(self, **_: Any) -> Any:  # pragma: no cover
        raise AssertionError("OAuth RPCs must not touch the adapter resolver")


class _FakeFlowProvider:
    """Static flow provider for tests — mirrors :class:`OAuthFlowProvider`'s
    contract.  M3: ``get_gitlab_flow`` takes a ``user_id`` (start /
    disconnect / status) and ``get_gitlab_completion_flow`` (the callback)
    takes none — both return the same fake handler here."""

    def requested_scopes(self, provider: str, instance_url: str) -> str:  # noqa: ARG002
        raise AssertionError("not expected")

    def __init__(
        self,
        *,
        gitlab: _FakeGitLabFlow | None = None,
        github: _FakeGitHubFlow | None = None,
    ) -> None:
        self._gitlab = gitlab
        self._github = github
        self.gitlab_flow_calls: list[str] = []

    async def get_code_flow(self, provider: str, user_id: str) -> _FakeGitLabFlow | None:
        self.gitlab_flow_calls.append(user_id)
        return self._gitlab

    async def get_code_completion_flow(self, provider: str) -> _FakeGitLabFlow | None:
        return self._gitlab

    def token_connector(self) -> NoTokenConnector:
        return NoTokenConnector()

    async def get_github_flow(self) -> _FakeGitHubFlow | None:
        return self._github

    async def test_connection(self, *_: Any, **__: Any) -> Any:  # pragma: no cover
        raise AssertionError("unreachable")


def _servicer(
    *,
    gitlab: _FakeGitLabFlow | None = None,
    github: _FakeGitHubFlow | None = None,
) -> ForgeServicer:
    return ForgeServicer(
        adapter_resolver=_FakeResolver(),
        flow_provider=_FakeFlowProvider(gitlab=gitlab, github=github),
        forges=STAND_IN_TABLE,
    )


# --------------------------------------------------------------------------- #
# StartOAuthFlow                                                              #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
class TestStartOAuthFlow:
    async def test_dispatches_to_gitlab(self) -> None:
        flow = _FakeGitLabFlow()
        servicer = _servicer(gitlab=flow)

        resp = await servicer.start_o_auth_flow(
            StartOAuthFlowRequest(
                user_id="u-1",
                provider="gitlab",
                next_url="/home",
                redirect_uri="https://council.example/api/v1/auth/forge/gitlab/callback",
            ),
        )

        assert flow.start_calls == [
            (
                "u-1",
                "/home",
                "https://council.example/api/v1/auth/forge/gitlab/callback",
            ),
        ]
        assert resp.authorize_url.startswith("https://gitlab.example")
        assert resp.state == "abc"

    async def test_dispatches_to_github(self) -> None:
        flow = _FakeGitHubFlow()
        servicer = _servicer(github=flow)

        resp = await servicer.start_o_auth_flow(
            StartOAuthFlowRequest(
                user_id="u-1", provider="github", next_url="",
            ),
        )

        assert flow.start_calls == [("u-1", "")]
        assert resp.authorize_url.startswith("https://github.com/apps/")
        assert resp.state == "xyz"

    async def test_missing_user_id_rejected(self) -> None:
        servicer = _servicer(gitlab=_FakeGitLabFlow())
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.start_o_auth_flow(
                StartOAuthFlowRequest(user_id="", provider="gitlab"),
            )
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_unknown_provider_rejected(self) -> None:
        servicer = _servicer(gitlab=_FakeGitLabFlow())
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.start_o_auth_flow(
                StartOAuthFlowRequest(user_id="u-1", provider="no-such-forge"),
            )
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_provider_not_configured_returns_failed_precondition(self) -> None:
        """If admin hasn't set forge.gitlab.* in system_config, the flow
        provider returns ``None`` and the servicer raises
        ``FAILED_PRECONDITION`` (T1.11.b.d — was ``UNAVAILABLE`` before
        creds moved from boot env to runtime config)."""
        servicer = _servicer(gitlab=None, github=None)
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.start_o_auth_flow(
                StartOAuthFlowRequest(user_id="u-1", provider="gitlab"),
            )
        assert exc.value.status == grpclib.const.Status.FAILED_PRECONDITION

    async def test_value_error_becomes_invalid_argument(self) -> None:
        flow = _FakeGitLabFlow()
        flow.start_exception = ValueError("bad next_url")
        servicer = _servicer(gitlab=flow)
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.start_o_auth_flow(
                StartOAuthFlowRequest(user_id="u-1", provider="gitlab"),
            )
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_runtime_error_becomes_failed_precondition(self) -> None:
        flow = _FakeGitLabFlow()
        flow.start_exception = RuntimeError("state-service down")
        servicer = _servicer(gitlab=flow)
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.start_o_auth_flow(
                StartOAuthFlowRequest(user_id="u-1", provider="gitlab"),
            )
        assert exc.value.status == grpclib.const.Status.FAILED_PRECONDITION


# --------------------------------------------------------------------------- #
# CompleteOAuthFlow                                                           #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
class TestCompleteOAuthFlow:
    async def test_gitlab_happy_path_uses_code(self) -> None:
        flow = _FakeGitLabFlow()
        flow.complete_return = CompleteFlowResult(user_id="u-42", next_url="")
        servicer = _servicer(gitlab=flow)

        resp = await servicer.complete_o_auth_flow(
            CompleteOAuthFlowRequest(
                provider="gitlab",
                state="nonce-1",
                code="auth-code",
                installation_id="",  # ignored for gitlab
                redirect_uri="https://council.example/api/v1/auth/forge/gitlab/callback",
            ),
        )

        assert flow.complete_calls == [
            (
                "nonce-1",
                "auth-code",
                "https://council.example/api/v1/auth/forge/gitlab/callback",
            ),
        ]
        assert resp.user_id == "u-42"

    async def test_github_happy_path_uses_installation_id(self) -> None:
        flow = _FakeGitHubFlow()
        flow.complete_return = CompleteFlowResult(user_id="u-42", next_url="")
        servicer = _servicer(github=flow)

        resp = await servicer.complete_o_auth_flow(
            CompleteOAuthFlowRequest(
                provider="github",
                state="nonce-2",
                code="",  # ignored for github
                installation_id="install-123",
            ),
        )

        assert flow.complete_calls == [("nonce-2", "install-123")]
        assert resp.user_id == "u-42"

    async def test_gitlab_requires_code(self) -> None:
        servicer = _servicer(gitlab=_FakeGitLabFlow())
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.complete_o_auth_flow(
                CompleteOAuthFlowRequest(
                    provider="gitlab", state="nonce-1", code="",
                ),
            )
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_github_requires_installation_id(self) -> None:
        servicer = _servicer(github=_FakeGitHubFlow())
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.complete_o_auth_flow(
                CompleteOAuthFlowRequest(
                    provider="github", state="nonce-2", installation_id="",
                ),
            )
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_missing_state_rejected(self) -> None:
        servicer = _servicer(gitlab=_FakeGitLabFlow())
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.complete_o_auth_flow(
                CompleteOAuthFlowRequest(
                    provider="gitlab", state="", code="c",
                ),
            )
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_runtime_error_becomes_failed_precondition(self) -> None:
        """Replay / unknown state / provider mismatch all surface as RuntimeError."""
        flow = _FakeGitLabFlow()
        flow.complete_exception = RuntimeError(
            "OAuth state is unknown or already consumed",
        )
        servicer = _servicer(gitlab=flow)
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.complete_o_auth_flow(
                CompleteOAuthFlowRequest(
                    provider="gitlab", state="replayed", code="c",
                ),
            )
        assert exc.value.status == grpclib.const.Status.FAILED_PRECONDITION

    async def test_value_error_becomes_invalid_argument(self) -> None:
        flow = _FakeGitLabFlow()
        flow.complete_exception = ValueError("state is required")
        servicer = _servicer(gitlab=flow)
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.complete_o_auth_flow(
                CompleteOAuthFlowRequest(
                    provider="gitlab", state="x", code="c",
                ),
            )
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT


# --------------------------------------------------------------------------- #
# DisconnectForge                                                             #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
class TestDisconnectForge:
    async def test_gitlab_dispatch_by_user_id(self) -> None:
        flow = _FakeGitLabFlow()
        flow.disconnect_return = True
        servicer = _servicer(gitlab=flow)

        resp = await servicer.disconnect_forge(
            DisconnectForgeRequest(user_id="u-1", provider="gitlab"),
        )

        assert flow.disconnect_calls == ["u-1"]
        assert resp.was_connected is True

    async def test_github_dispatch_by_installation_id(self) -> None:
        flow = _FakeGitHubFlow()
        flow.disconnect_return = True
        servicer = _servicer(github=flow)

        resp = await servicer.disconnect_forge(
            DisconnectForgeRequest(
                user_id="u-1",
                provider="github",
                installation_id="install-7",
            ),
        )

        assert flow.disconnect_calls == ["install-7"]
        assert resp.was_connected is True

    async def test_returns_false_when_not_connected(self) -> None:
        flow = _FakeGitLabFlow()
        flow.disconnect_return = False  # no row existed
        servicer = _servicer(gitlab=flow)

        resp = await servicer.disconnect_forge(
            DisconnectForgeRequest(user_id="u-1", provider="gitlab"),
        )
        assert resp.was_connected is False

    async def test_github_requires_installation_id(self) -> None:
        servicer = _servicer(github=_FakeGitHubFlow())
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.disconnect_forge(
                DisconnectForgeRequest(
                    user_id="u-1", provider="github", installation_id="",
                ),
            )
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_gitlab_requires_user_id(self) -> None:
        servicer = _servicer(gitlab=_FakeGitLabFlow())
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.disconnect_forge(
                DisconnectForgeRequest(user_id="", provider="gitlab"),
            )
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_unknown_provider_rejected(self) -> None:
        servicer = _servicer(gitlab=_FakeGitLabFlow())
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.disconnect_forge(
                DisconnectForgeRequest(user_id="u-1", provider="no-such-forge"),
            )
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_provider_not_configured_returns_failed_precondition(self) -> None:
        """T1.11.b.d: same FAILED_PRECONDITION shift on the disconnect
        path as on start/complete."""
        servicer = _servicer(gitlab=None, github=None)
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.disconnect_forge(
                DisconnectForgeRequest(user_id="u-1", provider="gitlab"),
            )
        assert exc.value.status == grpclib.const.Status.FAILED_PRECONDITION
