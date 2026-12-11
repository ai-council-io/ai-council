"""One run of a review, composed from the pieces that were built before it.

This is the caller every other module in this package was written to serve, and
it holds no rule of its own. `plan_run` decides what is left to do; `group_units`
decides who is judged together; `record_turn` decides what one reply did;
`anchor_fragment` decides where a finding points; `compose_run` decides what
survives the process. This module decides only the ORDER, and the order is the
part that can be wrong.

## The order is forced, not chosen

Three constraints leave exactly one sequence:

    the anchor enters the fingerprint   -> group BEFORE fingerprinting
    the fingerprint decides reuse       -> fingerprint BEFORE planning
    only pending units cost a model     -> plan BEFORE dispatching

Getting the first one backwards is the trap. Fingerprinting first and grouping
after would sign every unit against an anchor it did not have, so the first run
that regrouped anything would find every stored result stale — the reuse
mechanism would look implemented and reuse nothing, with no error anywhere.

## The model is a callable, and that is a boundary rather than a convenience

``judge`` takes the composed groups and returns one judgement each. Everything
about HOW they are judged — a Temporal workflow, a host worker, a queue — lives
on the other side of it, so this module can be run in a test at full fidelity
without a Temporal server. What it must NOT do is let that transport decide
outcomes: a failure comes back as a REASON on its group, never as an exception,
because a raise here would take the whole run and every other group's answer with
it. `ReviewGroupsWorkflow` on the orchestrator side keeps the same contract.

## A reduced group is deliberate, and it costs something

Only the PENDING units of a group are sent. The reused ones are not, so the model
sees fewer siblings than a first run would — a real loss of context, accepted
because the alternative is worse: sending them back would either re-judge units
that already have an answer, or ask the model about files whose findings we then
throw away. The group's ANCHOR is what enters the fingerprint, not its membership,
precisely so this narrowing does not stale everything (`group_units` chose the
directory for that reason).

## A finding is placed against what its GROUP saw

`anchor_fragment` is given the hunks of the group that produced the finding, never
the whole diff. Two consequences, and both are the point:

    FILE_NOT_SUPPLIED means what it says — the file never reached this reviewer,
                      so the finding was not checked rather than being wrong
    stage 3 cannot relocate a quote into a file the model never read, where a
                      match is a coincidence rather than a find

Given the whole diff instead, the first cause becomes unreachable — nothing is
ever "not supplied" when everything is — and the second turns every coincidental
match into a placed finding pointing at a file nobody reviewed. Measured on the
test below before this was fixed: a quote of another group's file came back placed,
with a line number, and nothing distinguished it from a real find.

## A unit with no MATERIAL is waived, never sent

A pending unit whose hunks are empty is not dispatched. Measured on a real
repository: `changed_files` reports a binary file as MODIFIED — so it enters the
denominator — and `diff_hunks` yields nothing for it, with no reason, because a
binary change has no hunks to yield. Sent anyway, the group carries "(the listed
files carry no hunks)", the model answers `{"findings": []}`, and the unit is
CHECKED and STORED as reviewed. A binary blob reported as reviewed-clean, and the
verdict offered to every later run.

`WAIVED` rather than `FAILED`, and the distinction is the enum's own: failed is
"we tried, or never got to it"; waived is "we deliberately did not review this,
and said why". Not reviewing a binary is a decision. `Coverage.rate` counts a
waived unit AGAINST coverage, which is the honest arithmetic — a unit nobody
looked at is not covered, however good the reason.

The rule is stated over MATERIAL rather than over "is it binary", so it also holds
for causes nobody has met yet: whatever the reason a unit arrives with nothing to
read, sending it produces a verdict about nothing.

## What this module does NOT do

It does not fetch anything. Diffs, rules, stored results and the graph watermark
arrive as arguments, because every one of them is a decision about scope that
belongs to the caller — and a runner that fetched would be a second place
deciding which branch, which repository and which rules apply.
"""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass

from ai_council_shared.agent_job_contract import (
    REVIEW_CALL_CAP_BYTES,
    ReviewGroupInput,
    ReviewUnitInput,
    render_material,
    review_call_wire_bytes,
)
from ai_council_shared.model_ids import model_without_context_qualifier
from ai_council_shared.staging import staged_rule_name

from review_service.domain.anchoring import (
    Anchor,
    Hunk,
    PlacementCounts,
    anchor_fragment,
    placement_counts,
)
from review_service.domain.authored import REVIEW_UNITS, AuthoredFinding, author_finding
from review_service.domain.call_scope import CallScope, rules_by_name
from review_service.domain.finding import Place, ReviewFinding
from review_service.domain.grouping import (
    Grouping,
    UnitGroup,
    group_units,
    split_for_transport,
)
from review_service.domain.persist import (
    FINDING_LABEL,
    OverlayNode,
    StoredResult,
    compose_run,
)
from review_service.domain.plan import plan_run
from review_service.domain.reconcile import Coverage, Outcome, RuleReach
from review_service.domain.reply import ReadReply, UnreadableReply, read_reply
from review_service.domain.second_pass import (
    PassOutcome,
    SecondPassReport,
    SecondPassVerdict,
    apply_second_pass,
    finding_stamps,
)
from review_service.domain.turn import TurnReading, record_turn
from review_service.domain.unit_identity import (
    DiffFile,
    Fingerprint,
    OverlayWatermark,
    ReviewerIdentity,
    ReviewUnit,
    UnitKey,
    fingerprint,
    normalise_path,
    select_units,
)
from review_service.rules_reader import RuleSet

#: The MODEL's half of block B6: which of these findings does a line of this
#: change directly refute?
#:
#: A callable for the same reason `Judge` is one — everything about HOW it is
#: asked (a Temporal workflow, a host worker, a queue) lives on the other side, so
#: this module runs at full fidelity in a test with no server. It must NOT raise:
#: a refusal comes back as `unreadable_reason`, because an exception here would
#: take the whole run and every finding with it.
SecondPassJudge = Callable[
    [Sequence[ReviewFinding], Sequence[Hunk]],
    Awaitable[SecondPassVerdict],
]


@dataclass(frozen=True)
class GroupJudgement:
    """What one group's model pass produced: a reply, or the reason there is none.

    Never neither, and never both. ``reason`` non-empty means the pass did not
    produce an answer, and every unit of that group is FAILED carrying it — which
    is what keeps the coverage arithmetic honest when a group dies.
    """

    reply: str = ""
    reason: str = ""
    #: The models the host worker's endpoint said ANSWERED this group (ADR-166), sorted;
    #: empty when it named none. Recorded on every unit the reply accounts for.
    answered_by: tuple[str, ...] = ()


def answered_as_recorded(models: Sequence[str], chosen: str) -> str:
    """The endpoint's names, with the CHOSEN model's own qualifier restored.

    Recording the base id would make every review under a qualifier-bearing model fail
    ADR-166's "Answered by X, not Y" check — the chosen id and the answer differ by the
    qualifier alone, which is the same model. So a name that matches the chosen id apart
    from its qualifier is recorded AS the chosen id; every other name stays verbatim,
    because a DIFFERENT model answering is exactly what that check exists to catch.
    """
    chosen_base = model_without_context_qualifier(chosen)
    recorded: list[str] = []
    for model in models:
        name = model.strip()
        if not name:
            continue
        recorded.append(
            chosen if model_without_context_qualifier(name) == chosen_base else name,
        )
    return ", ".join(recorded)


#: Recorded on a unit that changed but carries nothing readable — a binary file
#: is the measured case. Named rather than silent: the unit IS in the denominator
#: (it changed), and a reader must be able to tell "not reviewed, deliberately"
#: from "reviewed, nothing found".
NO_MATERIAL = (
    "the unit changed but carries no readable diff — a binary file, or content "
    "the diff reader could not produce hunks for — so nothing was judged"
)

#: Recorded on a unit whose FILE says it has material and does not say what
#: identifies it. Not a silent fallback to the empty string: every such unit
#: would then carry one fingerprint and reuse each other's verdicts, which is the
#: direction that fails without a symptom.
NO_MATERIAL_ID = (
    "the file said it carries material but named nothing that identifies it, so "
    "no stored result could safely be matched to it — reviewed afresh"
)

#: How the composed groups are judged. Async because every real implementation
#: crosses a process boundary; a callable because none of that belongs here.
Judge = Callable[[Sequence[ReviewGroupInput]], Awaitable[Sequence[GroupJudgement]]]


@dataclass(frozen=True)
class HunkReading:
    """The hunks of named files, or the reason they could not be read.

    An EMPTY ``unreadable_reason`` means the read ANSWERED, following the shared
    `ChangedFiles` / `DiffHunks` precedent — and it is load-bearing for the same
    reason: an empty hunk list alone cannot separate "these files have no lines"
    from "the tree could not be reached", and placement treats those opposite.
    """

    hunks: tuple[Hunk, ...] = ()
    unreadable_reason: str = ""


#: Fetching the hunks of named files, AFTER the replies are in.
#:
#: Whole files rather than paths, because `-M` needs both ends of a rename in the
#: pathspec to match one: asked for the new path alone git prints a whole-file
#: addition, and every untouched line becomes quotable material a finding can
#: anchor to cleanly.
#:
#: A callable for the same reason `Judge` is one, and it must NOT raise: a tree
#: that cannot be read is a `HunkReading` carrying the cause, because an exception
#: here would discard every answer the run had already collected.
HunkReader = Callable[[Sequence[DiffFile]], Awaitable[HunkReading]]


@dataclass(frozen=True)
class RunReport:
    """Everything one run produced, in the shapes the reader already knows.

    ``coverage`` and ``placement`` are separate on purpose: they answer different
    questions and can disagree loudly. A run can cover every unit and place no
    finding, or place everything it found while covering a third of the change —
    and a reader shown one number would draw the wrong conclusion from either.
    """

    coverage: Coverage
    #: The findings that SURVIVED the second pass, never the raw list.
    #:
    #: `placement` still counts what anchoring found, so the two can legitimately
    #: disagree: a finding whose quote appears nowhere is counted there and absent
    #: here. That is not a discrepancy — one says what the run could place, the
    #: other says what it stands behind — and `second_pass` names the difference.
    findings: tuple[ReviewFinding, ...] = ()
    nodes: tuple[OverlayNode, ...] = ()
    grouping: Grouping | None = None
    placement: PlacementCounts | None = None
    #: Whether the findings above were checked a second time, and what it removed.
    #:
    #: ``None`` only on a report built before this field existed. A run always
    #: produces one — even a run with no judge, where it says SKIPPED — because
    #: "the pass did not happen" is the fact a publisher acts on, and its absence
    #: would read as "no need to ask".
    second_pass: SecondPassReport | None = None
    #: Why the findings could not be placed, when a late read of the hunks failed.
    #:
    #: Its own field rather than a placement cause, because the two are different
    #: facts: `FILE_NOT_SUPPLIED` says the file never reached the reviewer, and
    #: that is FALSE here — it reached the reviewer, the model read it and raised
    #: a finding against it, and only the read BACK failed. Reporting the first
    #: would send whoever acts on it to check what the group was shown.
    hunks_unreadable: str = ""
    #: What the writer retires after this run's nodes land, or ``None`` for a run
    #: with no line to write to (source I4). See `FindingRetirement`.
    retirement: FindingRetirement | None = None


@dataclass(frozen=True)
class FindingRetirement:
    """What a run's write must retire, named by the run that knows it.

    A finding is keyed by what it SAYS, not by its unit (`domain/authored.py`), so
    a unit's new verdict creates new nodes and cannot replace the old ones by
    address. The writer therefore retires, after the run's own nodes land, every
    model finding of the line none of whose verdicts (`review_verdicts`) is a
    current unit verdict of this incarnation any more — an idempotent rule, so a
    retirement that failed once is repeated by the next run's write.

    ``rejudged`` exists for findings written before verdicts were recorded: such a
    finding is retired when the unit it is PLACED in got a new verdict in THIS
    run. One placed nowhere carries no unit at all and is never retired — the
    blind spot of that population, stated here rather than guessed around.

    ``keep`` is every finding this run authored, retired by nothing: the run
    stands behind it even when its unit's verdict could not be stored (an
    unidentifiable unit has no stored verdict to point at, so by the rule above
    its findings would otherwise go the moment they were written).

    ``change`` is every path of the line's WHOLE change — the units' lookup paths, so a
    renamed file's old name counts too — when this run was handed the whole change, and
    ``None`` when it was not (ADR-171). A stored verdict of a path outside it belongs to a
    file the line no longer changes, and it goes with its findings. ``None`` is not "the
    change is empty": a caller's diff (I5) is a slice of the line, and the files it leaves
    out are still part of the line's change, so a slice retires nothing on this ground.
    """

    incarnation: str
    rejudged: frozenset[str]
    keep: frozenset[str]
    change: frozenset[str] | None = None


#: What `review_verdicts` names for a unit whose verdict could not be identified.
#: Never a stored unit fingerprint (those are sha256 hex), so a finding pointing at
#: it is never "current" and goes with the next write that does not re-raise it —
#: which is right, because such a unit is judged afresh on every run.
_NO_VERDICT = "unidentified"


def _unit_hunks(hunks: Sequence[Hunk]) -> dict[str, tuple[Hunk, ...]]:
    by_path: dict[str, list[Hunk]] = {}
    for hunk in hunks:
        by_path.setdefault(hunk.file_path, []).append(hunk)
    return {path: tuple(items) for path, items in by_path.items()}


def _diff_text(hunks: Sequence[Hunk]) -> str:
    """The material a unit is judged on, rebuilt from the SAME hunks placement
    reads. Two inputs — one text for the prompt, one structure for anchoring —
    would let a model quote from material the placer never saw, and every such
    finding would come back unplaceable with no way to tell why.

    The rendering itself lives in the shared contract, because that argument has a
    THIRD party now: on the branch road the hunks never travel, and the worker reads
    them out of its checkout and renders them there. Three renderings of one idea is
    two too many, so all of them call `render_material`.
    """
    return render_material(hunks)


def _request(
    group: UnitGroup,
    *,
    pending: Sequence[UnitKey],
    hunks_by_path: Mapping[str, tuple[Hunk, ...]],
    rules: Mapping[str, RuleSet],
    tree: OverlayWatermark,
    previous_of: Mapping[str, str],
    model: str,
    language: str,
) -> ReviewGroupInput:
    """One group, reduced to the units this run still owes an answer for.

    ``model`` is the reviewer the run's fingerprints are signed with, and it is the
    one that must judge: the host worker passes it to ``claude --model`` verbatim.
    Taken from the SAME identity that signs (`ReviewerIdentity.reviewer_class`), so
    the model named in a stored verdict and the model that produced it cannot be two
    strings — until 2026-09-22 the worker ran its own default and they were.

    ``tree`` travels as the group's two ends: the commits the reviewer's checkout is
    written at and its own material is read between — the run's ADDRESS, the same
    fact the workflow writes the tree from. It is not the ``overlay`` the
    fingerprints are signed with, and the two differ on the pre-commit road (I5),
    where the tree is the caller's base and the watermark is the line's. They were
    one parameter until 2026-09-23, and on a base line — no overlay, so an empty
    watermark — the reviewer was told its tree was "commit , the head of the reviewed
    range, the change ALREADY applied" while it stood in the tree BEFORE the change.
    Empty on source I4, which has no repository and sends its hunks instead.

    ``previous_of`` is the other side of each rename, by NEW path. It is not on
    `UnitKey` on purpose (a rename would then be a different unit and re-review
    content nobody touched), and the reviewer's pathspec needs it: without both ends
    ``-M`` cannot match the rename and the file arrives as a whole new addition.
    """
    # The rules by NAME, never by body (ADR-169, contract v10): each name is derived from
    # the identity the unit's fingerprint signs (`RuleIdentity`), the orchestrator
    # stages the bodies under those names before any dispatch, and the host worker reads
    # them there — so the model reads exactly the rules the unit is signed with, and no
    # Temporal message carries a body. Until 2026-09-25 the bodies rode every call, and
    # one review of 270 files started at 12.9 MB and was refused at Temporal's 4 MiB wall.
    names: list[str] = []
    seen: set[str] = set()
    for key in pending:
        rule_set = rules.get(key.path)
        # A rule set that could not be READ contributes nothing rather than an
        # empty tuple: `identities` is None for it, and the difference is already
        # carried by the unit's fingerprint, which refuses.
        for identity in (rule_set.identities or ()) if rule_set else ():
            name = staged_rule_name(identity.fqn, identity.content_hash)
            if name not in seen:
                seen.add(name)
                names.append(name)
    return ReviewGroupInput(
        anchor=group.anchor,
        units=[
            ReviewUnitInput(
                path=key.path,
                operation=key.operation,
                hunks=_diff_text(hunks_by_path.get(key.path, ())),
                previous_path=previous_of.get(key.path, ""),
            )
            for key in pending
        ],
        rule_refs=names,
        base_sha=tree.base_sha,
        head_sha=tree.tip_sha,
        model=model,
        # The language the worker writes in, from the SAME identity that signs: the
        # worker composes its instruction from it (`review_instruction`), and the
        # fingerprint folded that instruction's text (ADR-165).
        language=language,
    )


def _fit_the_wire(
    keys: tuple[UnitKey, ...],
    build: Callable[[tuple[UnitKey, ...]], ReviewGroupInput],
) -> tuple[list[tuple[ReviewGroupInput, tuple[UnitKey, ...]]], list[tuple[UnitKey, str]]]:
    """The call for *keys*, cut by its units until each part weighs at most
    `REVIEW_CALL_CAP_BYTES` on the wire — and the units that alone weigh more.

    A TRANSPORT cut, exactly like the posture's unit cap before it: every part keeps the
    group's anchor, so no fingerprint depends on it. On the road where Council measures the
    change a call carries names and paths and weighs a few hundred bytes, so nothing is ever
    cut; only a caller's own diff (sources I4, I5) can approach the cap. Halving rather than
    packing: it keeps neighbouring files together, and a caller's diff heavy enough to need it
    is rare enough that the number of calls does not matter.

    Why a cap at all: a dispatch is one wave of calls (`REVIEW_CALLS_IN_FLIGHT`), and a call
    capped at 96 KiB is what keeps any wave under Temporal's 2 MiB start ceiling by
    construction — without it, one large diff made the whole run's single start too big to
    send, and nothing was reviewed (5.M.4; production 2026-09-25 for the rules).
    """
    fitted: list[tuple[ReviewGroupInput, tuple[UnitKey, ...]]] = []
    oversized: list[tuple[UnitKey, str]] = []
    pending: list[tuple[UnitKey, ...]] = [keys]
    while pending:
        part = pending.pop(0)
        request = build(part)
        weight = review_call_wire_bytes(request)
        if weight <= REVIEW_CALL_CAP_BYTES:
            fitted.append((request, part))
        elif len(part) == 1:
            oversized.append((part[0], _too_heavy_to_send(part[0], request, weight)))
        else:
            half = len(part) // 2
            pending[0:0] = [part[:half], part[half:]]
    return fitted, oversized


def _too_heavy_to_send(key: UnitKey, request: ReviewGroupInput, weight: int) -> str:
    """Why one file was not reviewed: the call carrying it ALONE is heavier than a call may be.

    Two things can make it so, and they have different owners, so the sentence names the one
    that does: the file's own diff (the developer's to route elsewhere) or the names of the
    rules reaching the file (the rulebook's owner's to thin). Each is weighed the way the
    converter writes it, so the two parts add up to the weight printed beside them.
    """
    diff = sum(len(json.dumps(unit.hunks).encode("utf-8")) for unit in request.units)
    names = len(json.dumps(request.rule_refs).encode("utf-8"))
    head = (
        f"{key.path} was not reviewed: the review call carrying it alone weighs {weight} bytes "
        f"as Temporal would carry it, over the {REVIEW_CALL_CAP_BYTES}-byte cap one call may "
        f"weigh (sixteen calls share one Temporal message with a 2 MiB ceiling)"
    )
    if diff >= names:
        return (
            f"{head}; {diff} bytes of it are the file's diff. Next step: review this file on "
            f"its branch, where Council reads the diff from the repository instead of carrying it"
        )
    return (
        f"{head}; {names} bytes of it are the names of the {len(request.rule_refs)} rules "
        f"reaching this file. Next step: the project has more rules applying to one file than "
        f"one review call can name — merge or retire rules that reach every file"
    )


def _raised_anything(reply: str) -> bool:
    """Did this reply put forward a finding to place?

    Reads with the SAME function `_reading` reads with, and decides nothing: a
    reply that defeats the reader answers False here and is still recorded as
    FAILED by `record_turn`, with the reader's own sentence. A private judgement
    of "did it say something" would be a second reader of one model answer.
    """
    read = read_reply(reply)
    return isinstance(read, ReadReply) and bool(read.findings)


def _place(
    raw_file: str, fragment: str, *, hunks: Sequence[Hunk],
) -> tuple[Place | None, Anchor]:
    anchor = anchor_fragment(fragment, hunks=hunks, claimed_file=raw_file)
    return anchor.place, anchor


#: The scope of a reading that names no call — the supplied road's tests and any caller that has
#: no rules to read a named rule against: every rule a finding names is then dropped, as unknown.
_NO_CALL = CallScope()


def _call_of(members: Sequence[UnitKey], rules: Mapping[str, RuleSet]) -> CallScope:
    """What one call was about: its units, and the rules it was given (by name, for `rule`)."""
    paths = tuple(key.path for key in members)
    return CallScope(speaks_for=paths, rules=rules_by_name(paths, rules))


def _reading(
    reply: str,
    *,
    hunks: Sequence[Hunk],
    anchors: list[Anchor],
    line: _AuthoringLine | None = None,
    authored_out: list[AuthoredFinding] | None = None,
    call: CallScope = _NO_CALL,
) -> TurnReading:
    """Turn one reply into findings, or into the reason it could not be read.

    Placement happens HERE rather than after the ledger, because a finding whose
    fragment cannot be found is still a finding — it carries its cause and is
    reported — while the UNIT it was raised against is checked either way. Doing
    it later would tempt the caller to treat an unplaceable finding as a failed
    unit, which is a different and wrong claim.
    """
    read = read_reply(reply)
    if isinstance(read, UnreadableReply):
        return TurnReading(unreadable_reason=read.reason)
    return TurnReading(
        findings=_findings_of(
            read, hunks=hunks, anchors=anchors,
            line=line, authored_out=authored_out, call=call,
        ),
        declarations=read.declarations,
    )


#: Stands in for a finding the model gave no category, and it is a CONSTANT for
#: one reason: `rule` is hashed into `finding_fingerprint`, so it is part of the
#: finding's identity.
#:
#: The severity was used here until 2026-09-02, and the defect is invisible until
#: you follow `rule` to the hash. A model that re-graded the same finding — `high`
#: on one run, `medium` on the next — gave it a DIFFERENT fingerprint, so the run
#: stored a second node for one finding and never retired the first. A grade is a
#: judgement about a finding; it must not decide which finding it is.
#:
#: An empty string is not available: `finding_fingerprint` refuses it outright
#: ("the finding names no rule, so two different findings would sign alike"), and
#: refusing would LOSE every uncategorised finding rather than merely blurring it.
#: So the stand-in has to exist, and its only requirement is that it never moves.
UNCATEGORISED = "review/uncategorised"


@dataclass(frozen=True)
class _AuthoringLine:
    """The address a composed finding is stored under.

    A dataclass rather than three parameters threaded through two functions: the
    three are only ever passed together, and `branch_overlay_id` refuses any
    proper subset of them — so a signature that lets them travel apart offers a
    combination the composer rejects.
    """

    project_id: str
    repo_id: str
    branch: str


def _findings_of(
    read: ReadReply,
    *,
    hunks: Sequence[Hunk],
    anchors: list[Anchor],
    line: _AuthoringLine | None = None,
    authored_out: list[AuthoredFinding] | None = None,
    call: CallScope = _NO_CALL,
) -> tuple[ReviewFinding, ...]:
    out: list[ReviewFinding] = []
    for raw in map(call.resolve, read.findings):
        place, anchor = _place(raw.file_path, raw.fragment, hunks=hunks)
        anchors.append(anchor)
        rule = raw.category or UNCATEGORISED
        # Authored HERE and nowhere later: `author_finding` needs the model's
        # `fragment` — the fingerprint is taken over it — and `ReviewFinding` does
        # not carry one. The pair (raw, anchor) exists in this loop and in no
        # other place, so composing afterwards would mean reconstructing it, and a
        # positional join against `anchors` is broken by the second pass.
        #
        # `line is None` on the supplied road (source I4), which arrives with
        # neither repository nor branch: `branch_overlay_id` refuses half an
        # address rather than composing a scope that names no line, and this is
        # the same guard `compose_run` is called under.
        authoring = (
            author_finding(
                project_id=line.project_id, repo_id=line.repo_id,
                branch=line.branch, rule=rule, raw=raw, anchor=anchor,
                speaks_for=call.speaks_for,
            )
            if line is not None else None
        )
        if authoring is not None and authoring.finding is not None:
            if authored_out is not None:
                authored_out.append(authoring.finding)
            fingerprint = authoring.finding.properties["fingerprint"]
            unusable = ""
        else:
            # The refusal travels instead of the key; empty on the supplied road too —
            # no line means the question was never asked: a third state, not a refusal.
            fingerprint = ""
            unusable = authoring.refused_reason if authoring is not None else ""
        out.append(ReviewFinding(
            rule=rule,
            fingerprint=fingerprint,
            fingerprint_unusable_reason=unusable,
            judgement=raw.comment,
            # What the model said ABOUT the judgement. Dropped here until
            # 2026-09-02, and nothing failed: `reply.py` sorts by `severity`, so
            # the value was real and load-bearing right up to this hop, and the
            # proto's own fields read as measured-and-empty on every surface.
            severity=raw.severity,
            category=raw.category,
            suggestion=raw.suggestion,
            reasoning=raw.reasoning,
            places=(place,) if place is not None else (),
            # WHY it has no place, carried from the anchor rather than left behind.
            # The model always quotes a fragment, so an empty `places` always means
            # the placement refused, and the cause says which of four refusals: the
            # second-pass filter reads exactly ONE of them as a ground for removal,
            # and a person reads each as its own sentence (`no_place_because`).
            unplaceable=anchor.unplaceable,
            title=raw.title, violates_fqn=raw.violates_fqn, violates_name=raw.rule_named,
            # The code the quote was placed on, cut from the hunk it was found in —
            # the same material this loop placed against, and nothing read later.
            excerpt=anchor.excerpt,
        ))
    return tuple(out)


def _one_per_address(authored: Sequence[AuthoredFinding]) -> list[AuthoredFinding]:
    """One node per finding address — the identity `domain/authored.py` gives a model finding.

    Two findings with one identity (one rule, one quoted fragment) are one finding said twice,
    and the address holds ONE. Composed as two, they reached the writer at one address and it
    refused the line's WHOLE review state: a collision is what a composer defect looks like, and
    it cannot tell the two apart (measured 2026-09-27, ADR-169 — a reviewer quoting one line
    twice cost the line every unit it had just reviewed).

    The first is kept; the units the others spoke for join its own (`REVIEW_UNITS`), so a later
    verdict on any of them retires it. **What it does NOT keep**, by the address's design: the
    second wording, and the second file's place when two files quote one fragment under one
    rule — the address has room for neither, which is what keeps it stable across edits.
    """
    by_address: dict[str, AuthoredFinding] = {}
    for finding in authored:
        first = by_address.get(finding.fqn)
        if first is None:
            by_address[finding.fqn] = finding
            continue
        units = {
            *first.properties[REVIEW_UNITS].split("\n"),
            *finding.properties[REVIEW_UNITS].split("\n"),
        } - {""}
        by_address[finding.fqn] = dataclasses.replace(
            first, properties={**first.properties, REVIEW_UNITS: "\n".join(sorted(units))},
        )
    return list(by_address.values())


def _absent_from_the_base(unit: ReviewUnit) -> bool:
    """Whether this unit's file has no node on the BASE graph, by construction.

    Entity-scope conventions bind to graph nodes, and the graph describes the
    base. So a file that does not exist there cannot receive an entity rule, no
    matter how many the project has written — while project-scope rules reach it
    anyway. The run would otherwise report `with_rules` over a rulebook part of
    which was never reachable for that file.

    Two shapes, and the second is the one a reader misses. A file ADDED on this
    branch is obvious. A RENAMED file is not: git reports `R` and this product
    maps it to ``modified`` (`git_branches`), so the operation says nothing —
    what says it is a non-empty ``previous_path``, because the NEW path is the
    one an entity rule would have to bind to and that path is not on the base
    either.

    Derived from what the run already holds rather than asked of the graph. That
    keeps this a single mechanism, which is the whole reason ADR-061 declines to
    build the second one (B5.3.b) — and it is what makes the number a LOWER
    bound: a file present on the base but never ANALYSED is invisible here, and
    naming that population is exactly the deferred question.
    """
    return unit.key.operation == "added" or bool(unit.previous_path)


async def run_review(
    *,
    project_id: str,
    repo_id: str,
    branch: str,
    incarnation: str,
    files: Sequence[DiffFile],
    hunks: Sequence[Hunk],
    rules: Mapping[str, RuleSet],
    reviewer: ReviewerIdentity,
    overlay: OverlayWatermark,
    tree: OverlayWatermark,
    stored: Mapping[str, StoredResult],
    judge: Judge,
    allow_reuse: bool,
    units_per_call: int,
    whole_change: bool,
    truncated: str = "",
    unmeasurable: str = "",
    second_pass: SecondPassJudge | None = None,
    read_hunks: HunkReader | None = None,
    reviewed_sha: str = "",
    reviewed_from_sha: str = "",
    merged_in_sha: str = "",
) -> RunReport:
    """Run one review over ``files`` and report what it covered and found.

    ``whole_change`` says whether ``files`` is the line's WHOLE change — true only where
    this service measured it (the branch road) — and licenses the write to retire the
    stored verdicts of files outside it (`FindingRetirement.change`, ADR-171). A caller's
    diff (I5) is a slice: claiming the whole for it would erase the review of every file
    the slice leaves out. Keyword-only with no default, like ``allow_reuse``: a new road
    cannot reach this without saying which it is.

    ``reviewed_sha`` is the COMMIT this review judges, when it judges one — the
    caller knows its road and this function does not: the branch road judges the
    line's head, the pre-commit road judges an uncommitted diff over a base and so
    judges no commit. Empty means "no commit to name", and it is carried on the
    coverage and the state node with the reviewer's model (`Coverage.reviewed_sha`).
    A caller that leaves it out produces a review a reader cannot tie to a commit,
    never one tied to the wrong commit. ``reviewed_from_sha`` and ``merged_in_sha`` are
    the other end of that range and the commit that merged it (`Coverage.reviewed_from_sha`),
    carried the same way and for the same reason.

    ``overlay`` and ``tree`` are two facts that coincide only on the branch road.
    ``overlay`` is the line's watermark and signs every fingerprint — WHAT state of
    the graph a verdict was taken under. ``tree`` is where the reviewer stands and
    what its material is read between — the run's address. On the pre-commit road
    (I5) the tree is the caller's base while the watermark is wherever the line was
    last analysed, and telling the reviewer the one while standing it in the other
    is the defect `_request` documents. Required, with no default, like the two
    below it.

    ``units_per_call`` caps how many units one model call carries — the reviewer's
    POSTURE decides it (`grouping.units_per_call`), because a reviewer standing in a
    tree explores every unit it is given and a blind one does not. Also keyword-only
    with no default, for the same reason as ``allow_reuse`` below: the day a caller
    could leave it out, a sighted run would go back to sending a whole directory as one
    call — the shape that timed out at two units on 2026-09-23. It is a TRANSPORT
    number: the pieces keep their group's anchor, so no fingerprint depends on it.

    ``allow_reuse`` is keyword-only with NO DEFAULT, following `plan_run` and
    `decide_reuse`: a new call site cannot reach this without answering the
    question, and answering ``False`` leaves a named reason on every unit rather
    than silence.

    ``truncated`` is the run's own statement that it stopped early. It reaches
    `Ledger.finalise` through `compose_run`, so every unit this run never got to
    stores WHY instead of looking merely absent.

    ``second_pass`` is the model's half of block B6 — the judge that says which
    findings a line of the diff refutes. ``None`` means no judge is configured,
    and the run then reports the pass as SKIPPED rather than silently omitting it:
    a publisher must be able to tell "checked, nothing wrong" from "nobody looked",
    and those are the same empty findings list without this.

    ``unmeasurable`` is the opposite statement and travels the same road: the run
    finished, and its coverage is not a number because the file list came from the
    caller rather than from an enumeration (source I4). It changes nothing about
    what is judged — the findings of an unmeasurable run are as real as any
    other's — only about what the run is willing to CLAIM. See
    `SUPPLIED_LIST_HAS_NO_DENOMINATOR`.
    """
    units = select_units(files)
    # Grouping precedes fingerprinting because the anchor is PART of the
    # fingerprint — see the module docstring for what the other order costs.
    grouping = group_units(units)
    anchor_of = {key: group.anchor for group in grouping.groups for key in group}
    # The FILE behind each unit, because both of the questions this run asks
    # about material — is there any, and what identifies it — are answered by the
    # producer on the file rather than derived here. See `DiffFile`.
    file_of = {file.path: file for file in files}
    # By NEW path, and only where a file actually moved: an entry mapping a path to
    # itself would put the same end in the reviewer's pathspec twice.
    previous_of = {
        file.path: file.previous_path
        for file in files
        if file.previous_path and file.previous_path != file.path
    }
    hunks_by_path = _unit_hunks(hunks)

    prints: dict[UnitKey, Fingerprint] = {}
    # Counted in the SAME pass that asks for each unit's rules. A second walk
    # would be a second answer to "did this unit have rules", and the two drift.
    #
    # THREE buckets, not two. An unreadable set (`rules is None`) and a path with
    # no entry at all both mean "we could not tell", and folding them into
    # `without_rules` would make "0 of 10 had rules" say two opposite things: the
    # project has written no review rules, or we failed to ask. The first is a
    # legitimate configuration; the second is a fault.
    with_rules = without_rules = unknown = 0
    # Counted in the SAME walk and kept OUT of the three, because it answers a
    # different question: not "did this unit have rules" but "could an entity
    # rule have reached it at all". See `RuleReach` for why folding them would
    # restore the silence this exists to break.
    unreachable = 0
    for unit in units:
        if _absent_from_the_base(unit):
            unreachable += 1
        rule_set = rules.get(unit.key.path)
        if rule_set is None or rule_set.rules is None:
            unknown += 1
        elif rule_set.rules:
            with_rules += 1
        else:
            without_rules += 1
        file = file_of.get(unit.key.path)
        if file is not None and file.has_material and not file.material_id:
            # A producer that did not answer, made LOUD. Signed with the empty
            # string every such unit would share one fingerprint and hand back
            # each other's verdicts; refused, the unit is re-reviewed and the
            # cause is readable in `rechecked_because`.
            prints[unit.key] = Fingerprint(unusable_reason=NO_MATERIAL_ID)
            continue
        prints[unit.key] = fingerprint(
            key=unit.key,
            material=file.material_id if file is not None else "",
            # `identities`, and `None` when the set could not be read — which
            # `fingerprint` turns into a REFUSED fingerprint carrying the reason,
            # so the unit is re-reviewed rather than scored against a subset.
            rules=rule_set.identities if rule_set else None,
            reviewer=reviewer,
            # `.get` without a default: a unit missing from the grouping has NO
            # anchor (`None`, refused), which is not the root's `""`.
            group_anchor=anchor_of.get(unit.key),
            overlay=overlay,
        )

    # The three buckets are filled by ONE walk over `units`, and `selected` is
    # `len(units)` — so `reach.total == coverage.selected` holds by construction
    # rather than by arithmetic. Pinned by a test, not by a runtime assert:
    # an assert here is stripped under -O, and the property belongs where a
    # reader can see it fail.
    reach = RuleReach(
        with_rules=with_rules, without_rules=without_rules, unknown=unknown,
        entity_rules_could_not_bind=unreachable,
    )

    plan = plan_run(units, fingerprints=prints, stored=stored, allow_reuse=allow_reuse)
    ledger = plan.ledger
    pending_keys = {p.unit.key for p in plan.pending}
    # Why each unit had to be judged instead of reused. `plan_run` decides it per unit and puts
    # it on `Pending`; without it, a run that paid full price because a read failed reads the
    # same as one that paid it because the change was large. Kept in the COVERAGE, on the line
    # road only — see `Coverage.rechecked_because`.
    rechecked: dict[str, int] = {}
    if repo_id and branch:
        for pending in plan.pending:
            cause = pending.reason or "no reason was recorded"
            rechecked[cause] = rechecked.get(cause, 0) + 1

    owed: list[UnitGroup] = []
    for group in grouping.groups:
        members = []
        for key in group:
            if key not in pending_keys:
                continue
            file = file_of.get(key.path)
            if file is not None and not file.has_material:
                # No material, so nothing to judge — see the module docstring.
                # Sending it would buy a verdict about an empty prompt and store
                # it as a review.
                ledger.record(key, Outcome.WAIVED, reason=NO_MATERIAL)
                continue
            members.append(key)
        if members:
            owed.append(UnitGroup(anchor=group.anchor, units=tuple(members)))

    # Cut AFTER the reused and waived units are gone, so a call carries up to the cap
    # of units that actually need a model — cutting the whole group first would send
    # a directory of twenty mostly-reused files as ten half-empty calls. Each piece
    # keeps its group's anchor, which is what the fingerprints above were signed with.
    requests: list[ReviewGroupInput] = []
    dispatched: list[tuple[UnitKey, ...]] = []
    calls = split_for_transport(Grouping(groups=tuple(owed)), max_units=units_per_call)
    for piece in calls:

        def build(keys: tuple[UnitKey, ...], piece: UnitGroup = piece) -> ReviewGroupInput:
            return _request(
                piece, pending=keys, hunks_by_path=hunks_by_path, rules=rules,
                tree=tree, previous_of=previous_of, model=reviewer.reviewer_class,
                language=reviewer.language,
            )

        fitted, oversized = _fit_the_wire(piece.units, build)
        for request, keys in fitted:
            requests.append(request)
            dispatched.append(keys)
        for key, reason in oversized:
            ledger.record(key, Outcome.FAILED, reason=reason)

    findings: list[ReviewFinding] = []
    anchors: list[Anchor] = []
    #: Composed beside each finding, filtered AFTER the second pass. The line is
    #: None on the supplied road, which has neither repository nor branch — the
    #: same condition `compose_run` is guarded by below.
    authored: list[AuthoredFinding] = []
    authoring_line = (
        _AuthoringLine(project_id=project_id, repo_id=repo_id, branch=branch)
        if repo_id and branch else None
    )
    hunks_unreadable = ""
    if requests:
        judgements = await judge(requests)
        if len(judgements) != len(requests):
            # Positional mapping, so a length mismatch would silently attribute
            # one group's findings to another's units. Refused as a whole rather
            # than zipped short: a partial answer here is not a partial run, it is
            # an answer nobody can align.
            msg = (
                f"the judge answered {len(judgements)} of {len(requests)} groups; "
                f"outcomes are mapped positionally, so a short answer would "
                f"attribute findings to units that were never reviewed"
            )
            raise ValueError(msg)

        # The hunks are fetched HERE, between the replies and the placement, and
        # only for the groups that actually said something. That ordering is the
        # whole reason the branch road works at all: reading every hunk of every
        # file up front is what carries a large change past Temporal's 2 MiB
        # payload ceiling, and a review that finds nothing — the common case on a
        # healthy branch — then pays for no read whatsoever.
        #
        # Read ONCE for every speaking group rather than per group: one call is
        # one clone stood up, and N calls would stand up N.
        #
        # `read_reply` is pure, so parsing each reply here and again inside
        # `record_turn` cannot produce two different answers. What it must not do
        # is DECIDE anything — the outcome of a turn stays `record_turn`'s, and
        # this pass only asks "did this group raise anything to place".
        if read_hunks is not None:
            wanted: list[DiffFile] = []
            for members, judgement in zip(dispatched, judgements, strict=True):
                if judgement.reason or not _raised_anything(judgement.reply):
                    continue
                wanted.extend(
                    file for key in members
                    if (file := file_of.get(key.path)) is not None
                )
            if wanted:
                reading = await read_hunks(wanted)
                hunks_unreadable = reading.unreadable_reason
                for path, items in _unit_hunks(reading.hunks).items():
                    hunks_by_path[path] = items

        for members, judgement in zip(dispatched, judgements, strict=True):
            if judgement.reason:
                for key in members:
                    ledger.record(key, Outcome.FAILED, reason=judgement.reason)
                continue
            # The hunks THIS GROUP was shown, not the whole diff. A finding is
            # placed against the material the model actually read, so
            # `FILE_NOT_SUPPLIED` means what it says — "that file never reached
            # this reviewer" — and stage 3 cannot relocate a quote into a file
            # the model never saw, where a match is coincidence rather than a
            # find. Searching the whole diff makes that cause unreachable and
            # quietly turns every coincidence into a placed finding: measured,
            # a quote of another group's file came back placed on its line.
            shown = tuple(
                hunk for key in members
                for hunk in hunks_by_path.get(key.path, ())
            )
            findings.extend(record_turn(
                ledger, members, reply=judgement.reply,
                answered_as=answered_as_recorded(
                    judgement.answered_by, reviewer.reviewer_class,
                ),
                # `shown` bound as a default: the lambda outlives this iteration
                # inside `record_turn`, and a free variable would place every
                # group's findings against the LAST group's material.
                read=lambda reply, shown=shown, members=members: _reading(
                    reply, hunks=shown, anchors=anchors,
                    line=authoring_line, authored_out=authored,
                    # The units of THIS call, bound like `shown` and for the same
                    # reason: they are what a finding placed nowhere speaks for.
                    call=_call_of(members, rules),
                ),
            ))

    # A run with no LINE has nothing that could survive it, and this is not an
    # optimisation: the overlay scope every node is addressed by is derived from
    # the repository AND the branch, and `branch_overlay_id` refuses half an
    # address rather than composing a scope that names no line. Source I4 arrives
    # with neither by construction — two calls carrying the same diff may be about
    # different code — so there is nothing to compose under.
    #
    # Deliberately NOT keyed on `unmeasurable`. The two coincide today (only the
    # supplied road has no line) and they are different questions: one is whether
    # coverage can be measured, the other is whether a result has an address. A
    # source that measured its own list and still had no line would need this
    # branch and not the other.
    # The second pass runs on the ASSEMBLED findings and before anything is
    # composed, because what a run stands behind is what it reports. `placement`
    # above still counts what anchoring found, so the two answer different
    # questions and may legitimately disagree.
    verdict: SecondPassVerdict | None = None
    if second_pass is not None:
        # The material the findings were PLACED against — the request's hunks plus
        # what was read late for the groups that raised something — never the
        # request's alone. On the branch road the request carries none, so handing
        # the pass `hunks` left a judge whose only ground is a diff line with
        # nothing to judge: every branch run, and so every merge request the sweep
        # reviews, came back NOT_PERFORMED (measured 2026-09-23, run 7ad7bccf).
        placed_against = tuple(
            hunk for items in hunks_by_path.values() for hunk in items
        )
        verdict = await second_pass(tuple(findings), placed_against)
    # What the pass did about EACH finding, stamped before the filter while the indices
    # the verdict speaks in still line up (ADR-170). Per finding, not per run: on a
    # partial pass the run is not vouched for, but a comment a judged part kept was
    # checked — and a stored verdict whose finding reads unchecked is judged again.
    stamped = tuple(
        dataclasses.replace(finding, second_pass=stamp.value)
        for finding, stamp in zip(
            findings, finding_stamps(verdict, total=len(findings)), strict=True,
        )
    )
    surviving, pass_report = apply_second_pass(stamped, verdict=verdict)

    nodes = compose_run(
        project_id=project_id, repo_id=repo_id, branch=branch,
        incarnation=incarnation, ledger=ledger, fingerprints=prints,
        reach=reach, truncated=truncated, unmeasurable=unmeasurable,
        reviewed_sha=reviewed_sha, reviewer_model=reviewer.reviewer_class,
        reviewed_from_sha=reviewed_from_sha, merged_in_sha=merged_in_sha,
        rechecked_because=rechecked,
    ) if repo_id and branch else ()
    # Joined on the finding's OWN key, never on position: the second pass filters,
    # so the surviving list and the authored list stop being parallel the moment
    # it removes anything. A finding whose fingerprint was refused carries an
    # empty one and is deliberately absent from this set — storing it would create
    # a new node on every run, which is what the refusal exists to prevent.
    kept = {f.fingerprint for f in surviving if f.fingerprint}
    kept_authored = _one_per_address(
        [a for a in authored if a.properties["fingerprint"] in kept],
    )
    # The stamp each stored identity carries. Two findings said as one are one node
    # (`_one_per_address`), and when one copy stood unchecked the node must not read as
    # confirmed: the weaker stamp wins, so its units are judged again.
    stamp_of: dict[str, str] = {}
    for finding in surviving:
        if (finding.fingerprint
                and stamp_of.get(finding.fingerprint) != PassOutcome.NOT_PERFORMED.value):
            stamp_of[finding.fingerprint] = finding.second_pass
    # The verdict each unit got in THIS run, by path — what a finding points at so a
    # later verdict on the same unit can tell it is superseded. `_NO_VERDICT` for a
    # unit whose fingerprint was refused: it has no stored verdict to point at.
    verdict_of = {key.path: fp.value or _NO_VERDICT for key, fp in prints.items()}
    nodes = (*nodes, *(
        OverlayNode(
            fqn=a.fqn, label=FINDING_LABEL,
            properties={
                **a.properties,
                "review_verdicts": "\n".join(sorted({
                    verdict_of.get(path, _NO_VERDICT)
                    for path in a.properties[REVIEW_UNITS].split("\n")
                })),
                # Per FINDING, never per line: the page shows findings of many runs
                # side by side, and a reused unit keeps what an earlier run's pass
                # checked or did not. A line-level stamp would vouch for findings
                # this pass never saw — and, on a partial pass, deny the ones it did.
                "second_pass": stamp_of[a.properties["fingerprint"]],
            },
            absent=a.absent,
        )
        for a in kept_authored
    ))
    unit_of = {unit.key: unit for unit in units}
    retirement = FindingRetirement(
        incarnation=incarnation,
        rejudged=frozenset(
            path
            for key, outcome, _ in ledger.results()
            if outcome is Outcome.CHECKED
            for path in unit_of[key].lookup_paths()
        ),
        keep=frozenset(a.fqn for a in kept_authored),
        # Every SELECTED unit, whatever became of it: a unit whose call failed is still
        # part of the line's change, and its stored verdict stays. Normalised the way the
        # unit nodes file their `path` (`persist._unit_node`).
        change=frozenset(
            normalise_path(path) for unit in units for path in unit.lookup_paths()
        ) if whole_change else None,
    ) if repo_id and branch else None
    return RunReport(
        retirement=retirement,
        second_pass=pass_report,
        hunks_unreadable=hunks_unreadable,
        # `compose_run` already finalised the ledger; asking again is safe and
        # returns the same object, because finalise only sweeps units that were
        # never reached and there are none left after the first call. Stamped with
        # the same two facts the state node carries, so the run's own answer and
        # the stored line say one thing.
        coverage=dataclasses.replace(
            ledger.finalise(reach=reach, truncated=truncated, unmeasurable=unmeasurable),
            reviewed_sha=reviewed_sha,
            reviewer_model=reviewer.reviewer_class,
            reviewed_from_sha=reviewed_from_sha,
            merged_in_sha=merged_in_sha,
            rechecked_because=rechecked,
        ),
        findings=surviving,
        nodes=nodes,
        # What went to the model TOGETHER: the calls, not the directories they were
        # cut from — see `Grouping`. A run that sent nothing reports no share.
        grouping=Grouping(groups=calls),
        placement=placement_counts(anchors),
    )


__all__ = [
    "NO_MATERIAL",
    "NO_MATERIAL_ID",
    "FindingRetirement",
    "GroupJudgement",
    "HunkReader",
    "HunkReading",
    "Judge",
    "RunReport",
    "run_review",
]
