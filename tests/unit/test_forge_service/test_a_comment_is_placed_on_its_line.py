"""A comment on a LINE of a merge request's diff (ADR-162) — the inline form.

`create_mr_note` posts the general form; a finding with one located place on a line
the change ADDED hangs on that line instead. What each forge needs to place it:

    GitLab   POST /merge_requests/:iid/discussions, a `position` carrying the MR's
             three commits — base_sha, start_sha, head_sha — plus the path and the
             new-side line. `start_sha` differs from `base_sha` on an open MR
             (measured on !9, knowledge/decision/1426f5d1…), so reaching for
             whichever is handy misplaces the comment where the base moved.
    GitHub   POST /pulls/:n/comments, the head commit as `commit_id`, the path, the
             line and `side: RIGHT`.

A position the forge rejects (GitLab 400, GitHub 422) is its own refusal, carrying
the forge's words: nothing was posted, and the caller can put the finding in a
general note instead. A 404 or 403 is not that — it keeps the ordinary mapping.

And the journal must see what was posted: GitHub keeps line comments at
`/pulls/:n/comments`, apart from the conversation at `/issues/:n/comments`, so the
note listing reads both — or a line comment would be published a second time.
"""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from ai_council_proto.ai_council.forge.v1 import CreateMrLineCommentRequest
from forge_service.adapter import LinePosition
from forge_service.errors import ForgePositionRefusedError
from forge_service.github import GitHubAdapter
from forge_service.servicer import ForgeServicer
from grpclib import GRPCError
from grpclib.const import Status

_POSITION = LinePosition(
    path="src/export_report.py", new_line=8,
    base_sha="b" * 40, start_sha="s" * 40, head_sha="h" * 40,
)

_GH_REVIEW_COMMENT: dict[str, Any] = {
    "id": 888, "body": "Shell command built from input.", "user": {"login": "council-bot"},
    "created_at": "2026-09-24T10:00:00Z", "path": "src/export_report.py", "line": 8,
}


def _github(handler: object) -> GitHubAdapter:
    return GitHubAdapter(httpx.AsyncClient(
        base_url="https://api.github.com",
        transport=httpx.MockTransport(handler),  # type: ignore[arg-type]
    ))


async def test_github_posts_a_review_comment_on_the_head_commit() -> None:
    seen: list[tuple[str, str, dict[str, Any]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path, json.loads(request.content)))
        return httpx.Response(201, json=_GH_REVIEW_COMMENT)

    note = await _github(handler).create_mr_line_comment(
        "octo/repo", "7", "Shell command built from input.", _POSITION,
    )

    (method, path, sent), = seen
    assert (method, path) == ("POST", "/repos/octo/repo/pulls/7/comments")
    assert sent == {
        "body": "Shell command built from input.", "commit_id": "h" * 40,
        "path": "src/export_report.py", "line": 8, "side": "RIGHT",
    }
    assert note.provider_note_id == "888"


async def test_github_rejecting_the_position_is_a_refusal_in_its_own_words() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(422, json={
            "message": "Validation Failed",
            "errors": [{"message": "line could not be resolved"}],
        })

    with pytest.raises(ForgePositionRefusedError, match="could not be resolved"):
        await _github(handler).create_mr_line_comment("octo/repo", "7", "x", _POSITION)


async def test_github_notes_include_the_line_comments_in_time_order() -> None:
    """The journal reads notes; a line comment it could not see would be posted twice."""
    conversation = {
        "id": 1, "body": "general", "user": {"login": "a"}, "created_at": "2026-09-24T09:00:00Z",
    }
    inline = {**_GH_REVIEW_COMMENT, "created_at": "2026-09-24T09:30:00Z"}
    later = {**conversation, "id": 2, "created_at": "2026-09-24T10:00:00Z"}
    asked: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.path)
        if request.url.path.endswith("/issues/7/comments"):
            return httpx.Response(200, json=[conversation, later])
        if request.url.path.endswith("/pulls/7/comments"):
            return httpx.Response(200, json=[inline])
        return httpx.Response(404)  # pragma: no cover

    notes = await _github(handler).list_mr_notes("octo/repo", "7")

    assert [n.provider_note_id for n in notes] == ["1", "888", "2"]
    assert "/repos/octo/repo/pulls/7/comments" in asked


# --- the RPC --------------------------------------------------------------------


def _servicer(adapter: object) -> ForgeServicer:
    class _Resolver:
        async def resolve(self, **_: object) -> object:
            return adapter

    return ForgeServicer(
        adapter_resolver=_Resolver(),  # type: ignore[arg-type]
        flow_provider=None,  # type: ignore[arg-type]
    )


def _request(**overrides: Any) -> CreateMrLineCommentRequest:
    fields: dict[str, Any] = {
        "user_id": "u", "provider": "github", "provider_repo_id": "octo/repo", "provider_mr_id": "7",
        "body": "Shell command built from input.", "path": "src/export_report.py",
        "new_line": 8, "base_sha": "b" * 40, "start_sha": "s" * 40, "head_sha": "h" * 40,
    }
    fields.update(overrides)
    return CreateMrLineCommentRequest(**fields)


async def test_the_rpc_places_the_comment_and_answers_with_the_forges_record() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(201, json=_GH_REVIEW_COMMENT)

    resp = await _servicer(_github(handler)).create_mr_line_comment(_request())

    assert (resp.note.provider_note_id, resp.note.author_username) == ("888", "council-bot")


async def test_a_refused_position_crosses_as_a_precondition_with_the_forges_words() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(422, json={
            "message": "Validation Failed",
            "errors": [{"message": "line could not be resolved"}],
        })

    with pytest.raises(GRPCError) as caught:
        await _servicer(_github(handler)).create_mr_line_comment(_request())

    assert caught.value.status is Status.FAILED_PRECONDITION
    assert "line could not be resolved" in str(caught.value.message)


@pytest.mark.parametrize("missing", ["body", "path", "head_sha"])
async def test_what_cannot_be_placed_is_refused_before_an_adapter_is_resolved(missing: str) -> None:
    class _Never:
        async def resolve(self, **_: object) -> object:  # pragma: no cover
            raise AssertionError("must not be reached")

    servicer = ForgeServicer(
        adapter_resolver=_Never(),  # type: ignore[arg-type]
        flow_provider=None,  # type: ignore[arg-type]
    )

    with pytest.raises(GRPCError) as caught:
        await servicer.create_mr_line_comment(_request(**{missing: ""}))

    assert caught.value.status is Status.INVALID_ARGUMENT
    assert missing in str(caught.value.message)


async def test_a_line_that_is_not_a_line_is_refused() -> None:
    class _Never:
        async def resolve(self, **_: object) -> object:  # pragma: no cover
            raise AssertionError("must not be reached")

    servicer = ForgeServicer(
        adapter_resolver=_Never(),  # type: ignore[arg-type]
        flow_provider=None,  # type: ignore[arg-type]
    )

    with pytest.raises(GRPCError) as caught:
        await servicer.create_mr_line_comment(_request(new_line=0))

    assert caught.value.status is Status.INVALID_ARGUMENT
