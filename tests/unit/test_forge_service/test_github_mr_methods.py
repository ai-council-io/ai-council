"""GitHubAdapter write-side: create_mr / get_mr_state / list_mr_notes (T1.4.c, ADR-024)."""
from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from forge_service.adapter import (
    MergeRequest,
    MergeRequestNote,
    MergeRequestState,
    PushToken,
)
from forge_service.github import GitHubAdapter, build_github_client
from forge_service.github.auth import InstallationToken


class _NoopInstallationTokenProvider:
    async def get_installation_token(self) -> InstallationToken:
        return InstallationToken("iat", datetime.now(UTC) + timedelta(hours=1))

    async def refresh_installation_token(self) -> InstallationToken:  # pragma: no cover
        return InstallationToken("iat-2", datetime.now(UTC) + timedelta(hours=1))

    async def mint_push_token(  # pragma: no cover
        self, repo: str | None = None,
    ) -> PushToken:
        raise NotImplementedError


def _pr_payload(
    number: int = 42,
    state: str = "open",
    merged: bool = False,
    title: str = "Fix thing",
    body: str | None = "body text",
    head_ref: str = "feature/x",
    base_ref: str = "main",
    created_at: str = "2026-01-02T03:04:05Z",
    updated_at: str = "2026-01-02T04:05:06Z",
) -> dict[str, object]:
    return {
        "id": 1_000_000 + number,
        "number": number,
        "state": state,
        "merged": merged,
        "title": title,
        "body": body,
        "head": {"ref": head_ref, "sha": "head-sha"},
        "base": {"ref": base_ref, "sha": "base-sha"},
        "html_url": f"https://github.com/acme/alpha/pull/{number}",
        "created_at": created_at,
        "updated_at": updated_at,
    }


def _comment_payload(
    id_: int = 1,
    body: str = "LGTM",
    login: str = "reviewer",
    created_at: str = "2026-01-02T00:00:00Z",
) -> dict[str, object]:
    return {
        "id": id_,
        "body": body,
        "user": {"id": 7, "login": login, "type": "User"},
        "created_at": created_at,
        "updated_at": created_at,
    }


def _client(handler):
    transport = httpx.MockTransport(handler)
    return build_github_client(
        "https://api.github.com",
        _NoopInstallationTokenProvider(),
        transport=transport,
    )


@pytest.mark.asyncio
async def test_create_mr_posts_head_base_title_body() -> None:
    observed: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        observed.append(request)
        assert request.method == "POST"
        assert request.url.path == "/repos/acme/alpha/pulls"
        body = json.loads(request.content.decode())
        # Protocol vocabulary ``source_branch``/``target_branch`` is translated
        # to GitHub's ``head``/``base`` at the adapter boundary.
        assert body == {
            "title": "Fix thing",
            "body": "Deets",
            "head": "feature/x",
            "base": "main",
        }
        return httpx.Response(201, json=_pr_payload())

    async with _client(handler) as c:
        mr = await GitHubAdapter(c).create_mr(
            "acme/alpha", "feature/x", "main", "Fix thing", "Deets",
        )

    assert isinstance(mr, MergeRequest)
    assert mr.provider_mr_id == "42"
    assert mr.number == 42
    assert mr.state == MergeRequestState.OPEN
    assert mr.source_branch == "feature/x"
    assert mr.target_branch == "main"
    assert mr.web_url.endswith("/pull/42")


@pytest.mark.asyncio
async def test_create_mr_raises_on_http_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(422, json={"message": "PR already exists"})

    async with _client(handler) as c:
        with pytest.raises(httpx.HTTPStatusError):
            await GitHubAdapter(c).create_mr("acme/alpha", "s", "m", "t", "d")


@pytest.mark.asyncio
async def test_get_mr_state_maps_three_github_shapes() -> None:
    """GitHub state+merged matrix → OPEN / MERGED / CLOSED."""
    matrix = [
        ("open", False, MergeRequestState.OPEN),
        ("closed", True, MergeRequestState.MERGED),
        ("closed", False, MergeRequestState.CLOSED),
    ]
    for state, merged, expected in matrix:
        def handler(
            request: httpx.Request, state=state, merged=merged,
        ) -> httpx.Response:
            return httpx.Response(200, json=_pr_payload(state=state, merged=merged))

        async with _client(handler) as c:
            mr = await GitHubAdapter(c).get_mr_state("acme/alpha", "42")
        assert mr.state == expected, f"{state}+merged={merged} must map to {expected}"


@pytest.mark.asyncio
async def test_get_mr_state_hits_correct_endpoint() -> None:
    observed: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        observed.append(request.url.path)
        return httpx.Response(200, json=_pr_payload())

    async with _client(handler) as c:
        await GitHubAdapter(c).get_mr_state("acme/alpha", "42")

    assert observed[0] == "/repos/acme/alpha/pulls/42"


def test_map_pr_state_raises_on_unknown_state() -> None:
    with pytest.raises(KeyError):
        GitHubAdapter._map_pr_state("flagellated", False)


def test_parse_pr_defaults_null_body_to_empty_string() -> None:
    mr = GitHubAdapter._parse_pr(_pr_payload(body=None))
    assert mr.description == ""


def _is_line_comments(request: httpx.Request) -> bool:
    """The pull request's LINE comments, which the listing also reads (ADR-162).

    The tests below are about the conversation collection; answering this one
    empty keeps them about that — a PR with no line comments.
    """
    return request.url.path.endswith("/pulls/42/comments")


@pytest.mark.asyncio
async def test_list_mr_notes_returns_chronological_order_and_system_false() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if _is_line_comments(request):
            return httpx.Response(200, json=[])
        assert request.url.params["sort"] == "created"
        assert request.url.params["direction"] == "asc"
        assert "since" not in request.url.params
        return httpx.Response(200, json=[
            _comment_payload(1, "first", created_at="2026-01-01T00:00:00Z"),
            _comment_payload(2, "second", created_at="2026-01-02T00:00:00Z"),
            _comment_payload(3, "third", created_at="2026-01-03T00:00:00Z"),
        ])

    async with _client(handler) as c:
        notes = await GitHubAdapter(c).list_mr_notes("acme/alpha", "42")

    assert [n.body for n in notes] == ["first", "second", "third"]
    # GitHub PR comments endpoint only returns human conversation — structural
    # events live at /events and are not surfaced here.
    assert all(n.is_system is False for n in notes)


@pytest.mark.asyncio
async def test_list_mr_notes_passes_since_as_iso_z_to_server() -> None:
    """`since` must serialise as ISO 8601 with trailing ``Z`` (GitHub's format)."""
    observed: list[httpx.Request] = []
    since = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)

    def handler(request: httpx.Request) -> httpx.Response:
        observed.append(request)
        return httpx.Response(200, json=[])

    async with _client(handler) as c:
        await GitHubAdapter(c).list_mr_notes("acme/alpha", "42", since=since)

    assert observed[0].url.params["since"] == "2026-01-02T03:04:05Z"


@pytest.mark.asyncio
async def test_list_mr_notes_drops_notes_at_or_before_since_client_side() -> None:
    """GitHub ``since`` filter keys on ``updated_at``, not ``created_at``.

    A comment created before ``since`` but edited recently leaks through
    the server filter — the adapter must still exclude it (Protocol is
    strictly-after on ``created_at``).  Similarly a comment whose
    ``created_at`` equals ``since`` exactly must be excluded.
    """
    since = datetime(2026, 1, 5, 0, 0, 0, tzinfo=UTC)

    def handler(request: httpx.Request) -> httpx.Response:
        if _is_line_comments(request):
            return httpx.Response(200, json=[])
        # Simulates GitHub returning a leaked comment (old created_at, new
        # updated_at) plus an exact-cutoff comment plus two genuinely new ones.
        return httpx.Response(200, json=[
            _comment_payload(10, "leaked-edit", created_at="2026-01-04T00:00:00Z"),
            _comment_payload(20, "cutoff", created_at="2026-01-05T00:00:00Z"),
            _comment_payload(30, "new-a", created_at="2026-01-05T00:00:01Z"),
            _comment_payload(40, "new-b", created_at="2026-01-06T00:00:00Z"),
        ])

    async with _client(handler) as c:
        notes = await GitHubAdapter(c).list_mr_notes("acme/alpha", "42", since=since)

    assert [n.body for n in notes] == ["new-a", "new-b"]


@pytest.mark.asyncio
async def test_list_mr_notes_hits_correct_endpoint_using_issues_path() -> None:
    """PR comments live under /issues/{n}/comments — GitHub data model quirk."""
    observed: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        observed.append(request.url.path)
        return httpx.Response(200, json=[])

    async with _client(handler) as c:
        await GitHubAdapter(c).list_mr_notes("acme/alpha", "42")

    assert observed[0] == "/repos/acme/alpha/issues/42/comments"


@pytest.mark.asyncio
async def test_list_mr_notes_follows_pagination() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        if _is_line_comments(request):
            return httpx.Response(200, json=[])
        calls += 1
        if calls == 1:
            return httpx.Response(
                200,
                json=[_comment_payload(1, "a", created_at="2026-01-01T00:00:00Z")],
                headers={
                    "Link": (
                        '<https://api.github.com/repos/acme/alpha/issues/42/'
                        'comments?page=2>; rel="next"'
                    ),
                },
            )
        return httpx.Response(
            200,
            json=[_comment_payload(2, "b", created_at="2026-01-02T00:00:00Z")],
        )

    async with _client(handler) as c:
        notes = await GitHubAdapter(c).list_mr_notes("acme/alpha", "42")

    assert [n.body for n in notes] == ["a", "b"]
    assert calls == 2


def test_parse_comment_handles_missing_user_gracefully() -> None:
    """Some GitHub comments can have ``user: null`` (ghost/deleted users)."""
    note = GitHubAdapter._parse_comment({
        "id": 99,
        "body": "msg",
        "user": None,
        "created_at": "2026-01-01T00:00:00Z",
    })
    assert isinstance(note, MergeRequestNote)
    assert note.author_username == ""
    assert note.is_system is False
