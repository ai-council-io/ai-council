"""The marks of what a session was shown reach the wire field for field, and the read is bounded (KC-4.1).

`claim_review_rpcs._entry_mark` copies `claim_delivery.EntryMark` into the proto message by hand, and a field it
forgets is dropped with no error — the hook then tells the agent a mark without its words. The
population is DERIVED from the producer: every field of the dataclass, set off its default, must come
out under the same name.

WHAT TURNS THIS RED: a field of the mark the message does not carry; a request over
`ENTRY_MARKS_ASKED_MAX` answered instead of refused (or one at the limit refused); the reader's branch
reaching the read while `branch_scoped_reads` is off, or not reaching it while it is on.
"""

from __future__ import annotations

import dataclasses
from typing import Any
from unittest.mock import patch

import pytest
from ai_council_proto.ai_council.graph.v1 import ListEntryMarksRequest
from graph_service.audit import NullAuditEmitter
from graph_service.claim_review_rpcs import _entry_mark
from graph_service.domain import claim_delivery, visibility
from graph_service.domain.claim_delivery import ENTRY_MARKS_ASKED_MAX, EntryMark, EntryMarks, MarkRelation
from graph_service.servicer import GraphServiceImpl
from grpclib import GRPCError
from grpclib.const import Status

pytestmark = pytest.mark.requirement("R-KR-28")


def _off_default() -> EntryMark:
    values: dict[str, object] = {}
    for f in dataclasses.fields(EntryMark):
        if f.name == "replaced_by":
            values[f.name] = (MarkRelation(fqn="p::knowledge/note/new", title="the new one"),)
        elif f.name == "declared_replaced_by":
            values[f.name] = (MarkRelation(fqn="p::knowledge/note/decl", title="the declared one", reason="moved"),)
        elif f.name == "of_earlier_text":
            values[f.name] = True
        else:
            values[f.name] = f"{f.name}-value"
    return EntryMark(**values)  # type: ignore[arg-type]


def test_every_field_of_a_mark_reaches_the_message() -> None:
    mark = _off_default()

    message = _entry_mark(mark)

    for f in dataclasses.fields(EntryMark):
        if f.name == "replaced_by":
            assert [(r.fqn, r.title) for r in message.replaced_by] == [("p::knowledge/note/new", "the new one")]
        elif f.name == "declared_replaced_by":
            assert [(r.fqn, r.title, r.reason) for r in message.declared_replaced_by] == [
                ("p::knowledge/note/decl", "the declared one", "moved"),
            ], "an author's declaration and its reason must reach the wire"
        else:
            assert getattr(message, f.name) == getattr(mark, f.name), f"{f.name} does not reach the wire"


def test_an_unjudged_earlier_text_stays_unset() -> None:
    message = _entry_mark(EntryMark(entry_fqn="e", title="t", mark="outdated"))

    assert message.of_earlier_text is None, "not judged must not travel as «the same text»"


class _Seen:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def __call__(self, _repo: object, **kwargs: Any) -> EntryMarks:
        self.calls.append(kwargs)
        return EntryMarks(visible=len(kwargs["entry_fqns"]))


def _servicer() -> GraphServiceImpl:
    return GraphServiceImpl(repository=object(), audit=NullAuditEmitter())  # type: ignore[arg-type]


async def test_more_entries_than_the_limit_are_refused_and_the_limit_is_answered() -> None:
    seen = _Seen()
    with patch.object(claim_delivery, "entry_marks", seen):
        at_limit = await _servicer().list_entry_marks(ListEntryMarksRequest(
            project_id="p", branch="main", entry_fqns=[f"e{i}" for i in range(ENTRY_MARKS_ASKED_MAX)],
        ))
        with pytest.raises(GRPCError) as refused:
            await _servicer().list_entry_marks(ListEntryMarksRequest(
                project_id="p", branch="main", entry_fqns=[f"e{i}" for i in range(ENTRY_MARKS_ASKED_MAX + 1)],
            ))

    assert at_limit.visible == ENTRY_MARKS_ASKED_MAX
    assert refused.value.status == Status.INVALID_ARGUMENT
    assert str(ENTRY_MARKS_ASKED_MAX) in str(refused.value.message)
    assert len(seen.calls) == 1, "a refused request must not reach the read"


@pytest.mark.parametrize("scoped", [True, False])
async def test_the_reader_s_line_reaches_the_read_with_the_lever(scoped: bool) -> None:
    """The line travels whole and the lever beside it: what the lever decides is `delivered_claims`' to apply, in
    one place for every road (BR-4.4d-4)."""
    seen = _Seen()
    with patch.object(claim_delivery, "entry_marks", seen), \
         patch("graph_service.claim_review_rpcs.settings.branch_scoped_reads", scoped):
        await _servicer().list_entry_marks(ListEntryMarksRequest(
            project_id="p", repo_id="r", branch="feat/x", entry_fqns=["e1"], caller_user_id="u1",
        ))

    assert seen.calls == [{
        "project_id": "p", "line": visibility.ReaderLine(branch="feat/x", repo_id="r"), "apply_branch_scope": scoped,
        "entry_fqns": ["e1"], "caller_user_id": "u1",
    }]


async def test_a_request_without_a_project_is_refused() -> None:
    with pytest.raises(GRPCError) as refused:
        await _servicer().list_entry_marks(ListEntryMarksRequest(entry_fqns=["e1"]))

    assert refused.value.status == Status.INVALID_ARGUMENT
