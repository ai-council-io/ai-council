"""The contract of ``ReviewGroupsWorkflow`` — its input and its per-group outcome.

Here rather than in the orchestrator because TWO services must agree on it and
neither may import the other: the orchestrator declares and runs the workflow;
review-service starts it BY NAME and decodes its result. A structurally-equal
copy on each side would be two dataclasses obliged to agree, and Temporal decodes
by FIELD NAME — so the day they diverge the workflow does not raise. It fails to
ACTIVATE, and Temporal retries that task about once a minute forever, which reads
as "the run is taking a while" rather than as an error.

That is the same placement rule `ApocExportDebouncerInput` already follows, and
for the same reason it was written down: graph-service must never import from
orchestrator-service.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from ai_council_shared.agent_job_contract import ReviewGroupInput


@dataclass
class ReviewMaterialAddress:
    """WHICH line is being reviewed. Not where its tree lives, not who owns it.

    An ADDRESS, never a path and never a secret — and deliberately not a project
    FACT either. review-service names only what it alone knows: the line under
    review and the two ends being compared. The workflow resolves the rest — the
    repository's clone URL, the owner's identity — from state-service, then
    materialises the checkout and mints the token, because only the orchestrator
    can: it holds git, the ``/clones`` volume and the deployment signing key.

    ## Why the project facts are not carried here

    The deciding reason is that the workflow is the CHOKEPOINT. Every sighted
    run passes through `ReviewGroupsWorkflow` and there is no second way in, so
    a resolution performed there cannot be skipped by a caller that does not
    exist yet. Resolution performed by the CALLER is a step every future road
    must remember: today there are two (the branch road and source I4), tomorrow
    a third, and the cost of forgetting it is not a crash — it is a run that
    quietly reviews on a context nobody looked at, which design fork 16 forbids.
    Put the step where the roads converge and forgetting it stops being
    possible.

    Note what this argument is NOT. It is not that an empty address would be
    indistinguishable from source I4's deliberate blindness — a caller-side
    address with a third state ("asked for, not resolved") would tell those two
    apart just as well. Distinguishability is necessary, and this placement
    delivers it, but it does not by itself pick the placement; a reader who
    weighs only that would rightly conclude the fork could be moved back into
    the caller. It cannot: a tri-state still relies on every future caller
    setting it.

    One supporting measurement. review-service has exactly ONE outbound channel
    (graph-service), and `knowledge/note/1149a495468347efa78da9a106d06e8a` records that the repository's
    provider and clone URL live in state-service rather than in the graph — so
    carrying them would mean a new service edge for facts review-service never
    reads.

    The consequence at this seam: with only line facts here the branch road
    always sets ``project_id``, so :attr:`wants_a_checkout` is always true there
    and every unresolvable project fact becomes a NAMED refusal raised by the
    workflow, never quiet blindness.

    **Empty is a posture, not a missing value.** The supplied-diff road (source
    I4) has no line and no tree by construction, so it sends no address and the
    reviewer stays blind — the honest answer there and the wrong one everywhere
    else.
    """

    project_id: str = ""
    repo_id: str = ""
    #: The two ends the review compares. Both must resolve in the clone, or the
    #: run refuses: a reviewer standing in a tree that lacks the reviewed commit
    #: would read the wrong code and never know.
    base_sha: str = ""
    head_sha: str = ""

    @property
    def wants_a_checkout(self) -> bool:
        """Whether this run asked for a tree at all.

        Read off `project_id` alone deliberately. A caller that named a project
        wants the sighted posture; anything else missing is a REFUSAL, not a
        quiet fall back to blind — see `ReviewGroupsWorkflow`.
        """
        return bool(self.project_id)

    @property
    def ends_resolved(self) -> bool:
        """Whether both ends of the comparison are named.

        Lives on the ADDRESS because two services need the same answer and cannot
        import each other: the prologue refuses an unresolved pair, and a caller
        that dispatched into that refusal would spend a run to be told something
        decidable from its own input. One predicate, read by both — two would be
        two opinions, and they only diverge once somebody tunes one of them.

        What it does NOT do: it says the pair was NAMED, never that either sha
        exists in any tree. That question needs a clone, and answering it is the
        prologue's job.

        Kept apart from `wants_a_checkout`, which asks whether a tree was wanted
        at all. A blind run (source I4) wants none and resolves none; a sighted
        run that resolved neither end is a different fact with a different remedy,
        and folding them would answer "you asked for no tree" to somebody whose
        branch is merely unanalysed.
        """
        return bool(self.base_sha) and bool(self.head_sha)


@dataclass
class ReviewGroupsInput:
    """The groups one run wants judged, in the order their outcomes come back.

    Order is part of the contract: outcomes are mapped onto groups POSITIONALLY,
    so a reordering would attribute one group's findings to another group's units
    — findings recorded against files nobody reviewed, with nothing reporting it.

    ``address`` is what the workflow needs to give those groups a checkout and a
    graph. It travels beside them rather than on each one because it is a property
    of the RUN: every group of one run reads the same tree as the same owner.
    """

    groups: list[ReviewGroupInput] = field(default_factory=list)
    address: ReviewMaterialAddress = field(default_factory=ReviewMaterialAddress)
    #: The convention bodies EVERY group of this run judges against, carried once.
    #:
    #: The same argument as ``address`` one paragraph up, applied to rules instead
    #: of to a tree: a rule that binds to every file of the change is a property of
    #: the RUN, and a property of the run belongs beside the groups rather than on
    #: each of them. `ReviewGroupInput.rules` are whole bodies, so on a large change
    #: the copies are most of the message — and the message is bounded
    #: (``limit.blobSize.error`` = 2 MiB, measured; see
    #: `ai_council_shared.workflows.review_change`). Over the ceiling nothing
    #: degrades: `StartWorkflowExecution` is refused whole and the run never begins.
    #:
    #: A review-service before ADR-169 lifted them here; `restore_shared_rules` puts
    #: them back on every group before any dispatch, so what the HOST worker receives
    #: is the same `ReviewGroupInput` it always received.
    #:
    #: EMPTY is an ordinary answer — the groups share no rule, or the caller did not
    #: hoist — and never a missing value.
    #:
    #: Since ADR-169 a dispatch names its rules instead (`ReviewGroupInput.rule_refs`) and
    #: hoists nothing; the field stays for a review-service one release behind, whose
    #: dispatches still carry bodies and still check the echo below.
    shared_rules: list[str] = field(default_factory=list)
    #: The project whose rules the groups NAME (ADR-169, contract v10): the workflow stages
    #: that project's rule bodies (`stage_review_rules`) before anything else, and the host
    #: worker reads each group's names from there. EMPTY is the input of a dispatch composed
    #: before rules travelled by name, and it runs exactly as it did — no staging command,
    #: so its recorded history replays (ADR-047 rule 1).
    rules_project_id: str = ""
    #: The name of the tree every dispatch of ONE review run stands in (ADR-169). A run is
    #: now several executions of this workflow, one wave each, and they share one checkout:
    #: `stand_up_review_checkout` keeps a tree it finds and only lengthens its hold. EMPTY
    #: names the tree after this execution, as every run did before.
    checkout_name: str = ""


@dataclass
class ReviewGroupOutcome:
    """What one group produced — an answer or a named failure, never neither.

    ``reason`` is non-empty exactly when the pass did not produce a reply, and
    ``reply`` is then empty. Two fields rather than one because the caller does
    different things with them: a reply is parsed into findings, a reason is
    recorded against every unit of the group as its cause of not being checked.

    ``anchor`` travels for diagnosis only — the mapping back onto units is
    positional, because two groups can legitimately share an anchor once a large
    directory is split for transport.
    """

    anchor: str = ""
    reply: str = ""
    reason: str = ""
    #: How many run-level rule bodies the workflow put back on this group.
    #:
    #: An ECHO, and the only thing that can make a version skew at this seam loud.
    #: The two services deploy separately (review-service `depends_on` names
    #: graph-service alone), so a new review-service can talk to an orchestrator one
    #: release behind for the length of a `compose up` — longer, if somebody rebuilt
    #: one service by hand. That orchestrator decodes `ReviewGroupsInput` FINE and
    #: silently drops `shared_rules`, and every group is then judged against fewer
    #: rules than the run signs its units with: a review that read less than it
    #: claims, reported as an ordinary success.
    #:
    #: A version field on the INPUT cannot catch that — a version gate only works
    #: when the new half is the reader, and here the old half is. The verdict has to
    #: come back from the doer, which is this. `TemporalGroupJudge` refuses the whole
    #: run when it hoisted rules and the answer says none were restored.
    #:
    #: Zero therefore means "this workflow inserted nothing", which is the truth for
    #: every run that hoisted nothing and the tell for an orchestrator that could
    #: not.
    rules_restored: int = 0

    @property
    def reviewed(self) -> bool:
        """Whether this group produced something to read.

        Deliberately not ``bool(self.reply)``: a model that answered with an empty
        string did NOT review anything, and both ends already refuse that. Reading
        the reason keeps the two halves from disagreeing here.
        """
        return not self.reason


def restore_shared_rules(inp: ReviewGroupsInput) -> int:
    """Put the run's rules back on every group, and say how many were put back.

    For a review-service one release behind (ADR-169): since contract v10 a dispatch names
    its rules instead of hoisting their bodies here, so a current dispatch carries no
    ``shared_rules`` and this restores nothing. An older review-service still hoists, and
    still refuses a run whose echo says the bodies were dropped — so the workflow keeps
    restoring them for as long as such a sender can exist.

    Mutates the groups in place, the way `_equip_for_sight` already stamps
    ``material_segments`` and ``mcp_token`` on them: this is the workflow filling
    in what only the RUN knows, and it must happen before any dispatch, on every
    road — including the blind one, which carries rules too.

    The count is the echo `ReviewGroupOutcome.rules_restored` carries back. It is
    the number of bodies the run supplied, not the number of insertions: every
    group receives the same set, and a run with no groups still says what it
    carried.

    A body a group already holds is not inserted twice — that duplicate would be
    a whole convention sent to the model twice in one prompt.
    """
    shared = list(dict.fromkeys(inp.shared_rules))
    if not shared:
        return 0
    lifted = set(shared)
    for group in inp.groups:
        group.rules = [*shared, *(t for t in group.rules if t not in lifted)]
    return len(shared)


__all__ = [
    "ReviewGroupOutcome",
    "ReviewGroupsInput",
    "ReviewMaterialAddress",
    "restore_shared_rules",
]
