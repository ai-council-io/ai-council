"""Line comments through `POST /projects/{id}/review-comments` (ADR-162).

A thin proxy with two duties here. It forwards WHICH findings go on lines and the
change whose stored review places them — never a place: a path or a line in the body
is refused, because the place is review-service's to read from the stored review. And
it carries every outcome back by name, since after the first comment is posted a
failure is an outcome to show, not an error to raise.
"""

from __future__ import annotations

from typing import Any

import pytest
from ai_council_proto.ai_council.review.v1 import (
    LineCommentOutcome,
    PostState,
    PublishFindingsResponse,
)

from .test_publishing_a_finding_needs_its_own_grant import _FP, _PROJECT, _URL, _app, _client, _review

_OTHER = "4e" * 32
_LINES: dict[str, Any] = {
    "provider": "gitlab", "provider_repo_id": "90", "provider_mr_id": "10",
    "line_comments": [
        {"fingerprint": _FP, "body": "**high** — shell command built from input"},
        {"fingerprint": _OTHER, "body": "**critical** — module at the root"},
    ],
    "repo_id": "repo-1", "branch": "review/block6",
}


def _answer() -> PublishFindingsResponse:
    return PublishFindingsResponse(line_comments=[
        LineCommentOutcome(
            fingerprint=_FP, state=PostState.POSTED, provider_note_id="33390",
            published_at_seconds=1_790_000_000,
        ),
        LineCommentOutcome(
            fingerprint=_OTHER, state=PostState.REFUSED,
            reason="the forge would not place the comment on that line: line_code",
        ),
    ])


@pytest.mark.asyncio
async def test_which_findings_and_which_change_are_forwarded_never_a_place() -> None:
    review = _review(_answer())
    async with _client(_app(review)) as client:
        resp = await client.post(_URL, json=_LINES)

    assert resp.status_code == 200
    sent = review.publish_findings.await_args.args[0]
    assert [(lc.fingerprint, lc.body) for lc in sent.line_comments] == [
        (_FP, "**high** — shell command built from input"),
        (_OTHER, "**critical** — module at the root"),
    ]
    assert (sent.project_id, sent.repo_id, sent.branch) == (_PROJECT, "repo-1", "review/block6")
    assert (sent.body, list(sent.fingerprints)) == ("", [])


@pytest.mark.asyncio
async def test_every_outcome_crosses_by_name_with_its_reason() -> None:
    async with _client(_app(_review(_answer()))) as client:
        resp = await client.post(_URL, json=_LINES)

    body = resp.json()
    assert body["line_comments"] == [
        {"fingerprint": _FP, "state": "posted", "provider_note_id": "33390",
         "published_at_seconds": 1_790_000_000, "reason": ""},
        {"fingerprint": _OTHER, "state": "refused", "provider_note_id": "",
         "published_at_seconds": None,
         "reason": "the forge would not place the comment on that line: line_code"},
    ]
    assert body["note_state"] == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", [
    # A place in the body: the place is the stored review's to give.
    {**_LINES, "line_comments": [{"fingerprint": _FP, "body": "x", "line": 8}]},
    # Line comments with no change to place them by.
    {**_LINES, "branch": ""},
    # A note's text with no finding named.
    {"provider": "gitlab", "provider_repo_id": "90", "provider_mr_id": "10", "body": "note"},
    # Nothing at all.
    {"provider": "gitlab", "provider_repo_id": "90", "provider_mr_id": "10"},
])
async def test_what_cannot_be_placed_never_leaves_the_gateway(payload: dict[str, Any]) -> None:
    review = _review(_answer())
    async with _client(_app(review)) as client:
        resp = await client.post(_URL, json=payload)

    assert resp.status_code == 422
    review.publish_findings.assert_not_awaited()
