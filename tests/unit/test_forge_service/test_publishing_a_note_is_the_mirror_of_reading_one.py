"""Posting a note to a merge request — the write side of a read side that exists.

Step 8 needs Council to put a review finding onto a merge request. The design
measured the gap with a control, and the control is what makes it a finding
rather than an impression::

    CONTROL  reading notes (list_mr_notes)              13 occurrences in services/
    SUBJECT  creating one (create/post/add note)         0

Re-measured 2026-09-02, same answer: the only `/notes` path in the tree is the
READING one in the GitLab adapter. Publication is therefore the mirror of a
mechanism already built and proven, which is also why it belongs INSIDE
forge-service as one more adapter method: building it anywhere else means a
second forge client beside the existing one, with its own authentication, its
own error handling and its own parsing.

## Two forms, and only one of them is built here

`review_service.domain.finding` already decided the shape, and the decision is
recorded as total::

    exactly one LOCATED place (with a line)   INLINE, anchored to that line
    everything else                           GENERAL, on the merge request

**Only the GENERAL form is built.** The inline form needs GitLab's three-commit
position (`base_sha`/`head_sha`/`start_sha`), and the meaning of `start_sha` on
an OPEN merge request has never been measured — every MR on the stand was merged
or closed, on 2026-08-31 and again on 2026-09-02. Shipping an inline poster on an
unmeasured premise would hang comments on lines nobody chose, and a wrong line
reads as a reviewer's mistake rather than as a bug.

That is a deliberate "not built", not a silent omission: the MUST
`a-capability-must-be-reachable-on-the-configuration-the-product-ships` names
three honest shapes — on by default, running on a substrate already on, or not
built — and says "built but unverifiable" is not a fourth. The general form is
the second shape. The inline form is the third, and one open merge request on the
stand is the whole cost of unblocking it.

## What this deliberately does NOT do: deduplicate

`POST` creates. Neither forge offers an idempotency key on a note, so posting the
same finding twice produces two comments, and nothing in the adapter can prevent
it. That is the correct layer: the identity saying "this finding on this unit was
already published" is the review unit's own, it lives in the overlay, and it is
the caller's to check BEFORE calling here.

Said out loud because the adapter is exactly where somebody would later add a
"check whether it already exists" read and turn one race into two.
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from forge_service.github import GitHubAdapter

_GH_COMMENT: dict[str, Any] = {
    "id": 4242,
    "body": "This function ignores the retry budget.",
    "user": {"login": "council-bot"},
    "created_at": "2026-09-02T10:00:00Z",
}


def _github(handler: object) -> GitHubAdapter:
    client = httpx.AsyncClient(
        base_url="https://api.github.com",
        transport=httpx.MockTransport(handler),  # type: ignore[arg-type]
    )
    return GitHubAdapter(client)


# --- the note reaches the forge, and the forge's answer reaches the caller -----


@pytest.mark.asyncio
async def test_github_posts_where_pull_request_conversation_lives() -> None:
    """GitHub's conversation comments live under `/issues`, not `/pulls`.

    Every pull request IS an issue there. `/pulls/:n/comments` is a different
    animal — inline review comments — so a poster reaching for the obvious path
    would either be rejected for a missing position or land where the existing
    reader does not look.
    """
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        return httpx.Response(201, json=_GH_COMMENT)

    note = await _github(handler).create_mr_note(
        "o/r", "8", "This function ignores the retry budget.",
    )

    assert seen == ["/repos/o/r/issues/8/comments"]
    assert note.provider_note_id == "4242"
    assert note.author_username == "council-bot"


# --- the wire ----------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_rpc_refuses_a_blank_body_before_resolving_an_adapter() -> None:
    """The refusal has to come BEFORE the credential path, not after.

    Resolving an adapter mints or refreshes a forge token. Doing that for a
    request we already know is invalid spends a credential operation on
    nothing — and, on a user whose token has expired, turns "your body was
    empty" into "reconnect your forge account", which is a different problem
    with a different owner.
    """
    from ai_council_proto.ai_council.forge.v1 import (  # noqa: PLC0415
        CreateMrNoteRequest,
    )
    from forge_service.servicer import ForgeServicer  # noqa: PLC0415
    from grpclib import GRPCError  # noqa: PLC0415

    resolved: list[str] = []

    class _Resolver:
        async def resolve(self, **_: object) -> object:  # pragma: no cover
            resolved.append("resolved")
            raise AssertionError("must not be reached")

    servicer = ForgeServicer(
        adapter_resolver=_Resolver(),  # type: ignore[arg-type]
        flow_provider=None,  # type: ignore[arg-type]
    )

    with pytest.raises(GRPCError) as exc:
        await servicer.create_mr_note(
            CreateMrNoteRequest(
                user_id="u", provider="github", provider_repo_id="o/r",
                provider_mr_id="8", body="   ",
            ),
        )

    assert "body" in str(exc.value)
    assert resolved == [], "an adapter was resolved for a request already known bad"


@pytest.mark.asyncio
async def test_the_published_note_survives_the_servicer() -> None:
    """Driven from the producer, because a schema in between is where fields die.

    This hop has eaten four fields in this repository already. The caller needs
    the forge's own id back — it is the only handle on a comment that was just
    created, and without it a republish cannot even be recognised by a human
    looking at the merge request.
    """
    from ai_council_proto.ai_council.forge.v1 import (  # noqa: PLC0415
        CreateMrNoteRequest,
    )
    from forge_service.servicer import ForgeServicer  # noqa: PLC0415

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(201, json=_GH_COMMENT)

    class _Resolver:
        async def resolve(self, **_: object) -> GitHubAdapter:
            return _github(handler)

    servicer = ForgeServicer(
        adapter_resolver=_Resolver(),  # type: ignore[arg-type]
        flow_provider=None,  # type: ignore[arg-type]
    )
    resp = await servicer.create_mr_note(
        CreateMrNoteRequest(
            user_id="u", provider="github", provider_repo_id="o/r",
            provider_mr_id="8", body="This function ignores the retry budget.",
        ),
    )

    produced = await _github(handler).create_mr_note("o/r", "8", "x")

    assert resp.note.provider_note_id == produced.provider_note_id == "4242"
    assert resp.note.author_username == produced.author_username == "council-bot"
    assert resp.note.body == produced.body
