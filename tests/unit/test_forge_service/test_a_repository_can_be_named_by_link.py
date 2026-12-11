"""A repository reaches Council by a pasted link, not only through a listing (ADR-172).

The GitHub listing is one App installation's repositories, and nobody here can install
our App on the keycloak organisation — so keycloak/keycloak could never be picked, only
cloned by hand as a "local" project. These tests hold the road that replaces that:
parse the link, check its host, read the repository with an intent that allows a public
repository outside every installation, and tell the caller honestly whether it may write.
"""
from __future__ import annotations

import dataclasses
from dataclasses import replace
from typing import Any

import grpclib
import httpx
import pytest
from ai_council_proto.ai_council.forge.v1 import (
    CreateMrLineCommentRequest,
    CreateMrNoteRequest,
    CreateMrRequest,
    GetBranchesRequest,
    GetBranchProtectionRequest,
    GetMrStateRequest,
    GetPushCredentialRequest,
    ListMergedMRsRequest,
    ListMrNotesRequest,
    ListOpenMRsRequest,
    ListReposRequest,
    PollSinceRequest,
    ResolveRepoRequest,
)
from ai_council_shared.repo_link import LinkGrammar, RepoLink, parse_repo_link
from forge_service.adapter import Repo
from forge_service.github.adapter import GitHubAdapter
from forge_service.provider_table import OPEN_TABLE, ForgeTable, table_with
from forge_service.servicer import ForgeServicer

from tests.unit.test_forge_service.token_connector_doubles import NoTokenConnector
from tests.unit.test_forge_service.user_scoped_stand_in import stand_in_forge

# --------------------------------------------------------------------------- #
# The link                                                                    #
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("provider", "pasted", "expected"),
    [
        ("github", "https://github.com/keycloak/keycloak", RepoLink("github.com", "keycloak/keycloak")),
        ("github", "https://github.com/keycloak/keycloak.git", RepoLink("github.com", "keycloak/keycloak")),
        ("github", "https://github.com/keycloak/keycloak/", RepoLink("github.com", "keycloak/keycloak")),
        ("github", "https://github.com/keycloak/keycloak/issues/53211", RepoLink("github.com", "keycloak/keycloak")),
        ("github", "https://github.com/keycloak/keycloak/tree/main/docs", RepoLink("github.com", "keycloak/keycloak")),
        ("github", "https://GitHub.com/Keycloak/keycloak?tab=readme", RepoLink("github.com", "Keycloak/keycloak")),
        ("github", "git@github.com:keycloak/keycloak.git", RepoLink("github.com", "keycloak/keycloak")),
        ("github", "github.com/keycloak/keycloak", RepoLink("github.com", "keycloak/keycloak")),
        ("github", "keycloak/keycloak", RepoLink("", "keycloak/keycloak")),
        ("github", "  keycloak/keycloak  ", RepoLink("", "keycloak/keycloak")),
    ],
)
def test_a_pasted_link_names_its_repository(provider: str, pasted: str, expected: RepoLink) -> None:
    assert parse_repo_link(OPEN_TABLE.link_grammar(provider), pasted) == expected


@pytest.mark.parametrize(
    ("provider", "pasted", "says"),
    [
        ("github", "", "Paste"),
        ("github", "https://github.com/keycloak", "no repository"),
        ("github", "https://github.com/", "no repository"),
        ("github", "keycloak", "no repository"),
        ("github", "https://github.com/../etc", "not a repository"),
        ("github", "ftp://github.com/keycloak/keycloak", "http"),
        ("github", "https://github.com/keycloak/key cloak", "not a repository"),
    ],
)
def test_what_is_not_a_repository_link_is_refused_with_a_reason(
    provider: str, pasted: str, says: str,
) -> None:
    with pytest.raises(ValueError, match=says):
        parse_repo_link(OPEN_TABLE.link_grammar(provider), pasted)


# --------------------------------------------------------------------------- #
# The adapters read ONE repository                                            #
# --------------------------------------------------------------------------- #


def _github_repo_payload(**over: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "full_name": "keycloak/keycloak",
        "clone_url": "https://github.com/keycloak/keycloak.git",
        "default_branch": "main",
        "private": False,
        "description": "Open Source Identity and Access Management",
    }
    payload.update(over)
    return payload


@pytest.mark.asyncio
async def test_github_reads_a_repository_by_its_path() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.raw_path.decode())
        return httpx.Response(
            200, json=_github_repo_payload(permissions={"pull": True, "push": False}),
        )

    client = httpx.AsyncClient(
        base_url="https://api.github.com", transport=httpx.MockTransport(handler),
    )
    repo = await GitHubAdapter(client).get_repo("keycloak/keycloak")

    assert seen == ["/repos/keycloak/keycloak"]
    assert repo.provider_repo_id == "keycloak/keycloak"
    assert repo.canonical_url == "https://github.com/keycloak/keycloak.git"
    # GitHub said it: this installation may read and not push.
    assert repo.writable is False


@pytest.mark.asyncio
async def test_github_without_permissions_says_nothing_about_writing() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_github_repo_payload())

    client = httpx.AsyncClient(
        base_url="https://api.github.com", transport=httpx.MockTransport(handler),
    )
    repo = await GitHubAdapter(client).get_repo("keycloak/keycloak")
    assert repo.writable is None


# --------------------------------------------------------------------------- #
# The RPC                                                                     #
# --------------------------------------------------------------------------- #


class _RepoAdapter:
    provider = "github"

    def __init__(self, *, repo: Repo | None = None, status: int = 200) -> None:
        self.repo = repo
        self.status = status
        self.asked: list[str] = []

    async def get_repo(self, repo_path: str) -> Repo:
        self.asked.append(repo_path)
        if self.status != 200:
            request = httpx.Request("GET", f"https://api.github.com/repos/{repo_path}")
            raise httpx.HTTPStatusError(
                "refused", request=request, response=httpx.Response(self.status, request=request),
            )
        assert self.repo is not None
        return self.repo


class _RecordingResolver:
    def __init__(self, adapter: object) -> None:
        self.adapter = adapter
        self.calls: list[dict[str, Any]] = []

    async def resolve(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        return self.adapter


class _NoFlows:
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

    async def test_connection(self, user_id: str, provider: str) -> Any:  # noqa: ARG002
        raise AssertionError("not expected")


def _servicer(adapter: object, forges: ForgeTable = OPEN_TABLE) -> tuple[ForgeServicer, _RecordingResolver]:
    resolver = _RecordingResolver(adapter)
    return ForgeServicer(adapter_resolver=resolver, flow_provider=_NoFlows(), forges=forges), resolver


_KEYCLOAK = Repo(
    provider_repo_id="keycloak/keycloak",
    full_name="keycloak/keycloak",
    canonical_url="https://github.com/keycloak/keycloak.git",
    default_branch="main",
    private=False,
    description="IAM",
    writable=False,
)


@pytest.mark.asyncio
async def test_a_link_resolves_to_a_repository_read_through_any_installation() -> None:
    adapter = _RepoAdapter(repo=_KEYCLOAK)
    servicer, resolver = _servicer(adapter)

    resp = await servicer.resolve_repo(ResolveRepoRequest(
        user_id="u-1", provider="github",
        repo_url="https://github.com/keycloak/keycloak/issues",
    ))

    assert resp.repo.provider_repo_id == "keycloak/keycloak"
    assert resp.repo.canonical_url == "https://github.com/keycloak/keycloak.git"
    assert resp.repo.writable is False
    assert adapter.asked == ["keycloak/keycloak"]
    (call,) = resolver.calls
    # A READ, so an installation that does not hold the repository may serve it;
    # and the link's host travels so the resolver can refuse another GitHub.
    assert call["access"] == "read"
    assert call["expected_host"] == "github.com"
    assert call["provider_repo_id"] == "keycloak/keycloak"


@pytest.mark.asyncio
async def test_writable_unknown_stays_unset_on_the_wire() -> None:
    """Unknown crosses as unset, never as `False` — "read-only" is a claim the forge did not make."""
    servicer, _resolver = _servicer(_RepoAdapter(repo=replace(_KEYCLOAK, writable=None)))
    resp = await servicer.resolve_repo(ResolveRepoRequest(
        user_id="u-1", provider="github", repo_url="keycloak/keycloak",
    ))
    assert resp.repo.writable is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("provider", "path", "says"),
    [
        ("github", "keycloak/does-not-exist", "added to your GitHub App installation"),
    ],
)
async def test_a_repository_the_forge_does_not_show_is_not_found_with_a_reason(
    provider: str, path: str, says: str,
) -> None:
    """The sentence names the forge as a person knows it, and the rule that hides a repository.

    Measured 2026-09-28 in the New Project dialog: it read "gitlab has no repository … — you
    must be a member of a private project", the provider's key where its name belongs and a
    remedy that reads as an instruction to join some private project.
    """
    servicer, _resolver = _servicer(_RepoAdapter(status=404))
    with pytest.raises(grpclib.GRPCError) as exc:
        await servicer.resolve_repo(ResolveRepoRequest(
            user_id="u-1", provider=provider, repo_url=path,
        ))
    assert exc.value.status == grpclib.Status.NOT_FOUND
    message = str(exc.value.message)
    assert path in message
    assert message.startswith({"github": "GitHub "}[provider])
    assert says in message


@pytest.mark.asyncio
async def test_a_forge_an_extension_brings_names_what_hides_its_repositories() -> None:
    """The reason is the forge's own, so a forge the build adds brings its sentence with it.

    A table of reasons keyed by name in the servicer would know only the forges written into
    it: a forge from the paid build would answer NOT_FOUND with no reason at all.
    """
    reason = "A private repository here is visible only to the stand-in's own accounts."
    stand_in = dataclasses.replace(stand_in_forge(provider="bitbucket"), private_visibility=reason)
    servicer, _resolver = _servicer(_RepoAdapter(status=404), table_with((stand_in,), base=OPEN_TABLE))

    with pytest.raises(grpclib.GRPCError) as exc:
        await servicer.resolve_repo(ResolveRepoRequest(
            user_id="u-1", provider="bitbucket", repo_url="PRJ/alpha",
        ))

    assert exc.value.status == grpclib.Status.NOT_FOUND
    assert str(exc.value.message).startswith("Bitbucket shows no repository 'PRJ/alpha'")
    assert str(exc.value.message).endswith(reason)


@pytest.mark.asyncio
async def test_a_forge_an_extension_brings_reads_its_links_by_its_own_grammar() -> None:
    """Where a repository ends in a link is the forge's own grammar, so a forge the build adds
    brings it along. A grammar chosen by the provider's NAME in shared code would know only
    the forges written into it, and the paid build's forge would be read by another forge's
    rules — or the shared code would have to carry the paid forge's grammar.
    """
    last_two = LinkGrammar(repository_segments=lambda _pasted, segments: segments[-2:])
    stand_in = dataclasses.replace(stand_in_forge(provider="bitbucket"), links=last_two)
    adapter = _RepoAdapter(repo=_KEYCLOAK)
    servicer, resolver = _servicer(adapter, table_with((stand_in,), base=OPEN_TABLE))

    await servicer.resolve_repo(ResolveRepoRequest(
        user_id="u-1", provider="bitbucket", repo_url="https://forge.example.test/team/sub/owner/repo",
    ))

    assert adapter.asked == ["owner/repo"]
    (call,) = resolver.calls
    assert call["expected_host"] == "forge.example.test"


@pytest.mark.asyncio
async def test_a_bad_link_is_refused_before_any_credential_is_touched() -> None:
    servicer, resolver = _servicer(_RepoAdapter(repo=_KEYCLOAK))
    with pytest.raises(grpclib.GRPCError) as exc:
        await servicer.resolve_repo(ResolveRepoRequest(
            user_id="u-1", provider="github", repo_url="https://github.com/keycloak",
        ))
    assert exc.value.status == grpclib.Status.INVALID_ARGUMENT
    assert resolver.calls == []


# --------------------------------------------------------------------------- #
# Every RPC states what it does                                               #
# --------------------------------------------------------------------------- #


class _AnyAdapter:
    """Answers every adapter method with nothing interesting — the intent is the subject."""

    provider = "github"

    def __getattr__(self, name: str) -> Any:
        async def call(*_args: Any, **_kwargs: Any) -> Any:
            raise httpx.ConnectError("not reached")
        return call


#: The four RPCs that change something on the forge. Every other adapter RPC reads.
_WRITES = {"create_mr", "create_mr_note", "create_mr_line_comment", "get_push_credential"}

_REQUESTS: dict[str, Any] = {
    "list_repos": ListReposRequest(user_id="u", provider="github", installation_id="200"),
    "get_branches": GetBranchesRequest(user_id="u", provider="github", provider_repo_id="o/r"),
    "poll_since": PollSinceRequest(user_id="u", provider="github", provider_repo_id="o/r", branch="main"),
    "create_mr": CreateMrRequest(
        user_id="u", provider="github", provider_repo_id="o/r",
        source_branch="a", target_branch="b", title="t",
    ),
    "get_mr_state": GetMrStateRequest(user_id="u", provider="github", provider_repo_id="o/r", provider_mr_id="1"),
    "list_merged_m_rs": ListMergedMRsRequest(user_id="u", provider="github", provider_repo_id="o/r"),
    "list_open_m_rs": ListOpenMRsRequest(user_id="u", provider="github", provider_repo_id="o/r"),
    "create_mr_note": CreateMrNoteRequest(
        user_id="u", provider="github", provider_repo_id="o/r", provider_mr_id="1", body="b",
    ),
    "create_mr_line_comment": CreateMrLineCommentRequest(
        user_id="u", provider="github", provider_repo_id="o/r", provider_mr_id="1",
        body="b", path="p", new_line=1, head_sha="h",
    ),
    "list_mr_notes": ListMrNotesRequest(user_id="u", provider="github", provider_repo_id="o/r", provider_mr_id="1"),
    "get_push_credential": GetPushCredentialRequest(user_id="u", provider="github", provider_repo_id="o/r"),
    "get_branch_protection": GetBranchProtectionRequest(
        user_id="u", provider="github", provider_repo_id="o/r", branch="main",
    ),
    "resolve_repo": ResolveRepoRequest(user_id="u", provider="github", repo_url="o/r"),
}


def _adapter_rpcs() -> list[str]:
    """Every servicer RPC that resolves an adapter — read off the servicer's source, not listed.

    A new adapter RPC therefore joins this test without anyone remembering it, and
    fails here until it has a request above and an intent in the servicer.
    """
    import inspect

    import forge_service.servicer as module

    names: list[str] = []
    for name, member in inspect.getmembers(module.ForgeServicer, inspect.iscoroutinefunction):
        if name.startswith("_"):
            continue
        if "_resolve_checked(" in inspect.getsource(member):
            names.append(name)
    return sorted(names)


def test_the_population_is_read_off_the_servicer() -> None:
    """Positive control: the derivation finds the RPCs it must, and nothing is left unmapped."""
    found = _adapter_rpcs()
    assert {"list_repos", "get_push_credential", "resolve_repo"} <= set(found)
    assert set(found) == set(_REQUESTS), (
        f"adapter RPCs without a request in this test: {sorted(set(found) - set(_REQUESTS))}"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("rpc", sorted(_REQUESTS))
async def test_each_rpc_states_whether_it_reads_or_writes(rpc: str) -> None:
    servicer, resolver = _servicer(_AnyAdapter())
    with pytest.raises(grpclib.GRPCError):
        await getattr(servicer, rpc)(_REQUESTS[rpc])
    (call,) = resolver.calls
    assert call["access"] == ("write" if rpc in _WRITES else "read")


@pytest.mark.asyncio
async def test_the_listing_names_the_installation_it_lists() -> None:
    servicer, resolver = _servicer(_AnyAdapter())
    with pytest.raises(grpclib.GRPCError):
        await servicer.list_repos(_REQUESTS["list_repos"])
    (call,) = resolver.calls
    assert call["installation_id"] == "200"
