"""The knowledge review journal and the verdicts not applied on the wire (ADR-195 §6, KC-2.7, KC-2.19, KR-32)."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class ClaimStateView(BaseModel):
    """A position's state — what a delta saw before or after, or what a reader is shown: what review
    found about the entry on the line, never a restatement of it."""

    kind: str = Field(
        description='"code_description" | "decision" | "measurement" — "" for a position a pair task '
                    "wrote, which checked no code.",
    )
    verified_commit: str
    diverges_since: str = Field(description="The commit the code was found to diverge at; empty — it does not.")
    divergence: str = Field(description="What the reviewer found the code doing instead.")
    measured_at: str
    code_committed_at: str
    written_at: str
    archived_at: str
    archive_reason: str
    model: str
    review_run: str


class PersonView(BaseModel):
    id: str
    email: str
    name: str


class ClaimDeltaView(BaseModel):
    fqn: str
    op: str = Field(description='"add" | "change" | "retire" | "undo" | "held" — a verdict nothing applied (KR-32).')
    entry_fqn: str
    entry_title: str
    line_fqn: str
    repo_id: str
    branch: str
    claim_fqn: str
    before: ClaimStateView | None = Field(description="Null — no position before (an add).")
    after: ClaimStateView | None = Field(description="Null — no position after (an undone add).")
    verdict: dict[str, Any] = Field(description="The reviewer's verdict object; {} for an undo.")
    request_fqn: str
    applied_at: str
    applied_by: PersonView | None = Field(description="Null — the applier, on its own.")
    undoes: str
    undone_at: str
    undone_by: str
    tier: str = Field(
        description=(
            'Which tier of the review answered the verdict this row applied — "short" or '
            '"agent" (KR-8). Empty: nothing is said, because the worker that answered '
            'predates the field.'
        ),
    )
    held_because: list[str] = Field(
        default_factory=list,
        description="Why a held row's verdict was not applied — its second opinion's words (KR-32); empty otherwise.",
    )


class ClaimDeltaPage(BaseModel):
    deltas: list[ClaimDeltaView]
    total: int
    has_more: bool
    offset: int


class ProposalView(BaseModel):
    request_fqn: str
    entry_fqn: str
    entry_title: str
    line_fqn: str
    repo_id: str
    branch: str
    verdict: dict[str, Any]
    answered_at: str
    model: str
    confirmed_by: list[str]
    checked_sha: str
    application: str = Field(
        description='"held" | "undone" | "" — not judged yet; a row from before KR-32 may say "proposed", '
                    "which is held.",
    )
    held_because: list[str] = Field(
        description="Why it is held: its second opinion did not confirm it. Nobody applies it.",
    )
    task: str = Field(description='"code" | "pair".')
    other_entry_fqn: str = Field(description="A pair task's other entry; empty for a code task.")
    other_entry_title: str
    tier: str = Field(
        description=(
            'Which tier of the run answered it (KR-8): "short" — one model with no tools over the '
            'material the worker assembled; "agent" — the model in the checkout with the read-only '
            "tools. Empty — a verdict answered before the field existed."
        ),
    )


class ProposalPage(BaseModel):
    proposals: list[ProposalView]
    total: int
    has_more: bool
    offset: int


class RequestReviewsBody(BaseModel):
    """The entries a person wants reviewed now, first and outside the budget (R-KR-53)."""

    # The cap is graph-service's (`claim_review_queue.REQUESTED_REVIEWS_MAX`, 1 000): more is refused
    # there with its own sentence. 1 000 full fqns are about 100 KB — far below
    # `client_max_body_size 300m` in `ui/nginx-server-common.conf`.
    entry_fqns: list[str] = Field(min_length=1, description="Full fqns of the entries to review.")


class RequestedReviewsResult(BaseModel):
    requested: list[str] = Field(description="The named entries whose open requests now go first, outside the budget.")
    not_waiting: list[str] = Field(
        description="The named entries no review waits for — answered, closed or never raised. Nothing was raised.",
    )
    not_checked_by_code: list[str] = Field(
        default_factory=list,
        description=(
            "The named entries whose only standing review is a code task on a decision or a "
            "measurement — the code says nothing about either (R-KR-58), so nothing was hurried "
            "and the sweep closes the request with its cause."
        ),
    )


class RequestedCalibrationResult(BaseModel):
    """What a person's ask for the project's measurement now reached (R-KR-20, R-KR-53)."""

    calibration_fqn: str = Field(
        description="The running set asked for; empty — the project has none, and nothing was asked.",
    )
    probes: int = Field(description="Its probes still waiting, now taken outside the daily budget.")
    requested_by: str = Field(description="The first asker, kept whoever asks again.")
    requested_at: str = Field(description="When the first asker asked (ISO-8601 UTC).")


class UndoDeltaBody(BaseModel):
    delta_fqn: str = Field(min_length=1)


class UndoDeltaResult(BaseModel):
    undone_by: str


class EntryMarksQuery(BaseModel):
    """The entries a session was shown whole, and the line its reader reads (KC-4.1)."""

    branch: str = Field("", description="The reader's branch, as its working tree reports it.")
    repo_id: str = Field("", description="Empty — the branch is read in every repository that has it.")
    # The cap is graph-service's (`claim_delivery.ENTRY_MARKS_ASKED_MAX`, 10 000): more is refused there
    # with its own sentence. 10 000 full fqns are under 1 MB — far below `client_max_body_size 300m`
    # in `ui/nginx-server-common.conf`.
    entry_fqns: list[str] = Field(default_factory=list, description="Full fqns, newest first.")


class EntryMarkRelationView(BaseModel):
    fqn: str
    title: str
    reason: str = Field("", description="Why, in the declaring author's words; empty for review's relations.")


class EntryMarkView(BaseModel):
    entry_fqn: str
    title: str
    mark: str = Field(
        description='"outdated" | "code_diverges" | "superseded" — review\'s label, or "superseded" when only '
                    "an author's declaration marks the entry.",
    )
    commit: str = Field(description="The commit at which the code was found to diverge; empty for a replaced entry.")
    divergence: str = Field(description="What review found the code doing instead.")
    of_earlier_text: bool | None = Field(
        description="The mark was set on an earlier text of the entry; null — not judged.",
    )
    replaced_by: list[EntryMarkRelationView] = Field(description="Entries whose positions replace this one (review).")
    declared_replaced_by: list[EntryMarkRelationView] = Field(
        description="Entries an author declared replace this one (supersede_knowledge), with the reason.",
    )


class EntryMarksPage(BaseModel):
    marks: list[EntryMarkView] = Field(description="In the order the entries were named.")
    visible: int = Field(description="How many of the named entries the caller may see.")


class EntryClaimsQuery(BaseModel):
    """The entries a screen names by title, and the line its reader reads them on (KR-47)."""

    branch: str = Field(
        "", description="The reader's branch, as the Knowledge listing reads it; empty — the default view.",
    )
    repo_id: str = Field("", description="Empty — the branch is read in every repository that has it.")
    # The cap is graph-service's (`claim_delivery.ENTRY_MARKS_ASKED_MAX`, 10 000): more is refused there
    # with its own sentence.
    entry_fqns: list[str] = Field(default_factory=list, description="Full fqns of the entries the screen names.")


class EntryClaimsPage(BaseModel):
    # Each claim passes through whole: it is the listing's `KnowledgeItem.claim`, the same producer
    # (`claim_delivery.claim_payload`), and the page draws it with the same badges.
    claims: dict[str, dict[str, Any]] = Field(
        description="Each seen entry that holds a position on the reader's line, by fqn, as the listing's `claim`.",
    )
    visible: int = Field(description="How many of the named entries the caller may see.")
