"""The review marks of the entries a screen names reach the wire whole, and the read is bounded (KR-47).

`GraphServiceImpl.list_entry_claims` hands `claim_delivery.entry_claims` the reader and the line and
returns its answer as JSON — the same `claim` dictionaries the listing carries, so a key the producer
adds reaches the screen without a second mapper to forget it.

WHAT TURNS THIS RED: a claim reshaped or narrowed on the way out, or `visible` dropped; a request over
`ENTRY_MARKS_ASKED_MAX` answered instead of refused (or one at the limit refused); the reader's branch
reaching the read while `branch_scoped_reads` is off, or not reaching it while it is on; a request
without a project answered.
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from ai_council_proto.ai_council.graph.v1 import ListEntryClaimsRequest
from graph_service.audit import NullAuditEmitter
from graph_service.domain import claim_delivery, visibility
from graph_service.domain.claim_delivery import ENTRY_MARKS_ASKED_MAX, ClaimsAsked, EntryClaims
from graph_service.servicer import GraphServiceImpl
from grpclib import GRPCError
from grpclib.const import Status

#: Claims as the producer hands them to the Knowledge page, saved from the stand's gateway (KR-42).
FIXTURES = Path(__file__).parents[3] / "ui/src/features/knowledge/lib/__fixtures__/review-claims.json"


def _saved(name: str) -> dict[str, Any]:
    return json.loads(FIXTURES.read_text(encoding="utf-8"))[name]["claim"]


class _Seen:
    def __init__(self, answer: EntryClaims | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self.answer = answer

    async def __call__(self, _repo: object, asked: ClaimsAsked) -> EntryClaims:
        self.calls.append(dataclasses.asdict(asked))
        return self.answer or EntryClaims(visible=len(asked.entry_fqns))


def _servicer() -> GraphServiceImpl:
    return GraphServiceImpl(repository=object(), audit=NullAuditEmitter())  # type: ignore[arg-type]


async def test_the_claims_and_the_seen_count_reach_the_wire_unchanged() -> None:
    claims = {"p::knowledge/note/a": _saved("outdated"), "p::knowledge/note/b": _saved("disputed")}
    seen = _Seen(EntryClaims(visible=5, claims=claims))
    with patch.object(claim_delivery, "entry_claims", seen):
        answer = await _servicer().list_entry_claims(ListEntryClaimsRequest(
            project_id="p", branch="main", entry_fqns=list(claims),
        ))

    assert json.loads(answer.json_payload) == {"claims": claims, "visible": 5}


async def test_more_entries_than_the_limit_are_refused_and_the_limit_is_answered() -> None:
    seen = _Seen()
    with patch.object(claim_delivery, "entry_claims", seen):
        at_limit = await _servicer().list_entry_claims(ListEntryClaimsRequest(
            project_id="p", branch="main", entry_fqns=[f"e{i}" for i in range(ENTRY_MARKS_ASKED_MAX)],
        ))
        with pytest.raises(GRPCError) as refused:
            await _servicer().list_entry_claims(ListEntryClaimsRequest(
                project_id="p", branch="main", entry_fqns=[f"e{i}" for i in range(ENTRY_MARKS_ASKED_MAX + 1)],
            ))

    assert json.loads(at_limit.json_payload)["visible"] == ENTRY_MARKS_ASKED_MAX
    assert refused.value.status == Status.INVALID_ARGUMENT
    assert str(ENTRY_MARKS_ASKED_MAX) in str(refused.value.message)
    assert len(seen.calls) == 1, "a refused request must not reach the read"


@pytest.mark.parametrize("scoped", [True, False])
async def test_the_reader_s_line_reaches_the_read_with_the_lever(scoped: bool) -> None:
    """The line travels whole and the lever beside it: what the lever decides is `delivered_claims`' to apply, in
    one place for every road (BR-4.4d-4)."""
    seen = _Seen()
    with patch.object(claim_delivery, "entry_claims", seen), \
         patch("graph_service.claim_review_rpcs.settings.branch_scoped_reads", scoped):
        await _servicer().list_entry_claims(ListEntryClaimsRequest(
            project_id="p", repo_id="r", branch="feat/x", entry_fqns=["e1"], caller_user_id="u1",
        ))

    assert seen.calls == [{
        "project_id": "p", "entry_fqns": ["e1"], "line": dataclasses.asdict(visibility.ReaderLine("feat/x", "r")),
        "apply_branch_scope": scoped, "caller_user_id": "u1",
    }]


async def test_a_request_without_a_project_is_refused() -> None:
    seen = _Seen()
    with patch.object(claim_delivery, "entry_claims", seen), pytest.raises(GRPCError) as refused:
        await _servicer().list_entry_claims(ListEntryClaimsRequest(entry_fqns=["e1"]))

    assert refused.value.status == Status.INVALID_ARGUMENT
    assert seen.calls == []
