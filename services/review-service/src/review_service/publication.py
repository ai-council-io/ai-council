"""Publishing findings into a merge request, and knowing what it already holds.

Two forms, one journal: a finding that can hang on an ADDED line goes there as a line
comment (ADR-162), everything else in one general note. Each carries the marker below,
and the forge lists line comments among the notes (measured on git_test, see
`GitLabAdapter.list_mr_notes`), so the journal reads both the same way.

## What this does NOT do — read before relying on it

- **It cannot recognise a note published before 2026-09-23.** Those carry no
  marker, so the merge request reads as holding none of their findings, and one
  press re-posts them. Measured on git_test MR !10: note 33295 is such a note.
- **It serialises per PROCESS.** The read-then-write below is locked per merge
  request inside one review-service; two replicas would race and could post twice.
  The deployment runs one.
- **It never edits or deletes a note.** Publication is append-only: a finding a
  later verdict retired stays on the merge request as what was said at the time,
  and a changed verdict is a NEW finding (a new fingerprint), published as new.
- **It does not choose the text.** The body is the caller's preview, verbatim;
  this module only appends the marker.
- **It does not choose WHERE a line comment hangs.** The place comes from the STORED
  review of the change, and only when the merge request's head is the commit that
  review judged — otherwise the lines it names may not be the lines the forge shows.
- **It does not comment on a line the change did not add.** The review keeps only the
  new side, and GitLab places a comment on an unchanged line by its old number too.
- **It cannot say "not posted" about a call that failed in transit.** The forge may
  have created the comment before the reply was lost; such a comment — a lone note
  included — is UNCONFIRMED, and reading the merge request again is how anybody
  learns which it was. Every exception `publish` raises is raised before the first
  write, so "nothing was published" is true of each of them.

## The merge request is the journal

Design B7, rule 5: "a repeat publication does not duplicate — a journal keeps which
fingerprints were sent". The journal is kept IN the merge request: every note this
module publishes ends in one line the forge does not render and a read of the notes
finds — an HTML comment where the forge drops one, a CommonMark link reference
definition where it escapes HTML (Bitbucket, ADR-213; ``NoteMarker``):

    <!-- ai-council-review: <fingerprint> <fingerprint> … -->
    [//]: # (ai-council-review: <fingerprint> <fingerprint> …)

The journal reads both forms on every forge. A table beside the
forge would be wrong both ways — blind to a note a person deleted (refusing a
finding the merge request no longer shows) and to a note whose reply was lost
after the forge created it (publishing that finding twice). The notes are what the
merge request's readers see, so they are what decides.

## Why a refusal, not a filter

A finding the merge request already holds is REFUSED with the notes that hold it,
never silently dropped from the note: the body is the person's preview, and
publishing a different text than the one they approved is the failure the preview
exists to prevent. The page reads the journal first and previews only what is new;
the refusal is for the page that was opened before somebody else pressed.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from ai_council_proto.ai_council.forge.v1 import (
    CreateMrLineCommentRequest,
    CreateMrLineCommentResponse,
    CreateMrNoteRequest,
    CreateMrNoteResponse,
    ForgeMergeRequest,
    ForgeMrNote,
    GetMrStateRequest,
    GetMrStateResponse,
    ListMrNotesRequest,
    ListMrNotesResponse,
)
from ai_council_shared.forge_providers import NoteMarker, forge_provider
from ai_council_shared.grpc_client import is_upstream_fault_or_connection_error
from ai_council_shared.resilience import (
    circuit_breaker,
    is_circuit_open,
    retry_with_backoff,
)
from grpclib import GRPCError
from grpclib.const import Status

from review_service.domain.finding import ReviewFinding
from review_service.domain.line_placement import line_place, not_on_a_line_because
from review_service.domain.state import StateAnswer

logger = logging.getLogger(__name__)

#: Statuses with which forge-service says the forge (or its own check) REFUSED a
#: comment — nothing was created. Every other failure cannot say whether it landed.
_REFUSED = frozenset({
    Status.FAILED_PRECONDITION, Status.INVALID_ARGUMENT, Status.NOT_FOUND,
    Status.PERMISSION_DENIED, Status.UNAUTHENTICATED, Status.ALREADY_EXISTS,
})

#: A fingerprint as `finding_identity` mints it: lowercase hex. Anything else is
#: refused, because the marker is parsed back out of free text — a value carrying
#: `-->` would close the comment early and let the rest read as a second marker.
_FINGERPRINT = re.compile(r"[0-9a-f]+")

_MARKER_TAG = "ai-council-review:"
#: Either form. A link reference definition is one only on a line of its own (CommonMark); quoted
#: inside a sentence it is shown as text, so it is no marker this module wrote.
_MARKER = re.compile(
    r"<!--\s*ai-council-review:([0-9a-f\s]*)-->|^ {0,3}\[//\]: # \(ai-council-review:([0-9a-f ]*)\)[ \t]*$",
    re.MULTILINE,
)


def marker(fingerprints: Iterable[str], provider: str) -> str:
    """The line that makes a note on *provider*'s forge recognisable as holding ``fingerprints``."""
    names = " ".join(sorted(set(fingerprints)))
    if forge_provider(provider).note_marker is NoteMarker.LINK_REFERENCE:
        return f"[//]: # ({_MARKER_TAG} {names})"
    return f"<!-- {_MARKER_TAG} {names} -->"


@dataclass(frozen=True)
class MergeRequest:
    """A merge request as its forge addresses it, and whose credential is used.

    The PUBLISHER's, not the project owner's: publishing is an act with an author,
    and the forge's audit log should name the person who chose to show findings.
    """

    user_id: str
    provider: str
    provider_repo_id: str
    provider_mr_id: str


@dataclass(frozen=True)
class Published:
    """One finding the merge request holds, and the note that holds it."""

    fingerprint: str
    provider_note_id: str
    author_username: str
    #: Epoch seconds, or ``None`` when the forge did not date the note.
    published_at_seconds: int | None


@dataclass(frozen=True)
class Change:
    """The change whose STORED review places line comments: one line of development."""

    project_id: str
    repo_id: str
    branch: str


@dataclass(frozen=True)
class LineCommentDraft:
    """One finding to hang on its line, with the text the person previewed for it."""

    fingerprint: str
    body: str


class PostState(StrEnum):
    """What happened to one comment. "Not posted" is the forge's to say (REFUSED);
    a call that failed in transit is UNCONFIRMED, because it may have landed."""

    POSTED = "posted"
    REFUSED = "refused"
    UNCONFIRMED = "unconfirmed"
    NOT_ATTEMPTED = "not_attempted"


@dataclass(frozen=True)
class LineCommentOutcome:
    fingerprint: str
    state: PostState
    #: Set exactly when ``state`` is POSTED.
    provider_note_id: str = ""
    published_at_seconds: int | None = None
    #: Why, whenever ``state`` is not POSTED — in words a person reads.
    reason: str = ""


@dataclass(frozen=True)
class PublishOutcome:
    provider_note_id: str
    author_username: str
    published_at_seconds: int | None
    #: What the note's marker names — what a later read reports as held by it.
    recorded: tuple[str, ...]
    #: One per requested line comment, in the order they were sent (ADR-162).
    line_comments: tuple[LineCommentOutcome, ...] = ()
    #: The note's outcome whenever a note was asked for; ``None`` exactly when none was.
    #: A lone note the forge REFUSED is not an outcome: nothing was created and nothing
    #: else was sent, so the forge's status crosses as the call's own failure.
    note_state: PostState | None = None
    note_reason: str = ""


class AlreadyPublished(Exception):  # noqa: N818 - a state the caller acts on, not an error kind
    """The merge request already holds some of the findings; nothing was written."""

    def __init__(self, held: dict[str, str]) -> None:
        self.held = held
        notes = sorted(set(held.values()))
        # The gateway hands this sentence to the page unchanged: it is read by
        # the person who pressed, so it is grammar, not a log line.
        verb = "is" if len(held) == 1 else "are"
        noun = "note" if len(notes) == 1 else "notes"
        super().__init__(
            f"{len(held)} of these findings {verb} already on the merge request "
            f"({noun} {', '.join(notes)}); nothing was posted — publish only the "
            f"findings it does not hold",
        )


class CannotPlaceLines(Exception):  # noqa: N818 - a state the caller acts on, not an error kind
    """The line comments could not be placed; NOTHING was posted.

    ``transient`` separates "the stored review could not be read" (ask again) from
    everything the caller must act on — a merge request that moved past the reviewed
    commit, a review that recorded no commit, a forge that gave no diff commits.
    """

    def __init__(self, reason: str, *, transient: bool = False) -> None:
        self.transient = transient
        super().__init__(reason)


class ForgeNotes(Protocol):
    """The forge-service RPCs this module uses — the double's contract."""

    # Positional-only: the generated stub names the parameter after its message
    # (`list_mr_notes_request`), and the contract is the call, not the name.
    async def list_mr_notes(
        self, request: ListMrNotesRequest, /,
    ) -> ListMrNotesResponse: ...

    async def create_mr_note(
        self, request: CreateMrNoteRequest, /,
    ) -> CreateMrNoteResponse: ...

    async def get_mr_state(
        self, request: GetMrStateRequest, /,
    ) -> GetMrStateResponse: ...

    async def create_mr_line_comment(
        self, request: CreateMrLineCommentRequest, /,
    ) -> CreateMrLineCommentResponse: ...


class StoredReviews(Protocol):
    """Where the stored review of a change is read — the servicer's own reader."""

    async def read(
        self, *, project_id: str, repo_id: str, branch: str,
    ) -> StateAnswer: ...


@dataclass(frozen=True)
class _Placed:
    draft: LineCommentDraft
    path: str
    line: int


def _seconds(note: ForgeMrNote) -> int | None:
    # An unset Timestamp arrives as seconds=0, which is 1970 rather than "not dated".
    return note.created_at.seconds or None if note.created_at else None


def published_in(notes: Sequence[ForgeMrNote]) -> tuple[Published, ...]:
    """What ``notes`` hold, by fingerprint — the EARLIEST note holding each.

    System notes are not publications even when they quote a marker (a description
    edit copies text), and a note with no marker holds nothing.
    """
    held: dict[str, Published] = {}
    for note in notes:
        if note.is_system:
            continue
        for match in _MARKER.finditer(note.body):
            for fingerprint in (match.group(1) or match.group(2) or "").split():
                held.setdefault(fingerprint, Published(
                    fingerprint=fingerprint,
                    provider_note_id=note.provider_note_id,
                    author_username=note.author_username,
                    published_at_seconds=_seconds(note),
                ))
    return tuple(held.values())


class Publisher:
    """Reads a merge request's journal and publishes into it.

    One lock per merge request serialises read-then-write inside this process, so
    two presses at once post one note — see the module docstring for why that is
    per process only.
    """

    def __init__(self, forge: ForgeNotes, *, reviews: StoredReviews | None = None) -> None:
        self._forge = forge
        #: Where line comments are PLACED from (ADR-162). `None` is a deployment that
        #: publishes notes only, and says so when asked for a line comment.
        self._reviews = reviews
        self._locks: dict[MergeRequest, asyncio.Lock] = {}

    async def published(self, mr: MergeRequest) -> tuple[Published, ...]:
        return published_in(await self._notes(mr))

    async def publish(
        self,
        mr: MergeRequest,
        *,
        body: str,
        fingerprints: Sequence[str],
        line_comments: Sequence[LineCommentDraft] = (),
        change: Change | None = None,
    ) -> PublishOutcome:
        """Post a general note and/or line comments, unless the MR holds any of them.

        Everything the caller could have got wrong is refused before the forge is asked
        anything — a malformed request, and a line comment the STORED review does not
        support (a page older than the run, a finding set aside, one that cannot hang
        on a line); saying so needs no merge request at all. Everything the merge
        request could have made stale is refused before the first write. After that, a
        failure is an outcome, not an exception — see the module.
        """
        recorded = tuple(sorted(set(fingerprints)))
        drafts = tuple(line_comments)
        _refuse_malformed(body, recorded, drafts, change)
        # `change is None` only when there are no drafts: `_refuse_malformed` says so.
        judged = await self._judge(change, drafts) if drafts and change is not None else None

        lock = self._locks.setdefault(mr, asyncio.Lock())
        async with lock:
            wanted = set(recorded) | {d.fingerprint for d in drafts}
            held = {
                p.fingerprint: p.provider_note_id
                for p in published_in(await self._notes(mr))
                if p.fingerprint in wanted
            }
            if held:
                raise AlreadyPublished(held)
            if judged is None:
                return await self._post_note(mr, body, recorded)
            placed, reviewed_sha = judged
            forge_mr = await self._ready_to_place(mr, reviewed_sha)
            return await self._post(mr, forge_mr, placed, body, recorded)

    async def _post_note(
        self, mr: MergeRequest, body: str, recorded: tuple[str, ...],
    ) -> PublishOutcome:
        """A lone note. The forge's "no" fails the call; a lost reply is an outcome.

        Until ADR-162 a failure here crossed as "nothing was published" whatever it
        was — true of a refusal, false of a reply lost after the forge created the
        note. Only the forge's refusal proves nothing exists, so only it still fails
        the call; the rest is UNCONFIRMED, and the merge request's notes say which.
        """
        try:
            note = await self._create(mr, f"{body.rstrip()}\n\n{marker(recorded, mr.provider)}\n")
        except Exception as exc:
            failed, _ = _failed("", exc, mr)
            if failed.state is PostState.REFUSED:
                raise
            return PublishOutcome(
                "", "", None, (), note_state=failed.state, note_reason=failed.reason,
            )
        return PublishOutcome(
            provider_note_id=note.provider_note_id,
            author_username=note.author_username,
            published_at_seconds=_seconds(note),
            recorded=recorded,
            note_state=PostState.POSTED,
        )

    async def _judge(
        self, change: Change, drafts: tuple[LineCommentDraft, ...],
    ) -> tuple[list[_Placed], str]:
        """Where each line comment hangs, read from the STORED review, and the commit that
        review judged — or a refusal. No forge call is made: none is needed to say that
        the page asks for something the stored review does not hold."""
        if self._reviews is None:
            raise CannotPlaceLines(
                "this review-service was started without a reader of stored reviews, so it "
                "can publish a note but cannot place a comment on a line",
            )
        answer = await self._reviews.read(
            project_id=change.project_id, repo_id=change.repo_id, branch=change.branch,
        )
        if answer.state is None:
            if answer.unavailable_reason and answer.transient:
                raise CannotPlaceLines(
                    f"the review of {change.branch} could not be read, so no comment was "
                    f"placed: {answer.unavailable_reason}",
                    transient=True,
                )
            # Nobody reviewed the line, or the graph cannot say anything about it that
            # asking again would change: either way there is no stored review to place by.
            why = f": {answer.unavailable_reason}" if answer.unavailable_reason else ""
            raise CannotPlaceLines(
                f"there is no stored review of {change.branch} to place comments by{why}",
            )
        state = answer.state
        reviewed_sha = state.coverage.reviewed_sha
        if not reviewed_sha:
            raise CannotPlaceLines(
                "the review did not record which commit it judged, so its lines cannot be "
                "placed on the merge request — review again, or publish in a note",
            )
        by_fingerprint = {f.fingerprint: f for f in state.findings if f.fingerprint}
        return (
            [_placed(d, by_fingerprint.get(d.fingerprint), change.branch) for d in drafts],
            reviewed_sha,
        )

    async def _ready_to_place(self, mr: MergeRequest, reviewed_sha: str) -> ForgeMergeRequest:
        """The merge request, if it still shows the commit the review judged — or a refusal.

        Read under the lock and last before the first write: the head is the one fact
        that can move under the page.
        """
        forge = forge_provider(mr.provider)
        forge_mr = await self._mr_state(mr)
        if not _same_commit(forge_mr.head_sha, reviewed_sha):
            raise CannotPlaceLines(
                f"{forge.change_sigil}{forge_mr.number} has commits the review "
                f"has not seen (reviewed at "
                f"{reviewed_sha[:8]}, now at {forge_mr.head_sha[:8] or 'an unknown head'}); "
                f"nothing was posted — review again to place comments on lines, or publish "
                f"them in a note",
            )
        refs = forge_mr.diff_refs
        if forge.places_line_comments_by_diff_refs and (
            refs is None or refs.absent_because
            or not (refs.base_sha and refs.start_sha and refs.head_sha)
        ):
            why = (refs.absent_because if refs is not None else "") or "they were not in its answer"
            raise CannotPlaceLines(
                f"{forge.display_name} did not give the commits a line comment is placed by: {why}",
            )
        return forge_mr

    async def _post(
        self,
        mr: MergeRequest,
        forge_mr: ForgeMergeRequest,
        placed: list[_Placed],
        body: str,
        recorded: tuple[str, ...],
    ) -> PublishOutcome:
        """One call per comment, then the note; a failure becomes the outcome it is."""
        refs = forge_mr.diff_refs
        head = (refs.head_sha if refs is not None and refs.head_sha else "") or forge_mr.head_sha
        outcomes: list[LineCommentOutcome] = []
        stopped = ""
        for item in placed:
            fp = item.draft.fingerprint
            if stopped:
                outcomes.append(LineCommentOutcome(fp, PostState.NOT_ATTEMPTED, reason=stopped))
                continue
            request = CreateMrLineCommentRequest(
                user_id=mr.user_id, provider=mr.provider,
                provider_repo_id=mr.provider_repo_id, provider_mr_id=mr.provider_mr_id,
                body=f"{item.draft.body.rstrip()}\n\n{marker((fp,), mr.provider)}\n",
                path=item.path, new_line=item.line,
                base_sha=refs.base_sha if refs is not None else "",
                start_sha=refs.start_sha if refs is not None else "",
                head_sha=head,
            )
            try:
                note = await self._create_line(mr, request)
            except Exception as exc:  # noqa: BLE001 - every failure here is an outcome
                outcome, stopped = _failed(fp, exc, mr)
                outcomes.append(outcome)
                continue
            outcomes.append(LineCommentOutcome(
                fp, PostState.POSTED, provider_note_id=note.provider_note_id,
                published_at_seconds=_seconds(note),
            ))

        lines = tuple(outcomes)
        if not recorded:
            return PublishOutcome("", "", None, (), line_comments=lines)
        if stopped:
            return PublishOutcome(
                "", "", None, (), line_comments=lines,
                note_state=PostState.NOT_ATTEMPTED, note_reason=stopped,
            )
        try:
            note = await self._create(mr, f"{body.rstrip()}\n\n{marker(recorded, mr.provider)}\n")
        except Exception as exc:  # noqa: BLE001 - the comments above stand; say what the note did
            failed, _ = _failed("", exc, mr)
            return PublishOutcome(
                "", "", None, (), line_comments=lines,
                note_state=failed.state, note_reason=failed.reason,
            )
        return PublishOutcome(
            provider_note_id=note.provider_note_id,
            author_username=note.author_username,
            published_at_seconds=_seconds(note),
            recorded=recorded,
            line_comments=lines,
            note_state=PostState.POSTED,
        )

    # --- the two forge calls, the only places a breaker sees ------------------

    @circuit_breaker("review.forge", fail_max=5, reset_timeout=30.0)
    @retry_with_backoff(max_attempts=3, retry_if=is_upstream_fault_or_connection_error)
    async def _notes(self, mr: MergeRequest) -> Sequence[ForgeMrNote]:
        # A plain unary read with no budget anywhere in its path: the generic
        # transport deadline is the liveness guard (case 1 of the budgeted-RPC
        # rule). Retried: repeating a read costs a round trip.
        response = await self._forge.list_mr_notes(ListMrNotesRequest(
            user_id=mr.user_id, provider=mr.provider,
            provider_repo_id=mr.provider_repo_id, provider_mr_id=mr.provider_mr_id,
        ))
        return response.notes

    @circuit_breaker("review.forge", fail_max=5, reset_timeout=30.0)
    @retry_with_backoff(max_attempts=3, retry_if=is_upstream_fault_or_connection_error)
    async def _mr_state(self, mr: MergeRequest) -> ForgeMergeRequest:
        # A read, retried for `_notes`' reason: the merge request's head and the
        # commits a line comment is placed by, from the forge's DETAIL answer.
        response = await self._forge.get_mr_state(GetMrStateRequest(
            user_id=mr.user_id, provider=mr.provider,
            provider_repo_id=mr.provider_repo_id, provider_mr_id=mr.provider_mr_id,
        ))
        return response.mr or ForgeMergeRequest()

    @circuit_breaker("review.forge", fail_max=5, reset_timeout=30.0)
    async def _create_line(
        self, mr: MergeRequest, request: CreateMrLineCommentRequest,
    ) -> ForgeMrNote:
        # NOT retried, for `_create`'s reason: a line comment is a POST too.
        response = await self._forge.create_mr_line_comment(request)
        logger.info(
            "published a review finding on %s:%d of %s MR %s as note %s",
            request.path, request.new_line, mr.provider, mr.provider_mr_id,
            response.note.provider_note_id,
        )
        return response.note

    @circuit_breaker("review.forge", fail_max=5, reset_timeout=30.0)
    async def _create(self, mr: MergeRequest, body: str) -> ForgeMrNote:
        # NOT retried: POST creates, the forge has no idempotency key on a note,
        # and a second attempt after a lost reply is exactly the duplicate this
        # module exists to prevent. The next press reads the journal instead.
        response = await self._forge.create_mr_note(CreateMrNoteRequest(
            user_id=mr.user_id, provider=mr.provider,
            provider_repo_id=mr.provider_repo_id, provider_mr_id=mr.provider_mr_id,
            body=body,
        ))
        logger.info(
            "published review findings into %s MR %s as note %s",
            mr.provider, mr.provider_mr_id, response.note.provider_note_id,
        )
        return response.note


def _refuse_malformed(
    body: str,
    recorded: tuple[str, ...],
    drafts: tuple[LineCommentDraft, ...],
    change: Change | None,
) -> None:
    """Everything the caller could have got wrong, refused before anything is read."""
    if not body.strip() and not recorded and not drafts:
        raise ValueError("there is nothing to publish: no note and no line comment")
    if body.strip() and not recorded:
        raise ValueError(
            "a publication names at least one finding — a note naming none could never "
            "be recognised again, so it would be published blind",
        )
    if recorded and not body.strip():
        raise ValueError("there is nothing to publish: the note body is empty")
    every = [*recorded, *(d.fingerprint for d in drafts)]
    if any(not _FINGERPRINT.fullmatch(fp) for fp in every):
        raise ValueError(
            "a finding fingerprint is lowercase hex; anything else could break the "
            "marker the merge request is read back by",
        )
    if len(set(every)) != len(every):
        raise ValueError(
            "a finding is published once — in the note or on its line, never both or twice",
        )
    if any(not d.body.strip() for d in drafts):
        raise ValueError("a line comment's body is empty — there is nothing to hang on the line")
    if drafts and change is None:
        raise ValueError(
            "line comments are placed by the stored review of one change — say which "
            "change (project, repository, branch)",
        )


def _placed(draft: LineCommentDraft, finding: ReviewFinding | None, branch: str) -> _Placed:
    """The added line the STORED review puts this finding on — or why there is none.

    A refusal here is the caller's to fix, so it is a ``ValueError``: a page older
    than the run that replaced the finding, a finding a person set aside, or one the
    placement rule keeps off lines (`domain/line_placement.py`).
    """
    short = draft.fingerprint[:12]
    if finding is None:
        raise ValueError(
            f"finding {short} is not in the stored review of {branch} — reload the page "
            f"to see what the review raises now",
        )
    if finding.dismissal is not None:
        raise ValueError(
            f"finding {short} was marked not an issue on this change, so it is not published",
        )
    place = line_place(finding)
    if place is None or place.line is None:
        raise ValueError(
            f"finding {short} cannot go on a line: {not_on_a_line_because(finding)}",
        )
    return _Placed(draft=draft, path=place.file_path, line=place.line)


def _same_commit(a: str, b: str) -> bool:
    """Whether two commit ids name one commit, tolerating one being abbreviated.

    The page asks the same question to decide what to OFFER (`sameCommit` in
    `ui/src/features/review/lib/merge-check.ts`); this answer decides what is POSTED.
    """
    x, y = a.strip().lower(), b.strip().lower()
    if not x or not y:
        return False
    if len(x) == len(y):
        return x == y
    return min(len(x), len(y)) >= 7 and (x.startswith(y) or y.startswith(x))  # noqa: PLR2004


def _failed(fingerprint: str, exc: Exception, mr: MergeRequest) -> tuple[LineCommentOutcome, str]:
    """A failed post as the outcome it is, and whether the rest must stop.

    REFUSED only on the forge's own "no" — nothing was created, and the calls after
    it are unaffected. An open breaker never sent the request: NOT_ATTEMPTED. Anything
    else cannot say whether the comment landed: UNCONFIRMED, and the rest stop,
    because posting past an unknown is how a finding gets published twice.
    """
    if isinstance(exc, GRPCError) and exc.status in _REFUSED:
        logger.info(
            "the forge refused a review comment on %s MR %s: %s",
            mr.provider, mr.provider_mr_id, exc.message,
        )
        return (
            LineCommentOutcome(
                fingerprint, PostState.REFUSED,
                reason=str(exc.message or exc.status.name.lower()),
            ),
            "",
        )
    stop = (
        "an earlier comment could not be confirmed, so the rest were not sent — read the "
        "merge request, then publish what it does not hold"
    )
    if is_circuit_open(exc):
        logger.warning(
            "a review comment on %s MR %s was not sent: the forge breaker is open",
            mr.provider, mr.provider_mr_id, exc_info=exc,
        )
        return (
            LineCommentOutcome(
                fingerprint, PostState.NOT_ATTEMPTED,
                reason="the forge has been failing, so it was not asked; nothing was sent",
            ),
            stop,
        )
    logger.warning(
        "a review comment on %s MR %s could not be confirmed",
        mr.provider, mr.provider_mr_id, exc_info=exc,
    )
    what = exc.message if isinstance(exc, GRPCError) else f"{type(exc).__name__}: {exc}"
    return (
        LineCommentOutcome(
            fingerprint, PostState.UNCONFIRMED,
            reason=(
                f"the forge did not confirm it ({what}); it may have landed — the merge "
                f"request's own notes will say"
            ),
        ),
        stop,
    )


__all__ = [
    "AlreadyPublished",
    "CannotPlaceLines",
    "Change",
    "ForgeNotes",
    "LineCommentDraft",
    "LineCommentOutcome",
    "MergeRequest",
    "PostState",
    "PublishOutcome",
    "Published",
    "Publisher",
    "StoredReviews",
    "marker",
    "published_in",
]
