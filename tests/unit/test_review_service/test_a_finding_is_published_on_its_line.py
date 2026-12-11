"""Publishing findings as comments ON THEIR LINES of the merge request (ADR-162).

The page sends, per finding, the text the person previewed; WHERE each comment hangs
is read here from the STORED review of the change — a page opened before a newer run
cannot aim a comment at a line nobody chose. In this order, each step able to stop
everything after it:

    stored review   read it FIRST, before the forge is asked anything: every line comment
                    must name a finding it raises, not marked "not an issue", that can hang
                    on an ADDED line -> else refused (the caller's to fix)
    -- under the merge request's lock --
    journal         any finding the merge request already holds -> refused, nothing posted
    the MR's head   must be the commit the review judged -> else refused: its lines
                    may not be the lines the review saw
    line comments   one call each, NOT retried; each carries a marker naming ONE finding
    the note        last, for everything else

Once anything is posted, a later failure is REPORTED per comment rather than raised —
an error would hide what already landed. And "not posted" is only said when the forge
said no: a call that failed in transit is UNCONFIRMED, because it may have landed.

The only doubles are the forge (the true external boundary) and the stored review,
built from the real domain types.
"""

from __future__ import annotations

import asyncio
import dataclasses

import pytest
from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.forge.v1 import (
    CreateMrLineCommentRequest,
    CreateMrLineCommentResponse,
    CreateMrNoteRequest,
    CreateMrNoteResponse,
    ForgeDiffRefs,
    ForgeMergeRequest,
    ForgeMrNote,
    GetMrStateRequest,
    GetMrStateResponse,
    ListMrNotesRequest,
    ListMrNotesResponse,
)
from ai_council_shared import forge_providers
from grpclib import GRPCError
from grpclib.const import Status
from review_service import publication
from review_service.domain.dismissal import Dismissal
from review_service.domain.excerpt import Excerpt, ExcerptLine
from review_service.domain.finding import Place, ReviewFinding
from review_service.domain.reconcile import Coverage
from review_service.domain.state import ReviewState, StateAnswer, never_reviewed, reviewed, unavailable
from review_service.publication import (
    AlreadyPublished,
    CannotPlaceLines,
    Change,
    LineCommentDraft,
    MergeRequest,
    PostState,
    Publisher,
    marker,
)

_MR = MergeRequest(user_id="u-publisher", provider="gitlab", provider_repo_id="90", provider_mr_id="10")
_CHANGE = Change(project_id="pid", repo_id="repo-1", branch="review/block6")
_HEAD = "675321fb4b6ca9817b5551167f1c3b7bdcf53c88"
_A, _B, _C, _N = "a" * 64, "b" * 64, "c" * 64, "d" * 64


def _excerpt(start: int, count: int, *, added: bool = True) -> Excerpt:
    return Excerpt(
        start_line=start,
        lines=tuple(ExcerptLine(text=f"l{start + i}", added=added) for i in range(count)),
        focus_first=start, focus_last=start, omitted=0,
    )


def _finding(fp: str, line: int, **overrides: object) -> ReviewFinding:
    fields: dict[str, object] = {
        "rule": "correctness", "judgement": f"judgement {fp[:2]}", "fingerprint": fp,
        "places": (Place(file_path="export_report.py", line=line),),
        "excerpt": _excerpt(line, 2),
    }
    fields.update(overrides)
    return ReviewFinding(**fields)  # type: ignore[arg-type]


def _state(*findings: ReviewFinding, reviewed_sha: str = _HEAD) -> StateAnswer:
    return reviewed(ReviewState(
        coverage=Coverage(
            selected=1, reused=0, checked=1, failed=0, waived=0, verdict="covered",
            reasons={}, reviewed_sha=reviewed_sha,
        ),
        findings=findings,
    ))


class _Reviews:
    def __init__(self, answer: StateAnswer, *, log: list[str] | None = None) -> None:
        self.answer = answer
        self.asked: list[tuple[str, str, str]] = []
        #: Shared with the forge's call log when a test asserts the ORDER of the two.
        self._log = log

    async def read(self, *, project_id: str, repo_id: str, branch: str) -> StateAnswer:
        self.asked.append((project_id, repo_id, branch))
        if self._log is not None:
            self._log.append("stored review")
        return self.answer


class _Forge:
    """A merge request's notes and its head, kept the way GitLab keeps them."""

    def __init__(self, *, head: str = _HEAD, refs_absent: str = "") -> None:
        self.notes: list[ForgeMrNote] = []
        self.calls: list[str] = []
        self.line_requests: list[CreateMrLineCommentRequest] = []
        self.note_requests: list[CreateMrNoteRequest] = []
        self.refuse_line: dict[int, GRPCError | Exception] = {}
        self.fail_note: GRPCError | Exception | None = None
        self._head, self._refs_absent = head, refs_absent
        self._next = 33400

    async def list_mr_notes(self, request: ListMrNotesRequest) -> ListMrNotesResponse:
        self.calls.append("journal")
        await asyncio.sleep(0)
        return ListMrNotesResponse(notes=list(self.notes))

    async def get_mr_state(self, request: GetMrStateRequest) -> GetMrStateResponse:
        self.calls.append("head")
        refs = (
            ForgeDiffRefs(absent_because=self._refs_absent) if self._refs_absent
            else ForgeDiffRefs(base_sha="b" * 40, start_sha="s" * 40, head_sha=self._head)
        )
        return GetMrStateResponse(mr=ForgeMergeRequest(number=10, head_sha=self._head, diff_refs=refs))

    def _record(self, body: str) -> ForgeMrNote:
        note = ForgeMrNote(
            provider_note_id=str(self._next), author_username="owner", body=body,
            created_at=Timestamp(seconds=1_790_000_000),
        )
        self._next += 1
        self.notes.append(note)
        return note

    async def create_mr_line_comment(
        self, request: CreateMrLineCommentRequest,
    ) -> CreateMrLineCommentResponse:
        self.calls.append(f"line:{request.new_line}")
        self.line_requests.append(request)
        failure = self.refuse_line.get(request.new_line)
        if failure is not None:
            raise failure
        return CreateMrLineCommentResponse(note=self._record(request.body))

    async def create_mr_note(self, request: CreateMrNoteRequest) -> CreateMrNoteResponse:
        self.calls.append("note")
        self.note_requests.append(request)
        if self.fail_note is not None:
            raise self.fail_note
        return CreateMrNoteResponse(note=self._record(request.body))


def _publisher(forge: _Forge, reviews: _Reviews) -> Publisher:
    return Publisher(forge, reviews=reviews)  # type: ignore[arg-type]


def _drafts(*fps: str) -> tuple[LineCommentDraft, ...]:
    return tuple(LineCommentDraft(fingerprint=fp, body=f"**{fp[:2]}** on its line") for fp in fps)


# --- the road, in order -----------------------------------------------------------


async def test_each_finding_hangs_where_the_stored_review_put_it_then_the_note() -> None:
    forge = _Forge()
    reviews = _Reviews(
        _state(_finding(_A, 1), _finding(_B, 8), _finding(_N, 6, places=())), log=forge.calls,
    )

    outcome = await _publisher(forge, reviews).publish(
        _MR, body="The rest of the review.", fingerprints=(_N,),
        line_comments=_drafts(_A, _B), change=_CHANGE,
    )

    assert forge.calls == ["stored review", "journal", "head", "line:1", "line:8", "note"]
    first, second = forge.line_requests
    assert (first.path, first.new_line) == ("export_report.py", 1)
    assert (first.base_sha, first.start_sha, first.head_sha) == ("b" * 40, "s" * 40, _HEAD)
    # The previewed text, and a marker naming exactly this one finding.
    assert first.body == f"**{_A[:2]}** on its line\n\n{marker((_A,), 'gitlab')}\n"
    assert second.body.endswith(f"{marker((_B,), 'gitlab')}\n")
    assert reviews.asked == [("pid", "repo-1", "review/block6")]
    assert [(o.fingerprint, o.state) for o in outcome.line_comments] == [
        (_A, PostState.POSTED), (_B, PostState.POSTED),
    ]
    assert outcome.note_state is PostState.POSTED
    assert outcome.recorded == (_N,)


async def test_the_journal_then_finds_each_finding_at_its_own_comment() -> None:
    forge = _Forge()
    publisher = _publisher(forge, _Reviews(_state(_finding(_A, 1), _finding(_B, 8))))

    outcome = await publisher.publish(
        _MR, body="", fingerprints=(), line_comments=_drafts(_A, _B), change=_CHANGE,
    )
    held = {p.fingerprint: p.provider_note_id for p in await publisher.published(_MR)}

    assert held == {o.fingerprint: o.provider_note_id for o in outcome.line_comments}
    assert len(set(held.values())) == 2
    assert outcome.note_state is None, "no note was asked for"


# --- refused before anything is posted ------------------------------------------


async def test_a_merge_request_that_moved_on_places_nothing() -> None:
    forge = _Forge(head="f" * 40)

    with pytest.raises(CannotPlaceLines, match="commits the review has not seen"):
        await _publisher(forge, _Reviews(_state(_finding(_A, 1)))).publish(
            _MR, body="note", fingerprints=(_N,), line_comments=_drafts(_A), change=_CHANGE,
        )

    assert forge.line_requests == [] and forge.note_requests == []


@pytest.mark.parametrize(("provider", "named"), [("gitlab", "!10 has commits"), ("bitbucket", "#10 has commits")])
async def test_the_refusal_numbers_the_change_the_way_its_forge_does(provider: str, named: str) -> None:
    """ADR-213: the refusal names the change by its forge's own sign — ``!`` is GitLab's, a
    pull request on Bitbucket or GitHub is ``#``."""
    pull_request = MergeRequest(
        user_id="u-publisher", provider=provider, provider_repo_id="acme/widgets", provider_mr_id="10",
    )

    with pytest.raises(CannotPlaceLines, match=named):
        await _publisher(_Forge(head="f" * 40), _Reviews(_state(_finding(_A, 1)))).publish(
            pull_request, body="note", fingerprints=(_N,), line_comments=_drafts(_A), change=_CHANGE,
        )


async def test_a_finding_the_stored_review_does_not_raise_is_refused() -> None:
    forge = _Forge()

    with pytest.raises(ValueError, match="not in the stored review"):
        await _publisher(forge, _Reviews(_state(_finding(_A, 1)))).publish(
            _MR, body="", fingerprints=(), line_comments=_drafts(_C), change=_CHANGE,
        )

    assert forge.calls == [], "refused by the stored review before the forge is asked"


async def test_a_finding_on_a_line_the_change_did_not_add_is_refused_with_why() -> None:
    forge = _Forge()
    unchanged = _finding(_A, 4, excerpt=_excerpt(4, 2, added=False))

    with pytest.raises(ValueError, match="did not add"):
        await _publisher(forge, _Reviews(_state(unchanged))).publish(
            _MR, body="", fingerprints=(), line_comments=_drafts(_A), change=_CHANGE,
        )

    assert forge.calls == [], "refused by the stored review before the forge is asked"


async def test_a_finding_marked_not_an_issue_is_not_published() -> None:
    forge = _Forge()
    marked = _finding(_A, 1, dismissal=Dismissal(
        fingerprint=_A, dismissed_by="u-7", dismissed_by_name="dev@example.com",
    ))

    with pytest.raises(ValueError, match="not an issue"):
        await _publisher(forge, _Reviews(_state(marked))).publish(
            _MR, body="", fingerprints=(), line_comments=_drafts(_A), change=_CHANGE,
        )

    assert forge.calls == [], "refused by the stored review before the forge is asked"


async def test_a_review_that_did_not_record_its_commit_cannot_be_placed() -> None:
    forge = _Forge()

    with pytest.raises(CannotPlaceLines, match="which commit"):
        await _publisher(forge, _Reviews(_state(_finding(_A, 1), reviewed_sha=""))).publish(
            _MR, body="", fingerprints=(), line_comments=_drafts(_A), change=_CHANGE,
        )

    assert forge.calls == [], "refused by the stored review before the forge is asked"


async def test_commits_gitlab_did_not_give_are_named_not_guessed() -> None:
    forge = _Forge(refs_absent="the merge request has no diff yet")

    with pytest.raises(CannotPlaceLines, match="GitLab did not give .*no diff yet"):
        await _publisher(forge, _Reviews(_state(_finding(_A, 1)))).publish(
            _MR, body="", fingerprints=(), line_comments=_drafts(_A), change=_CHANGE,
        )


async def test_whether_a_line_comment_needs_diff_refs_is_the_forge_list_s_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OC-4.3: the forge list says which forge places a line comment by ``diff_refs``, and the
    refusal names that forge — publication keeps no branch on a forge's name."""
    listed = forge_providers.forge_provider("bitbucket")
    by_refs = dataclasses.replace(listed, places_line_comments_by_diff_refs=True)
    monkeypatch.setattr(
        publication, "forge_provider",
        lambda key: by_refs if key == "bitbucket" else forge_providers.forge_provider(key),
    )
    pull_request = MergeRequest(
        user_id="u-publisher", provider="bitbucket", provider_repo_id="acme/widgets", provider_mr_id="10",
    )

    with pytest.raises(CannotPlaceLines, match="Bitbucket did not give .*no diff yet"):
        await _publisher(_Forge(refs_absent="no diff yet"), _Reviews(_state(_finding(_A, 1)))).publish(
            pull_request, body="", fingerprints=(), line_comments=_drafts(_A), change=_CHANGE,
        )


async def test_a_forge_that_places_without_diff_refs_does_not_wait_for_them() -> None:
    pull_request = MergeRequest(
        user_id="u-publisher", provider="github", provider_repo_id="acme/widgets", provider_mr_id="10",
    )
    forge = _Forge(refs_absent="GitHub names no such commits")

    outcome = await _publisher(forge, _Reviews(_state(_finding(_A, 1)))).publish(
        pull_request, body="", fingerprints=(), line_comments=_drafts(_A), change=_CHANGE,
    )

    assert [o.state for o in outcome.line_comments] == [PostState.POSTED]
    assert forge.line_requests[0].head_sha == _HEAD


@pytest.mark.parametrize(("answer", "transient", "said"), [
    (never_reviewed(), False, "no stored review"),
    (unavailable("neo4j went away", transient=True), True, "could not be read"),
    # Measured live on git_test 2026-09-24: a line the graph does not know was answered
    # 503 "could not be read", inviting an ask-again that repeats the same answer.
    (
        unavailable("the graph knows no branch 'x' in this repository", transient=False),
        False, "no stored review",
    ),
], ids=["never-reviewed", "the-read-failed", "no-such-line"])
async def test_a_review_that_is_not_there_to_read_places_nothing(
    answer: StateAnswer, transient: bool, said: str,
) -> None:
    forge = _Forge()

    with pytest.raises(CannotPlaceLines) as caught:
        await _publisher(forge, _Reviews(answer)).publish(
            _MR, body="", fingerprints=(), line_comments=_drafts(_A), change=_CHANGE,
        )

    assert caught.value.transient is transient
    assert said in str(caught.value)
    assert forge.calls == [], "refused by the stored review before the forge is asked"


async def test_a_line_finding_the_merge_request_holds_refuses_the_whole_publication() -> None:
    forge = _Forge()
    forge.notes.append(ForgeMrNote(provider_note_id="33356", body=f"old\n\n{marker((_A,), 'gitlab')}"))

    with pytest.raises(AlreadyPublished):
        await _publisher(forge, _Reviews(_state(_finding(_A, 1)))).publish(
            _MR, body="note", fingerprints=(_N,), line_comments=_drafts(_A), change=_CHANGE,
        )

    assert forge.line_requests == [] and forge.note_requests == []


@pytest.mark.parametrize(("body", "fps", "lines", "change", "why"), [
    ("", (), (), _CHANGE, "nothing to publish"),
    ("note", (), (), None, "names at least one finding"),
    ("", (_A,), (), None, "note body is empty"),
    ("", (), _drafts(_A), None, "which change"),
    ("note", (_A,), _drafts(_A), _CHANGE, "once"),
])
async def test_a_publication_the_caller_got_wrong_is_refused_before_any_read(
    body: str, fps: tuple[str, ...], lines: tuple[LineCommentDraft, ...],
    change: Change | None, why: str,
) -> None:
    forge = _Forge()

    with pytest.raises(ValueError, match=why):
        await _publisher(forge, _Reviews(_state(_finding(_A, 1)))).publish(
            _MR, body=body, fingerprints=fps, line_comments=lines, change=change,
        )

    assert forge.calls == []


# --- once something is posted, failures are outcomes -------------------------------


async def test_a_position_the_forge_refuses_does_not_stop_the_others() -> None:
    forge = _Forge()
    forge.refuse_line[8] = GRPCError(
        Status.FAILED_PRECONDITION, "the forge would not place the comment on that line: line_code",
    )
    reviews = _Reviews(_state(_finding(_A, 1), _finding(_B, 8), _finding(_C, 12)))

    outcome = await _publisher(forge, reviews).publish(
        _MR, body="note", fingerprints=(_N,), line_comments=_drafts(_A, _B, _C), change=_CHANGE,
    )

    states = {o.fingerprint: o for o in outcome.line_comments}
    assert states[_A].state is PostState.POSTED and states[_C].state is PostState.POSTED
    assert states[_B].state is PostState.REFUSED
    assert "line_code" in states[_B].reason
    assert states[_B].provider_note_id == ""
    assert outcome.note_state is PostState.POSTED


async def test_a_call_that_failed_in_transit_is_unconfirmed_and_stops_the_rest() -> None:
    forge = _Forge()
    forge.refuse_line[8] = GRPCError(Status.UNAVAILABLE, "forge transport error: ReadTimeout")
    reviews = _Reviews(_state(_finding(_A, 1), _finding(_B, 8), _finding(_C, 12)))

    outcome = await _publisher(forge, reviews).publish(
        _MR, body="note", fingerprints=(_N,), line_comments=_drafts(_A, _B, _C), change=_CHANGE,
    )

    assert [o.state for o in outcome.line_comments] == [
        PostState.POSTED, PostState.UNCONFIRMED, PostState.NOT_ATTEMPTED,
    ]
    # "Not posted" is the forge's word to say; a timeout cannot say it.
    assert "may have" in outcome.line_comments[1].reason
    assert outcome.note_state is PostState.NOT_ATTEMPTED
    assert forge.note_requests == []


async def test_a_note_refused_after_the_line_comments_is_reported_not_raised() -> None:
    forge = _Forge()
    forge.fail_note = GRPCError(Status.FAILED_PRECONDITION, "forge HTTP 403")

    outcome = await _publisher(forge, _Reviews(_state(_finding(_A, 1)))).publish(
        _MR, body="note", fingerprints=(_N,), line_comments=_drafts(_A), change=_CHANGE,
    )

    assert outcome.line_comments[0].state is PostState.POSTED
    assert outcome.note_state is PostState.REFUSED
    assert "403" in outcome.note_reason


async def test_line_comments_are_never_retried() -> None:
    """POST creates and the forge has no idempotency key on a comment: a retry after a
    lost reply is the duplicate the journal exists to prevent."""
    forge = _Forge()
    forge.refuse_line[1] = GRPCError(Status.UNAVAILABLE, "forge transport error")

    await _publisher(forge, _Reviews(_state(_finding(_A, 1)))).publish(
        _MR, body="", fingerprints=(), line_comments=_drafts(_A), change=_CHANGE,
    )

    assert forge.calls.count("line:1") == 1
