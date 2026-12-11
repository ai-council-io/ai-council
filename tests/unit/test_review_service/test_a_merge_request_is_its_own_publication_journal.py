"""Publishing into a merge request does not post the same finding twice.

The design (B7, rule 5): "a repeat publication does not duplicate — a journal keeps
which fingerprints were sent; a repeat run publishes only what is new". Measured
2026-09-23 on git_test MR !10: note 33295 carried three findings, and the page could
only warn that "publishing again would post a SECOND comment — nothing here
remembers what was sent".

The journal is the merge request itself. Every note this service publishes ends in
one HTML comment naming the fingerprints it carries; the forge does not render it,
and reading the notes back finds it. A table beside the forge would be wrong in both
directions: blind to a note a person deleted (it would refuse a finding the merge
request no longer shows) and to a note whose acknowledgement was lost after the
forge created it (it would publish that finding twice).

The only double is the forge — the true external boundary here — and it keeps its
notes the way GitLab does, so a note written by one call is what the next call
reads back.
"""

from __future__ import annotations

import asyncio
import re

import pytest
from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.forge.v1 import (
    CreateMrNoteRequest,
    CreateMrNoteResponse,
    ForgeMrNote,
    ListMrNotesRequest,
    ListMrNotesResponse,
)
from grpclib import GRPCError
from grpclib.const import Status
from review_service.publication import (
    AlreadyPublished,
    MergeRequest,
    PostState,
    Publisher,
    marker,
)

_MR = MergeRequest(
    user_id="u-publisher", provider="gitlab", provider_repo_id="90", provider_mr_id="10",
)
_A, _B, _C = "a" * 64, "b" * 64, "c" * 64


class _Forge:
    """A merge request's notes, kept the way the forge keeps them."""

    def __init__(self) -> None:
        self.notes: list[ForgeMrNote] = []
        self.created: list[CreateMrNoteRequest] = []
        self.listed: list[ListMrNotesRequest] = []
        self._next = 33295

    async def list_mr_notes(self, request: ListMrNotesRequest) -> ListMrNotesResponse:
        self.listed.append(request)
        await asyncio.sleep(0)  # a real await, so two publishes can interleave
        return ListMrNotesResponse(notes=list(self.notes))

    async def create_mr_note(self, request: CreateMrNoteRequest) -> CreateMrNoteResponse:
        self.created.append(request)
        await asyncio.sleep(0)
        note = ForgeMrNote(
            provider_note_id=str(self._next), author_username="owner",
            body=request.body, created_at=Timestamp(seconds=1_790_000_000),
        )
        self._next += 1
        self.notes.append(note)
        return CreateMrNoteResponse(note=note)

    def say(self, body: str, *, system: bool = False) -> None:
        """A note somebody else wrote."""
        self.notes.append(ForgeMrNote(
            provider_note_id=str(self._next), author_username="colleague",
            body=body, is_system=system,
        ))
        self._next += 1


_BODY = "## AI Council review — 2 findings\n\n1. **high** — shell=True …\n"


@pytest.mark.asyncio
async def test_a_published_note_is_read_back_as_holding_its_findings() -> None:
    forge = _Forge()
    publisher = Publisher(forge)  # type: ignore[arg-type]

    outcome = await publisher.publish(_MR, body=_BODY, fingerprints=(_A, _B))
    held = await publisher.published(_MR)

    assert {p.fingerprint for p in held} == {_A, _B}
    assert {p.provider_note_id for p in held} == {outcome.provider_note_id}
    assert outcome.recorded == (_A, _B)


@pytest.mark.asyncio
async def test_the_marker_is_the_only_thing_added_to_the_previewed_body() -> None:
    """The preview IS the payload, save one line the forge does not render. A second
    rendering of the findings here would be a preview and a note that disagree."""
    forge = _Forge()

    await Publisher(forge).publish(_MR, body=_BODY, fingerprints=(_B, _A))  # type: ignore[arg-type]

    [sent] = forge.created
    assert sent.body.startswith(_BODY)
    added = sent.body[len(_BODY):].strip()
    assert added == marker((_A, _B), "gitlab")
    assert re.fullmatch(r"<!--[^>]*-->", added), "an HTML comment: the forge does not render it"


@pytest.mark.asyncio
async def test_a_finding_the_merge_request_holds_is_refused_and_nothing_is_written() -> None:
    forge = _Forge()
    publisher = Publisher(forge)  # type: ignore[arg-type]
    first = await publisher.publish(_MR, body=_BODY, fingerprints=(_A,))

    with pytest.raises(AlreadyPublished) as refused:
        await publisher.publish(_MR, body=_BODY, fingerprints=(_A, _C))

    assert len(forge.created) == 1, "the second press posted a note"
    assert refused.value.held == {_A: first.provider_note_id}
    assert first.provider_note_id in str(refused.value)


@pytest.mark.parametrize(
    ("held", "sentence"),
    [
        ({_A: "33324"}, "1 of these findings is already on the merge request (note 33324)"),
        ({_A: "33324", _B: "33324"}, "2 of these findings are already on the merge request (note 33324)"),
        ({_A: "1", _B: "2"}, "2 of these findings are already on the merge request (notes 1, 2)"),
    ],
    ids=["one", "two-in-one-note", "two-notes"],
)
def test_the_refusal_is_a_sentence_a_person_reads(held: dict[str, str], sentence: str) -> None:
    """The gateway hands this text to the page unchanged, so it is read by the
    person who pressed — measured 2026-09-23 on git_test as "1 of these findings
    are already on the merge request (note 33324)"."""
    assert str(AlreadyPublished(held)).startswith(sentence)


@pytest.mark.asyncio
async def test_what_the_merge_request_does_not_hold_is_publishable() -> None:
    """The control for the refusal: an implementation refusing everything after the
    first note would pass the test above and never publish a new finding."""
    forge = _Forge()
    publisher = Publisher(forge)  # type: ignore[arg-type]
    await publisher.publish(_MR, body=_BODY, fingerprints=(_A,))

    second = await publisher.publish(_MR, body=_BODY, fingerprints=(_C,))

    assert second.recorded == (_C,)
    assert len(forge.created) == 2


@pytest.mark.asyncio
async def test_a_note_a_person_deleted_no_longer_holds_its_findings() -> None:
    forge = _Forge()
    publisher = Publisher(forge)  # type: ignore[arg-type]
    await publisher.publish(_MR, body=_BODY, fingerprints=(_A,))
    forge.notes.clear()  # somebody removed the comment from the merge request

    again = await publisher.publish(_MR, body=_BODY, fingerprints=(_A,))

    assert again.recorded == (_A,)


@pytest.mark.asyncio
async def test_notes_without_a_marker_hold_nothing() -> None:
    """Only a marker speaks. A colleague's note, a system note, and a note Council
    published before markers existed are all silent — the last is the blind spot
    this journal declares rather than guesses around."""
    forge = _Forge()
    forge.say("LGTM, but see line 8")
    forge.say("added 1 commit", system=True)
    forge.say("## AI Council review — 3 findings on review/block6-acceptance …")

    assert await Publisher(forge).published(_MR) == ()  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_a_marker_in_a_system_note_is_not_a_publication() -> None:
    forge = _Forge()
    forge.say(f"changed the description\n{marker((_A,), 'gitlab')}", system=True)

    assert await Publisher(forge).published(_MR) == ()  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("body", "fingerprints"),
    [
        (_BODY, ()),                      # a note naming nothing could never be recognised
        ("   ", (_A,)),                   # nothing to publish
        (_BODY, ("not-hex -->",)),        # would close the marker early and forge a second one
        (_BODY, ("",)),
    ],
)
@pytest.mark.asyncio
async def test_what_cannot_be_published_honestly_is_refused_before_the_forge(
    body: str, fingerprints: tuple[str, ...],
) -> None:
    forge = _Forge()

    with pytest.raises(ValueError, match=r"\S"):
        await Publisher(forge).publish(_MR, body=body, fingerprints=fingerprints)  # type: ignore[arg-type]

    assert forge.created == [] and forge.listed == []


@pytest.mark.asyncio
async def test_two_presses_at_once_post_one_note() -> None:
    """Two tabs, one merge request: the read-then-write is serialised per merge
    request, so the second press reads the note the first one wrote. Per PROCESS —
    two replicas would race, and that limit is stated on the class."""
    forge = _Forge()
    publisher = Publisher(forge)  # type: ignore[arg-type]

    results = await asyncio.gather(
        publisher.publish(_MR, body=_BODY, fingerprints=(_A,)),
        publisher.publish(_MR, body=_BODY, fingerprints=(_A,)),
        return_exceptions=True,
    )

    assert len(forge.created) == 1
    assert sum(isinstance(r, AlreadyPublished) for r in results) == 1


@pytest.mark.asyncio
async def test_the_journal_is_read_and_written_as_the_publisher() -> None:
    forge = _Forge()
    publisher = Publisher(forge)  # type: ignore[arg-type]

    await publisher.publish(_MR, body=_BODY, fingerprints=(_A,))

    for request in (*forge.listed, *forge.created):
        assert (request.user_id, request.provider, request.provider_repo_id,
                request.provider_mr_id) == ("u-publisher", "gitlab", "90", "10")


class _ReplyLostForge(_Forge):
    """The forge creates the note and the reply never arrives — the note EXISTS."""

    async def create_mr_note(self, request: CreateMrNoteRequest) -> CreateMrNoteResponse:
        await super().create_mr_note(request)
        raise ConnectionResetError("the connection closed before the reply")


class _RefusingForge(_Forge):
    """The forge says no: nothing is created."""

    async def create_mr_note(self, request: CreateMrNoteRequest) -> CreateMrNoteResponse:
        self.created.append(request)
        raise GRPCError(Status.PERMISSION_DENIED, "you cannot comment on this merge request")


@pytest.mark.asyncio
async def test_a_note_whose_reply_was_lost_is_unconfirmed_never_unpublished() -> None:
    """Measured shape of the defect this replaced: a lost reply crossed the wire as
    "the forge could not be reached … so nothing was published" while the note sat
    on the merge request. The journal read afterwards is the discriminating half."""
    forge = _ReplyLostForge()
    publisher = Publisher(forge)  # type: ignore[arg-type]

    outcome = await publisher.publish(_MR, body=_BODY, fingerprints=(_A,))

    assert outcome.note_state is PostState.UNCONFIRMED
    assert "may have landed" in outcome.note_reason
    assert (outcome.provider_note_id, outcome.recorded) == ("", ())
    # It did land, and the merge request says so.
    assert {p.fingerprint for p in await publisher.published(_MR)} == {_A}


@pytest.mark.asyncio
async def test_the_forges_no_to_a_lone_note_still_fails_the_call_with_its_status() -> None:
    """The control: a refusal proves nothing exists, so it keeps failing the call —
    with the forge's status, which says who repairs it."""
    with pytest.raises(GRPCError) as refused:
        await Publisher(_RefusingForge()).publish(  # type: ignore[arg-type]
            _MR, body=_BODY, fingerprints=(_A,),
        )

    assert refused.value.status is Status.PERMISSION_DENIED


@pytest.mark.asyncio
async def test_a_posted_lone_note_says_so() -> None:
    outcome = await Publisher(_Forge()).publish(  # type: ignore[arg-type]
        _MR, body=_BODY, fingerprints=(_A,),
    )

    assert outcome.note_state is PostState.POSTED
