"""How a person connects each forge — the servicer's OAuth RPCs without a forge's name (ADR-213).

A forge is connected one of two ways, and which one is the forge's
:class:`~ai_council_shared.forge_providers.ConnectStyle`, read off the shared list:

* :class:`OwnCredentialRoad` — the person connects with a credential of their own (GitLab,
  Bitbucket): an OAuth application they registered, which sends them back with ``?code=``, or —
  where the shared list allows it — a token they paste (``ConnectWithToken``). Start and
  disconnect know the user; the callback learns them only by consuming the one-time state.
* :class:`AppInstallationRoad` — the person installs the deployment's App and is sent back
  with ``?installation_id=`` (GitHub). Disconnect names the installation.

Before this module the servicer branched ``if provider == "gitlab" … else:`` in three RPCs,
so any forge that was not GitLab was walked down GitHub's road. Each road raises the
gRPC status a caller can act on (a missing input is INVALID_ARGUMENT, a forge not configured
is FAILED_PRECONDITION with what to set and where); flow handlers' own errors are left for
the servicer's ``_run_flow`` to translate.
"""
from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from typing import Protocol

import grpclib
from ai_council_proto.ai_council.forge.v1 import (
    CompleteOAuthFlowRequest,
    ConnectWithTokenRequest,
    DisconnectForgeRequest,
    ForgeUserConnection,
    StartOAuthFlowRequest,
)
from ai_council_proto.ai_council.state.v1 import (
    GetUserOAuthTokenRequest,
    GetUserOAuthTokenResponse,
    ListForgeInstallationsRequest,
    ListForgeInstallationsResponse,
)
from ai_council_shared.forge_providers import FORGE_PROVIDERS, AuthMethod, ConnectStyle

from forge_service.errors import not_set_up
from forge_service.oauth import CompleteFlowResult, StartFlowResult
from forge_service.token_connection import connection_of

logger = logging.getLogger(__name__)


class CodeFlowLike(Protocol):
    """Narrow Protocol for :class:`~forge_service.oauth.AuthorizationCodeFlow`."""

    async def start_flow(
        self, user_id: str, next_url: str, redirect_uri: str,
    ) -> StartFlowResult:
        ...

    async def complete_flow(
        self, state: str, code: str, redirect_uri: str,
    ) -> CompleteFlowResult:
        ...

    async def disconnect(self, user_id: str) -> bool:
        ...


class InstallationFlowLike(Protocol):
    """Narrow Protocol for :class:`~forge_service.oauth.GitHubAppInstallFlow`."""

    async def start_flow(self, user_id: str, next_url: str) -> StartFlowResult:
        ...

    async def complete_flow(
        self, state: str, installation_id: str,
    ) -> CompleteFlowResult:
        ...

    async def disconnect(self, installation_id: str) -> bool:
        ...


class TokenConnectorLike(Protocol):
    """Narrow Protocol for :class:`~forge_service.token_connection.TokenConnector`."""

    async def method_of(self, provider: str, user_id: str) -> AuthMethod | None: ...

    async def connect(
        self, provider: str, req: ConnectWithTokenRequest,
    ) -> ForgeUserConnection: ...

    async def disconnect(self, provider: str, user_id: str) -> bool: ...


class FlowSource(Protocol):
    """The flow handlers a road builds on — :class:`~forge_service.flow_provider.OAuthFlowProvider`.

    A getter returns ``None`` when the forge is not configured; the road turns that into
    FAILED_PRECONDITION with the sentence for that forge.
    """

    async def get_code_flow(self, provider: str, user_id: str) -> CodeFlowLike | None: ...

    async def get_code_completion_flow(self, provider: str) -> CodeFlowLike | None: ...

    async def get_github_flow(self) -> InstallationFlowLike | None: ...

    def token_connector(self) -> TokenConnectorLike: ...

    def requested_scopes(self, provider: str, instance_url: str) -> str:
        """The ``scope`` the authorize redirect of user-scoped ``provider`` sends at an instance."""
        ...


class ForgeConnectionsReader(Protocol):
    """The two state-service RPCs a road lists a user's connections with."""

    async def get_user_o_auth_token(
        self, request: GetUserOAuthTokenRequest,
    ) -> GetUserOAuthTokenResponse:
        ...

    async def list_forge_installations(
        self, request: ListForgeInstallationsRequest,
    ) -> ListForgeInstallationsResponse:
        ...


class ConnectionRoad(Protocol):
    """One way of connecting a forge, as the servicer's RPCs drive it."""

    async def start(self, req: StartOAuthFlowRequest) -> StartFlowResult: ...

    async def complete(self, req: CompleteOAuthFlowRequest) -> CompleteFlowResult: ...

    async def disconnect(self, req: DisconnectForgeRequest) -> bool: ...

    async def connect_with_token(self, req: ConnectWithTokenRequest) -> ForgeUserConnection: ...

    async def configured(self, user_id: str) -> bool: ...

    async def connections(
        self, reader: ForgeConnectionsReader, user_id: str,
    ) -> list[ForgeUserConnection]: ...

    def requested_scopes(self, instance_url: str) -> str:
        """What a person grants when connecting at ``instance_url`` — ``""`` where nothing is asked."""
        ...


def _required(value: str, name: str) -> None:
    if not value:
        raise grpclib.GRPCError(grpclib.const.Status.INVALID_ARGUMENT, f"{name} is required")


def _not_configured(sentence: str) -> grpclib.GRPCError:
    return grpclib.GRPCError(grpclib.const.Status.FAILED_PRECONDITION, sentence)


class OwnCredentialRoad:
    """A forge connected with the person's own credential (GitLab, Bitbucket): their OAuth
    application, or a token they pasted where the shared list allows one."""

    def __init__(self, provider: str, flows: FlowSource) -> None:
        self._provider = provider
        self._name = FORGE_PROVIDERS[provider].display_name
        self._flows = flows

    async def start(self, req: StartOAuthFlowRequest) -> StartFlowResult:
        # The api-gateway derives redirect_uri from its public origin (ui_base_url) and
        # passes the SAME value on start and callback; the forge requires them to match.
        flow = await self._user_flow(req.user_id)
        return await flow.start_flow(req.user_id, req.next_url, req.redirect_uri)

    async def complete(self, req: CompleteOAuthFlowRequest) -> CompleteFlowResult:
        # M3: the callback carries no user_id — the completion flow consumes the
        # oauth_state FIRST, then resolves the consumer's own application.
        _required(req.code, "code")
        flow = await self._flows.get_code_completion_flow(self._provider)
        if flow is None:
            raise _not_configured(
                f"{self._name} OAuth flow is unavailable — register your application "
                "and its instance under Settings > Git Forges",
            )
        return await flow.complete_flow(req.state, req.code, req.redirect_uri)

    async def disconnect(self, req: DisconnectForgeRequest) -> bool:
        """A pasted token is forgotten here; an application's token is revoked by its flow."""
        _required(req.user_id, "user_id")
        connector = self._flows.token_connector()
        if await connector.method_of(self._provider, req.user_id) is AuthMethod.PERSONAL_TOKEN:
            return await connector.disconnect(self._provider, req.user_id)
        flow = await self._user_flow(req.user_id)
        return await flow.disconnect(req.user_id)

    async def connect_with_token(self, req: ConnectWithTokenRequest) -> ForgeUserConnection:
        return await self._flows.token_connector().connect(self._provider, req)

    def requested_scopes(self, instance_url: str) -> str:
        """The scopes the redirect asks for there; no address yet is the forge's default one."""
        instance = instance_url or FORGE_PROVIDERS[self._provider].default_instance_url
        return self._flows.requested_scopes(self._provider, instance)

    async def configured(self, user_id: str) -> bool:
        if await self._flows.get_code_flow(self._provider, user_id) is not None:
            return True
        method = await self._flows.token_connector().method_of(self._provider, user_id)
        return method is AuthMethod.PERSONAL_TOKEN

    async def connections(
        self, reader: ForgeConnectionsReader, user_id: str,
    ) -> list[ForgeUserConnection]:
        """The user's token on this forge, if any, with how they connected. A state-service
        failure omits it, logged, so the user still sees and can manage every other one."""
        try:
            resp = await reader.get_user_o_auth_token(
                GetUserOAuthTokenRequest(user_id=user_id, provider=self._provider),
            )
            method = await self._flows.token_connector().method_of(self._provider, user_id)
        except grpclib.GRPCError as exc:
            logger.warning(
                "GetUserOAuthToken failed for user=%s: %s; "
                "%s connection will be omitted from the response",
                user_id, exc, self._name,
            )
            return []
        if not resp.found:
            return []
        return [connection_of(self._provider, resp.token, method)]

    async def _user_flow(self, user_id: str) -> CodeFlowLike:
        flow = await self._flows.get_code_flow(self._provider, user_id)
        if flow is None:
            raise _not_configured(not_set_up(self._provider))
        return flow


class AppInstallationRoad:
    """A forge connected by installing the deployment's App (GitHub)."""

    def __init__(self, provider: str, flows: FlowSource) -> None:
        self._provider = provider
        self._flows = flows

    async def start(self, req: StartOAuthFlowRequest) -> StartFlowResult:
        flow = await self._flow()
        return await flow.start_flow(req.user_id, req.next_url)

    async def complete(self, req: CompleteOAuthFlowRequest) -> CompleteFlowResult:
        _required(req.installation_id, "installation_id")
        flow = await self._flow()
        return await flow.complete_flow(req.state, req.installation_id)

    async def disconnect(self, req: DisconnectForgeRequest) -> bool:
        _required(req.installation_id, "installation_id")
        flow = await self._flow()
        return await flow.disconnect(req.installation_id)

    async def connect_with_token(self, req: ConnectWithTokenRequest) -> ForgeUserConnection:
        raise grpclib.GRPCError(
            grpclib.const.Status.INVALID_ARGUMENT,
            f"{FORGE_PROVIDERS[self._provider].display_name} is connected by installing the "
            f"deployment's App, not with a pasted token (provider {req.provider!r})",
        )

    async def configured(self, user_id: str) -> bool:  # noqa: ARG002 — the App is the deployment's
        return await self._flows.get_github_flow() is not None

    def requested_scopes(self, instance_url: str) -> str:  # noqa: ARG002 — one App per deployment
        """An App's permissions are set on the App itself; its install link asks for none."""
        return ""

    async def connections(
        self, reader: ForgeConnectionsReader, user_id: str,
    ) -> list[ForgeUserConnection]:
        """The user's App installations. A state-service failure omits them, logged."""
        try:
            resp = await reader.list_forge_installations(
                ListForgeInstallationsRequest(user_id=user_id, provider=self._provider),
            )
        except grpclib.GRPCError as exc:
            logger.warning(
                "ListForgeInstallations failed for user=%s: %s; "
                "GitHub installations will be omitted from the response",
                user_id, exc,
            )
            return []
        return [
            ForgeUserConnection(
                provider=self._provider,
                installation_id=install.installation_id,
                repos_count=_repos_count_from_json(install.repos_json),
                scopes=[],
                connected_at=install.created_at,
            )
            for install in resp.installations
        ]

    async def _flow(self) -> InstallationFlowLike:
        flow = await self._flows.get_github_flow()
        if flow is None:
            raise _not_configured(
                "GitHub App is not configured — an admin must set its App ID "
                "and private key under Settings > Git Forges",
            )
        return flow


_ROADS = {
    ConnectStyle.OAUTH_CODE: OwnCredentialRoad,
    ConnectStyle.APP_INSTALLATION: AppInstallationRoad,
}


def build_roads(flows: FlowSource) -> Mapping[str, ConnectionRoad]:
    """One road per forge in the shared list, chosen by how that forge is connected."""
    return {
        key: _ROADS[spec.connect_style](key, flows) for key, spec in FORGE_PROVIDERS.items()
    }


def _repos_count_from_json(repos_json: str) -> int:
    """Defensively parse the opaque ``repos_json`` column.

    ``len(parsed)`` when the column holds a JSON array. Empty string, non-JSON text, JSON
    that isn't a list — all collapse to ``0`` so a misbehaving installation row still
    surfaces in the UI and the user can disconnect it. A warning records the anomaly.
    """
    if not repos_json:
        return 0
    try:
        parsed = json.loads(repos_json)
    except (ValueError, TypeError) as exc:
        logger.warning("forge_installation.repos_json is not valid JSON: %s", exc)
        return 0
    if not isinstance(parsed, list):
        logger.warning(
            "forge_installation.repos_json is not a JSON array (got %s)",
            type(parsed).__name__,
        )
        return 0
    return len(parsed)


__all__ = [
    "AppInstallationRoad",
    "CodeFlowLike",
    "ConnectionRoad",
    "FlowSource",
    "ForgeConnectionsReader",
    "InstallationFlowLike",
    "OwnCredentialRoad",
    "TokenConnectorLike",
    "build_roads",
]
