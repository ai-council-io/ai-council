"""ForgeServicer — gRPC surface for the 7 adapter RPCs (T1.5.e.v, ADR-024).

The servicer is a thin proto ↔ dataclass translator.  It owns no HTTP
clients, no auth middleware, no token caches — all of that lives in
:class:`~forge_service.factory.ForgeProviderFactory` + the concrete
adapters.  The only dependency is an :class:`AdapterResolver` that
takes ``(user_id, provider)`` and hands back a :class:`ForgeAdapter`
ready to serve one call.

The three OAuth-flow RPCs (``start_o_auth_flow``, ``complete_o_auth_flow``,
``disconnect_forge``) go through one :class:`~forge_service.connection_roads.ConnectionRoad`
per forge, chosen by how that forge is connected — the servicer names no forge (ADR-213).

Error translation at the seam:

* Unknown ``provider`` or empty required field → ``INVALID_ARGUMENT``
* ``ValueError`` / ``KeyError`` from adapter parsers → ``INVALID_ARGUMENT``
  (bad input from the forge API — structural contract break)
* ``httpx.HTTPStatusError`` 5xx → ``UNAVAILABLE``
* ``httpx.HTTPStatusError`` 4xx → ``FAILED_PRECONDITION`` (wrong repo
  id, expired token, revoked installation — caller's problem, not
  server's)
* ``httpx.HTTPError`` (transport-level: DNS, connect, read) → ``UNAVAILABLE``
* :class:`RuntimeError` from resolver (user not connected, installation
  not found) → ``FAILED_PRECONDITION``
"""
from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Protocol, TypeVar

import grpclib
import httpx
from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.forge.v1 import (
    CompleteOAuthFlowRequest,
    CompleteOAuthFlowResponse,
    CreateMrLineCommentRequest,
    CreateMrLineCommentResponse,
    CreateMrNoteRequest,
    CreateMrNoteResponse,
    CreateMrRequest,
    CreateMrResponse,
    DisconnectForgeRequest,
    DisconnectForgeResponse,
    ForgeBranch,
    ForgeCommit,
    ForgeDiffRefs,
    ForgeMergeRequest,
    ForgeMrNote,
    ForgeMrState,
    ForgeParticipant,
    ForgeProviderStatus,
    ForgePushCredential,
    ForgeRepo,
    ForgeServiceBase,
    ForgeUserConnection,
    GetBranchesRequest,
    GetBranchesResponse,
    GetBranchProtectionRequest,
    GetBranchProtectionResponse,
    GetMrStateRequest,
    GetMrStateResponse,
    GetProvidersStatusRequest,
    GetProvidersStatusResponse,
    GetPushCredentialRequest,
    GetPushCredentialResponse,
    ListAppInstallationsRequest,
    ListAppInstallationsResponse,
    ListMergedMRsRequest,
    ListMergedMRsResponse,
    ListMrNotesRequest,
    ListMrNotesResponse,
    ListOpenMRsRequest,
    ListOpenMRsResponse,
    ListReposRequest,
    ListReposResponse,
    ListUserForgesRequest,
    ListUserForgesResponse,
    PollSinceRequest,
    PollSinceResponse,
    ResolveRepoRequest,
    ResolveRepoResponse,
    StartOAuthFlowRequest,
    StartOAuthFlowResponse,
    TestProviderConnectionRequest,
    TestProviderConnectionResponse,
)
from ai_council_proto.ai_council.forge.v1 import (
    ForgeBranchProtection as ProtoForgeBranchProtection,
)
from ai_council_shared.forge_providers import FORGE_PROVIDERS
from ai_council_shared.repo_link import parse_repo_link

from forge_service.adapter import (
    Branch,
    Commit,
    ForgeAccess,
    ForgeAdapter,
    ForgeBranchProtection,
    LinePosition,
    MergeRequest,
    MergeRequestNote,
    MergeRequestState,
    Participant,
    PushCredential,
    Repo,
)
from forge_service.app_installations import AppInstallations, mark_recorded
from forge_service.connection_roads import (
    ConnectionRoad,
    FlowSource,
    ForgeConnectionsReader,
    build_roads,
)
from forge_service.connection_test import ConnectionTestResult
from forge_service.errors import ForgePositionRefusedError, ForgeReauthRequiredError
from forge_service.provider_table import INSTALLATION, OPEN_TABLE, ForgeTable
from forge_service.requested_scopes_rpcs import RequestedScopesRpcs
from forge_service.token_connection_rpcs import TokenConnectionRpcs

logger = logging.getLogger(__name__)

#: Server-side default for ListMergedMRs. proto3 cannot distinguish an
#: unset int32 from a literal 0, and 0 would ask the adapter for nothing.
_DEFAULT_MERGED_MR_LIMIT = 100

# The forges the servicer routes are forge-service's provider table (ADR-213) — a closed
# set rather than "whatever the resolver accepts", so INVALID_ARGUMENT is raised at the seam
# before any downstream work happens.

_T = TypeVar("_T")


_MR_STATE_PROTO: dict[MergeRequestState, ForgeMrState] = {
    MergeRequestState.OPEN: ForgeMrState.OPEN,
    MergeRequestState.MERGED: ForgeMrState.MERGED,
    MergeRequestState.CLOSED: ForgeMrState.CLOSED,
    MergeRequestState.LOCKED: ForgeMrState.LOCKED,
}


class AdapterResolver(Protocol):
    """Hand back an authenticated :class:`ForgeAdapter` for a request.

    The production implementation (``FactoryAdapterResolver``) routes by the family
    :mod:`forge_service.provider_table` puts ``provider`` in:

    * a user-scoped forge (GitLab, Bitbucket) → the factory's
      ``user_token_provider(provider, user_id)`` + that forge's adapter over a
      per-user client cached by origin.
    * an installation forge (GitHub) → looks up the user's :class:`ForgeInstallation`
      rows (state-service) to pick the installation that owns
      ``provider_repo_id`` (or the single one if the user has exactly
      one), then builds a ``GitHubAdapter`` via
      ``github_installation_token_provider(installation_id)``.

    Failures (user not connected, installation revoked, repo not
    visible from any installation) are raised as ``RuntimeError`` and
    the servicer turns them into ``FAILED_PRECONDITION``.
    """

    async def resolve(
        self,
        *,
        user_id: str,
        provider: str,
        provider_repo_id: str | None = None,
        expected_host: str = "",
        access: ForgeAccess = "write",
        installation_id: str = "",
    ) -> ForgeAdapter:
        """Return an authenticated adapter for the caller.

        ``expected_host`` — when given, the adapter's instance must match it,
        otherwise a ``RuntimeError`` is raised.  Since a user-scoped forge's
        application (and with it the instance) is per user, two users of one Council
        can sit on different GitLabs; without this a request for a repository on
        one instance could be served by an adapter bound to another.  For
        GitHub it is the web host of the deployment's GitHub.

        ``provider_repo_id`` is passed when the RPC targets a specific
        repo (every adapter method except ``list_repos``).  For GitHub,
        it disambiguates between multiple App installations the user
        has authorised — the resolver picks the installation whose
        ``repos_json`` covers the requested repo.

        ``access`` — what the call does to that repository (ADR-172): a READ
        may be served by an installation that does not hold a public
        repository, a WRITE may not. ``installation_id`` names the GitHub
        installation outright (the per-installation repo listing).
        """
        ...


class OAuthFlowProviderLike(FlowSource, Protocol):
    """Narrow contract for the lazy flow provider (T1.11.b.c / .d).

    Implemented by :class:`~forge_service.flow_provider.OAuthFlowProvider` in production;
    tests inject a static fake. The flow getters are :class:`FlowSource`'s — the
    connection roads read them; a getter returns ``None`` when the forge isn't configured.
    ``test_connection`` takes the acting ``user_id``: a user-scoped forge's application is
    per user.
    """

    async def test_connection(
        self, user_id: str, provider: str,
    ) -> ConnectionTestResult: ...


class ForgeServicer(TokenConnectionRpcs, RequestedScopesRpcs, ForgeServiceBase):
    """Implement the ForgeService RPCs.

    Responsibilities split into two surfaces:

    * **Adapter RPCs** (7 methods — T1.5.e.v): thin wrappers over
      :class:`AdapterResolver`-backed adapters.
    * **OAuth flow RPCs** (3 methods — T1.5.e.vi.b): thin wrappers over a
      :class:`~forge_service.connection_roads.ConnectionRoad` per forge, which drives
      :class:`~forge_service.oauth.AuthorizationCodeFlow` or
      :class:`~forge_service.oauth.GitHubAppInstallFlow` handlers.
      The handlers are constructed lazily by an
      :class:`OAuthFlowProviderLike` from runtime ``system_config``
      (T1.11.b.c).  When credentials are missing the provider returns
      ``None`` and the servicer raises ``FAILED_PRECONDITION`` — a
      partial rollout of one provider is a realistic deployment shape
      and admins can switch a provider on/off via the
      ``/admin/forge-providers`` UI without a restart.
    """

    def __init__(
        self,
        *,
        adapter_resolver: AdapterResolver,
        flow_provider: OAuthFlowProviderLike,
        connections_reader: ForgeConnectionsReader | None = None,
        installations: AppInstallations | None = None,
        forges: ForgeTable = OPEN_TABLE,
    ) -> None:
        self._resolve = adapter_resolver.resolve
        self._flow_provider = flow_provider
        self._roads = build_roads(flow_provider)
        self._connections_reader = connections_reader
        self._installations = installations
        self._forges = forges

    # ------------------------------------------------------------------
    # Adapter RPCs
    # ------------------------------------------------------------------

    async def list_repos(
        self, list_repos_request: ListReposRequest,
    ) -> ListReposResponse:
        req = list_repos_request
        self._require(req.user_id, "user_id")
        self._check_provider(req.provider)
        adapter = await self._resolve_checked(
            user_id=req.user_id, provider=req.provider, access="read",
            installation_id=req.installation_id,
        )
        repos = await self._run_adapter(adapter.list_repos)
        return ListReposResponse(repos=[_repo_to_proto(r) for r in repos])

    async def resolve_repo(
        self, resolve_repo_request: ResolveRepoRequest,
    ) -> ResolveRepoResponse:
        """One repository named by a pasted link or path (ADR-172).

        The link is parsed BEFORE any credential is touched, and a malformed one is
        the caller's to fix (INVALID_ARGUMENT). Its host travels as
        ``expected_host``, so a link to another forge is refused by the resolver
        that knows which forge this user is on. The read is a READ: a public
        repository none of the user's GitHub installations holds is exactly the
        one a link is pasted for. A repository the forge does not show is
        NOT_FOUND with a sentence — not "forge HTTP 404".
        """
        req = resolve_repo_request
        self._require(req.user_id, "user_id")
        self._require(req.repo_url.strip(), "repo_url")
        self._check_provider(req.provider)
        try:
            link = parse_repo_link(self._forges.link_grammar(req.provider), req.repo_url)
        except ValueError as exc:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, str(exc),
            ) from exc
        adapter = await self._resolve_checked(
            user_id=req.user_id,
            provider=req.provider,
            # An installation forge picks the installation by the repository's path (GitHub's
            # repository id IS the path); a user-scoped forge has one credential and needs none.
            provider_repo_id=link.path if req.provider in INSTALLATION else None,
            expected_host=link.host,
            access="read",
        )
        repo = await self._run_adapter(
            _get_named_repo, adapter, link.path, req.provider, self._forges.private_visibility(req.provider),
        )
        return ResolveRepoResponse(repo=_repo_to_proto(repo))

    async def get_branches(
        self, get_branches_request: GetBranchesRequest,
    ) -> GetBranchesResponse:
        req = get_branches_request
        self._require(req.user_id, "user_id")
        self._require(req.provider_repo_id, "provider_repo_id")
        self._check_provider(req.provider)
        adapter = await self._resolve_checked(
            user_id=req.user_id,
            provider=req.provider,
            provider_repo_id=req.provider_repo_id,
            access="read",
        )
        branches = await self._run_adapter(
            adapter.get_branches, req.provider_repo_id,
        )
        return GetBranchesResponse(
            branches=[_branch_to_proto(b) for b in branches],
        )

    async def poll_since(
        self, poll_since_request: PollSinceRequest,
    ) -> PollSinceResponse:
        req = poll_since_request
        self._require(req.user_id, "user_id")
        self._require(req.provider_repo_id, "provider_repo_id")
        self._require(req.branch, "branch")
        self._check_provider(req.provider)
        adapter = await self._resolve_checked(
            user_id=req.user_id,
            provider=req.provider,
            provider_repo_id=req.provider_repo_id,
            access="read",
        )
        # Proto uses "" to signal first-observation; adapter contract
        # uses None.  The seam translates; adapter doesn't need to
        # care about wire semantics.
        since: str | None = req.since_sha or None
        commits = await self._run_adapter(
            adapter.poll_since, req.provider_repo_id, req.branch, since,
        )
        return PollSinceResponse(
            commits=[_commit_to_proto(c) for c in commits],
        )

    async def create_mr(
        self, create_mr_request: CreateMrRequest,
    ) -> CreateMrResponse:
        req = create_mr_request
        self._require(req.user_id, "user_id")
        self._require(req.provider_repo_id, "provider_repo_id")
        self._require(req.source_branch, "source_branch")
        self._require(req.target_branch, "target_branch")
        self._require(req.title, "title")
        self._check_provider(req.provider)
        adapter = await self._resolve_checked(
            user_id=req.user_id,
            provider=req.provider,
            provider_repo_id=req.provider_repo_id,
            access="write",
        )
        mr = await self._run_adapter(
            adapter.create_mr,
            req.provider_repo_id,
            req.source_branch,
            req.target_branch,
            req.title,
            req.description,
        )
        return CreateMrResponse(mr=_mr_to_proto(mr))

    async def get_mr_state(
        self, get_mr_state_request: GetMrStateRequest,
    ) -> GetMrStateResponse:
        req = get_mr_state_request
        self._require(req.user_id, "user_id")
        self._require(req.provider_repo_id, "provider_repo_id")
        self._require(req.provider_mr_id, "provider_mr_id")
        self._check_provider(req.provider)
        adapter = await self._resolve_checked(
            user_id=req.user_id,
            provider=req.provider,
            provider_repo_id=req.provider_repo_id,
            access="read",
        )
        mr = await self._run_adapter(
            adapter.get_mr_state, req.provider_repo_id, req.provider_mr_id,
        )
        return GetMrStateResponse(mr=_mr_to_proto(mr))

    async def list_merged_m_rs(
        self, list_merged_m_rs_request: ListMergedMRsRequest,
    ) -> ListMergedMRsResponse:
        """Merged MRs of a repository — see the proto for why it is repo-scoped.

        ``limit`` defaults on the server rather than trusting a zero from the
        wire: proto3 cannot tell "unset" from "0", and a literal 0 would ask the
        adapter for nothing at all.
        """
        req = list_merged_m_rs_request
        self._require(req.user_id, "user_id")
        self._require(req.provider_repo_id, "provider_repo_id")
        self._check_provider(req.provider)
        adapter = await self._resolve_checked(
            user_id=req.user_id,
            provider=req.provider,
            provider_repo_id=req.provider_repo_id,
            access="read",
        )
        mrs = await self._run_adapter(
            adapter.list_merged_mrs,
            req.provider_repo_id,
            _timestamp_to_datetime(req.since),
            req.limit or _DEFAULT_MERGED_MR_LIMIT,
        )
        return ListMergedMRsResponse(mrs=[_mr_to_proto(mr) for mr in mrs])

    async def list_open_m_rs(
        self, list_open_m_rs_request: ListOpenMRsRequest,
    ) -> ListOpenMRsResponse:
        """Open MRs of a repository — the mirror of ListMergedMRs.

        Same ``limit`` treatment and same reason: proto3 cannot tell "unset"
        from "0", so a literal zero on the wire would ask the adapter for
        nothing at all. No ``since`` to translate — see the proto.
        """
        req = list_open_m_rs_request
        self._require(req.user_id, "user_id")
        self._require(req.provider_repo_id, "provider_repo_id")
        self._check_provider(req.provider)
        adapter = await self._resolve_checked(
            user_id=req.user_id,
            provider=req.provider,
            provider_repo_id=req.provider_repo_id,
            access="read",
        )
        mrs = await self._run_adapter(
            adapter.list_open_mrs,
            req.provider_repo_id,
            req.limit or _DEFAULT_MERGED_MR_LIMIT,
        )
        return ListOpenMRsResponse(mrs=[_mr_to_proto(mr) for mr in mrs])

    async def create_mr_note(
        self, create_mr_note_request: CreateMrNoteRequest,
    ) -> CreateMrNoteResponse:
        """Publish a general note on an MR — the write mirror of ListMRNotes.

        ``body`` is required here and not merely forwarded: an empty body is the
        caller's mistake, and letting the forge answer it turns "we tried to
        publish nothing" into "the forge rejected the publication", which sends
        the reader to the wrong system.
        """
        req = create_mr_note_request
        self._require(req.user_id, "user_id")
        self._require(req.provider_repo_id, "provider_repo_id")
        self._require(req.provider_mr_id, "provider_mr_id")
        self._require(req.body.strip(), "body")
        self._check_provider(req.provider)
        adapter = await self._resolve_checked(
            user_id=req.user_id,
            provider=req.provider,
            provider_repo_id=req.provider_repo_id,
            access="write",
        )
        note = await self._run_adapter(
            adapter.create_mr_note,
            req.provider_repo_id,
            req.provider_mr_id,
            req.body,
        )
        return CreateMrNoteResponse(note=_note_to_proto(note))

    async def create_mr_line_comment(
        self, create_mr_line_comment_request: CreateMrLineCommentRequest,
    ) -> CreateMrLineCommentResponse:
        """Publish a comment on one added line of an MR's diff (ADR-162).

        Everything the forge would need is checked before an adapter is resolved,
        for `create_mr_note`'s reason: a request known to be unplaceable must not
        spend a credential operation, nor turn "no line was given" into "reconnect
        your forge". Which of the three commits a provider needs is the adapter's
        to judge (GitLab all three, GitHub the head); the head is required here
        because both need it. A position the forge rejects crosses as
        FAILED_PRECONDITION in the forge's words — nothing was posted.
        """
        req = create_mr_line_comment_request
        self._require(req.user_id, "user_id")
        self._require(req.provider_repo_id, "provider_repo_id")
        self._require(req.provider_mr_id, "provider_mr_id")
        self._require(req.body.strip(), "body")
        self._require(req.path.strip(), "path")
        self._require(req.head_sha.strip(), "head_sha")
        if req.new_line < 1:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                f"new_line is a 1-based line number; got {req.new_line}",
            )
        self._check_provider(req.provider)
        adapter = await self._resolve_checked(
            user_id=req.user_id,
            provider=req.provider,
            provider_repo_id=req.provider_repo_id,
            access="write",
        )
        note = await self._run_adapter(
            adapter.create_mr_line_comment,
            req.provider_repo_id,
            req.provider_mr_id,
            req.body,
            LinePosition(
                path=req.path, new_line=req.new_line, base_sha=req.base_sha,
                start_sha=req.start_sha, head_sha=req.head_sha,
            ),
        )
        return CreateMrLineCommentResponse(note=_note_to_proto(note))

    async def list_mr_notes(
        self, list_mr_notes_request: ListMrNotesRequest,
    ) -> ListMrNotesResponse:
        req = list_mr_notes_request
        self._require(req.user_id, "user_id")
        self._require(req.provider_repo_id, "provider_repo_id")
        self._require(req.provider_mr_id, "provider_mr_id")
        self._check_provider(req.provider)
        adapter = await self._resolve_checked(
            user_id=req.user_id,
            provider=req.provider,
            provider_repo_id=req.provider_repo_id,
            access="read",
        )
        since = _timestamp_to_datetime(req.since)
        notes = await self._run_adapter(
            adapter.list_mr_notes,
            req.provider_repo_id,
            req.provider_mr_id,
            since,
        )
        return ListMrNotesResponse(notes=[_note_to_proto(n) for n in notes])

    async def get_push_credential(
        self, get_push_credential_request: GetPushCredentialRequest,
    ) -> GetPushCredentialResponse:
        req = get_push_credential_request
        self._require(req.user_id, "user_id")
        self._require(req.provider_repo_id, "provider_repo_id")
        self._check_provider(req.provider)
        adapter = await self._resolve_checked(
            user_id=req.user_id,
            provider=req.provider,
            provider_repo_id=req.provider_repo_id,
            # The one call whose output is handed to git against a specific
            # remote — a token for the wrong instance would look valid here
            # and fail as an opaque auth error there.
            expected_host=req.expected_host,
            access="write",
        )
        credential = await self._run_adapter(
            adapter.get_push_credential, req.provider_repo_id,
        )
        return GetPushCredentialResponse(
            credential=_push_credential_to_proto(credential),
        )

    async def get_branch_protection(
        self,
        get_branch_protection_request: GetBranchProtectionRequest,
    ) -> GetBranchProtectionResponse:
        req = get_branch_protection_request
        self._require(req.user_id, "user_id")
        self._require(req.provider_repo_id, "provider_repo_id")
        self._require(req.branch, "branch")
        self._check_provider(req.provider)
        adapter = await self._resolve_checked(
            user_id=req.user_id,
            provider=req.provider,
            provider_repo_id=req.provider_repo_id,
            access="read",
        )
        protection = await self._run_adapter(
            adapter.get_branch_protection, req.provider_repo_id, req.branch,
        )
        return GetBranchProtectionResponse(
            protection=_branch_protection_to_proto(protection),
        )

    # ------------------------------------------------------------------
    # OAuth flow RPCs
    # ------------------------------------------------------------------

    async def start_o_auth_flow(
        self, start_o_auth_flow_request: StartOAuthFlowRequest,
    ) -> StartOAuthFlowResponse:
        req = start_o_auth_flow_request
        self._require(req.user_id, "user_id")
        result = await self._run_flow(self._road(req.provider).start, req)
        return StartOAuthFlowResponse(
            authorize_url=result.authorize_url,
            state=result.state,
        )

    async def complete_o_auth_flow(
        self, complete_o_auth_flow_request: CompleteOAuthFlowRequest,
    ) -> CompleteOAuthFlowResponse:
        req = complete_o_auth_flow_request
        self._require(req.state, "state")
        result = await self._run_flow(self._road(req.provider).complete, req)
        return CompleteOAuthFlowResponse(
            user_id=result.user_id, next_url=result.next_url,
        )

    async def disconnect_forge(
        self, disconnect_forge_request: DisconnectForgeRequest,
    ) -> DisconnectForgeResponse:
        req = disconnect_forge_request
        was_connected = await self._run_flow(self._road(req.provider).disconnect, req)
        return DisconnectForgeResponse(was_connected=was_connected)

    async def get_providers_status(
        self,
        get_providers_status_request: GetProvidersStatusRequest,
    ) -> GetProvidersStatusResponse:
        """Per-provider configuration status (T1.11.d).

        Returns ``configured`` flags only — never echoes credentials
        back, one per forge THIS build carries (``self._forges``), in the shared list's
        order: the settings page offers a card per named forge, so a forge the list names
        and the build lacks is not named at all (ADR-230).  Source of truth: each
        forge's connection road — ``configured`` is exactly "its flow getter returned a
        flow".  M3: a user-scoped forge is per-user, so ``configured`` reflects whether
        THIS user (``req.user_id``) has registered an OAuth app there; GitHub stays
        deployment-level.  The
        Settings → Git Forges UI uses this before rendering Connect
        buttons so users don't get a raw 412 page mid-redirect.

        Cheap probe — no upstream HTTP beyond the cached creds lookup.
        Available to any authenticated user (no admin gate) since the
        response carries no secrets.
        """
        req = get_providers_status_request
        return GetProvidersStatusResponse(
            providers=[
                ForgeProviderStatus(
                    provider=provider, configured=await road.configured(req.user_id),
                )
                for provider, road in self._roads.items()
                if provider in self._forges.provider_keys
            ],
        )

    async def test_provider_connection(
        self,
        test_provider_connection_request: TestProviderConnectionRequest,
    ) -> TestProviderConnectionResponse:
        """Dry-run connection test for a provider's configured credentials
        (T1.11.c.iii).

        Delegates to :meth:`OAuthFlowProviderLike.test_connection`, which
        returns an inline ``{ok, error_message}`` for every credential-level
        outcome — not configured, unreachable, or rejected.  A state-service
        read failure while loading config surfaces as the underlying
        ``GRPCError`` (left to propagate → ``UNAVAILABLE``); it is never
        masked as ``ok=true``.  Admin-gated at the api-gateway, not here —
        the response carries no secrets, only a boolean + message.
        """
        req = test_provider_connection_request
        provider = req.provider
        self._check_provider(provider)
        result = await self._flow_provider.test_connection(req.user_id, provider)
        return TestProviderConnectionResponse(
            ok=result.ok, error_message=result.error_message,
        )

    async def list_app_installations(
        self, list_app_installations_request: ListAppInstallationsRequest,
    ) -> ListAppInstallationsResponse:
        """The GitHub App's installations as GitHub lists them, marked recorded or not (ADR-172).

        What it does NOT do: return a list whose marks it could not read. When state-service does
        not answer, every installation would read "not recorded" — the one claim this list exists
        to make — so the call fails with UNAVAILABLE naming state-service instead. Nor does it
        record anything: see ``forge_service.app_installations``.
        """
        req = list_app_installations_request
        self._check_provider(req.provider)
        if req.provider not in INSTALLATION:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                f"{FORGE_PROVIDERS[req.provider].display_name} has no App installations: "
                "each user connects their own OAuth application.",
            )
        if self._installations is None:
            raise grpclib.GRPCError(
                grpclib.const.Status.UNAVAILABLE,
                "listing GitHub App installations is not wired on this deployment",
            )
        listing = await self._run_flow(self._installations.listing.list_github_installations)
        if listing is None:
            raise grpclib.GRPCError(
                grpclib.const.Status.FAILED_PRECONDITION,
                "The GitHub App is not configured — set its App ID and private key in "
                "Settings > Git Forges.",
            )
        try:
            installations = await mark_recorded(listing, self._installations.ledger)
        except (grpclib.GRPCError, OSError, TimeoutError, RuntimeError) as exc:
            logger.warning(
                "state-service did not answer which GitHub App installations are recorded",
                exc_info=True,
            )
            raise grpclib.GRPCError(
                grpclib.const.Status.UNAVAILABLE,
                "state-service did not answer which installations Council recorded "
                f"({type(exc).__name__}: {exc}); the list is not shown rather than every "
                "installation marked unrecorded.",
            ) from exc
        return ListAppInstallationsResponse(
            installations=installations, complete=listing.complete,
        )

    async def list_user_forges(
        self, list_user_forges_request: ListUserForgesRequest,
    ) -> ListUserForgesResponse:
        """Every connection the user has, on every forge, for ``Settings → Git Forges`` (T1.6).

        No forge HTTP happens here — each connection road reads state-service only
        (encrypted tokens stay encrypted, App tokens are not re-minted). Each forge's
        lookup is isolated: a state-service failure on one omits that forge's connections,
        logged, and never hides another's — the user must see every connection they can
        manage.
        """
        req = list_user_forges_request
        self._require(req.user_id, "user_id")
        reader = self._require_connections_reader()
        connections: list[ForgeUserConnection] = []
        for road in self._roads.values():
            connections.extend(await road.connections(reader, req.user_id))
        return ListUserForgesResponse(connections=connections)

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    @staticmethod
    def _require(value: str, name: str) -> None:
        if not value:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                f"{name} is required",
            )

    def _check_provider(self, provider: str) -> None:
        self._forges.refuse_unless_carried(provider)

    def _road(self, provider: str) -> ConnectionRoad:
        self._check_provider(provider)
        return self._roads[provider]

    def _require_connections_reader(self) -> ForgeConnectionsReader:
        if self._connections_reader is None:
            raise grpclib.GRPCError(
                grpclib.const.Status.UNAVAILABLE,
                "forge connections reader is not configured on this deployment",
            )
        return self._connections_reader

    @staticmethod
    async def _run_flow(
        func: Callable[..., Awaitable[_T]],
        *args: object,
        **kwargs: object,
    ) -> _T:
        """Call an OAuth flow handler method with error translation.

        Handler error surface (from T1.5.e.iv.a / T1.5.e.iv.b.2):

        * ``ValueError`` — empty required input → ``INVALID_ARGUMENT``
        * ``RuntimeError`` — replay / unknown state / provider mismatch
          / upstream 4xx from ``/oauth/token`` / config errors →
          ``FAILED_PRECONDITION`` (caller can fix by retrying the
          callback or checking their state-service/provider config)
        * ``httpx.HTTPError`` (transport) → ``UNAVAILABLE``
        """
        try:
            return await func(*args, **kwargs)
        except grpclib.GRPCError:
            raise
        except ValueError as exc:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, str(exc),
            ) from exc
        except RuntimeError as exc:
            raise grpclib.GRPCError(
                grpclib.const.Status.FAILED_PRECONDITION, str(exc),
            ) from exc
        except httpx.HTTPError as exc:
            logger.exception(
                "OAuth flow transport error: %s: %s",
                type(exc).__name__, exc,
            )
            raise grpclib.GRPCError(
                grpclib.const.Status.UNAVAILABLE,
                f"forge transport error: {type(exc).__name__}: {exc}",
            ) from exc

    async def _resolve_checked(
        self,
        *,
        user_id: str,
        provider: str,
        access: ForgeAccess,
        provider_repo_id: str | None = None,
        expected_host: str = "",
        installation_id: str = "",
    ) -> ForgeAdapter:
        """Resolve an adapter; ``access`` has no default on purpose.

        Every adapter RPC states whether it reads or writes (ADR-172) — the one
        decision that lets a public repository outside every installation be read
        while a write there is refused. A default here would let a new RPC inherit
        an intent nobody chose.
        """
        try:
            return await self._resolve(
                user_id=user_id,
                provider=provider,
                provider_repo_id=provider_repo_id,
                expected_host=expected_host,
                access=access,
                installation_id=installation_id,
            )
        except RuntimeError as exc:
            raise grpclib.GRPCError(
                grpclib.const.Status.FAILED_PRECONDITION,
                str(exc),
            ) from exc

    @staticmethod
    async def _run_adapter(
        func: Callable[..., Awaitable[_T]],
        *args: object,
        **kwargs: object,
    ) -> _T:
        """Call an adapter method and translate common errors."""
        try:
            return await func(*args, **kwargs)
        except grpclib.GRPCError:
            raise
        except ForgeReauthRequiredError as exc:
            # Dead/absent user token — only a fresh interactive Connect fixes
            # it. Carry the typed marker so the api-gateway maps it to a
            # "reconnect" CTA (HTTP 409) instead of a generic 500.
            raise grpclib.GRPCError(
                grpclib.const.Status.FAILED_PRECONDITION,
                str(exc),
            ) from exc
        except ForgePositionRefusedError as exc:
            # The forge would not place a line comment there (ADR-162). Its own
            # words travel: they say whether the line is outside the diff or the
            # head moved, and the caller's remedy — a general note — needs them.
            raise grpclib.GRPCError(
                grpclib.const.Status.FAILED_PRECONDITION,
                f"the forge would not place the comment on that line: {exc.message}",
            ) from exc
        except (ValueError, KeyError) as exc:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                f"{type(exc).__name__}: {exc}",
            ) from exc
        except NotImplementedError as exc:
            # A RuntimeError subclass, but a version skew, not a refusal.
            raise grpclib.GRPCError(
                grpclib.const.Status.UNIMPLEMENTED, str(exc) or type(exc).__name__,
            ) from exc
        except RuntimeError as exc:
            # The refusal convention of this service (providers, resolver, flows):
            # a sentence naming what is missing and who fixes it. `_resolve_checked`
            # and `_run_flow` already answer it FAILED_PRECONDITION; raised one layer
            # down — a token provider inside the adapter — it escaped as UNKNOWN
            # (2026-09-28, keycloak/keycloak outside the installation).
            raise grpclib.GRPCError(
                grpclib.const.Status.FAILED_PRECONDITION, str(exc),
            ) from exc
        except httpx.HTTPStatusError as exc:
            # 5xx → treat as transient upstream failure; 4xx → caller
            # needs to fix input (wrong repo id, revoked install, etc.)
            if exc.response.status_code >= 500:  # noqa: PLR2004
                status = grpclib.const.Status.UNAVAILABLE
            else:
                status = grpclib.const.Status.FAILED_PRECONDITION
            raise grpclib.GRPCError(
                status,
                f"forge HTTP {exc.response.status_code}",
            ) from exc
        except httpx.HTTPError as exc:
            # Transport-layer (DNS, connect, read timeout) — not the
            # caller's fault.  Temporal will retry the call.
            raise grpclib.GRPCError(
                grpclib.const.Status.UNAVAILABLE,
                f"forge transport error: {type(exc).__name__}: {exc}",
            ) from exc


# --------------------------------------------------------------------------- #
# Translation helpers — dataclass ↔ proto                                     #
# --------------------------------------------------------------------------- #


def _datetime_to_timestamp(value: datetime) -> Timestamp:
    """Aware-UTC datetime → proto Timestamp.

    Adapters contract says every datetime is aware; we neither coerce
    nor tolerate naive datetimes here.  A ``ValueError`` here would
    surface as INVALID_ARGUMENT via ``_run_adapter``; letting it bubble
    is the right behaviour if an adapter ever regresses.
    """
    return Timestamp(seconds=int(value.timestamp()))


def _timestamp_to_datetime(value: Timestamp | None) -> datetime | None:
    """Proto Timestamp → aware-UTC datetime; zero Timestamp → None.

    An unset proto Timestamp field appears as ``seconds=0, nanos=0``;
    adapter contract for ``since`` uses ``None`` to mean "no filter".
    """
    if value is None or (value.seconds == 0 and value.nanos == 0):
        return None
    return datetime.fromtimestamp(value.seconds, tz=UTC)


def _repo_to_proto(repo: Repo) -> ForgeRepo:
    return ForgeRepo(
        provider_repo_id=repo.provider_repo_id,
        full_name=repo.full_name,
        canonical_url=repo.canonical_url,
        default_branch=repo.default_branch,
        private=repo.private,
        description=repo.description or "",
        # `None` stays unset: "the forge did not say" must not cross as "read-only".
        writable=repo.writable,
    )


async def _get_named_repo(adapter: ForgeAdapter, repo_path: str, provider: str, hidden_by: str) -> Repo:
    """``adapter.get_repo`` with the forge's 404 turned into a sentence.

    A 404 on a named repository means one of two things the forge will not tell
    apart — it does not exist, or this connection may not see it — and what hides
    a repository from a connection is specific to the forge, so the sentence ends with
    ``hidden_by``, the forge's own reason (:meth:`ForgeTable.private_visibility`).
    Every other failure keeps :meth:`ForgeServicer._run_adapter`'s mapping.
    """
    try:
        return await adapter.get_repo(repo_path)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code != 404:  # noqa: PLR2004
            raise
        raise grpclib.GRPCError(
            grpclib.const.Status.NOT_FOUND,
            f"{FORGE_PROVIDERS[provider].display_name} shows no repository {repo_path!r} "
            f"to this connection — check the link. {hidden_by}"
            .rstrip(),
        ) from exc


def _branch_to_proto(branch: Branch) -> ForgeBranch:
    return ForgeBranch(
        name=branch.name,
        head_sha=branch.head_sha,
        protected=branch.protected,
    )


def _commit_to_proto(commit: Commit) -> ForgeCommit:
    return ForgeCommit(
        sha=commit.sha,
        message=commit.message,
        author_name=commit.author_name,
        author_email=commit.author_email,
        authored_at=_datetime_to_timestamp(commit.authored_at),
        committed_at=_datetime_to_timestamp(commit.committed_at),
    )


def _mr_to_proto(mr: MergeRequest) -> ForgeMergeRequest:
    return ForgeMergeRequest(
        provider_mr_id=mr.provider_mr_id,
        number=mr.number,
        title=mr.title,
        description=mr.description,
        source_branch=mr.source_branch,
        target_branch=mr.target_branch,
        state=_MR_STATE_PROTO[mr.state],
        web_url=mr.web_url,
        created_at=_datetime_to_timestamp(mr.created_at),
        updated_at=_datetime_to_timestamp(mr.updated_at),
        merge_commit_sha=mr.merge_commit_sha,
        squash=mr.squash,
        head_sha=mr.head_sha,
        # Carried whole, absence included. `absent_because` is the half that is
        # easy to drop and expensive to lose: without it the reader gets three
        # empty shas and cannot tell "re-fetch by iid" from "this forge has no
        # triplet", which are opposite actions.
        diff_refs=ForgeDiffRefs(
            base_sha=mr.diff_refs.base_sha,
            head_sha=mr.diff_refs.head_sha,
            start_sha=mr.diff_refs.start_sha,
            absent_because=mr.diff_refs.absent_because,
        ),
        source_repository=mr.source_repository,
        source_is_fork=mr.source_is_fork,
        head_ref=mr.head_ref,
        # Derived, and carried anyway: every reader asks "which line reviews this merge
        # request", and one answer on the wire beats a copy of the rule in each (ADR-181).
        line=mr.line,
        source_clone_url=mr.source_clone_url,
        # An author the payload did not name travels as an empty username — the only thing
        # it can mean, since both forges name one on every merge request.
        author=_participant_to_proto(mr.author) if mr.author is not None else ForgeParticipant(),
        # `repeated` cannot say "not answered", so the flag beside it does: "nobody" and
        # "the forge did not say" must not reach the screen as the same empty list.
        reviewers=[_participant_to_proto(r) for r in mr.reviewers or ()],
        reviewers_reported=mr.reviewers is not None,
    )


def _participant_to_proto(participant: Participant) -> ForgeParticipant:
    return ForgeParticipant(username=participant.username, name=participant.name)


def _note_to_proto(note: MergeRequestNote) -> ForgeMrNote:
    return ForgeMrNote(
        provider_note_id=note.provider_note_id,
        author_username=note.author_username,
        body=note.body,
        created_at=_datetime_to_timestamp(note.created_at),
        is_system=note.is_system,
    )


def _push_credential_to_proto(cred: PushCredential) -> ForgePushCredential:
    return ForgePushCredential(
        username=cred.username,
        token=cred.token,
        # Unset when the forge did not say: a pasted token lives until it is refused.
        expires_at=_datetime_to_timestamp(cred.expires_at) if cred.expires_at else Timestamp(),
    )


def _branch_protection_to_proto(
    protection: ForgeBranchProtection,
) -> ProtoForgeBranchProtection:
    """Map :class:`ForgeBranchProtection` dataclass → proto message.

    Tuples on the dataclass become lists on the proto (betterproto only
    surfaces ``List[str]`` for ``repeated`` fields).  No translation of
    the opaque pusher / status-check identifiers — they are forwarded
    verbatim and the policy evaluator (T8.3.4) interprets them.
    """
    return ProtoForgeBranchProtection(
        protected=protection.protected,
        required_approvals=protection.required_approvals,
        allowed_pushers=list(protection.allowed_pushers),
        required_status_checks=list(protection.required_status_checks),
        allows_force_push=protection.allows_force_push,
        force_push_allowed_users=list(protection.force_push_allowed_users),
        unreadable_because=protection.unreadable_because,
    )
