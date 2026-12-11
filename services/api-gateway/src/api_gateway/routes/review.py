"""Review, over REST: state that is read, and runs that are dispatched.

Thin by construction: the RBAC gate, the path arguments and the JSON shape. Which
of the three answers a line has, what a coverage means and whether "no findings"
may be claimed all live in review-service, which owns the overlay.

## Two shapes on this router, and which routes have which

``review-state`` and ``review-queue`` answer from stored state, so they answer in
the call. ``review-run`` DISPATCHES: it hands back a run id and the answer is
collected from ``review-runs/{run_id}``, because a run may call a model once per
group and every proxy on that road caps a held connection well below the budget.
``review-supplied-diff`` dispatches too, since 2026-09-10: it waited until a real
run produced four findings the caller never received, because the gateway answered
at 61 672 ms and the caller had given up at 60 000. **No route on this file
derives a transport deadline from a run budget any more**, and that is a property
worth stating rather than a gap — the generic default is the right liveness guard
on a call that dispatches, and the wrong second cap on one that waits.

The rest of this docstring is about the READ shape, which is where the fields
this hop can silently drop live.

## There is NO `reviewed` boolean, and its absence is the design

`GetReviewStateResponse` carries `optional Coverage` because **presence is the
answer**, and a `bool ever_reviewed` beside it was rejected on the wire for one
reason: two fields obliged to agree are two fields that can disagree, unreportably.
Adding that boolean HERE would reintroduce it at the last hop, where the reader
can still be misled::

    coverage present, reason ""      a run happened; empty findings means clean
    coverage absent,  reason ""      nobody has looked
    coverage absent,  reason "..."   we could not tell

JSON expresses absence as well as proto3 does, so the shape crosses unchanged.

## `rate` may be null, and null is the answer

A share over an empty denominator is not a small number. Declaring it `float`
would let pydantic invent a zero at exactly the hop this project has lost fields
to before.

## What is deliberately NOT forwarded, and why each omission is a DECISION

The schema is derived from what the PRODUCER sets, not from what the proto
message can hold. `GetReviewStateResponse` is built by two paths and this route
reads one of them, so most of the message's fields are never touched here:

``grouping`` / ``placement``
    `graph_reader` leaves both `None` on purpose — they are per-RUN facts and
    nothing stores them — so the servicer emits zeros with the shares absent.
    Forwarding `{grouped_units: 0, lone_units: 0, lone_share: null}` would put
    two counters on this surface whose only producer cannot move them: zero
    forever, and indistinguishable from "every unit was grouped". The nulls
    would be the sole honest part of the object.

``severity`` / ``category`` / ``suggestion`` / ``reasoning``
    **Carried since 2026-09-02.** This paragraph used to list them among the
    omitted, and the reason it gave — "each would arrive as its proto default" —
    was true of the state it described and is now history:

        WAS   domain ReviewFinding   rule, judgement, places, lost_its_places
              _finding_to_proto      those, plus was_placed, comment_form
              proto ReviewFinding    those five, plus EIGHT nothing set

    (`lost_its_places` and `was_placed` are gone since ADR-171: a finding cannot lose
    its places, and why one has none is its cause — see ``unplaceable`` below.)

    `reply.RawFinding` had always carried the four off the model's reply, and
    `author_finding` had always stored them as node properties; what was missing
    was a field on the domain finding and a projection that asked. Both roads now
    produce them, so this schema declares them — the hop this file exists to keep
    honest works in the other direction too, and a field a producer returns that
    the schema does not name is dropped in silence.

    ``severity`` arrives as a STRING and empty means ungraded, never `info`. The
    proto enum's `UNSPECIFIED` is a real third state: a finding read back from a
    row with no grade was never graded, which is a different fact from the lowest
    grade a model can assign — and the feed sorts by this scale.

``kind`` / ``fingerprint_unusable_reason``
    Still omitted, and still for the original reason: each would arrive as its
    proto default from a producer that sets nothing, which reads as measured and
    empty rather than as a field this RPC does not carry.

``unplaceable``
    SET by the read path since ADR-171, and withheld here by decision. A person reads
    why a finding has no place as the cause's own sentence, `not_on_a_line_because`,
    which review-service composes FROM this cause. Forwarding the enum as well would
    invite the page to compose a sentence of its own — how the page, the publish window
    and the merge request came to explain every such finding as "the files no longer
    differ from the base", a cause none of them had. The gate names it
    (`WITHHELD_FROM_A_FINDING` in `test_a_review_state_survives_the_gateway.py`).

``fingerprint`` / ``second_pass``
    Declared since 2026-09-23, when the read path began to set them — the
    publisher keys its journal by the first and asks a person before publishing
    on anything but a "performed" second. Named here because this is the file the
    note above said would have to grow the key in the same change, and it did.

The omission is stated here rather than left to read as an oversight. Should the
read path ever start storing the remaining two, this is the file that has to
grow the key in the same change.

## The runtime drop detector does NOT cover this route, by construction

`response_fidelity` wraps every route carrying a `response_model` and compares the
keys a handler RETURNED against the keys the model declares. It can only do that
for a `dict`: its check is `isinstance(result, dict)`, and this handler returns a
`ReviewStateResponse`. Measured on the assembled app — this route is `watched`
(wrapped, the model has fields) and contributes nothing to `routes_observable`,
which stands at 69 with and without it.

So the panel's silence about this route means "it cannot report", not "it lost
nothing". What actually guards the hop is the producer-derived gate in
`tests/unit/api_gateway/routes/test_a_review_state_survives_the_gateway.py`, which
executes review-service's real `_to_proto` and asserts every key it SET is
declared here. Returning a dict to buy runtime coverage would trade a typed
contract for a detector, and the gate is the stronger of the two: it runs on
every commit rather than on whatever traffic happened to arrive.
"""
from __future__ import annotations

import logging

from ai_council_proto.ai_council.orchestrator.v1 import (
    ResolveReviewBasesRequest,
)
from ai_council_proto.ai_council.review.v1 import (
    AgentWorkQueue,
    CommentForm,
    DismissFindingRequest,
    FindingDismissal,
    GetKnowledgeReviewSettingsRequest,
    GetReviewRunRequest,
    GetReviewSettingsRequest,
    GetReviewStateRequest,
    GetTicketDistillSettingsRequest,
    KnowledgeReviewSettingsResponse,
    LineComment,
    ListPublishedFindingsRequest,
    ListReviewedLinesRequest,
    MergeRequestAddress,
    PublishFindingsRequest,
    RestoreFindingRequest,
    ReviewBranchRequest,
    ReviewDiffFile,
    ReviewDiffHunk,
    ReviewFinding,
    ReviewSettingsResponse,
    ReviewSuppliedDiffRequest,
    RunReviewRequest,
    SetKnowledgeReviewSettingsRequest,
    SetReviewSettingsRequest,
    SetTicketDistillSettingsRequest,
    TicketDistillSettingsResponse,
)
from ai_council_proto.ai_council.review.v1 import (
    PostState as ProtoPostState,
)
from ai_council_proto.ai_council.review.v1 import (
    ReviewNotStarted as ProtoReviewNotStarted,
)
from ai_council_proto.ai_council.review.v1 import (
    ReviewRunState as ProtoReviewRunState,
)
from ai_council_proto.ai_council.review.v1 import (
    SecondPassOutcome as ProtoSecondPassOutcome,
)
from ai_council_shared.grpc_client import deadline_for_budget
from ai_council_shared.review_findings import severity_name
from ai_council_shared.review_material import resolve_bases_wait_seconds
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from grpclib import GRPCError
from pydantic import BaseModel, ConfigDict, Field, model_validator

from api_gateway.dependencies import require_project_permission
from api_gateway.grpc_errors import grpc_error_to_http
from api_gateway.grpc_retry import retry_idempotent_grpc
from api_gateway.routes.review_activity import ReviewActivitySchema, review_activity

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/projects", tags=["review"])

#: Gated PER ROUTE, not at the include site, and the difference is a
#: misconfiguration trap rather than a style choice.
#:
#: This router stopped being single-action the moment `RunReview` existed. Had the
#: include kept its `view` gate, a run route inside it would require `view` AND
#: `run` — so a role granted exactly `review:run` (with `view` left undefined and
#: therefore denied by the lattice) could not start a review. `conventions` and
#: `knowledge` are gated this way for the same reason.
#:
#: Existence-hiding survives the move: `require_project_permission` itself
#: resolves the project and answers 404 for a missing or cross-company one BEFORE
#: it checks any permission, so taking the gate off the include opens nothing.
_view = Depends(require_project_permission("review", "view"))
#: Separate from `view` on purpose: starting a run spends model time on somebody's
#: behalf. `publish` is the third grant for the same reason — it writes into
#: somebody's merge request.
_run = Depends(require_project_permission("review", "run"))
#: Writing a finding where the author's colleagues read it. Irreversible from
#: Council's side: no forge offers a way to unsay a comment, and the catalog has
#: carried this action since step 0 with nothing able to spend it.
_publish = Depends(require_project_permission("review", "publish"))
#: Marking a finding "not an issue" on its change (ADR-162). It changes what every
#: reader of the change sees — the finding stops counting against merging and stops
#: being offered for publication — so it is its own grant, as `publish` is.
_dismiss = Depends(require_project_permission("review", "dismiss"))
#: Configuring code review on this project — here, choosing its reviewer (ADR-165).
#: The grant of the Auto-review switch (`PUT /projects/{id}/mr-watch`), and for the
#: same reason: a new model or language re-reviews every file on the next run, so
#: the choice spends model time for everyone who starts one.
_edit = Depends(require_project_permission("review", "edit"))
#: How the project's TICKETS are distilled into knowledge (KC-2.18) answers to the tickets
#: feature, not to the review: who may read and change the project's tickets decides how they
#: are distilled.
_tickets_view = Depends(require_project_permission("tickets", "view"))
_tickets_edit = Depends(require_project_permission("tickets", "edit"))


def _severity(value: object) -> str:
    """A grade in the PRODUCT's vocabulary, or the empty string for ungraded.

    Delegates: the conversion lives in `ai_council_shared.severity` because the
    MCP review tool renders the same field for an AGENT, and two implementations
    of one idea let two surfaces disagree about the same finding. Kept as a
    named local so the reason a route needs it stays readable here.
    """
    return severity_name(value)


def _comment_form(value: object) -> str:
    """A proto enum as its NAME, not its ordinal.

    An integer on this surface is a number whose meaning lives in a file the
    reader does not have, and renumbering the enum would silently change what
    every stored response means.

    `==` on the value, never `is` on the member: betterproto leaves an ASSIGNED
    enum field as a raw `int` and a DEFAULTED one as the Enum member, so identity
    comparison is true exactly where nobody set the field (AF-228).
    """
    for member in CommentForm:
        if member.value == int(value):  # type: ignore[call-overload]
            return str(member.name)
    return str(CommentForm.UNSPECIFIED.name)


def _not_started(value: object) -> str:
    """Who repairs a refusal, as the enum's NAME — or EMPTY when nobody has to.

    Empty, not `UNSPECIFIED`: the unset value is what a started run carries, and
    what a review-service older than this field sends beside its sentence. The page
    branches on the names it knows and reads the sentence for everything else, so
    printing a member name for "nothing to repair" would hand it a refusal nobody
    minted. Read off the generated enum like `_run_state`, so a value added to the
    proto reaches the browser without this function being opened.
    """
    for member in ProtoReviewNotStarted:
        if member.value == int(value):  # type: ignore[call-overload]
            return "" if member.value == 0 else str(member.name)
    return ""


def _run_state(value: object) -> str:
    """Where a dispatched run stands, as the enum's NAME.

    The states are the whole point of the poll route, and the expensive
    confusion is between `UNKNOWN` and `RUNNING`: a caller that reads the first
    as the second waits forever, and one that reads the second as the first pays
    for the entire review again. An ordinal on this surface would put that
    distinction in a file the reader does not have.

    The member list is NOT restated here — the loop below reads whatever the
    generated enum carries, so a state added to the proto reaches the browser
    without this function being opened. That is what makes the browser's own
    constants the place a new state can go missing, and why
    `tests/unit/test_contracts/test_every_run_state_reaches_the_screen.py`
    derives them from the proto rather than listing them.

    `UNSPECIFIED` cannot arrive from review-service — `_PROTO_STATE` there has no
    member that produces it, and an absent record answers `UNKNOWN` on purpose —
    so it is not special-cased into anything friendlier. Reaching it would mean
    the wire carries a state nobody minted, and the honest report of that is the
    name itself.

    `==` on the value, never `is` on the member: betterproto leaves an ASSIGNED
    enum field as a raw `int` and a DEFAULTED one as the Enum member, so identity
    comparison is true exactly where nobody set the field (AF-228).
    """
    for member in ProtoReviewRunState:
        if member.value == int(value):  # type: ignore[call-overload]
            return str(member.name)
    return str(ProtoReviewRunState.UNSPECIFIED.name)


class PlaceSchema(BaseModel):
    """Where to look. ``line`` is null for a finding about a package — 650 such
    findings already exist in this graph, and a zero would be a line number
    nobody recorded."""

    file_path: str
    line: int | None = None


class ExcerptLineSchema(BaseModel):
    """One line of the code a finding was placed on, without its diff marker."""

    text: str
    #: Whether the change added this line, as against a context line.
    added: bool = False


class ExcerptSchema(BaseModel):
    """The code a finding was placed on: new-side lines of the hunk its quote was in.

    Line ``i`` is ``start_line + i``. ``focus_first``..``focus_last`` are the quoted
    lines; ``omitted`` counts quoted lines beyond what was kept (ADR-160).
    """

    start_line: int
    lines: list[ExcerptLineSchema] = Field(default_factory=list)
    focus_first: int
    focus_last: int
    omitted: int = 0


class DismissalSchema(BaseModel):
    """A person's "not an issue" on one finding of one change (ADR-162).

    ``dismissed_by`` is the user id — what a page compares with the viewer to say
    "you"; ``dismissed_by_name`` is what they were signed in as when they marked it.
    ``dismissed_at`` is ISO-8601 UTC, EMPTY when not recorded — never "now".

    The snapshot (``title`` .. ``line``) is filled for a mark whose finding the review
    no longer raises — it is then the only description of what was marked — and left
    empty on a finding's own mark, where the finding describes itself.
    """

    fingerprint: str
    dismissed_by: str = ""
    dismissed_by_name: str = ""
    dismissed_at: str = ""
    title: str = ""
    category: str = ""
    #: EMPTY means ungraded, never `info` — the scale the findings use.
    severity: str = ""
    file_path: str = ""
    line: int | None = None


def _mark(mark: FindingDismissal) -> DismissalSchema:
    return DismissalSchema(
        fingerprint=mark.fingerprint,
        dismissed_by=mark.dismissed_by,
        dismissed_by_name=mark.dismissed_by_name,
        dismissed_at=mark.dismissed_at,
        title=mark.title,
        category=mark.category,
        severity=_severity(mark.severity),
        file_path=mark.file_path,
        # Absent stays absent: betterproto renders an unset optional as None.
        line=mark.line,
    )


class FindingSchema(BaseModel):
    """One judgement, and the places it points at.

    A finding with no places says why in ``not_on_a_line_because`` — the cause's own
    sentence, composed in review-service (ADR-171). Nothing here derives a reason from
    an empty list: that is the second implementation the sentence exists to prevent.
    """

    rule: str
    judgement: str
    places: list[PlaceSchema] = Field(default_factory=list)
    comment_form: str = ""
    #: The project rule the finding breaks (address and name), when the reviewer named one its
    #: call was given; both empty otherwise. ``rule`` is the finding's kind, not this.
    violates_fqn: str = ""
    violates_name: str = ""

    #: What the model said ABOUT the judgement. ``severity`` is a string on this
    #: surface and EMPTY means ungraded — never `info`, which is the lowest grade
    #: a model can assign. Folding the two would bury a finding nobody graded
    #: among the trivial ones on a feed that sorts by this scale.
    severity: str = ""
    category: str = ""
    suggestion: str = ""
    reasoning: str = ""

    #: WHICH finding this is across runs — what the publication journal is keyed
    #: by, so a second press can tell what the merge request already holds.
    fingerprint: str = ""
    #: The second pass that judged THIS finding: "performed", "not_performed",
    #: "skipped", or EMPTY when nothing recorded one. Only "performed" may be
    #: published without a person confirming it (design B7 rule 2).
    second_pass: str = ""
    #: The problem's name in the reviewer's words (ADR-160). EMPTY for a finding
    #: stored before titles were asked for; the screen then names it by its category.
    title: str = ""
    #: The code the finding was placed on. ``None`` for an unplaced finding and for
    #: one stored before excerpts were kept — no code rather than other code.
    excerpt: ExcerptSchema | None = None
    #: A person's "not an issue" on this finding of this change (ADR-162). ``None``
    #: when nobody marked it. The merge check and the publication plan leave a
    #: marked finding out; the screen lists it in its own section.
    dismissal: DismissalSchema | None = None
    #: Why this finding cannot hang on its line of the merge request; EMPTY when it
    #: can (ADR-162). The one rule the publisher applies too, so the page offers a
    #: line comment exactly where one will be accepted.
    not_on_a_line_because: str = ""


class RuleReachSchema(BaseModel):
    """How many selected units had rules to be judged against.

    Three counts rather than one, because `without_rules` (the project wrote no
    review rules — legitimate) and `unknown` (the rule set could not be read — a
    fault) are different facts, and one number would mean either.
    """

    with_rules: int
    without_rules: int
    unknown: int
    #: Units whose file has no node on the BASE, so no entity-scope rule COULD
    #: bind to one — orthogonal to the three above, and not a fourth bucket. The
    #: three sum to `selected`; this one does not join that sum, because a unit
    #: counted in `with_rules` (project-scope rules reach every file) can be
    #: counted here at the same time.
    #:
    #: Declared here because this schema is a FILTER: a key it does not name is
    #: dropped with no error and no failing test, and this gateway has lost four
    #: fields exactly that way. What would be lost here is the run's own
    #: statement that part of the rulebook was never reachable for those files —
    #: leaving "no entity rule applied because the file is new" indistinguishable
    #: from "the project has no rule for this".
    entity_rules_could_not_bind: int = 0


class CoverageSchema(BaseModel):
    """The five buckets and the verdict drawn from them.

    ``reasons`` crosses too: it is what separates "not reviewed because the run
    was stopped" from "not reviewed because the model refused", and a coverage
    without it can only say how many failed.
    """

    selected: int
    reused: int
    checked: int
    failed: int
    waived: int
    verdict: str
    reasons: dict[str, int] = Field(default_factory=dict)
    #: ``None`` over an empty denominator — see the module docstring.
    rate: float | None = None
    #: What the run had RULES to judge against, or ``None`` when it did not
    #: record it. Coverage says how much was looked at; this says what FOR — and
    #: an empty rulebook produces coverage identical to a real review, so a
    #: reader without this cannot tell a clean line from an unchecked one.
    rule_reach: RuleReachSchema | None = None
    #: Why ``rate`` is absent, when the answer is not "the selection was empty".
    #: Non-empty only on a run over a file list the CALLER composed, where the
    #: quotient is computable and meaningless: it would be a share of what the
    #: caller chose to send, published as a share of the change. Without this the
    #: two absences are the same bytes and say opposite things.
    unmeasurable_reason: str = ""
    #: The commit whose tree the reviewer judged, and the model that judged it
    #: (ADR-160). EMPTY when not recorded — a run stored before these existed, or a
    #: pre-commit review of uncommitted work, which judged no commit. A reader asking
    #: "is this review of the current head?" must then answer that it cannot tell.
    reviewed_sha: str = ""
    reviewer_model: str = ""
    #: Who ANSWERED, per the host worker's endpoint (ADR-166): units per model named.
    #: ``{}`` is "nobody named a model" — NOT "the chosen model answered"; a key other
    #: than ``reviewer_model`` is another model answering under its name.
    answered_by: dict[str, int] = Field(default_factory=dict)
    #: Where the reviewed change STARTS and the commit that merged it (ADR-169): the page
    #: shows ``reviewed_from_sha..reviewed_sha`` and, for a merged branch, "as merged in".
    #: EMPTY when not recorded — a run stored before these existed, or a caller's diff.
    reviewed_from_sha: str = ""
    merged_in_sha: str = ""
    #: Why the units NOT reused were judged instead, per reason (ADR-170). ``{}`` when every
    #: unit was reused or the stored review predates the field — ``reused == selected`` tells
    #: them apart — and always on a caller's diff, which reuses nothing by construction.
    rechecked_because: dict[str, int] = Field(default_factory=dict)


class ReviewStateResponse(BaseModel):
    """One of three answers, kept apart on the wire and here.

    Every key the producer sets is declared. A schema is a FILTER, and a field it
    does not name is dropped with no error and no failing test — which on this
    surface would turn "we could not tell" into "nobody has looked".
    """

    coverage: CoverageSchema | None = None
    unavailable_reason: str = ""
    findings: list[FindingSchema] = Field(default_factory=list)
    #: Marks on this line whose finding this review does not raise (ADR-162) — the
    #: reviewer stopped raising it, or raised it again in other words.
    unmatched_dismissals: list[DismissalSchema] = Field(default_factory=list)
    #: What is going on with this line's review right now (ADR-184): a run going and a
    #: person's request waiting for the analysis. ``None`` when review-service does not say.
    activity: ReviewActivitySchema | None = None


def _coverage(coverage: object) -> CoverageSchema | None:
    """Coverage on the wire, for BOTH routes.

    One implementation because two would drift, and the drift would be invisible:
    each copy looks right on its own, and the field one of them forgets is dropped
    with no error and no failing test — the hop that has eaten four fields in this
    repository already.

    Absent stays absent, twice over. `None` here is the tri-state's third answer,
    not an empty coverage; and `rate` is forwarded as it arrives, because
    betterproto renders an unset optional as `None` and coercing it would
    manufacture the very zero the tri-state exists to avoid.
    """
    if coverage is None:
        return None
    return CoverageSchema(
        selected=coverage.selected,  # type: ignore[attr-defined]
        reused=coverage.reused,  # type: ignore[attr-defined]
        checked=coverage.checked,  # type: ignore[attr-defined]
        failed=coverage.failed,  # type: ignore[attr-defined]
        waived=coverage.waived,  # type: ignore[attr-defined]
        verdict=coverage.verdict,  # type: ignore[attr-defined]
        reasons=dict(coverage.reasons),  # type: ignore[attr-defined]
        rate=coverage.rate,  # type: ignore[attr-defined]
        unmeasurable_reason=coverage.unmeasurable_reason,  # type: ignore[attr-defined]
        reviewed_sha=coverage.reviewed_sha,  # type: ignore[attr-defined]
        reviewer_model=coverage.reviewer_model,  # type: ignore[attr-defined]
        answered_by=dict(coverage.answered_by),  # type: ignore[attr-defined]
        reviewed_from_sha=coverage.reviewed_from_sha,  # type: ignore[attr-defined]
        merged_in_sha=coverage.merged_in_sha,  # type: ignore[attr-defined]
        rechecked_because=dict(coverage.rechecked_because),  # type: ignore[attr-defined]
        # Absent a THIRD time, and for the same reason: betterproto renders an
        # unset message as None, and building an empty RuleReachSchema here would
        # tell the reader "measured: no rules applied" about a run that measured
        # nothing of the kind.
        rule_reach=(
            None if getattr(coverage, "rule_reach", None) is None
            else RuleReachSchema(
                with_rules=coverage.rule_reach.with_rules,  # type: ignore[attr-defined]
                without_rules=coverage.rule_reach.without_rules,  # type: ignore[attr-defined]
                unknown=coverage.rule_reach.unknown,  # type: ignore[attr-defined]
                # Declared on the schema since it shipped and never ASSIGNED here
                # until 2026-09-09, so the wire carried the field's default: a run
                # that recorded 11 units no entity rule could bind to answered 0.
                # That is worse than dropping it — a dropped field is absent and
                # visible, a defaulted one arrives as a MEASUREMENT.
                entity_rules_could_not_bind=(
                    coverage.rule_reach.entity_rules_could_not_bind  # type: ignore[attr-defined]
                ),
            )
        ),
    )


def _finding(f: ReviewFinding) -> FindingSchema:
    return FindingSchema(
        rule=f.rule,
        judgement=f.judgement,
        violates_fqn=f.violates_fqn, violates_name=f.violates_name,
        places=[
            PlaceSchema(file_path=p.file_path, line=p.line)
            for p in f.places
        ],
        comment_form=_comment_form(f.comment_form),
        severity=_severity(f.severity),
        category=f.category, suggestion=f.suggestion, reasoning=f.reasoning,
        fingerprint=f.fingerprint,
        second_pass=_finding_pass(f.second_pass),
        title=f.title,
        # Absent stays absent: betterproto renders an unset optional message as
        # None, and an empty excerpt would say the code is zero lines long.
        excerpt=None if f.excerpt is None else ExcerptSchema(
            start_line=f.excerpt.start_line,
            lines=[
                ExcerptLineSchema(text=line.text, added=line.added)
                for line in f.excerpt.lines
            ],
            focus_first=f.excerpt.focus_first,
            focus_last=f.excerpt.focus_last,
            omitted=f.excerpt.omitted,
        ),
        dismissal=None if f.dismissal is None else _mark(f.dismissal),
        not_on_a_line_because=f.not_on_a_line_because,
    )


def _finding_pass(value: object) -> str:
    """The pass that judged a finding, as the name the run-level `outcome` uses.

    UNSPECIFIED — nothing recorded one — crosses as EMPTY, never as "skipped" or
    "unspecified": the reader asks a person before publishing on anything but
    "performed", and it must be able to say WHY — "not recorded" and "the pass was
    not asked" are different sentences.
    """
    name = ProtoSecondPassOutcome(value).name or ""
    return "" if name == "UNSPECIFIED" else name.lower()


@router.get(
    "/{project_id}/repos/{repo_id}/branches/{branch:path}/review-state",
    response_model=ReviewStateResponse,
    dependencies=[_view],
)
async def get_review_state(
    project_id: str,
    repo_id: str,
    branch: str,
    request: Request,
) -> ReviewStateResponse:
    """Read what review knows about one line of development.

    ``branch:path`` because a branch name legitimately contains slashes
    (`feat/x`), and a plain path parameter would match only its first segment —
    silently answering about a branch nobody asked for rather than refusing.
    """
    try:
        response = await retry_idempotent_grpc(
            lambda: request.app.state.grpc_pool.review.get_review_state(
                GetReviewStateRequest(
                    project_id=project_id, repo_id=repo_id, branch=branch,
                ),
            ),
        )
    except GRPCError as exc:
        # Mapped, never a blanket 500: an unaddressable request is the caller's
        # to fix, and review-service has already phrased it for a person.
        raise grpc_error_to_http(exc) from exc

    return ReviewStateResponse(
        coverage=_coverage(response.coverage),
        unavailable_reason=response.unavailable_reason,
        findings=[_finding(f) for f in response.findings],
        unmatched_dismissals=[_mark(m) for m in response.unmatched_dismissals],
        activity=review_activity(response.activity),
    )


class ReviewedLineSchema(BaseModel):
    """One QUEUE row: a line carrying review state, and how its findings grade.

    ``coverage`` is REQUIRED here while it is optional on
    :class:`ReviewStateResponse`, and the asymmetry is the design. There the
    absence is the answer ("nobody looked"); here the population is defined by
    the state existing, so an unreviewed line is not a row of blanks — it is not
    a row. A reader who assumes the two agree reads a short queue as "everything
    is clean" instead of "almost nothing was looked at".

    ``by_severity`` keys the EMPTY STRING for an ungraded finding, never
    ``info``: ``info`` is the lowest grade a model can assign, and folding the
    two buries a finding nobody graded among the trivial ones.
    """

    repo_id: str
    branch: str
    coverage: CoverageSchema
    #: OPEN findings only; a finding marked "not an issue" counts in
    #: ``dismissed_count`` instead (ADR-162), so the card grades a line the way the
    #: change's own page does.
    finding_count: int
    by_severity: dict[str, int] = Field(default_factory=dict)
    #: Empty when the producer did not record it — rendered as absence, never as
    #: "just now".
    updated_at: str = ""
    dismissed_count: int = 0


class ReviewQueueResponse(BaseModel):
    """The queue, its denominator, and the one reason it might be neither.

    Every key the producer sets is declared. A schema is a FILTER, and a field it
    does not name is dropped with no error and no failing test — the hop that has
    eaten four fields in this repository already.

    ``lines_total`` is ``None`` when it could not be counted, NEVER 0: the
    listing and the count are two reads, so one can fail beside a good listing,
    and a zero here would claim the project has no branches while a reviewed line
    sits in ``lines``.
    """

    lines: list[ReviewedLineSchema] = Field(default_factory=list)
    lines_total: int | None = None
    unavailable_reason: str = ""


@router.get(
    "/{project_id}/review-queue",
    response_model=ReviewQueueResponse,
    dependencies=[_view],
)
async def get_review_queue(
    project_id: str,
    request: Request,
) -> ReviewQueueResponse:
    """Every line of this project that review knows something about.

    ONE read, not a per-branch read repeated: measured 2026-09-02 on the live
    install, 2 lines carry review state against 4943 branches, so asking per
    branch would be 4943 requests to find 2 rows.

    An empty ``lines`` list is the ordinary answer of a project nobody has
    reviewed yet. That is why a failure becomes ``unavailable_reason`` instead —
    an empty list standing in for a failed read would report a broken pipe as
    "nothing needs review".
    """
    try:
        response = await retry_idempotent_grpc(
            lambda: request.app.state.grpc_pool.review.list_reviewed_lines(
                ListReviewedLinesRequest(project_id=project_id),
            ),
        )
    except GRPCError as exc:
        raise grpc_error_to_http(exc) from exc

    lines: list[ReviewedLineSchema] = []
    for line in response.lines:
        coverage = _coverage(line.coverage)
        if coverage is None:
            # REFUSES the whole queue rather than dropping the row. A row that
            # vanishes is indistinguishable from a line nobody reviewed — the
            # inversion this surface exists to prevent — and a shorter list is
            # exactly what a reader would trust.
            return ReviewQueueResponse(
                unavailable_reason=(
                    f"the stored review state of {line.branch} arrived without "
                    f"coverage, so this queue cannot be shown without hiding it"
                ),
            )
        lines.append(
            ReviewedLineSchema(
                repo_id=line.repo_id,
                branch=line.branch,
                coverage=coverage,
                finding_count=line.finding_count,
                by_severity=dict(line.by_severity),
                updated_at=line.updated_at,
                dismissed_count=line.dismissed_count,
            ),
        )

    return ReviewQueueResponse(
        lines=lines,
        # Forwarded as it arrives: betterproto renders an unset optional as
        # `None`, and coercing it would manufacture the zero this field exists
        # to avoid.
        lines_total=response.lines_total,
        unavailable_reason=response.unavailable_reason,
    )


class DiffFileSchema(BaseModel):
    """One file of the change under review.

    ``previous_path`` is empty except on a rename or copy, and it stays beside the
    path rather than folded into it because a review unit IS a file: a renamed
    file is one file that moved. Splitting it into a delete and an add would give
    it a different unit key, so a refactor that renamed a thousand untouched files
    would re-review all thousand.
    """

    operation: str
    path: str
    previous_path: str = ""


class DiffHunkSchema(BaseModel):
    """One hunk, with BOTH sides of the change.

    ``lines`` are raw diff lines carrying their leading ``+``, ``-`` or space, and
    ``new_start`` is the line number the first NEW-side line has in the new file.
    Neither is derivable from the other: a quote is matched against the new side
    to place a finding, and against the removed side to tell "probably right, no
    line to attach it to" from "probably wrong".
    """

    file_path: str
    new_start: int
    lines: list[str] = Field(default_factory=list)


class RunReviewBody(BaseModel):
    """The material a run judges, measured by the CALLER.

    The diff travels in the request rather than being fetched by review-service,
    and that is what makes this road reachable rather than convenient: review has
    no clone of its own, so a server-side fetch would have nowhere to read from —
    and for a pre-commit review there is nothing to fetch by construction, because
    the work exists only on the developer's machine.

    **No `model`, and one sent is refused (ADR-165).** Who reviews is the
    project's setting, read by review-service at the start of every run. A caller
    that named a model and was answered by another would never know; a 422 tells
    it the choice lives in the project's settings now.

    **The line's incarnation and overlay watermark are deliberately NOT here.**
    They are graph facts; review-service reads them at the moment it groups the
    units, which is the moment they are true. A caller could only guess, and a
    guessed watermark is stable across recomputes — so every unit would look
    current and reuse verdicts taken under a different graph state.
    """

    model_config = ConfigDict(extra="forbid")

    #: The commit the diff applies to, where the reviewer stands. No default:
    #: review-service refuses an empty one by name, and a default here would answer
    #: for the caller and hide the refusal.
    base_sha: str
    files: list[DiffFileSchema] = Field(default_factory=list)
    hunks: list[DiffHunkSchema] = Field(default_factory=list)
    #: Set by a caller that already knows its run is partial — a budget ran out,
    #: an operator stopped it. Empty means the caller believes it sent everything.
    truncated: str = ""


class ReviewBranchBody(BaseModel):
    """Everything a caller who has NO working tree can honestly supply.

    The address is in the path, and that is the whole point of the road: the body
    carries NOTHING. `RunReviewBody` beside it carries the diff because its callers
    measured one — a pre-commit review judges work that exists nowhere but the
    developer's machine. A browser is the opposite case: it can name a line and
    it cannot measure it, so review-service measures it where the clone is.

    **There is deliberately no `files`/`hunks` here**, and the absence is checked
    rather than trusted (`test_a_line_can_be_reviewed_without_the_caller_supplying_a_diff`).
    Accepting material on this road would let a page send PART of a change and
    have the run stored as a review of the line — a clean verdict over code
    nobody looked at, which is the failure this project has already paid for once
    on the hunks road.

    Nor a `model` since ADR-165: who reviews is the project's setting. The body
    exists only to REFUSE what a caller should not send (``extra="forbid"``) — a page
    that sent hunks or a model and was silently ignored would believe it had chosen
    what was reviewed. The route takes it optionally, so a caller may send nothing.
    """

    model_config = ConfigDict(extra="forbid")


class GroupingSchema(BaseModel):
    """How much of the change was judged with its neighbours.

    ``lone_share`` is nullable for the same reason ``rate`` is: a share over an
    empty selection is not a small number.
    """

    grouped_units: int
    lone_units: int
    lone_share: float | None = None


class UnplaceableCountSchema(BaseModel):
    cause: str
    count: int


class PlacementSchema(BaseModel):
    """Where the findings landed, and why the rest did not — per CAUSE.

    One bucket for every unplaceable finding would tell half the readers the
    opposite of the truth: "not in the diff" reads as probably wrong, and "only on
    the removed side" reads as probably right with nowhere to attach.
    """

    placed: int
    unplaced: int
    by_cause: list[UnplaceableCountSchema] = Field(default_factory=list)
    placed_share: float | None = None


class ReviewRunResultSchema(BaseModel):
    """What one run produced, with its three facts kept apart.

    ``coverage`` says what was judged, ``stored`` says whether the next run will
    find it, and ``degraded`` says the run paid full price for a reason unrelated
    to either. A run can judge every unit and fail to write; a reader acts
    differently on each, so folding any pair would answer one question with
    another's answer.

    **``grouping`` and ``placement`` ARE forwarded here, unlike on the read
    route above, and the asymmetry is the point.** There they are omitted because
    nothing stores them — their only producer cannot move them, so they would read
    as zeros measured rather than as fields the read path does not carry. A RUN
    computes both, so on this surface they have a producer and omitting them would
    drop a measurement.

    **Named for what it is, not for a route.** Since the run became a DISPATCH
    this is nobody's response body: it is the ``result`` nested inside
    :class:`ReviewRunResponse`, present exactly on ``COMPLETED``. A name of
    ``RunReviewResponse`` would now point at the route that no longer returns it.

    ``unavailable_reason`` is deliberately ABSENT. It said "no run happened" on
    an object whose whole subject is what a run produced, and under the dispatch
    shape the two facts live where they can be told apart: a run that could not
    be STARTED says so in :class:`ReviewRunHandleSchema`, and one that started and
    broke says so in ``ReviewRunResponse.failure_reason``.
    """

    coverage: CoverageSchema | None = None
    findings: list[FindingSchema] = Field(default_factory=list)
    grouping: GroupingSchema | None = None
    placement: PlacementSchema | None = None
    stored: bool = False
    degraded: str = ""
    #: Non-empty when the model raised findings and the hunks needed to PLACE
    #: them could not be read back. Only the branch road can set it, so it is
    #: empty on every response the supplied-material road produces — which is
    #: exactly why it was invisible here until now: `to_dict` omits an empty
    #: field, so a producer-derived gate run over roads that never set it saw
    #: nothing to declare.
    hunks_unreadable: str = ""
    #: Whether these findings were checked a second time. Absent only on a
    #: response that produced no run.
    second_pass: SecondPassSchema | None = None


class ReviewRunHandleSchema(BaseModel):
    """A dispatched run, as the caller sees it the moment it was asked for.

    ``run_id`` is EMPTY exactly when no run was started, and that is the field to
    branch on. A handle carrying both a reason and an id would send the caller to
    poll a run that does not exist, where it would read ``UNKNOWN`` and conclude
    it had lost one.
    """

    run_id: str = ""
    state: str = ""
    unavailable_reason: str = ""
    #: Who repairs a refusal, as the enum's NAME (`LINE_NOT_ANALYSED`, ...); empty
    #: when a run was started. The MR sweep and the Review page branch on this, never
    #: on the sentence beside it.
    not_started: str = ""


class ReviewRunResponse(BaseModel):
    """Where the run this id names stands, and what it found.

    ``result`` is present exactly on ``COMPLETED`` and ``failure_reason``
    non-empty exactly on ``FAILED`` — both decided by ``state`` in review-service
    rather than by a second rule here that could disagree with it.
    """

    state: str
    run_id: str = ""
    result: ReviewRunResultSchema | None = None
    failure_reason: str = ""
    #: How far the run has got, in model calls (ADR-169): answered and planned so far —
    #: the reviewer's calls, then the second pass's asks. Both 0 until the run has planned
    #: anything, which the page reads as "preparing", never as "done".
    calls_done: int = 0
    calls_total: int = 0


@router.post(
    "/{project_id}/repos/{repo_id}/branches/{branch:path}/review-run",
    response_model=ReviewRunHandleSchema,
    dependencies=[_run],
)
async def run_review(
    project_id: str,
    repo_id: str,
    branch: str,
    body: RunReviewBody,
    request: Request,
) -> ReviewRunHandleSchema:
    """Start a review of this line against the material supplied.

    **This DISPATCHES.** It hands back the run's id and returns; the answer is
    collected from ``GET /{project_id}/review-runs/{run_id}``. A run may call a
    model once per group, so waiting for it here made the whole road only as long
    as the SHORTEST cap on it — and there were three of that shape, each with a
    different owner: nginx's generic 60 s, its scoped 3600 s (seven groups
    exactly), and httpx's own 60 s default inside mcp-server, which no nginx
    setting reaches because that hop bypasses the proxy entirely. Raising them is
    a number somebody has to keep ahead of a budget that grows with the diff;
    dispatching removes the question.

    **Not retried.** `retry_idempotent_grpc` wraps the reads on this router
    because a repeat read costs a round trip; a repeat DISPATCH can spend model
    time on somebody's behalf, which is the whole reason `review:run` is a grant
    of its own. A dispatch that fails is reported, and the caller decides whether
    to pay for another.

    **No derived deadline any more, and that is case 1 of the budgeted-RPC
    convention rather than an omission.** The budget belonged to the run, and the
    run no longer happens inside this call — what is left is a map write and a
    task creation, so the generic default is doing its real job here: a liveness
    guard against a half-open connection. `review_supplied_diff` still waits, and
    still derives its deadline from the same `review_run_budget_seconds`.
    """
    proto_request = RunReviewRequest(
        project_id=project_id,
        repo_id=repo_id,
        branch=branch,
        base_sha=body.base_sha,
        files=[
            ReviewDiffFile(
                operation=f.operation,
                path=f.path,
                previous_path=f.previous_path,
            )
            for f in body.files
        ],
        hunks=[
            ReviewDiffHunk(
                file_path=h.file_path,
                new_start=h.new_start,
                lines=list(h.lines),
            )
            for h in body.hunks
        ],
        truncated=body.truncated,
    )

    try:
        handle = await request.app.state.grpc_pool.review.run_review(proto_request)
    except GRPCError as exc:
        raise grpc_error_to_http(exc) from exc

    return ReviewRunHandleSchema(
        run_id=handle.run_id,
        state=_run_state(handle.state),
        unavailable_reason=handle.unavailable_reason,
        not_started=_not_started(handle.not_started),
    )


@router.post(
    "/{project_id}/repos/{repo_id}/branches/{branch:path}/review-branch",
    response_model=ReviewRunHandleSchema,
    dependencies=[_run],
)
async def review_branch(
    project_id: str,
    repo_id: str,
    branch: str,
    request: Request,
    body: ReviewBranchBody | None = None,  # noqa: ARG001 - validated, carries nothing
) -> ReviewRunHandleSchema:
    """Start a review of this line, letting the service work out what changed.

    **The road for a caller with no clone.** `review-run` next door takes the
    diff in its body because its caller measured one; this one takes an ADDRESS,
    and the change is measured where the clone actually is. Those are the only
    two honest shapes: a browser that guessed at the diff would send part of a
    change and have the answer stored as a review of the whole line.

    **This DISPATCHES**, exactly like `review-run`, and answers with the same
    `ReviewRunHandleSchema` — one shape for both roads, so a page polls
    ``GET /{project_id}/review-runs/{run_id}`` without first remembering which
    button was pressed.

    **Gated on `review:run`.** A dispatch spends model time on somebody's
    behalf; that is why the grant exists apart from `review:view`, and why this
    call is NOT retried — a repeat read costs a round trip, a repeat run costs a
    model pass.

    No derived deadline, and that is case 1 of the budgeted-RPC convention
    rather than an omission: the run no longer happens inside this call, so what
    is left is a map write and a task creation, and the generic default is doing
    its real job as a liveness guard.

    **Who pressed travels** (ADR-184): a press refused for now — the line is not
    analysed yet — is kept by review-service as this person's request, which the MR
    sweep serves after the page is gone. From the session, never from the body.
    """
    proto_request = ReviewBranchRequest(
        project_id=project_id,
        repo_id=repo_id,
        branch=branch,
        requested_by=getattr(request.state, "user_id", "") or "",
    )

    try:
        handle = await request.app.state.grpc_pool.review.review_branch(proto_request)
    except GRPCError as exc:
        raise grpc_error_to_http(exc) from exc

    return ReviewRunHandleSchema(
        run_id=handle.run_id,
        state=_run_state(handle.state),
        unavailable_reason=handle.unavailable_reason,
        not_started=_not_started(handle.not_started),
    )


@router.get(
    "/{project_id}/review-runs/{run_id}",
    response_model=ReviewRunResponse,
    dependencies=[_run],
)
async def get_review_run(
    project_id: str,
    run_id: str,
    request: Request,
) -> ReviewRunResponse:
    """Collect the answer of a run that was dispatched.

    **Gated on `review:run`, not on `review:view`.** A role granted exactly
    `review:run` can start a run, and a poll behind `view` would let it start one
    and never collect the answer — the same trap that moved the gate off this
    router's include site. It also hands such a role exactly what the synchronous
    POST used to give it, and nothing more.

    **Addressed by project, not by branch.** `GetReviewRunRequest` carries
    `project_id` and `run_id` and nothing else, so repo and branch in the path
    would be an address review-service does not use — and one a caller could get
    wrong while still being handed the right run, which reads as confirmation.
    The project stays because it is the AUTHORIZATION boundary, and the servicer
    scopes the lookup by it for the same reason.

    Retried: this is a map lookup, so a repeat costs a round trip and nothing
    else. That is what makes polling cheap enough to be the shape of this road.
    """
    try:
        response = await retry_idempotent_grpc(
            lambda: request.app.state.grpc_pool.review.get_review_run(
                GetReviewRunRequest(project_id=project_id, run_id=run_id),
            ),
        )
    except GRPCError as exc:
        raise grpc_error_to_http(exc) from exc

    result = response.result
    return ReviewRunResponse(
        state=_run_state(response.state),
        run_id=response.run_id,
        # Present EXACTLY on COMPLETED, because review-service decides that from
        # `state`. Rebuilding the condition here would be a second rule for one
        # question, and the two would drift with nothing failing.
        result=None if result is None else ReviewRunResultSchema(
            coverage=_coverage(result.coverage),
            findings=[_finding(f) for f in result.findings],
            grouping=_grouping(result.grouping),
            placement=_placement(result.placement),
            stored=result.stored,
            degraded=result.degraded,
            hunks_unreadable=result.hunks_unreadable,
            second_pass=_second_pass(result.second_pass),
        ),
        failure_reason=response.failure_reason,
        calls_done=response.calls_done,
        calls_total=response.calls_total,
    )


class SecondPassSchema(BaseModel):
    """Whether the findings were checked a second time, and what that removed.

    A PUBLISHER acts on this, not just a reader: only `performed` lets a run go
    into somebody else's merge request without a person confirming each comment.
    Without it "skipped" and "performed, nothing removed" are the same empty
    removal list, and an unchecked comment out there costs trust rather than
    attention.
    """

    outcome: str
    #: Why the model's half is not `performed`. Empty exactly when it is.
    reason: str = ""
    #: Removed because the quoted code appears nowhere in the change. Always a
    #: number — anchoring measured it, no judgement was involved.
    dropped_mechanically: int = 0
    #: Removed because a diff line refutes the claim, or ``None`` when the model
    #: produced no verdict. A `0` here would answer "checked, nothing wrong" for a
    #: run nothing checked, which is the substitution the whole block prevents.
    dropped_by_model: int | None = None
    by_ground: dict[str, int] = Field(default_factory=dict)
    #: Findings a protected subject saved from a ground that would have removed
    #: them — memory, concurrency, declaration consistency, behaviour change, an
    #: unused parameter.
    protected_findings: int = 0


def _second_pass(second_pass: object) -> SecondPassSchema | None:
    """The pass on the wire, for BOTH run routes, with its absence intact.

    One implementation because two would drift, and the drift is invisible: each
    copy looks right alone, and the field one forgets is dropped with no error and
    no failing test.

    `dropped_by_model` is forwarded as it arrives — betterproto renders an unset
    optional as `None`, and coercing it here would manufacture the very zero the
    field exists to avoid.

    The enum is re-wrapped rather than read through `.name`, because a betterproto
    message built with an enum member holds the plain INT: `.name` then raises
    `AttributeError` on an `int` and the route answers 500. Measured 2026-09-02 —
    the first live call did exactly that, and only because a test drove the real
    route rather than the translator.
    """
    if second_pass is None:
        return None
    return SecondPassSchema(
        outcome=ProtoSecondPassOutcome(second_pass.outcome).name.lower(),  # type: ignore[attr-defined]
        reason=second_pass.reason,  # type: ignore[attr-defined]
        dropped_mechanically=second_pass.dropped_mechanically,  # type: ignore[attr-defined]
        dropped_by_model=second_pass.dropped_by_model,  # type: ignore[attr-defined]
        by_ground=dict(second_pass.by_ground),  # type: ignore[attr-defined]
        protected_findings=second_pass.protected_findings,  # type: ignore[attr-defined]
    )


class ReviewSuppliedDiffBody(BaseModel):
    """A diff the CALLER composed, with no line of development behind it.

    Source I4. Deliberately NOT `RunReviewBody` with a flag: this body cannot name
    a branch and must not grow one, because two calls carrying the same diff text
    may be about different code. The route is the provenance, and a route cannot
    be left unset the way a discriminator field can.

    No `truncated` either. Coverage on this road is unmeasurable by construction,
    so a second way to say "this is incomplete" would be two fields that must
    agree — and the one that can disagree is the one nobody checks.

    No `model`, and one sent is refused: who reviews is the project's setting
    (ADR-165), exactly as on `RunReviewBody`.
    """

    model_config = ConfigDict(extra="forbid")

    files: list[DiffFileSchema] = Field(default_factory=list)
    hunks: list[DiffHunkSchema] = Field(default_factory=list)


# `ReviewSuppliedDiffResponse` was here and is GONE (2026-09-10): this road
# dispatches now, so what it answers is the same `ReviewRunHandleSchema` the other
# two roads answer, and what it PRODUCES is read back through
# `GET /{project_id}/review-runs/{run_id}`. Two schemas for one question would
# make the page branch on which button was pressed rather than on what came back.


@router.post(
    "/{project_id}/review-supplied-diff",
    response_model=ReviewRunHandleSchema,
    dependencies=[_run],
)
async def review_supplied_diff(
    project_id: str,
    body: ReviewSuppliedDiffBody,
    request: Request,
) -> ReviewRunHandleSchema:
    """Start a review of a diff the caller measured, and answer with its id.

    Gated by `review:run` like the line road, and for the same reason: a run
    spends model time on somebody's behalf. Not retried, for the same reason too —
    a repeat read costs a round trip, a repeat run costs a model pass.

    **No derived deadline any more, and its absence is the change.** The call
    DISPATCHES: what happens on this connection is composing the material and
    refusing an unusable request, and neither has a budget. The generic default is
    correct here for exactly the reason it was wrong before — it is a liveness
    guard on a short call rather than a second, shorter cap on a long one.

    The answer is collected from `GET /{project_id}/review-runs/{run_id}`, the
    same reader the other two roads use.
    """
    proto_request = ReviewSuppliedDiffRequest(
        project_id=project_id,
        files=[
            ReviewDiffFile(
                operation=f.operation,
                path=f.path,
                previous_path=f.previous_path,
            )
            for f in body.files
        ],
        hunks=[
            ReviewDiffHunk(
                file_path=h.file_path,
                new_start=h.new_start,
                lines=list(h.lines),
            )
            for h in body.hunks
        ],
    )

    try:
        handle = await request.app.state.grpc_pool.review.review_supplied_diff(
            proto_request,
        )
    except GRPCError as exc:
        raise grpc_error_to_http(exc) from exc

    return ReviewRunHandleSchema(
        run_id=handle.run_id,
        state=_run_state(handle.state),
        unavailable_reason=handle.unavailable_reason,
        not_started=_not_started(handle.not_started),
    )


def _grouping(grouping: object) -> GroupingSchema | None:
    if grouping is None:
        return None
    return GroupingSchema(
        grouped_units=grouping.grouped_units,  # type: ignore[attr-defined]
        lone_units=grouping.lone_units,  # type: ignore[attr-defined]
        lone_share=grouping.lone_share,  # type: ignore[attr-defined]
    )


def _placement(placement: object) -> PlacementSchema | None:
    if placement is None:
        return None
    return PlacementSchema(
        placed=placement.placed,  # type: ignore[attr-defined]
        unplaced=placement.unplaced,  # type: ignore[attr-defined]
        by_cause=[
            UnplaceableCountSchema(cause=str(c.cause), count=c.count)
            for c in placement.by_cause  # type: ignore[attr-defined]
        ],
        placed_share=placement.placed_share,  # type: ignore[attr-defined]
    )


class ResolveBasesBody(BaseModel):
    """Which commits the caller wants Council to confirm it can see.

    There is no `remote`, and its absence is the decision (2026-09-22). The
    caller's remote used to be the fetch address, so a local project whose
    checkout names a private forge asked that forge, anonymously, for a commit
    sitting in the mounted tree. Where a repository lives is the row Council
    keeps, and the orchestrator reads it itself. An older client that still
    sends the field is not refused: the body ignores it, and nothing it says
    can steer the fetch.
    """

    wanted: list[str] = Field(default_factory=list)


class ResolveBasesResponse(BaseModel):
    """Four states, and the middle two are why this endpoint exists.

    A base ABSENT from the remote and a base merely DEEPER than the current
    fetch give git the same emptiness, and only the second is fixed by digging.
    Reporting them as one would tell a developer their sha is wrong when the
    truth is that our clone is shallow. The fourth is a repository Council has
    no address for, and its repair is in the project's configuration.
    """

    resolvable: list[str] = Field(default_factory=list)
    #: Non-empty when the clone was deepened to its limit and the commits still
    #: did not appear. Names the LIMIT, because "not found" without it cannot be
    #: acted on by anybody.
    unresolved_reason: str = ""
    #: Non-empty when git could not be asked at all. An empty string here means
    #: git ANSWERED — the distinction between "we looked" and "we could not".
    unreadable_reason: str = ""
    #: Non-empty when Council has no address to fetch this repository from — no
    #: such repository in the project, no recorded path, no clone URL, no owner.
    #: Git is never asked, and the repair is the project's, not ours.
    unaddressable_reason: str = ""
    #: Whether the clone had to grow. A cost signal, never a verdict.
    deepened: bool = False


@router.post(
    "/{project_id}/repos/{repo_id}/review-bases",
    response_model=ResolveBasesResponse,
    dependencies=[_run],
)
async def resolve_review_bases(
    project_id: str,
    repo_id: str,
    body: ResolveBasesBody,
    request: Request,
) -> ResolveBasesResponse:
    """Ask whether Council's review clone can see the commits a caller names.

    Gated on `review:run`, not `view`: answering can MATERIALISE and deepen a
    clone, which spends network and disk on somebody's behalf. That is the same
    line `run` draws for starting a review.

    **Not retried.** `retry_idempotent_grpc` wraps the read route above because a
    repeated read costs a round trip; a repeat here can cost a second fetch of a
    repository's history. The answer is also never a failure — the orchestrator
    reports every failure as a REASON — so there is nothing for a retry to
    rescue.

    The transport deadline is derived from the shared ceiling, the same object
    the orchestrator waits on. A literal here would be a second cap, and the
    shorter one always wins in silence.
    """
    proto_request = ResolveReviewBasesRequest(
        project_id=project_id,
        repo_id=repo_id,
        wanted=list(body.wanted),
    )

    try:
        response = await request.app.state.grpc_pool.orchestrator.resolve_review_bases(
            proto_request,
            timeout=deadline_for_budget(resolve_bases_wait_seconds()),
        )
    except GRPCError as exc:
        # An unaddressable request is the caller's to fix and the orchestrator
        # has already phrased it. Everything else it answers as a reason.
        raise grpc_error_to_http(exc) from exc

    return ResolveBasesResponse(
        resolvable=list(response.resolvable),
        unresolved_reason=response.unresolved_reason,
        unreadable_reason=response.unreadable_reason,
        unaddressable_reason=response.unaddressable_reason,
        deepened=response.deepened,
    )


class LineCommentBody(BaseModel):
    """One finding to hang on its line: which one, and the text previewed for it.

    ``extra="forbid"``: a page cannot send a PLACE — a path or a line in the body is
    refused rather than ignored, since the place comes from the stored review alone.
    """

    model_config = ConfigDict(extra="forbid")

    fingerprint: str = Field(min_length=1)
    body: str = Field(min_length=1)


class PublishFindingBody(BaseModel):
    """Where to publish, and the exact text to publish.

    The TEXT is supplied by the caller rather than composed here, and that is the
    decision this route rests on. The screen renders a preview; if the gateway
    re-composed the comment, the preview would be a SECOND rendering of the same
    finding and the two could drift — a reviewer would approve one paragraph and
    their colleagues would read another. Sending exactly what was shown makes the
    preview the payload, so they cannot disagree.

    It is also what `RunReview` already does one route up: the caller supplies the
    material, the gateway proxies it. Composing here would be domain logic in a
    thin proxy (`no-smart-api-gateway`).
    """

    provider: str = Field(min_length=1)
    provider_repo_id: str = Field(min_length=1)
    provider_mr_id: str = Field(min_length=1)
    #: The general note. EMPTY when every finding goes on a line (ADR-162).
    body: str = ""
    #: The findings the note carries, by fingerprint — what the merge request's
    #: journal is read by afterwards. Empty exactly when ``body`` is: a note naming
    #: none could never be recognised again, so publishing it would be blind.
    fingerprints: list[str] = Field(default_factory=list)
    #: Findings to hang on their lines (ADR-162). WHERE each hangs is read by
    #: review-service from the stored review of the change named below, never from
    #: this body — a page opened before a newer run cannot aim a comment.
    line_comments: list[LineCommentBody] = Field(default_factory=list)
    #: The change whose stored review places the line comments; required with them.
    #: The project is the path's — the authorization boundary.
    repo_id: str = ""
    branch: str = ""

    @model_validator(mode="after")
    def _something_to_publish(self) -> PublishFindingBody:
        """Refuse what cannot be published before it leaves the gateway."""
        note = bool(self.body.strip()) or bool(self.fingerprints)
        if note and not (self.body.strip() and self.fingerprints):
            msg = "a note needs both its text and the findings it carries"
            raise ValueError(msg)
        if not note and not self.line_comments:
            msg = "there is nothing to publish: no note and no line comment"
            raise ValueError(msg)
        if self.line_comments and not (self.repo_id and self.branch):
            msg = (
                "line comments are placed by the stored review of one change — send "
                "repo_id and branch"
            )
            raise ValueError(msg)
        return self


class LineCommentOutcomeSchema(BaseModel):
    """What happened to one line comment (ADR-162).

    ``state`` is ``posted``, ``refused`` (the forge said no — nothing was created),
    ``unconfirmed`` (the call failed in a way that cannot say whether it landed; the
    merge request's own notes will say) or ``not_attempted`` (stopped after an
    unconfirmed one). ``reason`` says why whenever it is not ``posted``.
    """

    fingerprint: str
    state: str
    provider_note_id: str = ""
    #: Epoch seconds, ``null`` when not posted or not dated.
    published_at_seconds: int | None = None
    reason: str = ""


def _post_state(value: object) -> str:
    """A post state as its lowercased name; UNSPECIFIED — nothing to report — as ''."""
    name = ProtoPostState(value).name or ""
    return "" if name == "UNSPECIFIED" else name.lower()


class PublishFindingResponse(BaseModel):
    """The forge's own handle on what was just created.

    Returned because it is the only address a caller has for a comment that now
    exists in somebody else's repository — without it a duplicate cannot even be
    recognised by a human looking at the merge request.
    """

    provider_note_id: str = ""
    author_username: str = ""
    #: Epoch SECONDS, and `null` when the forge did not date the note.
    #:
    #: Not a string, and the name carries the unit for the reason `message_projection`
    #: gives: `ai_council.common.v1.Timestamp` is a MESSAGE, not a scalar, so assigning
    #: it to a `str` field made pydantic refuse the response — AFTER the comment had
    #: already been posted to somebody else's merge request. Every successful publish
    #: answered 500 until 2026-09-11; the test's fake had set this to a string, so the
    #: fixture and the schema agreed and both were wrong.
    #:
    #: `null` rather than `0`, by the same rule as `project_message`: an unset Timestamp
    #: arrives as `seconds=0`, which is 1970 rather than "not dated".
    created_at_seconds: int | None = None
    #: The fingerprints the note's marker names — what a later read of the merge
    #: request's journal reports as held by this note.
    recorded: list[str] = Field(default_factory=list)
    #: One per requested line comment, in the order sent (ADR-162).
    line_comments: list[LineCommentOutcomeSchema] = Field(default_factory=list)
    #: The note's outcome whenever a note was asked for — ``posted`` / ``refused`` /
    #: ``unconfirmed`` / ``not_attempted`` — and EMPTY when none was. A lone note the
    #: forge refused fails the request instead: nothing was created, nothing else sent.
    note_state: str = ""
    note_reason: str = ""


class PublishedFindingSchema(BaseModel):
    """One finding a merge request holds, and the note that holds it."""

    fingerprint: str
    provider_note_id: str
    author_username: str = ""
    #: Epoch seconds, `null` when the forge did not date the note.
    published_at_seconds: int | None = None


class PublishedFindingsResponse(BaseModel):
    """What a merge request already holds from Council, read from its own notes."""

    published: list[PublishedFindingSchema] = Field(default_factory=list)


@router.post(
    "/{project_id}/review-comments",
    response_model=PublishFindingResponse,
    dependencies=[_publish],
)
async def publish_review_comment(
    project_id: str,
    body: PublishFindingBody,
    request: Request,
) -> PublishFindingResponse:
    """Put review findings onto the merge request, under the publisher's identity.

    Through review-service's `PublishFindings`, which reads the merge request's
    notes first and REFUSES (409, naming the note) findings it already holds —
    the merge request is the publication journal (design B7 rule 5). That check is
    domain logic, which is why this route no longer calls forge-service itself.

    **Not retried, deliberately.** A repeat POST after a lost reply is the duplicate
    the journal exists to prevent; a failed publish is reported, and the person
    reads the journal and decides.

    The identity is the PUBLISHER's — `request.state.user_id`, whose forge
    credential forge-service resolves — not the project owner's. Publishing is an
    act with an author, and the forge's audit log should name the person who chose
    to show these findings.

    `project_id` is in the path because it is the AUTHORIZATION boundary; the forge
    coordinates travel in the body because they address the merge request, which is
    a different question and one Council does not own.
    """
    user_id = getattr(request.state, "user_id", "")

    try:
        response = await request.app.state.grpc_pool.review.publish_findings(
            PublishFindingsRequest(
                merge_request=MergeRequestAddress(
                    user_id=user_id,
                    provider=body.provider,
                    provider_repo_id=body.provider_repo_id,
                    provider_mr_id=body.provider_mr_id,
                ),
                body=body.body,
                fingerprints=list(body.fingerprints),
                line_comments=[
                    LineComment(fingerprint=lc.fingerprint, body=lc.body)
                    for lc in body.line_comments
                ],
                project_id=project_id if body.line_comments else "",
                repo_id=body.repo_id,
                branch=body.branch,
            ),
        )
    except GRPCError as exc:
        logger.warning(
            "Publishing review findings failed for project %s on %s MR %s",
            project_id, body.provider, body.provider_mr_id, exc_info=True,
        )
        raise grpc_error_to_http(exc) from exc

    return PublishFindingResponse(
        provider_note_id=response.provider_note_id,
        author_username=response.author_username,
        created_at_seconds=response.published_at_seconds,
        recorded=list(response.recorded),
        line_comments=[
            LineCommentOutcomeSchema(
                fingerprint=o.fingerprint,
                state=_post_state(o.state),
                provider_note_id=o.provider_note_id,
                published_at_seconds=o.published_at_seconds,
                reason=o.reason,
            )
            for o in response.line_comments
        ],
        note_state=_post_state(response.note_state),
        note_reason=response.note_reason,
    )


@router.get(
    "/{project_id}/review-comments",
    response_model=PublishedFindingsResponse,
    dependencies=[_view],
)
async def list_published_review_findings(
    project_id: str,
    request: Request,
    provider: str = Query(min_length=1),
    provider_repo_id: str = Query(min_length=1),
    provider_mr_id: str = Query(min_length=1),
) -> PublishedFindingsResponse:
    """Which findings a merge request already holds, read from its own notes.

    Under `review:view`: seeing what was published is part of reading a review.
    Read with the VIEWER's forge credential, so an answer that could not be read
    arrives as the forge's refusal, never as an empty list — "holds nothing" would
    invite exactly the duplicate this read exists to prevent.
    """
    user_id = getattr(request.state, "user_id", "")
    try:
        response = await request.app.state.grpc_pool.review.list_published_findings(
            ListPublishedFindingsRequest(merge_request=MergeRequestAddress(
                user_id=user_id,
                provider=provider,
                provider_repo_id=provider_repo_id,
                provider_mr_id=provider_mr_id,
            )),
        )
    except GRPCError as exc:
        logger.warning(
            "Reading the review journal of %s MR %s failed for project %s",
            provider, provider_mr_id, project_id, exc_info=True,
        )
        raise grpc_error_to_http(exc) from exc
    return PublishedFindingsResponse(published=[
        PublishedFindingSchema(
            fingerprint=p.fingerprint,
            provider_note_id=p.provider_note_id,
            author_username=p.author_username,
            published_at_seconds=p.published_at_seconds,
        )
        for p in response.published
    ])


class DismissFindingBody(BaseModel):
    """Which finding to mark. Nothing else: WHO marks it is the signed-in caller.

    ``extra="forbid"`` so a body carrying a name is refused rather than ignored — a
    page must not be able to sign a mark with somebody else's identity, and a field
    silently dropped would let it believe it had.
    """

    model_config = ConfigDict(extra="forbid")

    fingerprint: str = Field(min_length=1)


class RestoreFindingAnswer(BaseModel):
    """How many marks went: 0 when there was none — a second click lands there."""

    removed: int


@router.post(
    "/{project_id}/repos/{repo_id}/branches/{branch:path}/dismissals",
    response_model=DismissalSchema,
    dependencies=[_dismiss],
)
async def dismiss_review_finding(
    project_id: str,
    repo_id: str,
    branch: str,
    body: DismissFindingBody,
    request: Request,
) -> DismissalSchema:
    """Mark one finding of one change "not an issue" (ADR-162).

    review-service refuses a finding the line's current review does not raise (404 —
    a page older than the run that replaced it; reloading shows what is raised now).
    A second mark answers with the first, so this is safe to send again.
    """
    try:
        response = await request.app.state.grpc_pool.review.dismiss_finding(
            DismissFindingRequest(
                project_id=project_id, repo_id=repo_id, branch=branch,
                fingerprint=body.fingerprint,
                user_id=getattr(request.state, "user_id", "") or "",
                user_name=getattr(request.state, "user_email", "") or "",
            ),
        )
    except GRPCError as exc:
        logger.warning(
            "Marking finding %s not an issue failed for project %s on %s",
            body.fingerprint, project_id, branch, exc_info=True,
        )
        raise grpc_error_to_http(exc) from exc
    if response.dismissal is None:
        # review-service always sets it on success; an answer without it would
        # otherwise reach the page as a mark by nobody. The call ran and its answer
        # is broken, which is ours to fix — a 500, not a status a retry could cure.
        raise HTTPException(
            status_code=500,
            detail="review-service accepted the mark but did not say what it stored",
        )
    return _mark(response.dismissal)


@router.delete(
    "/{project_id}/repos/{repo_id}/branches/{branch:path}/dismissals/{fingerprint}",
    response_model=RestoreFindingAnswer,
    dependencies=[_dismiss],
)
async def restore_review_finding(
    project_id: str,
    repo_id: str,
    branch: str,
    fingerprint: str,
    request: Request,
) -> RestoreFindingAnswer:
    """Take a "not an issue" mark back — also a mark whose finding is no longer raised."""
    try:
        response = await request.app.state.grpc_pool.review.restore_finding(
            RestoreFindingRequest(
                project_id=project_id, repo_id=repo_id, branch=branch,
                fingerprint=fingerprint,
            ),
        )
    except GRPCError as exc:
        logger.warning(
            "Restoring finding %s failed for project %s on %s",
            fingerprint, project_id, branch, exc_info=True,
        )
        raise grpc_error_to_http(exc) from exc
    return RestoreFindingAnswer(removed=response.removed)


# --- the project's reviewer (ADR-165) ----------------------------------------------


class ReviewModelOptionSchema(BaseModel):
    """A model the project may be reviewed by: the id the run is signed with, and
    the name a person picks from."""

    id: str
    label: str
    is_default: bool


class ReviewLanguageOptionSchema(BaseModel):
    """A language the reviewer may write in: the code stored, the name shown."""

    code: str
    name: str
    is_default: bool


class ReviewSettingsSchema(BaseModel):
    """The project's reviewer, with every choice on offer.

    The options come from review-service — the one place that decides what may be
    chosen — so the page holds no list of its own to drift from it.
    ``unusable_reason`` is non-empty when the STORED choice is no longer offered:
    every review of the project is then refused, and the page must say so rather
    than draw a healthy choice.
    """

    model: str
    language: str
    #: False when the project never chose: ``model`` and ``language`` are then the
    #: defaults, not a decision somebody made.
    chosen: bool
    models: list[ReviewModelOptionSchema]
    languages: list[ReviewLanguageOptionSchema]
    unusable_reason: str = ""


class ReviewSettingsBody(BaseModel):
    """The whole choice, both halves: half a choice would be completed by a default
    nobody picked. ``extra="forbid"`` so a field nobody reads is refused rather than
    believed to be a setting."""

    model_config = ConfigDict(extra="forbid")

    model: str
    language: str


def _review_settings(answer: ReviewSettingsResponse) -> ReviewSettingsSchema:
    return ReviewSettingsSchema(
        model=answer.model,
        language=answer.language,
        chosen=answer.chosen,
        models=[
            ReviewModelOptionSchema(id=m.id, label=m.label, is_default=m.is_default)
            for m in answer.models
        ],
        languages=[
            ReviewLanguageOptionSchema(
                code=lang.code, name=lang.name, is_default=lang.is_default,
            )
            for lang in answer.languages
        ],
        unusable_reason=answer.unusable_reason,
    )


@router.get(
    "/{project_id}/review-settings",
    response_model=ReviewSettingsSchema,
    dependencies=[_view],
)
async def get_review_settings(project_id: str, request: Request) -> ReviewSettingsSchema:
    """Which model reviews this project's changes, and in which language (ADR-165).

    Under `review:view`: who reviewed is part of reading a review.
    """
    try:
        answer = await retry_idempotent_grpc(
            lambda: request.app.state.grpc_pool.review.get_review_settings(
                GetReviewSettingsRequest(project_id=project_id),
            ),
        )
    except GRPCError as exc:
        logger.warning(
            "Reading the review settings of project %s failed", project_id, exc_info=True,
        )
        raise grpc_error_to_http(exc) from exc
    return _review_settings(answer)


@router.put(
    "/{project_id}/review-settings",
    response_model=ReviewSettingsSchema,
    dependencies=[_edit],
)
async def set_review_settings(
    project_id: str,
    body: ReviewSettingsBody,
    request: Request,
) -> ReviewSettingsSchema:
    """Choose this project's reviewer. It applies to the next run anybody starts.

    review-service refuses a model or a language it does not offer (400, its own
    sentence). Not retried: the page shows a failed save and the person saves again,
    which is the whole of what a retry here would add.
    """
    try:
        answer = await request.app.state.grpc_pool.review.set_review_settings(
            SetReviewSettingsRequest(
                project_id=project_id, model=body.model, language=body.language,
            ),
        )
    except GRPCError as exc:
        logger.warning(
            "Choosing the reviewer of project %s failed", project_id, exc_info=True,
        )
        raise grpc_error_to_http(exc) from exc
    return _review_settings(answer)


class KnowledgeReviewModelOptionSchema(BaseModel):
    """A model the project's knowledge may be reviewed by, whether it was measured on the project's
    own known-answer set for the prompt the reviewer answers with now (R-KR-39), and what that
    measurement decided about a second opinion (R-KR-51). No precision bound: the page has no decision
    it informs, and the ranking that reads it is review-service's (KR-33)."""

    id: str
    label: str
    is_default: bool
    #: False when no finished measurement of this model counts for the current prompt.
    measured: bool
    probes: int = 0
    measured_at: str = ""
    #: R-KR-51 as graph-service decided it: more than five wrong marks per hundred statements the code
    #: proves — a second opinion is needed. Null while not measured or not judged — never false.
    second_opinion_needed: bool | None = None
    #: Why R-KR-51 is not judged on this measurement; "" when it is, or when nothing was measured.
    code_task_not_judged: str = ""
    #: The statements the code proves true answered and marked; those it proves false answered and
    #: marked — the control.
    fixture_holds: int = 0
    fixture_wrong: int = 0
    fixture_outdated: int = 0
    fixture_outdated_marked: int = 0
    #: The control held; null below the answers it is judged from.
    fixture_control: bool | None = None


class AgentWorkQueueSchema(BaseModel):
    """What waits for the project's knowledge reviewer and how much of today's budget it was given
    (KC-2.18). A count review-service could not read is null with ``unknown_reason`` — never a 0,
    which would read as an empty queue or an untouched budget."""

    waiting: int | None = None
    #: A calibration's probes waiting beside the requests (R-KR-20).
    probes_waiting: int | None = None
    spent_today: int | None = None
    #: Of ``spent_today``, the calibration probes — what the measurement took of the day's budget
    #: (KR-18). Null for a queue that has none or could not be read.
    probes_today: int | None = None
    #: Null when there is no limit, or the spending could not be read.
    budget_left: int | None = None
    #: When the day's budget starts again, in words: "00:00 UTC".
    resets_at: str
    unknown_reason: str = ""
    #: Of ``waiting``, the knowledge reviews a person asked for — taken first and outside the
    #: budget (R-KR-53). Null for a queue that has no such requests (ticket distillation) or that
    #: could not be read.
    requested: int | None = None
    #: Of ``waiting``, the knowledge reviews whose entry the hook showed agents whole or quoted in the
    #: last ``read_window_days`` days — taken next (KR-9). Null for a queue that weighs nothing
    #: (ticket distillation) or that could not be read.
    read_waiting: int | None = None
    #: The days ``read_waiting`` covers; 0 — the queue was not told over how many.
    read_window_days: int = 0
    #: Of ``waiting``, the code tasks and the pairs; of ``spent_today``, the code tasks and the pairs beside
    #: ``probes_today`` (KR-27). Null for a queue with no such kinds (ticket distillation), that could not
    #: be read, or whose server is older than the fields — never 0, which would read as none waiting.
    waiting_code: int | None = None
    waiting_pairs: int | None = None
    taken_today_code: int | None = None
    taken_today_pairs: int | None = None


class KnowledgeReviewSettingsSchema(BaseModel):
    """How the project's knowledge entries are reviewed (R-KR-38, KC-2.18): the model, whether at
    all, the second opinion and the daily budget, with every model on offer and how each measured
    (R-KR-39), and the queue beside them. The choices and the default come from review-service,
    which every knowledge review run and the hourly sweep ask before they act."""

    model: str
    #: False when the project never chose: ``model`` is then the default, not a decision.
    chosen: bool
    models: list[KnowledgeReviewModelOptionSchema]
    #: "measured" — the best measured precision; "offered" — nothing measured, the first offered.
    default_because: str
    #: How many offered models the default was chosen among — those measured on the current prompt
    #: with a precision to rank by (KR-33); 0 with "offered".
    default_among: int = 0
    #: Non-empty when the stored choice is no longer offered: every knowledge review of the
    #: project waits until another is chosen.
    unusable_reason: str = ""
    #: The prompt measurements count for; "" when none counts.
    current_prompt_identity: str = ""
    #: False when the project switched its knowledge review off: nothing is swept or reviewed.
    enabled: bool
    #: The model asked, blind to the first answer, about every verdict that sets a mark; "" — none,
    #: and marks apply on their own (R-KR-51, KC-2.19).
    second_opinion: str = ""
    #: The budget in force — entries the reviewer is given per UTC day; null only when there is no
    #: limit, which since KR-6 somebody chose (R-KR-53).
    daily_budget: int | None = None
    queue: AgentWorkQueueSchema
    #: Where ``daily_budget`` comes from (KR-6): "default" (the project chose nothing, the
    #: installation's number applies), "chosen", or "unlimited". A number alone cannot say it.
    budget_source: str
    #: The installation's default, so the page can name it whatever the project chose.
    budget_default: int


class KnowledgeReviewSettingsBody(BaseModel):
    """What to change in how the project's knowledge is reviewed; a field left out keeps what is
    stored. ``model`` "" keeps the reviewer, ``second_opinion`` "" switches the second opinion off,
    ``daily_budget`` 0 goes back to the installation's default and ``no_limit`` removes the limit
    (KR-6: the two are different budgets, and naming both is refused) — review-service judges every
    value. ``extra="forbid"`` so a field nobody reads is refused rather than believed to be a
    setting."""

    model_config = ConfigDict(extra="forbid")

    model: str = ""
    enabled: bool | None = None
    second_opinion: str | None = None
    daily_budget: int | None = None
    no_limit: bool | None = None

    @model_validator(mode="after")
    def _names_a_change(self) -> KnowledgeReviewSettingsBody:
        if not self.model_fields_set:
            raise ValueError("the request names nothing to change")
        return self


def _knowledge_review_settings(answer: KnowledgeReviewSettingsResponse) -> KnowledgeReviewSettingsSchema:
    return KnowledgeReviewSettingsSchema(
        model=answer.model,
        chosen=answer.chosen,
        models=[
            KnowledgeReviewModelOptionSchema(
                id=m.id, label=m.label, is_default=m.is_default, measured=m.measured,
                probes=m.probes, measured_at=m.measured_at,
                second_opinion_needed=m.second_opinion_needed, code_task_not_judged=m.code_task_not_judged,
                fixture_holds=m.fixture_holds, fixture_wrong=m.fixture_wrong,
                fixture_outdated=m.fixture_outdated, fixture_outdated_marked=m.fixture_outdated_marked,
                fixture_control=m.fixture_control,
            )
            for m in answer.models
        ],
        default_because=answer.default_because,
        default_among=answer.default_among,
        unusable_reason=answer.unusable_reason,
        current_prompt_identity=answer.current_prompt_identity,
        enabled=answer.enabled,
        second_opinion=answer.second_opinion,
        daily_budget=answer.daily_budget,
        queue=_work_queue(answer.queue),
        budget_source=answer.budget_source,
        budget_default=answer.budget_default,
    )


def _work_queue(queue: AgentWorkQueue) -> AgentWorkQueueSchema:
    return AgentWorkQueueSchema(
        waiting=queue.waiting, probes_waiting=queue.probes_waiting, spent_today=queue.spent_today,
        probes_today=queue.probes_today,
        budget_left=queue.budget_left, resets_at=queue.resets_at, unknown_reason=queue.unknown_reason,
        requested=queue.requested, read_waiting=queue.read_waiting, read_window_days=queue.read_window_days,
        waiting_code=queue.waiting_code, waiting_pairs=queue.waiting_pairs,
        taken_today_code=queue.taken_today_code, taken_today_pairs=queue.taken_today_pairs,
    )


@router.get(
    "/{project_id}/knowledge-review-settings",
    response_model=KnowledgeReviewSettingsSchema,
    dependencies=[_view],
)
async def get_knowledge_review_settings(
    project_id: str, request: Request,
) -> KnowledgeReviewSettingsSchema:
    """Which model reviews this project's knowledge entries, beside how each offered model
    measured (R-KR-38, R-KR-39). Under `review:view`, like the code review's reviewer."""
    try:
        answer = await retry_idempotent_grpc(
            lambda: request.app.state.grpc_pool.review.get_knowledge_review_settings(
                GetKnowledgeReviewSettingsRequest(project_id=project_id),
            ),
        )
    except GRPCError as exc:
        logger.warning(
            "Reading the knowledge review settings of project %s failed", project_id,
            exc_info=True,
        )
        raise grpc_error_to_http(exc) from exc
    return _knowledge_review_settings(answer)


@router.put(
    "/{project_id}/knowledge-review-settings",
    response_model=KnowledgeReviewSettingsSchema,
    dependencies=[_edit],
)
async def set_knowledge_review_settings(
    project_id: str,
    body: KnowledgeReviewSettingsBody,
    request: Request,
) -> KnowledgeReviewSettingsSchema:
    """Change how this project's knowledge is reviewed — the model, whether at all, the second
    opinion, the daily budget; the next run and the next sweep read it. review-service refuses a
    value nobody can use (400, its own sentence). Not retried, for the reason the code review's
    choice is not."""
    try:
        answer = await request.app.state.grpc_pool.review.set_knowledge_review_settings(
            SetKnowledgeReviewSettingsRequest(
                project_id=project_id, model=body.model, enabled=body.enabled,
                second_opinion=body.second_opinion, daily_budget=body.daily_budget,
                no_limit=body.no_limit,
            ),
        )
    except GRPCError as exc:
        logger.warning(
            "Choosing the knowledge reviewer of project %s failed", project_id, exc_info=True,
        )
        raise grpc_error_to_http(exc) from exc
    return _knowledge_review_settings(answer)


class TicketDistillModelOptionSchema(BaseModel):
    """A model the project's tickets may be distilled by — the installation's list (ADR-166)."""

    id: str
    label: str
    is_default: bool


class TicketDistillSettingsSchema(BaseModel):
    """How the project's tickets are distilled into knowledge (KC-2.18): whether at all, by which
    model, how many a UTC day, and the queue. Read by the ticket sweep before it hands any ticket
    to the agent; review-service owns every value."""

    model: str
    #: False when the project never chose: ``model`` is then the installation's first.
    chosen: bool
    models: list[TicketDistillModelOptionSchema]
    enabled: bool
    #: Tickets handed to the agent per UTC day; null — no limit.
    daily_budget: int | None = None
    #: Non-empty when a stored value nobody can use stops the distillation until it is changed.
    unusable_reason: str = ""
    queue: AgentWorkQueueSchema


class TicketDistillSettingsBody(BaseModel):
    """What to change in how the project's tickets are distilled; a field left out keeps what is
    stored. ``model`` "" keeps the model, ``daily_budget`` 0 removes the limit. ``extra="forbid"``
    so a field nobody reads is refused rather than believed to be a setting."""

    model_config = ConfigDict(extra="forbid")

    model: str = ""
    enabled: bool | None = None
    daily_budget: int | None = None

    @model_validator(mode="after")
    def _names_a_change(self) -> TicketDistillSettingsBody:
        if not self.model_fields_set:
            raise ValueError("the request names nothing to change")
        return self


def _ticket_distill_settings(answer: TicketDistillSettingsResponse) -> TicketDistillSettingsSchema:
    return TicketDistillSettingsSchema(
        model=answer.model,
        chosen=answer.chosen,
        models=[
            TicketDistillModelOptionSchema(id=m.id, label=m.label, is_default=m.is_default)
            for m in answer.models
        ],
        enabled=answer.enabled,
        daily_budget=answer.daily_budget,
        unusable_reason=answer.unusable_reason,
        queue=_work_queue(answer.queue),
    )


@router.get(
    "/{project_id}/ticket-distill-settings",
    response_model=TicketDistillSettingsSchema,
    dependencies=[_tickets_view],
)
async def get_ticket_distill_settings(
    project_id: str, request: Request,
) -> TicketDistillSettingsSchema:
    """How this project's tickets are distilled into knowledge, and what waits (KC-2.18)."""
    try:
        answer = await retry_idempotent_grpc(
            lambda: request.app.state.grpc_pool.review.get_ticket_distill_settings(
                GetTicketDistillSettingsRequest(project_id=project_id),
            ),
        )
    except GRPCError as exc:
        logger.warning(
            "Reading the ticket distillation settings of project %s failed", project_id,
            exc_info=True,
        )
        raise grpc_error_to_http(exc) from exc
    return _ticket_distill_settings(answer)


@router.put(
    "/{project_id}/ticket-distill-settings",
    response_model=TicketDistillSettingsSchema,
    dependencies=[_tickets_edit],
)
async def set_ticket_distill_settings(
    project_id: str,
    body: TicketDistillSettingsBody,
    request: Request,
) -> TicketDistillSettingsSchema:
    """Change how this project's tickets are distilled; the next ticket sweep reads it.
    review-service refuses a value nobody can use (400, its own sentence). Not retried, for the
    reason the code review's choice is not."""
    try:
        answer = await request.app.state.grpc_pool.review.set_ticket_distill_settings(
            SetTicketDistillSettingsRequest(
                project_id=project_id, model=body.model, enabled=body.enabled,
                daily_budget=body.daily_budget,
            ),
        )
    except GRPCError as exc:
        logger.warning(
            "Changing the ticket distillation settings of project %s failed", project_id,
            exc_info=True,
        )
        raise grpc_error_to_http(exc) from exc
    return _ticket_distill_settings(answer)
