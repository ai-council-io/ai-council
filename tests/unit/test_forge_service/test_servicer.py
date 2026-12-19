"""ForgeServicer tests (T1.5.e.v, ADR-024).

The servicer is a thin proto ↔ dataclass translator.  It does NOT own
HTTP clients or auth middleware — it delegates to a
:class:`forge_service.servicer.AdapterResolver` that T1.5.e.vi will
wire to :class:`forge_service.factory.ForgeProviderFactory`.

Test strategy: inject a ``_FakeResolver`` that hands back a
``_FakeAdapter``.  The adapter records which method was called with
which args, and returns canned dataclasses.  The servicer's job is
then pure translation, which is what we assert.
"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import grpclib
import httpx
import pytest
from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.forge.v1 import (
    CreateMrRequest,
    ForgeMrState,
    GetBranchesRequest,
    GetMrStateRequest,
    GetPushCredentialRequest,
    ListMergedMRsRequest,
    ListMrNotesRequest,
    ListReposRequest,
    PollSinceRequest,
)
from ai_council_shared.outbound_url import OutboundUrlRefusedError
from forge_service.adapter import (
    Branch,
    Commit,
    ForgeAdapter,
    MergeRequest,
    MergeRequestNote,
    MergeRequestState,
    PushCredential,
    Repo,
)
from forge_service.errors import ForgeReauthRequiredError
from forge_service.servicer import ForgeServicer

from tests.unit.test_forge_service.token_connector_doubles import NoTokenConnector
from tests.unit.test_forge_service.user_scoped_stand_in import STAND_IN_TABLE

# --------------------------------------------------------------------------- #
# Fakes                                                                       #
# --------------------------------------------------------------------------- #


class _FakeAdapter:
    """Test double with method-level call recording + configurable returns."""

    def __init__(self, *, provider: str = "gitlab") -> None:
        self.provider = provider
        self.calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []
        self.list_repos_return: list[Repo] = []
        self.get_branches_return: list[Branch] = []
        self.poll_since_return: list[Commit] = []
        self.create_mr_return: MergeRequest | None = None
        self.get_mr_state_return: MergeRequest | None = None
        self.list_merged_mrs_return: list[MergeRequest] = []
        self.list_mr_notes_return: list[MergeRequestNote] = []
        self.push_credential_return: PushCredential | None = None
        self.exception: BaseException | None = None

    async def list_repos(self) -> list[Repo]:
        self.calls.append(("list_repos", (), {}))
        if self.exception:
            raise self.exception
        return self.list_repos_return

    async def get_branches(self, provider_repo_id: str) -> list[Branch]:
        self.calls.append(("get_branches", (provider_repo_id,), {}))
        if self.exception:
            raise self.exception
        return self.get_branches_return

    async def poll_since(
        self,
        provider_repo_id: str,
        branch: str,
        since_sha: str | None,
    ) -> list[Commit]:
        self.calls.append(
            ("poll_since", (provider_repo_id, branch, since_sha), {}),
        )
        if self.exception:
            raise self.exception
        return self.poll_since_return

    async def create_mr(
        self,
        provider_repo_id: str,
        source_branch: str,
        target_branch: str,
        title: str,
        description: str,
    ) -> MergeRequest:
        self.calls.append(
            (
                "create_mr",
                (provider_repo_id, source_branch, target_branch, title, description),
                {},
            ),
        )
        if self.exception:
            raise self.exception
        assert self.create_mr_return is not None
        return self.create_mr_return

    async def get_mr_state(
        self,
        provider_repo_id: str,
        provider_mr_id: str,
    ) -> MergeRequest:
        self.calls.append(
            ("get_mr_state", (provider_repo_id, provider_mr_id), {}),
        )
        if self.exception:
            raise self.exception
        assert self.get_mr_state_return is not None
        return self.get_mr_state_return

    async def list_merged_mrs(
        self,
        provider_repo_id: str,
        since: datetime | None = None,
        limit: int = 100,
    ) -> list[MergeRequest]:
        self.calls.append(
            ("list_merged_mrs", (provider_repo_id, since, limit), {}),
        )
        if self.exception:
            raise self.exception
        return self.list_merged_mrs_return

    async def list_mr_notes(
        self,
        provider_repo_id: str,
        provider_mr_id: str,
        since: datetime | None = None,
    ) -> list[MergeRequestNote]:
        self.calls.append(
            (
                "list_mr_notes",
                (provider_repo_id, provider_mr_id),
                {"since": since},
            ),
        )
        if self.exception:
            raise self.exception
        return self.list_mr_notes_return

    async def get_push_credential(
        self, provider_repo_id: str,
    ) -> PushCredential:
        self.calls.append(("get_push_credential", (provider_repo_id,), {}))
        if self.exception:
            raise self.exception
        assert self.push_credential_return is not None
        return self.push_credential_return


class _FakeResolver:
    def __init__(self, adapter: _FakeAdapter | None = None) -> None:
        self.adapter = adapter
        self.calls: list[tuple[str, str, str | None]] = []
        self.expected_hosts: list[str] = []
        self.accesses: list[str] = []
        # If set, resolve() raises this instead of returning the adapter.
        self.exception: BaseException | None = None

    async def resolve(
        self,
        *,
        user_id: str,
        provider: str,
        provider_repo_id: str | None = None,
        expected_host: str = "",
        access: str = "",
        installation_id: str = "",
    ) -> ForgeAdapter:
        del installation_id  # the per-installation listing is covered elsewhere
        self.accesses.append(access)
        self.expected_hosts.append(expected_host)
        self.calls.append((user_id, provider, provider_repo_id))
        if self.exception is not None:
            raise self.exception
        assert self.adapter is not None
        return self.adapter  # type: ignore[return-value]


def _now() -> datetime:
    return datetime(2026, 4, 22, 12, 0, 0, tzinfo=UTC)


class _NullFlowProvider:
    """Placeholder flow provider for the adapter-RPC tests — these
    don't exercise OAuth flows but ``ForgeServicer`` requires a
    provider after T1.11.b.d.  Both getters return ``None`` so any
    accidental flow call surfaces as FAILED_PRECONDITION rather than
    silently passing."""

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


def _servicer(adapter: _FakeAdapter | None = None) -> tuple[ForgeServicer, _FakeResolver]:
    resolver = _FakeResolver(adapter)
    return ForgeServicer(
        adapter_resolver=resolver, flow_provider=_NullFlowProvider(), forges=STAND_IN_TABLE,
    ), resolver


# --------------------------------------------------------------------------- #
# ListRepos                                                                   #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
class TestListRepos:
    async def test_translates_repos_to_proto(self) -> None:
        adapter = _FakeAdapter()
        adapter.list_repos_return = [
            Repo(
                provider_repo_id="42",
                full_name="acme/alpha",
                canonical_url="https://gitlab.example/acme/alpha.git",
                default_branch="main",
                private=True,
                description="alpha repo",
            ),
            Repo(
                provider_repo_id="43",
                full_name="acme/beta",
                canonical_url="https://gitlab.example/acme/beta.git",
                default_branch="develop",
                private=False,
                description=None,
            ),
        ]
        servicer, resolver = _servicer(adapter)

        resp = await servicer.list_repos(
            ListReposRequest(user_id="u-1", provider="gitlab"),
        )

        assert resolver.calls == [("u-1", "gitlab", None)]
        assert adapter.calls == [("list_repos", (), {})]
        assert len(resp.repos) == 2
        assert resp.repos[0].provider_repo_id == "42"
        assert resp.repos[0].full_name == "acme/alpha"
        assert resp.repos[0].private is True
        assert resp.repos[0].description == "alpha repo"
        # description=None becomes empty string on the wire (proto default).
        assert resp.repos[1].description == ""

    async def test_missing_user_id_rejected(self) -> None:
        servicer, _ = _servicer(_FakeAdapter())
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.list_repos(
                ListReposRequest(user_id="", provider="gitlab"),
            )
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_unknown_provider_rejected(self) -> None:
        servicer, _ = _servicer(_FakeAdapter())
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.list_repos(
                ListReposRequest(user_id="u-1", provider="no-such-forge"),
            )
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT


# --------------------------------------------------------------------------- #
# GetBranches                                                                 #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
class TestGetBranches:
    async def test_translates_branches_to_proto(self) -> None:
        adapter = _FakeAdapter()
        adapter.get_branches_return = [
            Branch(name="main", head_sha="abc123", protected=True),
            Branch(name="feature/x", head_sha="def456", protected=False),
        ]
        servicer, _ = _servicer(adapter)

        resp = await servicer.get_branches(
            GetBranchesRequest(
                user_id="u-1", provider="gitlab", provider_repo_id="42",
            ),
        )

        assert adapter.calls == [("get_branches", ("42",), {})]
        assert [b.name for b in resp.branches] == ["main", "feature/x"]
        assert [b.protected for b in resp.branches] == [True, False]

    async def test_missing_provider_repo_id_rejected(self) -> None:
        servicer, _ = _servicer(_FakeAdapter())
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.get_branches(
                GetBranchesRequest(
                    user_id="u-1", provider="gitlab", provider_repo_id="",
                ),
            )
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_reauth_required_maps_to_failed_precondition_marker(self) -> None:
        """A dead user token (ForgeReauthRequiredError from the token provider,
        surfacing through any adapter call) → FAILED_PRECONDITION carrying the
        ``forge_reauth_required`` marker the api-gateway parses for the CTA."""
        adapter = _FakeAdapter()
        adapter.exception = ForgeReauthRequiredError(
            provider="gitlab", message="refresh token expired",
        )
        servicer, _ = _servicer(adapter)
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.get_branches(
                GetBranchesRequest(
                    user_id="u-1", provider="gitlab", provider_repo_id="42",
                ),
            )
        assert exc.value.status == grpclib.const.Status.FAILED_PRECONDITION
        assert str(exc.value.message).startswith("forge_reauth_required:gitlab:")


# --------------------------------------------------------------------------- #
# PollSince                                                                   #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
class TestPollSince:
    async def test_empty_since_sha_maps_to_none(self) -> None:
        """Proto uses '' to signal 'first observation'; adapter wants None."""
        adapter = _FakeAdapter()
        adapter.poll_since_return = [
            Commit(
                sha="tip",
                message="hello",
                author_name="Alice",
                author_email="a@example.com",
                authored_at=_now(),
                committed_at=_now(),
            ),
        ]
        servicer, _ = _servicer(adapter)

        resp = await servicer.poll_since(
            PollSinceRequest(
                user_id="u-1",
                provider="gitlab",
                provider_repo_id="42",
                branch="main",
                since_sha="",  # first observation
            ),
        )

        assert adapter.calls == [
            ("poll_since", ("42", "main", None), {}),
        ]
        assert len(resp.commits) == 1
        assert resp.commits[0].sha == "tip"
        assert resp.commits[0].authored_at.seconds == int(_now().timestamp())

    async def test_non_empty_since_sha_passed_through(self) -> None:
        adapter = _FakeAdapter()
        adapter.poll_since_return = []
        servicer, _ = _servicer(adapter)

        await servicer.poll_since(
            PollSinceRequest(
                user_id="u-1",
                provider="gitlab",
                provider_repo_id="42",
                branch="main",
                since_sha="feedbeef",
            ),
        )

        assert adapter.calls == [
            ("poll_since", ("42", "main", "feedbeef"), {}),
        ]


# --------------------------------------------------------------------------- #
# CreateMR                                                                    #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
class TestCreateMR:
    async def test_translates_mr_to_proto(self) -> None:
        adapter = _FakeAdapter()
        adapter.create_mr_return = MergeRequest(
            provider_mr_id="7",
            number=7,
            title="Add feature X",
            description="body",
            source_branch="feat/x",
            target_branch="main",
            state=MergeRequestState.OPEN,
            web_url="https://gitlab.example/acme/alpha/-/merge_requests/7",
            created_at=_now(),
            updated_at=_now(),
        )
        servicer, _ = _servicer(adapter)

        resp = await servicer.create_mr(
            CreateMrRequest(
                user_id="u-1",
                provider="gitlab",
                provider_repo_id="42",
                source_branch="feat/x",
                target_branch="main",
                title="Add feature X",
                description="body",
            ),
        )

        assert adapter.calls == [
            (
                "create_mr",
                ("42", "feat/x", "main", "Add feature X", "body"),
                {},
            ),
        ]
        assert resp.mr.provider_mr_id == "7"
        assert resp.mr.number == 7
        assert resp.mr.state == ForgeMrState.OPEN
        assert resp.mr.web_url.endswith("/merge_requests/7")

    async def test_mr_state_mapping_covers_all_values(self) -> None:
        """Each MergeRequestState value maps to the expected ForgeMrState."""
        mapping = {
            MergeRequestState.OPEN: ForgeMrState.OPEN,
            MergeRequestState.MERGED: ForgeMrState.MERGED,
            MergeRequestState.CLOSED: ForgeMrState.CLOSED,
            MergeRequestState.LOCKED: ForgeMrState.LOCKED,
        }
        for dc_state, proto_state in mapping.items():
            adapter = _FakeAdapter()
            adapter.get_mr_state_return = MergeRequest(
                provider_mr_id="1",
                number=1,
                title="t",
                description="",
                source_branch="s",
                target_branch="main",
                state=dc_state,
                web_url="",
                created_at=_now(),
                updated_at=_now(),
            )
            servicer, _ = _servicer(adapter)
            resp = await servicer.get_mr_state(
                GetMrStateRequest(
                    user_id="u-1",
                    provider="gitlab",
                    provider_repo_id="42",
                    provider_mr_id="1",
                ),
            )
            assert resp.mr.state == proto_state, (
                f"{dc_state} should map to {proto_state}, got {resp.mr.state}"
            )


# --------------------------------------------------------------------------- #
# ListMRNotes                                                                 #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
class TestListMRNotes:
    async def test_zero_since_maps_to_none(self) -> None:
        """An unset Timestamp (seconds=0, nanos=0) means 'all notes'."""
        adapter = _FakeAdapter()
        adapter.list_mr_notes_return = [
            MergeRequestNote(
                provider_note_id="n1",
                author_username="alice",
                body="hello",
                created_at=_now(),
                is_system=False,
            ),
        ]
        servicer, _ = _servicer(adapter)

        resp = await servicer.list_mr_notes(
            ListMrNotesRequest(
                user_id="u-1",
                provider="gitlab",
                provider_repo_id="42",
                provider_mr_id="7",
                # `since` left as default (zero Timestamp)
            ),
        )

        assert adapter.calls == [
            (
                "list_mr_notes",
                ("42", "7"),
                {"since": None},
            ),
        ]
        assert len(resp.notes) == 1

    async def test_non_zero_since_passed_through(self) -> None:
        adapter = _FakeAdapter()
        adapter.list_mr_notes_return = []
        servicer, _ = _servicer(adapter)

        await servicer.list_mr_notes(
            ListMrNotesRequest(
                user_id="u-1",
                provider="gitlab",
                provider_repo_id="42",
                provider_mr_id="7",
                since=Timestamp(seconds=int(_now().timestamp())),
            ),
        )

        call = adapter.calls[0]
        assert call[0] == "list_mr_notes"
        received_since = call[2]["since"]
        assert isinstance(received_since, datetime)
        assert received_since.tzinfo is UTC
        assert int(received_since.timestamp()) == int(_now().timestamp())


# --------------------------------------------------------------------------- #
# GetPushCredential                                                           #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
class TestGetPushCredential:
    async def test_translates_credential(self) -> None:
        adapter = _FakeAdapter()
        adapter.push_credential_return = PushCredential(
            username="oauth2",
            token="glpat-xxxx",
            expires_at=_now(),
        )
        servicer, _ = _servicer(adapter)

        resp = await servicer.get_push_credential(
            GetPushCredentialRequest(
                user_id="u-1", provider="gitlab", provider_repo_id="42",
            ),
        )

        assert adapter.calls == [("get_push_credential", ("42",), {})]
        assert resp.credential.username == "oauth2"
        assert resp.credential.token == "glpat-xxxx"
        assert resp.credential.expires_at.seconds == int(_now().timestamp())


# --------------------------------------------------------------------------- #
# Error translation                                                           #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
class TestErrorTranslation:
    async def test_value_error_becomes_invalid_argument(self) -> None:
        adapter = _FakeAdapter()
        adapter.exception = ValueError("bad input")
        servicer, _ = _servicer(adapter)

        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.list_repos(
                ListReposRequest(user_id="u-1", provider="gitlab"),
            )
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_key_error_becomes_invalid_argument(self) -> None:
        """KeyError from adapter parsers (unknown MR state) → INVALID_ARGUMENT."""
        adapter = _FakeAdapter()
        adapter.exception = KeyError("weird_state")
        servicer, _ = _servicer(adapter)

        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.get_branches(
                GetBranchesRequest(
                    user_id="u-1", provider="gitlab", provider_repo_id="42",
                ),
            )
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_httpx_status_error_5xx_becomes_unavailable(self) -> None:
        request = httpx.Request("GET", "https://gitlab.example/x")
        response = httpx.Response(503, request=request, text="upstream down")
        adapter = _FakeAdapter()
        adapter.exception = httpx.HTTPStatusError(
            "503 Service Unavailable", request=request, response=response,
        )
        servicer, _ = _servicer(adapter)

        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.list_repos(
                ListReposRequest(user_id="u-1", provider="gitlab"),
            )
        assert exc.value.status == grpclib.const.Status.UNAVAILABLE

    async def test_httpx_status_error_4xx_becomes_failed_precondition(self) -> None:
        request = httpx.Request("GET", "https://gitlab.example/x")
        response = httpx.Response(404, request=request, text="no such repo")
        adapter = _FakeAdapter()
        adapter.exception = httpx.HTTPStatusError(
            "404 Not Found", request=request, response=response,
        )
        servicer, _ = _servicer(adapter)

        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.get_branches(
                GetBranchesRequest(
                    user_id="u-1", provider="gitlab", provider_repo_id="42",
                ),
            )
        assert exc.value.status == grpclib.const.Status.FAILED_PRECONDITION

    async def test_httpx_transport_error_becomes_unavailable(self) -> None:
        adapter = _FakeAdapter()
        adapter.exception = httpx.ConnectError("DNS fail")
        servicer, _ = _servicer(adapter)

        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.list_repos(
                ListReposRequest(user_id="u-1", provider="gitlab"),
            )
        assert exc.value.status == grpclib.const.Status.UNAVAILABLE

    async def test_a_refusal_raised_inside_the_adapter_is_failed_precondition(self) -> None:
        """One convention for both layers (measured 2026-09-28).

        A refusal from the resolver was already FAILED_PRECONDITION. The same kind of
        refusal one layer down — the token provider inside the adapter, refusing a
        repository outside the installation — escaped as UNKNOWN with a traceback, and
        the orchestrator logged ``status=Status.UNKNOWN`` for a sentence it could show.
        """
        adapter = _FakeAdapter(provider="github")
        adapter.exception = RuntimeError(
            "the GitHub App installation 1 cannot reach keycloak/keycloak",
        )
        servicer, _ = _servicer(adapter)

        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.get_push_credential(
                GetPushCredentialRequest(
                    user_id="u-1", provider="github", provider_repo_id="keycloak/keycloak",
                ),
            )
        assert exc.value.status == grpclib.const.Status.FAILED_PRECONDITION
        assert "keycloak/keycloak" in str(exc.value.message)

    async def test_invalid_api_base_is_refused_during_resolution(self) -> None:
        servicer, resolver = _servicer(_FakeAdapter())
        resolver.exception = OutboundUrlRefusedError("Invalid forge API base")
        with pytest.raises(grpclib.GRPCError, match="forge_invalid_address") as exc:
            await servicer.list_repos(ListReposRequest(user_id="u-1", provider="gitlab"))
        assert exc.value.status == grpclib.Status.FAILED_PRECONDITION

    async def test_resolver_failure_propagates(self) -> None:
        """Resolver-level failures (no installation, revoked token) bubble up."""
        servicer, resolver = _servicer(_FakeAdapter())
        resolver.exception = RuntimeError("user not connected")

        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.list_repos(
                ListReposRequest(user_id="u-1", provider="gitlab"),
            )
        assert exc.value.status == grpclib.const.Status.FAILED_PRECONDITION


@pytest.mark.asyncio
class TestListMergedMRs:
    """Repository-scoped, because Council may not have created the MR at all
    (ADR-061 §6) — a human can open and merge one from the forge UI."""

    @staticmethod
    def _merged(sha: str = "abc123", squash: bool = False) -> MergeRequest:
        now = datetime(2026, 1, 2, tzinfo=UTC)
        return MergeRequest(
            provider_mr_id="7",
            number=7,
            title="t",
            description="d",
            source_branch="feat/x",
            target_branch="main",
            state=MergeRequestState.MERGED,
            web_url="https://forge/mr/7",
            created_at=now,
            updated_at=now,
            merge_commit_sha=sha,
            squash=squash,
        )

    async def test_the_merge_commit_survives_the_wire(self) -> None:
        """The one field the branch graph actually needs: after a squash the
        source's commits are gone and the knowledge anchor has to move onto this
        commit (ADR-061 §8). Dropping it in the mapper would leave the anchor
        dangling with nothing to report."""
        adapter = _FakeAdapter()
        adapter.list_merged_mrs_return = [self._merged("squash999", squash=True)]
        servicer, _ = _servicer(adapter)

        resp = await servicer.list_merged_m_rs(
            ListMergedMRsRequest(
                user_id="u-1", provider="gitlab", provider_repo_id="42",
            ),
        )

        assert [m.merge_commit_sha for m in resp.mrs] == ["squash999"]
        assert [m.squash for m in resp.mrs] == [True]
        assert [m.source_branch for m in resp.mrs] == ["feat/x"]

    async def test_an_unset_limit_becomes_the_server_default(self) -> None:
        """proto3 cannot tell "unset" from "0", and a literal 0 forwarded to the
        adapter would ask for nothing and quietly return an empty list."""
        adapter = _FakeAdapter()
        servicer, _ = _servicer(adapter)

        await servicer.list_merged_m_rs(
            ListMergedMRsRequest(
                user_id="u-1", provider="gitlab", provider_repo_id="42",
            ),
        )

        assert adapter.calls[0][1][2] > 0

    async def test_an_explicit_limit_is_passed_through(self) -> None:
        adapter = _FakeAdapter()
        servicer, _ = _servicer(adapter)

        await servicer.list_merged_m_rs(
            ListMergedMRsRequest(
                user_id="u-1",
                provider="gitlab",
                provider_repo_id="42",
                limit=5,
            ),
        )

        assert adapter.calls[0][1][2] == 5

    async def test_a_repository_with_no_merges_is_not_an_error(self) -> None:
        adapter = _FakeAdapter()
        servicer, _ = _servicer(adapter)

        resp = await servicer.list_merged_m_rs(
            ListMergedMRsRequest(
                user_id="u-1", provider="gitlab", provider_repo_id="42",
            ),
        )

        assert list(resp.mrs) == []
