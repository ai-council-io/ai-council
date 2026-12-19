"""GitHubAppInstallFlow tests (T1.5.e.iv.b.2, ADR-024).

GitHub App install flow is structurally different from GitLab OAuth2:

* No PKCE — the install URL is the App's own page (as ``GET /app`` names it)
  plus ``/installations/new``, with a ``state`` query param we echo to protect
  against CSRF.
* No authorization-code exchange — the /setup callback carries
  ``installation_id`` directly.
* Persistence lands on the ``forge_installation`` table (one row per
  (provider, installation_id)), not ``user_oauth_token``.
* Repos are fetched via a caller-supplied repos-fetcher — the flow
  handler doesn't own HTTP to GitHub.  The production wiring composes
  :class:`ForgeProviderFactory.github_installation_token_provider` +
  :meth:`GitHubAdapter.list_repos` into a single callable at
  construction time (T1.5.e.vi).  The tests inject fakes.
"""
from __future__ import annotations

from datetime import UTC, datetime
from urllib.parse import parse_qs, urlparse

import pytest
from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.state.v1 import (
    ConsumeOAuthStateRequest,
    ConsumeOAuthStateResponse,
    CreateOAuthStateRequest,
    CreateOAuthStateResponse,
    DeleteForgeInstallationRequest,
    DeleteForgeInstallationResponse,
    ForgeInstallation,
    OAuthState,
    UpsertForgeInstallationRequest,
    UpsertForgeInstallationResponse,
)
from ai_council_shared.forge_errors import ForgeFailure
from forge_service.connection_diagnostics import ForgeConnectionError
from forge_service.oauth import AppPage, GitHubAppInstallFlow

# --------------------------------------------------------------------------- #
# Fakes                                                                       #
# --------------------------------------------------------------------------- #


class _FakeStateClient:
    """In-memory stand-in for state-service RPCs the flow uses."""

    def __init__(self) -> None:
        self.create_calls: list[CreateOAuthStateRequest] = []
        self.consume_calls: list[ConsumeOAuthStateRequest] = []
        self.upsert_calls: list[UpsertForgeInstallationRequest] = []
        self.delete_calls: list[DeleteForgeInstallationRequest] = []
        self._state_rows: dict[str, OAuthState] = {}
        self._deleted: set[tuple[str, str]] = set()

    async def create_o_auth_state(
        self, create_o_auth_state_request: CreateOAuthStateRequest,
    ) -> CreateOAuthStateResponse:
        self.create_calls.append(create_o_auth_state_request)
        req = create_o_auth_state_request
        row = OAuthState(
            state=req.state,
            user_id=req.user_id,
            provider=req.provider,
            pkce_verifier=req.pkce_verifier,
            created_at=Timestamp(seconds=int(datetime.now(UTC).timestamp())),
        )
        self._state_rows[req.state] = row
        return CreateOAuthStateResponse(state_row=row)

    async def consume_o_auth_state(
        self, consume_o_auth_state_request: ConsumeOAuthStateRequest,
    ) -> ConsumeOAuthStateResponse:
        self.consume_calls.append(consume_o_auth_state_request)
        req = consume_o_auth_state_request
        row = self._state_rows.pop(req.state, None)
        if row is None:
            return ConsumeOAuthStateResponse(found=False)
        return ConsumeOAuthStateResponse(state_row=row, found=True)

    async def upsert_forge_installation(
        self,
        upsert_forge_installation_request: UpsertForgeInstallationRequest,
    ) -> UpsertForgeInstallationResponse:
        self.upsert_calls.append(upsert_forge_installation_request)
        req = upsert_forge_installation_request
        return UpsertForgeInstallationResponse(
            installation=ForgeInstallation(
                id="forge-install-row-1",
                user_id=req.user_id,
                provider=req.provider,
                installation_id=req.installation_id,
                repos_json=req.repos_json,
                created_at=Timestamp(seconds=int(datetime.now(UTC).timestamp())),
            ),
        )

    async def delete_forge_installation(
        self,
        delete_forge_installation_request: DeleteForgeInstallationRequest,
    ) -> DeleteForgeInstallationResponse:
        self.delete_calls.append(delete_forge_installation_request)
        req = delete_forge_installation_request
        key = (req.provider, req.installation_id)
        deleted = key not in self._deleted
        self._deleted.add(key)
        return DeleteForgeInstallationResponse(deleted=deleted)


class _ReposFetcher:
    """Configurable fake that records which installation_ids it saw."""

    def __init__(self, *, payload: str = '[{"full_name":"acme/alpha"}]') -> None:
        self.payload = payload
        self.calls: list[str] = []

    async def __call__(self, installation_id: str) -> str:
        self.calls.append(installation_id)
        return self.payload


def _app_page(url: str = "https://github.com/apps/ai-council-app") -> AppPage:
    """Stands in for `GET /app`: the page GitHub says the App lives on."""

    async def page() -> str:
        return url

    return page


def _build_flow(
    *,
    app_page: AppPage | None = None,
    fetcher: _ReposFetcher | None = None,
) -> tuple[GitHubAppInstallFlow, _FakeStateClient, _ReposFetcher]:
    state = _FakeStateClient()
    fetcher = fetcher or _ReposFetcher()
    flow = GitHubAppInstallFlow(
        app_page=app_page or _app_page(),
        state_client=state,
        repos_fetcher=fetcher,
    )
    return flow, state, fetcher


# --------------------------------------------------------------------------- #
# Tests                                                                       #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
class TestStartFlow:
    async def test_persists_state_with_empty_pkce_verifier(self) -> None:
        flow, state, _ = _build_flow()
        result = await flow.start_flow(user_id="u-1", next_url="/dashboard")

        assert len(state.create_calls) == 1
        persisted = state.create_calls[0]
        assert persisted.user_id == "u-1"
        assert persisted.provider == "github"
        assert persisted.state == result.state
        # GitHub App install flow doesn't use PKCE — verifier stays
        # empty so the servicer knows to route to GitHubAppInstallFlow
        # on callback.
        assert persisted.pkce_verifier == ""

    async def test_install_url_is_the_apps_own_page(self) -> None:
        flow, _, _ = _build_flow(app_page=_app_page("https://github.com/apps/acme-council"))
        result = await flow.start_flow(user_id="u-1", next_url="")

        parsed = urlparse(result.authorize_url)
        assert parsed.scheme + "://" + parsed.netloc == "https://github.com"
        assert parsed.path == "/apps/acme-council/installations/new"
        params = parse_qs(parsed.query)
        assert params["state"] == [result.state]

    async def test_install_url_follows_an_enterprise_page(self) -> None:
        """GitHub Enterprise Server serves Apps under `/github-apps/`, not `/apps/`.

        The origin used to be the literal `https://github.com`, so an Enterprise install link
        pointed at the public GitHub. The page GitHub names is right on either.
        """
        flow, _, _ = _build_flow(
            app_page=_app_page("https://ghe.example/github-apps/acme-council"),
        )
        result = await flow.start_flow(user_id="u-1", next_url="")

        parsed = urlparse(result.authorize_url)
        assert parsed.netloc == "ghe.example"
        assert parsed.path == "/github-apps/acme-council/installations/new"

    async def test_an_app_github_will_not_name_leaves_no_state_behind(self) -> None:
        """The App is read before the CSRF state is stored: a refusal strands nothing."""

        async def refused() -> str:
            raise RuntimeError("GitHub rejected the App credentials (HTTP 401).")

        flow, state, _ = _build_flow(app_page=refused)
        with pytest.raises(RuntimeError, match="rejected the App credentials"):
            await flow.start_flow(user_id="u-1", next_url="")
        assert state.create_calls == []

    async def test_state_is_high_entropy(self) -> None:
        flow, _, _ = _build_flow()
        result = await flow.start_flow(user_id="u-1", next_url="")
        # 32 bytes via token_urlsafe → 43 URL-safe chars; match the
        # GitLab handler's entropy budget.
        assert len(result.state) >= 32


@pytest.mark.asyncio
class TestCompleteFlow:
    async def test_happy_path_fetches_repos_and_upserts(self) -> None:
        fetcher = _ReposFetcher(payload='[{"full_name":"acme/alpha"}]')
        flow, state, _ = _build_flow(fetcher=fetcher)
        start = await flow.start_flow(user_id="u-1", next_url="/home")

        result = await flow.complete_flow(
            state=start.state,
            installation_id="12345",
        )

        assert result.user_id == "u-1"
        assert result.next_url == ""  # T1.5.f decides
        assert fetcher.calls == ["12345"]
        assert len(state.upsert_calls) == 1
        up = state.upsert_calls[0]
        assert up.user_id == "u-1"
        assert up.provider == "github"
        assert up.installation_id == "12345"
        assert up.repos_json == '[{"full_name":"acme/alpha"}]'

    async def test_unknown_state_raises(self) -> None:
        flow, _, _ = _build_flow()
        with pytest.raises(ForgeConnectionError) as error:
            await flow.complete_flow(state="never-started", installation_id="1")
        assert error.value.reason is ForgeFailure.STATE_INVALID

    async def test_replay_second_consume_raises(self) -> None:
        flow, _, _ = _build_flow()
        start = await flow.start_flow(user_id="u-1", next_url="")
        await flow.complete_flow(state=start.state, installation_id="1")
        with pytest.raises(ForgeConnectionError) as error:
            await flow.complete_flow(state=start.state, installation_id="1")
        assert error.value.reason is ForgeFailure.STATE_INVALID

    async def test_cross_provider_state_rejected(self) -> None:
        """A state row created for GitLab must not be consumable by GitHub."""
        flow, state, _ = _build_flow()
        # Hand-seed a gitlab-provider state row — simulates an attacker
        # replaying a GitLab nonce into the GitHub callback.
        gitlab_state = "fake-gitlab-state"
        state._state_rows[gitlab_state] = OAuthState(  # noqa: SLF001
            state=gitlab_state,
            user_id="u-1",
            provider="gitlab",
            pkce_verifier="v",
            created_at=Timestamp(seconds=0),
        )
        with pytest.raises(ForgeConnectionError) as error:
            await flow.complete_flow(
                state=gitlab_state,
                installation_id="1",
            )
        assert error.value.reason is ForgeFailure.STATE_INVALID

    async def test_missing_state_rejected(self) -> None:
        flow, _, _ = _build_flow()
        with pytest.raises(ValueError, match="state is required"):
            await flow.complete_flow(state="", installation_id="1")

    async def test_missing_installation_id_rejected(self) -> None:
        flow, _, _ = _build_flow()
        with pytest.raises(ValueError, match="installation_id is required"):
            await flow.complete_flow(state="s", installation_id="")

    async def test_repos_fetcher_failure_surfaces(self) -> None:
        """If repos-fetcher raises, state row is consumed but upsert skipped.

        The state row is single-use (T1.5.e.ii atomic consume), so a
        retry needs a new /setup click.  This is the correct UX — we
        don't want to swallow a fetch error and leave the user with a
        half-wired installation row with no repos.
        """
        class _BadFetcher:
            async def __call__(self, installation_id: str) -> str:
                msg = f"boom for {installation_id}"
                raise RuntimeError(msg)

        flow, state, _ = _build_flow(fetcher=_BadFetcher())  # type: ignore[arg-type]
        start = await flow.start_flow(user_id="u-1", next_url="")
        with pytest.raises(RuntimeError, match="boom"):
            await flow.complete_flow(
                state=start.state,
                installation_id="99",
            )
        assert state.upsert_calls == []


@pytest.mark.asyncio
class TestDisconnect:
    async def test_returns_true_when_row_existed(self) -> None:
        flow, state, _ = _build_flow()
        deleted = await flow.disconnect(installation_id="12345")

        assert deleted is True
        assert len(state.delete_calls) == 1
        assert state.delete_calls[0].provider == "github"
        assert state.delete_calls[0].installation_id == "12345"

    async def test_returns_false_on_second_call_idempotent(self) -> None:
        flow, _, _ = _build_flow()
        await flow.disconnect(installation_id="12345")
        deleted = await flow.disconnect(installation_id="12345")
        assert deleted is False

    async def test_missing_installation_id_rejected(self) -> None:
        flow, _, _ = _build_flow()
        with pytest.raises(ValueError, match="installation_id is required"):
            await flow.disconnect(installation_id="")
