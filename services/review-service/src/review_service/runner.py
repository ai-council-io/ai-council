"""Assembling one run: the readers, the composition, and the write.

`domain.run.run_review` takes its diff, its rules and its stored results as
ARGUMENTS and holds no opinion about where they come from. This is the one place
that fetches them, and it is deliberately thin: every decision it could make is
already made somewhere better.

## What it adds beyond calling four things in order

Two failure policies, and both are the reason this is a module rather than a
paragraph in a servicer.

**A rule set that could not be read does NOT stop the run.** `rules_for` answers
per path, so one unreadable set makes exactly those units' fingerprints refuse —
they are reviewed and their results are not stored. The rest of the line proceeds.
Aborting instead would let one convention query take a whole review down.

**A stored-results read that FAILS turns reuse off, rather than pretending there
is nothing stored.** This is the load-bearing decision here, and the alternatives
are both wrong:

    pass {} on failure   -> every unit looks unreviewed, the run silently re-does
                            the whole line and reports it as first-time work.
                            `read_unit_results` raises specifically to prevent this
    raise                -> the run dies and produces no coverage at all, over a
                            read whose only purpose was to make the run CHEAPER

`allow_reuse=False` is neither: `plan_run` then leaves a NAMED reason on every
unit, the work is done in full, and the report says why it cost what it cost. The
mechanism already existed for exactly this — the parameter is keyword-only with no
default so that a caller has to answer the question.

## The store outcome travels beside the coverage, and is not folded into it

A run can cover every unit and fail to write. Those are different facts and a
reader acts differently on each — one says "review this line again", the other
says "the graph is unreachable" — so `RunOutcome` carries both rather than
degrading the coverage into a lie about what is durable.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Protocol, TypedDict

from ai_council_shared.agent_job_contract import ReviewGroupInput, review_instruction
from ai_council_shared.workflows.review_groups import ReviewMaterialAddress

from review_service.domain.anchoring import Hunk
from review_service.domain.grouping import units_per_call
from review_service.domain.persist import StoredResult
from review_service.domain.reconcile import SUPPLIED_LIST_HAS_NO_DENOMINATOR
from review_service.domain.run import (
    GroupJudgement,
    HunkReader,
    HunkReading,
    Judge,
    RunReport,
    SecondPassJudge,
    run_review,
)
from review_service.domain.unit_identity import (
    DiffFile,
    OverlayWatermark,
    ReviewerIdentity,
    select_units,
)
from review_service.graph_reader import GraphReviewStateReader
from review_service.graph_writer import GraphReviewStateWriter, StoreOutcome
from review_service.rules_reader import ReviewRuleSetReader, RuleSet

logger = logging.getLogger(__name__)


class _Line(TypedDict):
    """The three parts of a line's address, unpacked into four callees.

    A `dict[str, str]` here type-checks against any signature whose remaining
    keyword parameters are strings — and stops the moment one is not. That is not
    a nuisance: `**` on a loose dict says "some of these keys may land on any
    parameter", which is exactly the claim that was false the day `run_review`
    grew a callable. Named so the unpacking means what it looks like.
    """

    project_id: str
    repo_id: str
    branch: str

def reviewer_for(model: str, *, language: str, in_tree: bool) -> ReviewerIdentity:
    """Who reviewed, and with what words — both halves, from the real sources.

    ``prompt_text`` is the SHARED instruction the host activity actually sends, so
    editing it stales every unit rather than silently reusing verdicts obtained
    under different words. Until this existed nothing in production built a
    `ReviewerIdentity` at all, and the fingerprint signed whatever string a caller
    happened to pass — the AF-221 shape the type's own docstring warns about.

    ``in_tree`` picks WHICH instruction: the sighted one the host activity sends when
    the reviewer stands in a checkout, or the blind one. The caller reads it off the
    run's address (`ReviewMaterialAddress.wants_a_checkout`) — the fact the workflow
    reads to decide the posture. Until 2026-09-22 this signed the blind text on
    every road, so the sighted half of the prompt moved no fingerprint, and the
    verdicts stored by a reviewer that had (unknown to everyone) stood in an empty
    directory could not be made stale by anything.

    ``reviewer_class`` is the MODEL. A different model is a different reviewer, and
    reusing its verdict would be reusing somebody else's answer. It is legitimately
    per-PROJECT, unlike the prompt's wording: two projects on different models SHOULD
    disagree about a unit's identity, which is the opposite of ADR-080's case.

    ``language`` is the project's other choice (ADR-165), and it signs through the
    instruction's TEXT: `review_instruction(language=...)` adds the sentence the worker
    sends, so a verdict written in one language is not reused for a project that
    asked for another. Refused here, not defaulted, when nobody offers it — the same
    `ValueError` the instruction raises.
    """
    if not model.strip():
        # Refused rather than defaulted: an empty class signs every model's
        # verdicts alike, so a stand that changed model would reuse the old one's
        # answers with nothing saying so.
        msg = "a review run must name the model that reviewed"
        raise ValueError(msg)
    return ReviewerIdentity(
        reviewer_class=model.strip(),
        prompt_text=review_instruction(in_tree=in_tree, language=language),
        language=language,
    )


class AddressedJudge(Protocol):
    """A judge that is told WHICH line it is judging, not only what to judge.

    Wider than `domain.run.Judge` by exactly one keyword, and the widening is the
    whole of block 5.M: without an address the dispatcher cannot ask for a
    checkout, so every run ever made was blind — the posture built in 5.M.1.a/b
    was reachable from no caller.

    ## Why a Protocol here and not a wider `Judge`

    `run_review` invokes its judge ONCE and needs nothing but "groups in,
    judgements out". Widening the domain's alias would push a transport concern —
    which tree the worker stands in — through a pure module that has no opinion
    about it, and force every fake in the domain's tests to grow a parameter it
    would never read. The address is bound HERE, in a closure, so the domain keeps
    the narrow contract and this module keeps the knowledge of the line.

    ## The address is a per-RUN argument, never constructor state

    `main.py` builds ONE `TemporalGroupJudge` and shares it across every run of
    every project. An address held on the judge would be the previous run's line,
    and two runs in flight would read each other's — so it travels through the
    call, where it cannot outlive the run that composed it.
    """

    async def __call__(
        self,
        groups: Sequence[ReviewGroupInput],
        *,
        address: ReviewMaterialAddress,
        rules_project_id: str,
    ) -> Sequence[GroupJudgement]:
        """``rules_project_id`` — the project whose rules the groups NAME (ADR-169); the
        workflow stages that project's rule bodies before any group is judged. Bound by
        the same closure as the address, and for the same reason: it is the run's, and a
        judge shared by every run must not hold it."""
        ...  # pragma: no cover - structural


class AddressedHunkReader(Protocol):
    """A late hunk read that is told WHICH tree to read, not only which files.

    The branch road fingerprints its units before any line has been read — git's
    blob sha is the identity — and fetches the hunks afterwards, for the groups
    whose replies raised something. That second ask needs the two ends, and they
    are the run's own, so it is bound here exactly as the judge is.

    Wider than `domain.run.HunkReader` by the same one keyword, for the same
    reason: `run_review` asks "these files, their hunks" and has no opinion about
    which tree they live in. Widening the domain's alias would push the line
    through a pure module and make every fake in its tests grow a parameter it
    would never read.

    Per-RUN, never constructor state on the reader itself — `main.py` builds ONE
    measurer and shares it across every run of every project, so an address held
    there would be the previous run's line and two runs in flight would read each
    other's.
    """

    async def __call__(
        self,
        files: Sequence[DiffFile],
        *,
        address: ReviewMaterialAddress,
    ) -> HunkReading:
        ...  # pragma: no cover - structural


#: Recorded on every unit when the stored results could not be read. Named rather
#: than silent: the run did full work, and the report has to say that the cost was
#: not the change's size but a failed read.
REUSE_UNAVAILABLE = "the stored results of this line could not be read"


@dataclass(frozen=True)
class RunOutcome:
    """What one run produced AND whether it survived the process.

    Kept apart on purpose. Coverage answers "what did this run judge"; `stored`
    answers "will the next run find it". A run that judged everything and wrote
    nothing is a complete review and an empty overlay, and folding the two would
    report one of them as the other.
    """

    report: RunReport
    stored: StoreOutcome
    #: Non-empty when reuse was turned off because the stored results could not be
    #: read — a fact about the RUN's COST, not about its coverage.
    #:
    #: Deliberately not folded into `truncated`: a degraded run is COMPLETE, it
    #: simply did work it might have reused. Stamping it as truncated would put
    #: "this run stopped early" on the state node of a run that finished.
    degraded: str = ""


@dataclass(frozen=True)
class Material:
    """The diff a run judges: its files and their hunks.

    One object rather than two arguments because they must describe the SAME
    change — `run_review` counts units from `files` and quotes evidence from
    `hunks`, and a caller that assembled them from two reads could hand it a
    denominator and a body that disagree.
    """

    files: Sequence[DiffFile] = field(default_factory=tuple)
    hunks: Sequence[Hunk] = field(default_factory=tuple)
    #: The commit a SUPPLIED diff applies to, when its caller named one (the
    #: pre-commit road, I5). Empty for a change this service measured itself, whose
    #: ends are the ones it was measured between.
    base_sha: str = ""
    #: Where a branch this service MEASURED left its base line (ADR-169): the review stands
    #: at ``measured_from..head`` — the branch's own change, as its merge request carried it
    #: — while the units stay signed with the overlay watermark, the graph state they were
    #: judged under. Empty on every supplied road.
    measured_from: str = ""
    #: The commit that merged a MEASURED branch into its base line, when it had been merged
    #: (ADR-169): its own change was measured against that merge's first parent. Empty
    #: otherwise, and on every supplied road.
    merged_in: str = ""


class ReviewRunner:
    """One run of a review over one line of development."""

    def __init__(
        self,
        *,
        rules: ReviewRuleSetReader,
        results: GraphReviewStateReader,
        writer: GraphReviewStateWriter,
        judge: AddressedJudge,
        model: str,
        language: str,
        second_pass: SecondPassJudge | None = None,
        hunks: AddressedHunkReader | None = None,
    ) -> None:
        self._rules = rules
        self._results = results
        self._writer = writer
        self._judge = judge
        #: The MODEL and LANGUAGE, not an identity: which instruction signs depends on
        #: the road, and only the road's address knows whether the reviewer stands in
        #: a tree. Checked here so an empty model or an unoffered language fails the
        #: runner's construction, not its first run.
        reviewer_for(model, language=language, in_tree=False)
        self._model = model
        self._language = language
        #: Block B6's model half. ``None`` is a real deployment state — no judge
        #: configured — and the run then reports the pass as SKIPPED rather than
        #: omitting it, so a publisher can tell "checked, nothing wrong" from
        #: "nobody looked". The default matches `run_review`'s own.
        self._second_pass = second_pass
        #: How the BRANCH road gets the hunks that place its findings. ``None``
        #: is what every supplied road passes and is not a degradation: their
        #: caller handed the hunks over, so there is nothing to read back. The
        #: two states are kept apart at `run_review`, which asks nothing when it
        #: has no reader and reports `hunks_unreadable` when a reader failed.
        self._hunks = hunks

    async def run(
        self,
        *,
        project_id: str,
        repo_id: str,
        branch: str,
        incarnation: str,
        material: Material,
        overlay: OverlayWatermark,
        truncated: str = "",
    ) -> RunOutcome:
        """Read what this line needs, judge it, and store what survived."""
        line = _Line(project_id=project_id, repo_id=repo_id, branch=branch)

        # `select_units` only to learn WHICH paths to ask rules for. `run_review`
        # selects again from the same `files`; it is a pure function of its input,
        # so the two answers cannot differ — and passing units through instead
        # would make this module the one that decides what a unit is.
        paths = [unit.key.path for unit in select_units(material.files)]
        rules: Mapping[str, RuleSet] = (
            await self._rules.rules_for(**line, paths=paths) if paths else {}
        )

        stored, degraded = await self._read_stored(**line)

        # The line's own facts, and only those: the repository's clone URL and the
        # owner's identity are resolved by the workflow from state-service, which
        # review-service cannot reach. Composed ONCE because two consumers are
        # bound to it.
        #
        # WHERE the reviewer stands depends on who measured the change:
        #
        #   this service measured it   the two ends it was measured between — the
        #                              graph's watermark, read one RPC earlier, so a
        #                              caller cannot aim the checkout at a commit this
        #                              line never had
        #   the caller measured it     the commit its diff applies to (I5). The
        #                              line's watermark is where the BRANCH was
        #                              analysed; a working tree is often behind or
        #                              ahead of it, and on a line with no overlay
        #                              there is no watermark at all — measured
        #                              2026-09-22, every group of such a run refused
        #                              by the prologue. The caller has already asked
        #                              the review clone whether it can see this commit.
        #
        # The reuse identity is untouched either way: fingerprints carry the
        # WATERMARK below (`overlay=`), not the checkout, so standing somewhere else
        # cannot make one line's verdict read as another state's.
        if material.base_sha:
            base_sha = head_sha = material.base_sha
        elif material.measured_from:
            # The branch's own change: its reviewer, its late hunk read and its groups all
            # stand at the fork, never at the base line's tip, whose difference from the
            # head carries every commit the base gained after the cut (ADR-169).
            base_sha, head_sha = material.measured_from, overlay.tip_sha
        else:
            base_sha, head_sha = overlay.base_sha, overlay.tip_sha
        address = ReviewMaterialAddress(
            project_id=project_id,
            repo_id=repo_id,
            base_sha=base_sha,
            head_sha=head_sha,
        )

        report = await run_review(
            **line,
            incarnation=incarnation,
            files=material.files,
            hunks=material.hunks,
            rules=rules,
            # Signed by the posture this run's reviewer will ACTUALLY have, read off the
            # same address the workflow reads to give it one.
            reviewer=reviewer_for(
                self._model, language=self._language, in_tree=address.wants_a_checkout,
            ),
            # And cut to what that posture can judge in one call, off the SAME fact: a
            # sighted reviewer given a whole directory timed out at two units.
            units_per_call=units_per_call(in_tree=address.wants_a_checkout),
            overlay=overlay,
            # The tree the reviewer is TOLD it stands in is the one the workflow
            # writes: the address, not the watermark above. On this road they
            # differ whenever the caller measured its own diff (I5), and on a base
            # line the watermark is empty altogether.
            tree=OverlayWatermark(tip_sha=address.head_sha, base_sha=address.base_sha),
            stored=stored,
            judge=self._addressed(address, project_id=project_id),
            # The SAME object the judge was bound to, not a second composition of
            # the same fields. The model judged a checkout at these two ends and
            # the hunks that place its findings are fetched afterwards: read at a
            # different pair, a quote either misses or matches a line that exists
            # there and not here — and the second is worse, because it anchors.
            #
            # And a run that was HANDED its material does not read any tree at
            # all, which is the same sentence applied one step earlier. This road
            # serves two sources: `ReviewBranch`, whose material this service
            # measured and whose two ends are therefore where that material came
            # from, and `RunReview` (I5), whose caller sent a diff of work that
            # often exists only on their machine. For the second, `address` is
            # the LINE's watermark — where the branch is, not where the diff came
            # from — so a late read there would replace what the model was shown
            # with what some other tree holds, and `hunks_unreadable` would
            # report a read that should never have been attempted. The material's
            # own shape is the honest discriminator: evidence that arrived with
            # the request is the evidence this run has.
            read_hunks=(
                None if material.hunks else self._addressed_hunks(address)
            ),
            second_pass=self._second_pass,
            # Off when the stored results could not be read: reusing against a map
            # we could not fill would call every unit new, and `plan_run` leaves a
            # named reason on each instead of pretending nothing was stored.
            allow_reuse=not degraded,
            # The line's WHOLE change only where this service measured it — the branch
            # road, which alone carries a fork point (ADR-169). A caller's diff (I5) is a
            # slice, and claiming the whole for it would retire the verdicts of every file
            # it leaves out (ADR-171).
            whole_change=bool(material.measured_from),
            # `truncated` is NOT where `degraded` goes, and conflating them was a
            # defect this module's own test caught. "The run stopped early" and
            # "reuse was unavailable" are different facts: the first is stamped on
            # every unit the run never reached and appears on the state node, so a
            # COMPLETE run that merely paid full price would be reported as cut
            # short. The degradation travels on `RunOutcome` instead, where it
            # describes the run's COST rather than its coverage.
            truncated=truncated,
            # The commit this review judges, off the same fact that decided where
            # the reviewer stands: a caller-measured diff (I5) is uncommitted work
            # over `material.base_sha`, so it names no commit; otherwise the
            # reviewer stands at the line's head and that head is what was judged.
            reviewed_sha="" if material.base_sha else overlay.tip_sha,
            # Where that change starts, when this service measured it (ADR-169): the
            # branch's fork point, and the merge that closed it if there was one. A
            # caller's diff carries no range of its own, so it names none.
            reviewed_from_sha=material.measured_from,
            merged_in_sha=material.merged_in,
        )

        outcome = await self._writer.store(
            **line, nodes=report.nodes, retire=report.retirement,
        )
        if not outcome.stored:
            # Reported, never raised: the run's judgement stands and the caller
            # must not present this line as reviewed. The numbers say why.
            logger.warning(
                "review run for %s/%s judged %d unit(s) and did not store: %s",
                repo_id, branch, report.coverage.selected, outcome.reason,
            )
        elif outcome.retire_reason:
            # The writer logged the exception; this line says what it cost the run.
            logger.warning(
                "review run for %s/%s stored, superseded findings kept: %s",
                repo_id, branch, outcome.retire_reason,
            )
        return RunOutcome(report=report, stored=outcome, degraded=degraded)

    async def review_supplied(
        self, *, project_id: str, material: Material,
    ) -> RunReport:
        """Judge a diff the CALLER composed, against no line of development.

        Source I4. Everything this method does NOT do is the contract:

            no stored results are read    no unit here can be identified, so
                                          there is nothing a fingerprint could
                                          match against
            nothing is written            there is no line to write to, and a
                                          state node under an empty address
                                          would claim a line that does not exist
            coverage is not measured      the file list came from the caller

        **Storage is prevented STRUCTURALLY — by not calling the writer — rather
        than by the fingerprints happening to refuse.** They do refuse today (an
        empty overlay watermark identifies nothing), so `compose_run` would emit
        no unit node either way. That is a property of another module, and the day
        it changes this road would start writing with nothing here to say so.

        The rules are resolved against the project's BASE graph, because there is
        no branch to resolve them on. Stated here because it is a real loss and
        invisible from the outside: a file that exists only on some branch gets
        none of the rules that bind to it there (ADR-061 §9).
        """
        paths = [unit.key.path for unit in select_units(material.files)]
        rules: Mapping[str, RuleSet] = (
            await self._rules.rules_for(
                project_id=project_id, repo_id="", branch="", paths=paths,
            ) if paths else {}
        )
        return await run_review(
            project_id=project_id,
            # No line, and empty rather than a plausible stand-in. A branch name
            # invented here would be the caller's claim wearing the product's
            # authority, and it would silently re-enable overlay-scoped rules for
            # a tree nobody measured.
            repo_id="",
            branch="",
            incarnation="",
            files=material.files,
            hunks=material.hunks,
            rules=rules,
            reviewer=reviewer_for(
                self._model,
                language=self._language,
                in_tree=ReviewMaterialAddress().wants_a_checkout,
            ),
            units_per_call=units_per_call(
                in_tree=ReviewMaterialAddress().wants_a_checkout,
            ),
            overlay=OverlayWatermark(tip_sha="", base_sha=""),
            # No tree: this road judges the hunks it was handed, blind.
            tree=OverlayWatermark(tip_sha="", base_sha=""),
            stored={},
            # Blind ON PURPOSE, and said out loud rather than by omitting the
            # argument. Source I4 judges a diff that exists on no tree Council can
            # reach, so there is nothing for the reviewer to stand in; the empty
            # address is the one honest answer here and the wrong one everywhere
            # else, which is why the branch road above always fills it in.
            judge=self._addressed(ReviewMaterialAddress(), project_id=project_id),
            second_pass=self._second_pass,
            # Not a degradation: there is nothing to reuse. `plan_run` leaves a
            # named reason on every unit, which is the honest record — the units
            # were checked because they could not be recognised, not because a
            # read failed.
            allow_reuse=False,
            # No line, so nothing is stored and nothing retired; said rather than
            # defaulted, like every road.
            whole_change=False,
            unmeasurable=SUPPLIED_LIST_HAS_NO_DENOMINATOR,
        )

    def _addressed(self, address: ReviewMaterialAddress, *, project_id: str) -> Judge:
        """The judge, with this run's line and project already bound to it.

        A closure rather than a wider `Judge` alias: `run_review` stays a pure
        function of groups, and the ONE place that knows which line is being
        reviewed is the one place that says so. The project travels beside the
        address rather than inside it: the supplied-diff road has no address and
        still has rules, and the workflow stages them by project.
        """

        async def judge(
            groups: Sequence[ReviewGroupInput],
        ) -> Sequence[GroupJudgement]:
            return await self._judge(groups, address=address, rules_project_id=project_id)

        return judge

    def _addressed_hunks(
        self, address: ReviewMaterialAddress,
    ) -> HunkReader | None:
        """The late hunk read, with this run's tree already bound to it.

        ``None`` travels through unchanged rather than becoming a reader that
        refuses: `run_review` asks nothing when it has no reader, and reports
        `hunks_unreadable` when a reader it DID have could not answer. A stand-in
        that always failed would collapse those two into one, and every supplied
        run would report a read that was never supposed to happen.
        """
        reader = self._hunks
        if reader is None:
            return None

        async def read(files: Sequence[DiffFile]) -> HunkReading:
            return await reader(files, address=address)

        return read

    async def _read_stored(
        self, *, project_id: str, repo_id: str, branch: str,
    ) -> tuple[dict[str, StoredResult], str]:
        """Stored results, or the reason there are none to trust.

        The empty map and the failure must not be the same answer — that is what
        `read_unit_results` raises for. Here the failure becomes a REASON, which
        turns reuse off rather than losing the run.
        """
        try:
            return await self._results.read_unit_results(
                project_id=project_id, repo_id=repo_id, branch=branch,
            ), ""
        except Exception as exc:  # noqa: BLE001 - every failure is one answer
            logger.warning(
                "review run for %s/%s cannot read stored results; reuse is off",
                repo_id, branch, exc_info=True,
            )
            return {}, f"{REUSE_UNAVAILABLE}: {exc}"


__all__ = [
    "REUSE_UNAVAILABLE",
    "AddressedJudge",
    "Material",
    "ReviewRunner",
    "RunOutcome",
    "reviewer_for",
]
