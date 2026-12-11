"""Review state on the wire: reads that answer now, runs that answer later.

The servicer decides nothing. It refuses what must never reach a reader, asks the
reader or the registry for an answer, and maps it onto the wire without losing a
distinction the domain exists to hold.

**Two shapes, and which RPC has which.** ``GetReviewState`` and
``ListReviewedLines`` answer from stored state, so they answer in the call.
``RunReview`` and ``ReviewBranch`` DISPATCH: a run can call a model once per
group, which is longer than any proxy on the road will hold a connection open, so
they hand back a :class:`ReviewRunHandle` and the answer is collected by
``GetReviewRun``. ``ReviewSuppliedDiff`` is deliberately still synchronous — see
its own docstring for the boundary and why it has not moved yet.

**Why the mapping is the interesting part.** A read that failed and a line nobody
has reviewed both carry no findings and no coverage, and they mean opposite
things. On the wire they differ by ONE field, ``unavailable_reason``, so any path
that drops it turns a broken read into a statement about a clean line. That is why
the exception handler below produces a reason rather than an empty response: an
exception escaping into a default message is exactly how the empty list gets
manufactured.

The same distinction on the run roads lives in TWO places rather than one, and
that is the dispatch shape rather than an inconsistency: a run that could not be
STARTED says so in ``ReviewRunHandle.unavailable_reason`` (no ``run_id``, nothing
to poll), and one that started and broke says so in
``GetReviewRunResponse.failure_reason``. ``RunReviewResponse`` therefore reserves
field 8: it describes what a run PRODUCED, and "no run happened" is not one of the
things a run can produce.
"""

from __future__ import annotations

import dataclasses
import logging
from collections.abc import Awaitable, Mapping
from typing import Protocol, TypeVar

from ai_council_proto.ai_council.graph.v1 import OverlayOrderRefused
from ai_council_proto.ai_council.review.v1 import (
    AgentWorkQueue,
    DismissFindingRequest,
    DismissFindingResponse,
    GetKnowledgeReviewSettingsRequest,
    GetReviewRunRequest,
    GetReviewRunResponse,
    GetReviewSettingsRequest,
    GetReviewStateRequest,
    GetReviewStateResponse,
    GetTicketDistillSettingsRequest,
    GroupingCounts,
    KnowledgeReviewModelOption,
    KnowledgeReviewSettingsResponse,
    LineActivity,
    ListPublishedFindingsRequest,
    ListPublishedFindingsResponse,
    ListReviewActivityRequest,
    ListReviewActivityResponse,
    ListReviewedLinesRequest,
    ListReviewedLinesResponse,
    MergeRequestAddress,
    PlacementCounts,
    PublishedFinding,
    PublishFindingsRequest,
    PublishFindingsResponse,
    RestoreFindingRequest,
    RestoreFindingResponse,
    ReviewActivity,
    ReviewBranchRequest,
    ReviewLanguageOption,
    ReviewModelOption,
    ReviewNotStarted,
    ReviewRequestState,
    ReviewRequestView,
    ReviewRunHandle,
    ReviewRunState,
    ReviewServiceBase,
    ReviewSettingsResponse,
    ReviewSuppliedDiffRequest,
    RunReviewRequest,
    RunReviewResponse,
    SetKnowledgeReviewSettingsRequest,
    SetReviewSettingsRequest,
    SetTicketDistillSettingsRequest,
    TicketDistillSettingsResponse,
    UnplaceableCount,
)
from ai_council_proto.ai_council.review.v1 import (
    CodeExcerpt as ProtoCodeExcerpt,
)
from ai_council_proto.ai_council.review.v1 import (
    CodeExcerptLine as ProtoCodeExcerptLine,
)
from ai_council_proto.ai_council.review.v1 import (
    CommentForm as ProtoCommentForm,
)
from ai_council_proto.ai_council.review.v1 import (
    Coverage as ProtoCoverage,
)
from ai_council_proto.ai_council.review.v1 import (
    FindingDismissal as ProtoFindingDismissal,
)
from ai_council_proto.ai_council.review.v1 import (
    LineCommentOutcome as ProtoLineCommentOutcome,
)
from ai_council_proto.ai_council.review.v1 import (
    Place as ProtoPlace,
)
from ai_council_proto.ai_council.review.v1 import (
    PostState as ProtoPostState,
)
from ai_council_proto.ai_council.review.v1 import (
    ReviewedLine as ProtoReviewedLine,
)
from ai_council_proto.ai_council.review.v1 import (
    ReviewFinding as ProtoFinding,
)
from ai_council_proto.ai_council.review.v1 import (
    RuleReach as ProtoRuleReach,
)
from ai_council_proto.ai_council.review.v1 import (
    SecondPass as ProtoSecondPass,
)
from ai_council_proto.ai_council.review.v1 import (
    SecondPassOutcome as ProtoSecondPassOutcome,
)
from ai_council_proto.ai_council.review.v1 import (
    Severity as ProtoSeverity,
)
from ai_council_proto.ai_council.review.v1 import (
    Unplaceable as ProtoUnplaceable,
)
from ai_council_proto.ai_council.state.v1 import ReviewRequest as StoredReviewRequest
from ai_council_proto.ai_council.state.v1 import ReviewRequestClosure
from ai_council_shared.agent_job_contract import DEFAULT_REVIEW_LANGUAGE, REVIEW_LANGUAGES
from ai_council_shared.merge_request_lines import change_named_by, merge_request_number
from ai_council_shared.overlays import is_overlay_project_id
from ai_council_shared.review_requests import REPAIRED_BY_WAITING
from ai_council_shared.severity import Severity
from ai_council_shared.work_budget import (
    BUDGET_RESETS_AT,
    BUDGET_SOURCE_CHOSEN,
    BUDGET_SOURCE_DEFAULT,
    BUDGET_SOURCE_UNLIMITED,
    KNOWLEDGE_REVIEW_DAILY_BUDGET_DEFAULT,
    budget_left,
)
from ai_council_shared.workflows.review_change import ReviewChangeMeasurement
from ai_council_shared.workflows.review_groups import ReviewMaterialAddress
from grpclib import GRPCError, Status

from review_service.change_measurer import MeasurementOutcome, Reading
from review_service.dismissals import ReviewDismissalStore
from review_service.domain import knowledge_review_settings, ticket_distill_settings
from review_service.domain.anchoring import Hunk, Unplaceable
from review_service.domain.dismissal import Dismissal
from review_service.domain.excerpt import Excerpt
from review_service.domain.finding import CommentForm, ReviewFinding, comment_form
from review_service.domain.knowledge_review_settings import (
    KnowledgeQueue,
    KnowledgeReviewer,
    Measurement,
    Measurements,
    default_reviewer,
    read_knowledge_reviewer,
    with_changes,
)
from review_service.domain.line_placement import not_on_a_line_because
from review_service.domain.reconcile import Coverage
from review_service.domain.review_settings import (
    SETTINGS_SECTION,
    ReviewerOffer,
    ReviewModel,
    ReviewSettings,
    UnusableReviewSettingsError,
    as_section,
    checked,
    read_review_settings,
)
from review_service.domain.second_pass import PassOutcome, SecondPassReport
from review_service.domain.state import (
    ReviewedLines,
    ReviewState,
    StateAnswer,
    unavailable,
    unlistable,
)
from review_service.domain.ticket_distill_settings import (
    TicketQueue,
    read_ticket_distiller,
    with_ticket_changes,
)
from review_service.domain.unit_identity import (
    DiffFile,
    OverlayWatermark,
    measured_files,
    select_units,
    supplied_files,
)
from review_service.graph_reader import LineIdentity
from review_service.knowledge_measurements import KnowledgeMeasurements, KnowledgeQueues
from review_service.overlay_demand import OverlayDemand
from review_service.project_settings import ProjectNotFoundError, ProjectSettingsStore
from review_service.publication import (
    AlreadyPublished,
    CannotPlaceLines,
    Change,
    LineCommentDraft,
    LineCommentOutcome,
    MergeRequest,
    PostState,
    Publisher,
    PublishOutcome,
)
from review_service.review_requests import RequestRead, ReviewRequests
from review_service.run_registry import (
    ReviewRunRegistry,
    RunRecord,
    RunState,
    RunUndeterminedError,
    review_run_id,
)
from review_service.runner import Material, ReviewRunner, RunOutcome
from review_service.ticket_queues import TicketQueues

logger = logging.getLogger(__name__)

_T = TypeVar("_T")
_Queue = TypeVar("_Queue", covariant=True)


class ReviewStateReader(Protocol):
    """Where a line's review state comes from.

    Returns a :class:`StateAnswer`, never a bare state: "nobody reviewed this
    line" is an answer the reader is in the best position to give, and turning it
    into ``None`` here would put the decision in the servicer, one layer from the
    evidence.
    """

    async def read(
        self, *, project_id: str, repo_id: str, branch: str,
    ) -> StateAnswer: ...

    async def list_reviewed_lines(self, project_id: str) -> ReviewedLines:
        """Every line of this project that carries review state.

        Declared here for the same reason `read_line_identity` is: a double that
        satisfied the older Protocol would type-check and fail at runtime.
        """
        ...

    async def read_line_identity(
        self, *, project_id: str, repo_id: str, branch: str,
    ) -> LineIdentity:
        """Who this line is and when its overlay was computed.

        Declared here, not merely called: a double that satisfied the old
        Protocol would type-check and fail at runtime, which is the seam this
        project has paid for before.
        """
        ...


class ReviewRunnerFactory(Protocol):
    """Builds the runner for ONE run, from the reviewer the project chose.

    A factory rather than a runner, because the reviewer's identity is part of a
    unit's fingerprint and the reviewer — model and language — is the PROJECT's
    choice (ADR-165), read at the start of every run: a runner built once at boot
    would sign every project's runs with whichever reviewer happened to be
    configured, and two projects on different models would reuse each other's
    verdicts with nothing saying so. Assembly stays in `main`, which is the only
    place that knows what a rules reader, a writer and a judge are.
    """

    def __call__(self, *, settings: ReviewSettings) -> ReviewRunner: ...


class ReviewChangeMeasurer(Protocol):
    """Names the files a branch review would cover, without this service reading
    a repository.

    review-service has no clone and never will: a second place that fetches is a
    second answer to "what is on this branch". The measurement happens where the
    material already stands up — the orchestrator — and only its ANSWER crosses.

    Narrow to `files` on purpose. The measurer also reads hunks, but that read
    happens LATE and is bound to the run through `ReviewRunner`, so the servicer
    has no business holding a second reference to it.
    """

    async def files(
        self, address: ReviewMaterialAddress, *, from_fork: bool = False,
    ) -> Reading[ReviewChangeMeasurement]: ...


class ReviewServicer(ReviewServiceBase):
    """Serves review state. Owns no state of its own."""

    def __init__(
        self,
        reader: ReviewStateReader,
        make_runner: ReviewRunnerFactory | None = None,
        measurer: ReviewChangeMeasurer | None = None,
        runs: ReviewRunRegistry[RunReviewResponse] | None = None,
        overlays: OverlayDemand | None = None,
        publisher: Publisher | None = None,
        dismissals: ReviewDismissalStore | None = None,
        project_settings: ProjectSettingsStore | None = None,
        offer: ReviewerOffer | None = None,
        review_requests: ReviewRequests | None = None,
        knowledge_measurements: KnowledgeMeasurements | None = None,
        knowledge_queues: KnowledgeQueues | None = None,
        ticket_queues: TicketQueues | None = None,
    ) -> None:
        self._reader = reader
        #: What waits for a project's ticket distillation and what it spent today (KC-2.18), read
        #: from state-service beside its settings — unknown, never zero, when it cannot be read.
        self._ticket_queues = ticket_queues
        #: What waits for a project's knowledge reviewer and what it spent today (KC-2.18) — read
        #: beside the settings for the page. `None`, or a read that fails, makes the page say the
        #: queue is unknown; the settings still answer.
        self._knowledge_queues = knowledge_queues
        #: How each knowledge reviewer measured on a project (R-KR-39) — what a project that
        #: chose no knowledge reviewer is reviewed by depends on it. `None` is a deployment that
        #: cannot say which model reviews a project's knowledge, and says so.
        self._knowledge_measurements = knowledge_measurements
        #: Where a person's press that could not start a run is kept until the MR sweep
        #: serves it (ADR-184). `None` is a deployment that answers every press as before
        #: and keeps nothing: the page then says it cannot tell whether a review was
        #: asked for, rather than showing nobody asked.
        self._review_requests = review_requests
        self._make_runner = make_runner
        #: The models this installation offers a project, the first being the default
        #: (ADR-166). Today that list can come from two places: an explicit
        #: ``AI_COUNCIL_REVIEW_MODELS``, or the host worker's reading of the CLI's own
        #: settings, adopted at runtime through :meth:`apply_offer`. `None` is the
        #: built-in Claude list — what an installation that names none offers.
        self._offer = offer or ReviewerOffer.built_in()
        #: Where the project's choice of reviewer lives (ADR-165). `None` is a
        #: deployment that can read review state and cannot say which model and
        #: language a project reviews with — every run is then refused as NOT_WIRED
        #: rather than signed by a reviewer nobody chose.
        self._project_settings = project_settings
        #: Where "not an issue" marks are written (ADR-162). `None` is a deployment
        #: that can still read marks with the state and cannot write one, and says so
        #: with FAILED_PRECONDITION rather than an UNIMPLEMENTED nobody can act on.
        self._dismissals = dismissals
        #: Publishes into a merge request and reads what it already holds. `None`
        #: is a deployment with no forge client, which answers both journal RPCs
        #: with FAILED_PRECONDITION naming exactly that.
        self._publisher = publisher
        #: How a branch nobody has analysed gets analysed (ADR-146). `None` is a
        #: deployment that can still refuse such a branch honestly and cannot
        #: order its analysis — the refusal then names the step a person takes.
        self._overlays = overlays
        #: The runs this PROCESS is executing. Per-process on purpose — a run is
        #: an asyncio task here, so a registry that outlived the process would go
        #: on reporting RUNNING about a task that no longer exists. See
        #: `run_registry` for the two blind spots that follow from it.
        self._runs: ReviewRunRegistry[RunReviewResponse] = runs or ReviewRunRegistry()
        #: How the BRANCH road learns what changed. Separate from `make_runner`
        #: because they are separate deployment states: a stand wired for the
        #: supplied roads can review a diff it is HANDED and cannot measure a
        #: branch, and one cause for both would send an admin to wire a component
        #: that is already there.
        self._measurer = measurer

    @property
    def offer(self) -> ReviewerOffer:
        """The models currently on offer — the list every settings read renders."""
        return self._offer

    def apply_offer(self, offer: ReviewerOffer) -> None:
        """Adopt a model list discovered at runtime (the host CLI's own models).

        Called by the refresher, never from a request path: the requests read the
        frozen offer this leaves behind, so a slow or absent host worker cannot make a
        settings page wait. A list equal to the current one is a no-op — the refresher
        runs on a timer and an unchanged answer must not churn logs.
        """
        if offer.models == self._offer.models:
            return
        self._offer = offer
        logger.info("review models now offered: %s", ", ".join(offer.ids))

    async def get_review_settings(
        self, request: GetReviewSettingsRequest,
    ) -> ReviewSettingsResponse:
        """Which model reviews this project and in which language (ADR-165).

        A project that chose nothing gets the defaults, with ``chosen`` false. A stored
        choice nobody offers any more comes back AS STORED with ``unusable_reason`` set,
        never replaced by a default: the page must show what every run of this project
        is being refused for, not a value that would hide it.
        """
        store = self._settings_store()
        _refuse_unaddressable(project_id=request.project_id)
        try:
            blob = await store.read(request.project_id)
        except ProjectNotFoundError as exc:
            raise GRPCError(Status.NOT_FOUND, str(exc)) from exc
        except Exception as exc:
            logger.warning(
                "project settings read failed for %s", request.project_id, exc_info=True,
            )
            raise GRPCError(
                Status.UNAVAILABLE,
                f"the project's review settings could not be read: {exc}",
            ) from exc
        return _settings_to_proto(blob, self._offer)

    async def set_review_settings(
        self, request: SetReviewSettingsRequest,
    ) -> ReviewSettingsResponse:
        """Choose the model and the language this project is reviewed with (ADR-165).

        Checked by the SAME rule every run reads the setting with (`checked`), so a
        value that could be saved can always be read back, and one refused here never
        reaches a run. Only the ``review`` section is written; every other feature's
        settings stay as they are.
        """
        store = self._settings_store()
        _refuse_unaddressable(project_id=request.project_id)
        try:
            chosen = checked(model=request.model, language=request.language, offer=self._offer)
        except UnusableReviewSettingsError as exc:
            raise GRPCError(Status.INVALID_ARGUMENT, str(exc)) from exc
        try:
            blob = await store.write_section(
                request.project_id, SETTINGS_SECTION, as_section(chosen),
            )
        except ProjectNotFoundError as exc:
            raise GRPCError(Status.NOT_FOUND, str(exc)) from exc
        except Exception as exc:
            logger.warning(
                "project settings write failed for %s", request.project_id, exc_info=True,
            )
            raise GRPCError(
                Status.UNAVAILABLE,
                f"the project's review settings could not be saved: {exc}",
            ) from exc
        return _settings_to_proto(blob, self._offer)

    async def get_knowledge_review_settings(
        self, request: GetKnowledgeReviewSettingsRequest,
    ) -> KnowledgeReviewSettingsResponse:
        """Which model reviews this project's knowledge entries (R-KR-38), each offered model
        beside how it measured on the project's own known-answer set (R-KR-39).

        The one reader the knowledge review runs ask before they start: no caller names the
        model. A project that chose nothing gets the best measured model, else the
        installation's first; a stored choice nobody offers comes back AS STORED with
        ``unusable_reason`` set, never replaced.
        """
        store = self._settings_store()
        measurements_of = self._measurements_reader()
        _refuse_unaddressable(project_id=request.project_id)
        blob = await self._project_blob(store, request.project_id, "knowledge review settings")
        measurements = await self._measured(measurements_of, request.project_id)
        queue = await self._knowledge_queue(request.project_id)
        return _knowledge_settings_to_proto(blob, self._offer, measurements, queue)

    async def set_knowledge_review_settings(
        self, request: SetKnowledgeReviewSettingsRequest,
    ) -> KnowledgeReviewSettingsResponse:
        """Change how this project's knowledge is reviewed — only what the request names (R-KR-38,
        KC-2.18): the reviewer, whether it runs, the second opinion, the daily budget.

        Each value is checked by the SAME rule its read applies (`with_changes`). The stored section
        and the measurements are read BEFORE the write: a page that could not be answered after
        saving would show a failure for a choice that was made. Only the ``knowledge_review``
        section is written.
        """
        store = self._settings_store()
        measurements_of = self._measurements_reader()
        _refuse_unaddressable(project_id=request.project_id)
        stored = await self._project_blob(store, request.project_id, "knowledge review settings")
        measurements = await self._measured(measurements_of, request.project_id)
        try:
            section = with_changes(
                stored.get(knowledge_review_settings.SETTINGS_SECTION), offer=self._offer,
                reviewer_default=default_reviewer(self._offer, measurements)[0],
                model=request.model or None, enabled=request.enabled,
                second_opinion=request.second_opinion,
                daily_budget=request.daily_budget or None, clear_budget=request.daily_budget == 0,
                no_limit=bool(request.no_limit),
            )
        except UnusableReviewSettingsError as exc:
            raise GRPCError(Status.INVALID_ARGUMENT, str(exc)) from exc
        queue = await self._knowledge_queue(request.project_id)
        blob = await _write_section(
            store, request.project_id, knowledge_review_settings.SETTINGS_SECTION, section,
            "knowledge review settings",
        )
        return _knowledge_settings_to_proto(blob, self._offer, measurements, queue)

    async def get_ticket_distill_settings(
        self, request: GetTicketDistillSettingsRequest,
    ) -> TicketDistillSettingsResponse:
        """How this project's tickets are distilled into knowledge (KC-2.18): whether at all, by
        which model, how many a day, and the queue.

        The one reader the ticket sweep asks before it hands a project's tickets to the agent: no
        caller names the model. A stored value nobody can use comes back AS STORED with
        ``unusable_reason`` set, never replaced.
        """
        store = self._settings_store()
        _refuse_unaddressable(project_id=request.project_id)
        blob = await self._project_blob(store, request.project_id, "ticket distillation settings")
        queue = await _read_queue(self._ticket_queues, request.project_id, "ticket distillation")
        return _ticket_settings_to_proto(blob, self._offer, queue)

    async def set_ticket_distill_settings(
        self, request: SetTicketDistillSettingsRequest,
    ) -> TicketDistillSettingsResponse:
        """Change how this project's tickets are distilled — only what the request names, each value
        checked by the rule its read applies (`with_ticket_changes`). Only the ``ticket_distill``
        section is written."""
        store = self._settings_store()
        _refuse_unaddressable(project_id=request.project_id)
        stored = await self._project_blob(store, request.project_id, "ticket distillation settings")
        try:
            section = with_ticket_changes(
                stored.get(ticket_distill_settings.SETTINGS_SECTION), offer=self._offer,
                model=request.model or None, enabled=request.enabled,
                daily_budget=request.daily_budget or None, clear_budget=request.daily_budget == 0,
            )
        except UnusableReviewSettingsError as exc:
            raise GRPCError(Status.INVALID_ARGUMENT, str(exc)) from exc
        queue = await _read_queue(self._ticket_queues, request.project_id, "ticket distillation")
        blob = await _write_section(
            store, request.project_id, ticket_distill_settings.SETTINGS_SECTION, section,
            "ticket distillation settings",
        )
        return _ticket_settings_to_proto(blob, self._offer, queue)

    async def _knowledge_queue(self, project_id: str) -> KnowledgeQueue | str:
        """The project's knowledge review queue, or why it could not be read — never a zero."""
        return await _read_queue(self._knowledge_queues, project_id, "knowledge review")

    def _measurements_reader(self) -> KnowledgeMeasurements:
        if self._knowledge_measurements is None:
            raise GRPCError(
                Status.FAILED_PRECONDITION,
                "this review-service was started without the knowledge review measurements "
                "reader, so it cannot say which model reviews a project's knowledge",
            )
        return self._knowledge_measurements

    async def _project_blob(
        self, store: ProjectSettingsStore, project_id: str, what: str,
    ) -> Mapping[str, object]:
        try:
            return await store.read(project_id)
        except ProjectNotFoundError as exc:
            raise GRPCError(Status.NOT_FOUND, str(exc)) from exc
        except Exception as exc:
            logger.warning("project settings read failed for %s", project_id, exc_info=True)
            raise GRPCError(
                Status.UNAVAILABLE, f"the project's {what} could not be read: {exc}",
            ) from exc

    async def _measured(self, measurements_of: KnowledgeMeasurements, project_id: str) -> Measurements:
        """How this project's knowledge reviewers measured — or a refusal: guessing the
        default without the measurements could hand the project another reviewer."""
        try:
            return await measurements_of.of(project_id)
        except Exception as exc:
            logger.warning(
                "knowledge review measurements read failed for %s", project_id, exc_info=True,
            )
            raise GRPCError(
                Status.UNAVAILABLE,
                f"how this project's knowledge reviewers measured could not be read: {exc}",
            ) from exc

    def _settings_store(self) -> ProjectSettingsStore:
        if self._project_settings is None:
            raise GRPCError(
                Status.FAILED_PRECONDITION,
                "this review-service was started without the project settings reader, "
                "so it cannot say which model and language a project reviews with",
            )
        return self._project_settings

    async def _reviewer_of(self, project_id: str) -> ReviewSettings | ReviewRunHandle:
        """The reviewer this project chose, or the no-run that says why none is named.

        Read at the start of EVERY run, never cached: a choice saved a second ago
        applies to the next run. A stored value nobody offers is refused by name and
        never replaced by the default — that would sign the project's findings with a
        reviewer it did not choose (ADR-165).
        """
        if self._project_settings is None:
            return _no_run(
                "this review-service was started without the project settings reader, "
                "so it cannot say which model and language this project reviews with",
                ReviewNotStarted.NOT_WIRED,
            )
        try:
            blob = await self._project_settings.read(project_id)
        except ProjectNotFoundError as exc:
            raise GRPCError(Status.NOT_FOUND, str(exc)) from exc
        except Exception as exc:  # noqa: BLE001 - the cause becomes the answer
            logger.warning("project settings read failed for %s", project_id, exc_info=True)
            return _no_run(
                f"the project's review settings could not be read: {exc}",
                ReviewNotStarted.SETTINGS_UNREADABLE,
            )
        try:
            return read_review_settings(blob, self._offer)
        except UnusableReviewSettingsError as exc:
            return _no_run(
                f"{exc}. This project's review settings name it — choose another in "
                "Settings > Code review",
                ReviewNotStarted.SETTINGS_UNUSABLE,
            )

    async def get_review_state(
        self, request: GetReviewStateRequest,
    ) -> GetReviewStateResponse:
        _refuse_unaddressable(
            project_id=request.project_id,
            repo_id=request.repo_id,
            branch=request.branch,
        )

        try:
            answer = await self._reader.read(
                project_id=request.project_id,
                repo_id=request.repo_id,
                branch=request.branch,
            )
        except Exception as exc:  # noqa: BLE001 - the cause becomes the answer
            # NOT re-raised, and not swallowed either. A raise here reaches the
            # caller as a transport error whose text names grpclib rather than
            # the read; swallowing it returns an empty findings list, which reads
            # as "reviewed, nothing raised". The cause travels as the one field
            # that separates those.
            logger.warning(
                "review state read failed for %s/%s",
                request.repo_id, request.branch, exc_info=True,
            )
            answer = unavailable(f"the review state could not be read: {exc}", transient=True)

        return _to_proto(answer, activity=await self._activity_of(
            project_id=request.project_id, repo_id=request.repo_id, branch=request.branch,
        ))

    async def list_review_activity(
        self, request: ListReviewActivityRequest,
    ) -> ListReviewActivityResponse:
        """Every line of this project with a review going or a request open (ADR-184).

        What the list of changes marks, in one read — the same reason `ListReviewedLines`
        is one read: asking per card would be a hundred requests to find two lines.

        **What it does not list.** A run going in ANOTHER review-service process: the
        registry is this process's (see `run_registry`), and the service runs as one
        replica. Open requests beyond `_ACTIVITY_REQUESTS_LISTED`, oldest first — a
        bound no measured project comes near (one open request, keycloak 2026-09-29);
        the ones past it carry no mark until the sweep serves them.

        A store that could not be read keeps the running runs listed and says so in
        `unavailable_reason`: "no request is open" and "requests are unknown" must not
        be the same empty list.
        """
        if not request.project_id:
            raise GRPCError(
                Status.INVALID_ARGUMENT,
                "project_id is required to list review activity",
            )
        _refuse_unaddressable(project_id=request.project_id)

        lines: dict[tuple[str, str], ReviewActivity] = {}
        for record in self._runs.running_in_project(request.project_id):
            assert record.line is not None  # running_in_project keeps only lines
            lines[record.line] = _running(record)

        if self._review_requests is None:
            return ListReviewActivityResponse(
                lines=_line_activities(lines), unavailable_reason=_REQUESTS_NOT_KEPT,
            )
        stored, unreadable = await self._review_requests.list_open(
            project_id=request.project_id, limit=_ACTIVITY_REQUESTS_LISTED,
        )
        for kept in stored:
            line = (kept.repo_id, kept.branch)
            activity = lines.setdefault(line, ReviewActivity())
            activity.request = _request_view(kept)
        return ListReviewActivityResponse(
            lines=_line_activities(lines),
            unavailable_reason=(
                f"the review requests could not be read: {unreadable}" if unreadable else ""
            ),
        )

    async def _activity_of(
        self, *, project_id: str, repo_id: str, branch: str,
    ) -> ReviewActivity:
        """The run going for this line and the person's request for it, as the page reads them."""
        record = self._runs.running_for_line(
            project_id=project_id, repo_id=repo_id, branch=branch,
        )
        activity = _running(record) if record is not None else ReviewActivity()
        if self._review_requests is None:
            activity.request_unreadable_reason = _REQUESTS_NOT_KEPT
            return activity
        read: RequestRead = await self._review_requests.read(
            project_id=project_id, repo_id=repo_id, branch=branch,
        )
        if read.unreadable_reason:
            activity.request_unreadable_reason = (
                f"the review request could not be read: {read.unreadable_reason}"
            )
        elif read.request is not None:
            activity.request = _request_view(read.request)
        return activity

    async def list_reviewed_lines(
        self, request: ListReviewedLinesRequest,
    ) -> ListReviewedLinesResponse:
        """Every line of this project that carries review state, in one read.

        The QUEUE, not a per-line read repeated. Measured 2026-09-02 on the live
        install: 2 lines carry review state against 4943 branches, so asking per
        branch would be 4943 requests to find 2 rows.

        A failure becomes `unavailable_reason` for the same reason it does on
        `GetReviewState`: an empty `lines` list is the ordinary answer of a
        project nobody has reviewed yet, so a failed read answering with one
        would report a broken pipe as "nothing needs review".
        """
        if not request.project_id:
            raise GRPCError(
                Status.INVALID_ARGUMENT,
                "project_id is required to list reviewed lines",
            )

        try:
            queue = await self._reader.list_reviewed_lines(request.project_id)
        except Exception as exc:  # noqa: BLE001 - the cause becomes the answer
            logger.warning(
                "review queue read failed for %s",
                request.project_id, exc_info=True,
            )
            queue = unlistable(f"the review queue could not be read: {exc}")

        return _queue_to_proto(queue)

    async def run_review(self, request: RunReviewRequest) -> ReviewRunHandle:
        """Start a run over the caller's material and answer with its id.

        The diff arrives in the REQUEST. Review has no clone of its own, so a
        fetch here would have nowhere to read from — and for source I5 there is
        nothing to fetch by construction: a local review before a commit judges
        work that exists only on the developer's machine.

        **This call does not wait for the run.** A run may call a model once per
        group, so its cost has no ceiling; every layer that carried the answer
        back on the request's own connection became a cap on it, and the shortest
        cap won silently. What travels back now is the run's id, minted before the
        work and derived from the request, so a caller that retries lands on the
        run it already started instead of paying for a second pass.

        **What can be answered NOW still is.** A deployment with no runner, an
        unusable address, a branch the graph has never seen — each is knowable in
        one cheap step, and making a caller poll to learn it would trade a
        straight answer for a round trip.
        """
        if self._make_runner is None:
            # Configured, not crashed. A deployment that wired no runner can still
            # SERVE reads, and a reader must be able to tell "this line was not
            # reviewed" from "this installation cannot review" — which is what the
            # reason field is for.
            return _no_run(
                "this review-service was started without a runner, so it can "
                "read review state and cannot produce any",
                ReviewNotStarted.NOT_WIRED,
            )

        _refuse_unaddressable(
            project_id=request.project_id,
            repo_id=request.repo_id,
            branch=request.branch,
            # The line's incarnation and overlay watermark are NOT here: they are
            # graph facts, read below at the moment they are true. Asking a caller
            # for them produced either a refusal on every call or a confident
            # wrong value — and the second silently reuses verdicts taken under a
            # different graph state, because the watermark enters the fingerprint.
            # Neither is the reviewer: that is the project's choice (ADR-165).
            #
            # Where the reviewer stands: the commit the caller's diff applies to.
            # Empty is refused by name rather than read as "stand on the line's
            # watermark" — a line with no overlay has none, and every group of such
            # a run was refused by the orchestrator AFTER it had been dispatched.
            base_sha=request.base_sha,
        )
        settings = await self._reviewer_of(request.project_id)
        if isinstance(settings, ReviewRunHandle):
            return settings

        identity = await self._reader.read_line_identity(
            project_id=request.project_id,
            repo_id=request.repo_id,
            branch=request.branch,
        )
        if not identity.known:
            # Reported, not raised, and the two causes stay apart: "we have never
            # seen this branch" is the caller's to fix by pushing it, "we could
            # not ask" is ours. One message for both sends half the readers to
            # the wrong system.
            return _line_not_placed(identity)

        material = _material(request)
        try:
            # The SAME rule the run applies, applied here because it can be: it is
            # pure, it needs no I/O, and its subject is the caller's own diff. A
            # defect in the material is knowable before any work starts, and once
            # the handle has gone back there is no status left to set — a caller
            # would have to poll to learn its own diff names one path twice.
            #
            # Not a second answer to one question: this calls `select_units`
            # rather than restating what it refuses, so a rule added there is
            # enforced here without anybody remembering to copy it.
            select_units(material.files)
        except ValueError as exc:
            raise GRPCError(Status.INVALID_ARGUMENT, str(exc)) from exc

        return _handle(self._runs.dispatch(
            run_id=review_run_id(_ROAD_SUPPLIED, request, settings=settings),
            project_id=request.project_id,
            work=lambda: self._perform_supplied_run(request, material, identity, settings),
        ))

    async def _perform_supplied_run(
        self,
        request: RunReviewRequest,
        material: Material,
        identity: LineIdentity,
        settings: ReviewSettings,
    ) -> RunReviewResponse:
        """The run itself, executed after its caller has already been answered.

        Failures RAISE here rather than becoming an `unavailable_reason`, and that
        is the difference the async form introduces: a run that reached no answer
        is FAILED, and a `RunReviewResponse` carrying only a reason would be read
        under COMPLETED as a review that ran and found nothing. The registry turns
        the exception into the state and carries its message to the caller.

        `material` is the one the caller was answered about — composed and
        checked at the POST — rather than composed again here. Two compositions
        of one request are two answers to what the run is over, and the second
        would be the one that actually ran.
        """
        outcome = await self._make_runner(settings=settings).run(  # type: ignore[misc]
            project_id=request.project_id,
            repo_id=request.repo_id,
            branch=request.branch,
            # READ, never taken from the request — see `read_line_identity`.
            incarnation=identity.incarnation,
            material=material,
            overlay=OverlayWatermark(
                tip_sha=identity.overlay_tip_sha,
                base_sha=identity.overlay_base_sha,
            ),
            truncated=request.truncated,
        )
        return _run_to_proto(outcome)

    async def review_branch(
        self, request: ReviewBranchRequest,
    ) -> ReviewRunHandle:
        """Start a run over a line whose material COUNCIL measures — and keep what was asked.

        The road itself is `_review_branch`. What this adds is ADR-184: a press of Review is a
        person's request, and what becomes of it must not live in the browser tab that pressed.
        Measured on keycloak !53279: the page ran the branch pass, the person moved on a minute
        later, the pass built the line — and nobody asked for the review.

            a run started              the line's open request closes with the run's id,
                                       whoever started it — the page, or the sweep serving it
            refused, from a person,    kept as that person's request with the refusal; the MR
            and waiting repairs it     sweep asks again each tick until a run starts
            refused otherwise          nothing kept: a request nothing can ever serve

        Neither record changes the answer. A store that failed is logged by the store, and the
        handle goes back exactly as the road produced it.
        """
        handle = await self._review_branch(request)
        await self._keep_what_was_asked(request, handle)
        return handle

    async def _keep_what_was_asked(
        self, request: ReviewBranchRequest, handle: ReviewRunHandle,
    ) -> None:
        if self._review_requests is None:
            return
        if handle.run_id:
            await self._review_requests.settle_dispatched(
                project_id=request.project_id, repo_id=request.repo_id,
                branch=request.branch, run_id=handle.run_id,
            )
            return
        # The wire keeps the enum as whatever was assigned — a plain int after a decode —
        # so the refusal is read back through its type before its name is stored. Kept
        # only when waiting repairs it (the rule the MR sweep closes requests by): a
        # request nothing can ever serve would sit open for a day saying "requested"
        # about a review that cannot come.
        refusal = ReviewNotStarted(handle.not_started)
        if request.requested_by and refusal.name in REPAIRED_BY_WAITING:
            await self._review_requests.record(
                project_id=request.project_id, repo_id=request.repo_id,
                branch=request.branch, requested_by=request.requested_by,
                last_answer=refusal.name or "", last_reason=handle.unavailable_reason,
            )

    async def _review_branch(
        self, request: ReviewBranchRequest,
    ) -> ReviewRunHandle:
        """Start a run over a line whose material COUNCIL measures.

        The same handle as `RunReview` and the same registry, deliberately: what
        comes back on both roads is a run over a line, and a second dispatch
        mechanism would be a second answer to "is this run still going" — the two
        would drift with nothing failing.

        ## Why this road has no size at which it stops working

        The request carries an ADDRESS and nothing else. What changed is measured
        where a clone already stands, each unit is identified by git's own blob
        sha, and the material of a file is fetched only once a finding needs a
        line to sit on. So a thousand-file branch costs one file list on the way
        in, rather than a diff nobody can send.

        ## The measurement is INSIDE the run

        It stands up a clone, so it is part of what the run costs rather than
        something the caller waits through. Only the two questions that cost a
        round trip each — is this deployment wired, does the graph know this line
        — are answered before the handle goes back, plus two that the line's
        identity already answers: are both ends on record, and — when the caller
        names a head — were they analysed at that head.
        """
        if self._make_runner is None:
            return _no_run(
                "this review-service was started without a runner, so it can "
                "read review state and cannot produce any",
                ReviewNotStarted.NOT_WIRED,
            )
        if self._measurer is None:
            # Its OWN sentence. See `_measurer`: a runner and a measurer are two
            # independent pieces of wiring, and an admin told the wrong one goes
            # looking at a component that is working.
            return _no_run(
                "this review-service was started without a change measurer, "
                "so it can review a diff it is given and cannot work out what "
                "a branch changed",
                ReviewNotStarted.NOT_WIRED,
            )

        _refuse_unaddressable(
            project_id=request.project_id,
            repo_id=request.repo_id,
            branch=request.branch,
        )
        # BEFORE the graph and the analysis order: a project whose reviewer cannot be
        # named must not order an analysis for a run that will be refused anyway.
        settings = await self._reviewer_of(request.project_id)
        if isinstance(settings, ReviewRunHandle):
            return settings

        # BEFORE the measurement, which stands up a clone. The graph read is the
        # cheap question and it can answer "we have never seen this branch",
        # which no amount of fetching would improve on.
        identity = await self._reader.read_line_identity(
            project_id=request.project_id,
            repo_id=request.repo_id,
            branch=request.branch,
        )
        if not identity.known or not identity.in_clone:
            return await _answer_unread_line(self._overlays, request, identity)
        if identity.is_base:
            # Before the ends, and whatever they say: the base line is what the other
            # lines are differences FROM, so it has no change of its own on this road.
            # A leftover overlay can still carry two ends — measured on the stand,
            # `stable` with an overlay from a day another branch was the base — and
            # reviewing that difference would review a comparison nobody is making.
            # No order either: no pass builds the base line's overlay (ADR-146).
            return _no_run(f"{_BASE_LINE_REASON}.", ReviewNotStarted.LINE_IS_BASE)

        address = ReviewMaterialAddress(
            project_id=request.project_id,
            repo_id=request.repo_id,
            base_sha=identity.overlay_base_sha,
            head_sha=identity.overlay_tip_sha,
        )
        if not address.ends_resolved:
            # The third cheap question, and it is the one that was missing.
            #
            # The measurement workflow's prologue refuses an address with an
            # unresolved end as its FIRST statement, so dispatching one buys a run
            # id for a run that cannot start. That would be merely wasteful if the
            # run id went nowhere. It does not: the MR sweep stamps a watermark on
            # the strength of a run id, and a head recorded as reviewed is never
            # retried — so the line would be dropped silently and permanently.
            #
            # Measured 2026-09-11: 24 of 74 branches on this deployment carry an
            # `overlay_base_sha`, and the single branch with an open merge request
            # did not. This is the ordinary state of a branch nobody has analysed,
            # not an edge case.
            #
            # The predicate is the address's own and the prologue reads the same
            # one; the two are asserted to agree in
            # `tests/unit/test_contracts/test_a_run_is_not_dispatched_into_a_refusal.py`.
            #
            # And the refusal is no longer the end of it (ADR-146): the analysis
            # that would make this line reviewable is ORDERED, so the same request
            # succeeds once it lands — the first review of a new branch, which
            # until then could not happen at all. Unless no pass ever analyses such
            # a line, which only graph-service can say, and then it is refused.
            return await self._order_analysis(request, address)
        if request.head_sha and request.head_sha != address.head_sha:
            # The caller named the commit it means, and Council analysed the line up
            # to another one: the branch pass that moves `overlay_sha` runs on its own
            # schedule, so a push it has not read yet is exactly this. A run now would
            # judge `address.head_sha` while the caller records `request.head_sha` —
            # the MR sweep writes it into its watermark, and a recorded head is never
            # retried, so the pushed commit would never be reviewed at all. The
            # remedy is the one for a line never analysed: order it. The pass reads
            # the moved ref, finds the overlay behind it, rebuilds it first, and this
            # same request then reviews the head it names.
            return await self._order_analysis(request, address)

        return _handle(self._runs.dispatch(
            # The head the caller named is a PRECONDITION, checked above, not part of
            # what is reviewed: once it holds it names the very commit this run
            # reviews, so the page asking for the line (no head) and the MR sweep
            # asking at that head are one run, and the second re-attaches. Digested
            # with the head, the two got two ids and ran twice over one line. The
            # person who pressed is left out for the same reason (ADR-184): the page's
            # press and the sweep serving that press are one run.
            run_id=review_run_id(
                _ROAD_MEASURED,
                dataclasses.replace(request, head_sha="", requested_by=""),
                settings=settings,
            ),
            project_id=request.project_id,
            work=lambda: self._perform_branch_run(request, identity, address, settings),
            line=(request.repo_id, request.branch),
        ))

    async def _order_analysis(
        self, request: ReviewBranchRequest, address: ReviewMaterialAddress,
    ) -> ReviewRunHandle:
        """Order the line's analysis, and refuse with what the order came to.

        The sentence is what a person acts on, so it names the outcome of the
        ORDER, not only the refusal: "ordered" sends them to wait, a lost order
        sends them to start the analysis themselves — and a line no pass will ever
        analyse sends them nowhere, because pointing at the pass would promise it.

        The value is decided by graph-service's VALUE, never by its words: it owns
        the rule the overlay pass filters by. Its words go into the sentence
        untouched, because they say which of merged, deleted or never pushed this
        line is, and what — if anything — makes it reviewable.

        Two states arrive here and share everything but their first clause: a line
        with an end missing (never analysed), and a line analysed up to a commit
        other than the head the caller named. The second has an overlay, so telling
        its reader "no overlay on record" would send them looking for the wrong
        thing.
        """
        if address.ends_resolved:
            state = "this line has not been analysed at the head asked about"
            why = (
                f"Council analysed it up to {address.head_sha[:12]}, and the head asked "
                f"about is {request.head_sha[:12]}, so a review now would judge a "
                f"commit that is no longer the head"
            )
        else:
            missing = "base" if not address.base_sha else "tip"
            state = "this line has not been analysed yet"
            why = (
                f"it has no overlay {missing} on record, so Council does not know which "
                f"two commits a review would compare"
            )
        nothing = "Nothing was reviewed and no watermark was written."
        if self._overlays is None:
            return _no_run(
                f"{state}: {why}. {nothing} Next step: analyse this branch — the "
                f"overlay a review compares against is written by that pass",
                ReviewNotStarted.LINE_NOT_ANALYSED,
            )
        order = await self._overlays.demand(
            project_id=request.project_id,
            repo_id=request.repo_id,
            branch=request.branch,
        )
        if order.demanded:
            return _no_run(
                f"{state}: {why}. {nothing} Its "
                f"analysis has been ordered: the next branch-overlay pass takes it "
                f"first, and this same request reviews it once that lands. To have it "
                f"sooner, sync the branches of this project.",
                ReviewNotStarted.LINE_NOT_ANALYSED,
            )
        if order.refused == OverlayOrderRefused.BASE_LINE:
            return _no_run(
                f"{_BASE_LINE_REASON} — {order.reason}.", ReviewNotStarted.LINE_IS_BASE,
            )
        if order.refused == OverlayOrderRefused.NOT_A_LIVE_LINE:
            # graph-service's sentence already says that no pass analyses the line
            # and why; repeating "no pass will analyse it" in front of it read twice.
            return _no_run(
                f"this line cannot be reviewed: {why}, and {order.reason}. "
                f"{nothing}",
                ReviewNotStarted.LINE_NOT_LIVE,
            )
        if order.refused == OverlayOrderRefused.NOT_IN_GRAPH:
            # The identity read found the branch a moment ago; the order did not.
            # It left the graph in between, and what repairs that is what repairs a
            # line the graph never saw.
            return _no_run(
                f"the branch left the graph while its review was being prepared: "
                f"{order.reason}. Nothing was reviewed.",
                ReviewNotStarted.LINE_UNKNOWN,
            )
        # Nobody said no — the order did not arrive, or its producer predates the
        # value. The one step that may still work is to run the pass by hand.
        return _no_run(
            f"{state}: {why}. {nothing} Council "
            f"could not order its analysis ({order.reason}). Next step: analyse this "
            f"branch — sync the branches of this project",
            ReviewNotStarted.LINE_NOT_ANALYSED,
        )

    async def _perform_branch_run(
        self,
        request: ReviewBranchRequest,
        identity: LineIdentity,
        address: ReviewMaterialAddress,
        settings: ReviewSettings,
    ) -> RunReviewResponse:
        """Measure the branch, then review what was measured.

        ## The ends come back changed, and the run adopts them

        We send the watermark the graph holds; the workflow echoes both ends back,
        and THOSE are what the file list is true of. A run signed with the pair we
        sent would answer one question twice, and the late hunk read — addressed
        from this same overlay — would stand in a tree the reviewer never saw.

        `address` arrives already built rather than being derived here again: the
        caller had to construct it to ask whether both ends resolved, and a second
        construction is a second chance for the run to be measured at an address
        nobody checked.

        CORRECTED 2026-09-11. This docstring used to say the watermark "may be
        EMPTY … the workflow resolves what it was not given". It never did. The
        prologue refuses an unresolved end, so such a run failed after the caller
        had already been handed a run id — see the refusal in `review_branch`.
        """
        # `_measurer` is refused in `review_branch` before this road is taken;
        # pyright cannot see a guard in another method. Same idiom as
        # `_make_runner` below.
        reading = await self._measurer.files(address, from_fork=True)  # type: ignore[union-attr]
        measurement = reading.measurement
        if reading.outcome is MeasurementOutcome.REFUSED:
            # The tri-state, at the hop where collapsing it is worst: an empty
            # file list is ALSO what a branch that differs by nothing produces,
            # and a run over that is a legitimate review covering zero units. A
            # measurement that refused is a run that FAILED, not one that covered
            # nothing — those two look identical in a coverage of zero.
            raise ReviewRunUnmeasurableError(measurement.reason)
        if reading.outcome is MeasurementOutcome.UNDETERMINED:
            # A DIFFERENT failure, and the difference is what a person does next.
            # Nobody said the work failed — this attempt stopped waiting for it —
            # so a run that reported FAILED here would state a negative no doer
            # produced. Measured 2026-09-09: exactly that, over a Temporal
            # execution that went on to complete successfully.
            raise ReviewRunUndeterminedError(measurement.reason)
        if not measurement.base_line_sha:
            # Asked for the branch's own change and answered without the base line it was
            # measured against: an orchestrator older than that question measured the
            # base's TIP against the head — other people's work, reversed, as this branch's
            # change (production, 2026-09-25). Reviewing it would report that as a review.
            raise ReviewRunUnmeasurableError(
                "the orchestrator measured this branch from the tip of its base rather than "
                "from where the branch left it, so the change it reported includes other "
                "people's work. Nothing was reviewed. Next step: deploy the orchestrator "
                "from the same release as review-service",
            )

        try:
            outcome = await self._make_runner(settings=settings).run(  # type: ignore[misc]
                project_id=request.project_id,
                repo_id=request.repo_id,
                branch=request.branch,
                incarnation=identity.incarnation,
                # No hunks. The identity of each unit is git's answer about the
                # side under review, and the lines are fetched afterwards for the
                # groups that raised something — see `measured_files`.
                material=Material(
                    files=measured_files(measurement.files),
                    # The branch's OWN change starts here (ADR-169), and the review
                    # stands at it: reviewer, groups, late hunk read.
                    measured_from=measurement.base_sha,
                    merged_in=measurement.merged_at,
                ),
                # ADOPTED from the measurement, not re-derived from what we sent — and
                # it is the GRAPH state the units are signed under: the base line's tip
                # and the head, exactly what this watermark meant before the fork.
                overlay=OverlayWatermark(
                    tip_sha=measurement.head_sha,
                    base_sha=measurement.base_line_sha,
                ),
                # NOT taken from the request, and the field does not exist there:
                # a truncation on this road is something the run discovers about
                # itself, never something a caller may assert about it.
            )
        except ValueError as exc:
            # `select_units` refusing a file list that names one path twice. On
            # this road that is OUR measurement, not the caller's diff — so the
            # sentence says so, and nobody goes looking at their own tree.
            raise ValueError(
                f"the measured change of this branch cannot be reviewed as it "
                f"stands: {exc}",
            ) from exc
        return _run_to_proto(outcome)

    async def get_review_run(
        self, request: GetReviewRunRequest,
    ) -> GetReviewRunResponse:
        """Where is the run this id names, and what did it find.

        A map lookup, so no proxy timeout on any path can be shorter than it —
        which is the whole reason the run was dispatched rather than awaited.

        Four states, never a boolean. The expensive confusion is between "we do
        not know this run" and "it is still coming": a caller that reads the first
        as the second waits forever, and one that reads the second as the first
        pays for the entire review again.
        """
        _refuse_unaddressable(
            project_id=request.project_id,
            run_id=request.run_id,
        )

        record = self._runs.get(request.run_id, project_id=request.project_id)
        if record is None:
            return GetReviewRunResponse(
                state=ReviewRunState.UNKNOWN,
                run_id=request.run_id,
            )
        return GetReviewRunResponse(
            state=_PROTO_STATE[record.state],
            run_id=record.run_id,
            # Present EXACTLY on COMPLETED. `record.result` is `None` in the other
            # two states by construction, so this is the state deciding, not a
            # second rule that could disagree with it.
            result=record.result,
            failure_reason=record.failure_reason,
            # How far it has got, in model calls (ADR-169): what tells a long run from
            # a stuck one. Kept after it finishes, so the last poll reads the total.
            calls_done=record.progress.calls_done,
            calls_total=record.progress.calls_total,
        )

    async def wait_for_run(self, run_id: str) -> None:
        """Wait for a dispatched run to stop.

        For tests and for an orderly shutdown. Not an RPC: a caller that wants to
        wait has `GetReviewRun`, and an RPC that blocked until a run finished
        would rebuild the wall this whole road exists to remove.
        """
        await self._runs.wait(run_id)

    async def list_published_findings(
        self, request: ListPublishedFindingsRequest,
    ) -> ListPublishedFindingsResponse:
        """What the merge request already holds from Council, read from its notes."""
        publisher, mr = self._publishing(request.merge_request)
        held = await _through_the_forge(publisher.published(mr), mr)
        return ListPublishedFindingsResponse(published=[
            PublishedFinding(
                fingerprint=p.fingerprint,
                provider_note_id=p.provider_note_id,
                author_username=p.author_username,
                published_at_seconds=p.published_at_seconds,
            )
            for p in held
        ])

    async def publish_findings(
        self, request: PublishFindingsRequest,
    ) -> PublishFindingsResponse:
        """One note into the merge request, unless it already holds any finding.

        The refusals, by who repairs them: a finding already on the merge request
        is ALREADY_EXISTS with the notes that hold it; nothing to publish is the
        caller's INVALID_ARGUMENT; the forge's own refusal (a missing credential,
        a merge request that is not there) crosses with ITS status and sentence.
        """
        publisher, mr = self._publishing(request.merge_request)
        drafts = tuple(
            LineCommentDraft(fingerprint=lc.fingerprint, body=lc.body)
            for lc in request.line_comments
        )
        change: Change | None = None
        if drafts:
            # Line comments are PLACED by the stored review of one change, so the
            # change is addressed whole — and never as an overlay scope (ADR-162).
            _refuse_unaddressable(
                project_id=request.project_id, repo_id=request.repo_id,
                branch=request.branch,
            )
            change = Change(
                project_id=request.project_id, repo_id=request.repo_id,
                branch=request.branch,
            )
        try:
            outcome = await _through_the_forge(
                publisher.publish(
                    mr, body=request.body, fingerprints=tuple(request.fingerprints),
                    line_comments=drafts, change=change,
                ),
                mr,
            )
        except ValueError as exc:
            raise GRPCError(Status.INVALID_ARGUMENT, str(exc)) from exc
        except AlreadyPublished as exc:
            raise GRPCError(Status.ALREADY_EXISTS, str(exc)) from exc
        except CannotPlaceLines as exc:
            # Nothing was posted. A review that could not be READ is ours and asking
            # again is the remedy; everything else is a state of the change or the
            # merge request that the person resolves (review again, or use a note).
            status = Status.UNAVAILABLE if exc.transient else Status.FAILED_PRECONDITION
            raise GRPCError(status, str(exc)) from exc
        return _publish_outcome_to_proto(outcome)

    async def dismiss_finding(
        self, request: DismissFindingRequest,
    ) -> DismissFindingResponse:
        """Mark one finding of one change "not an issue" (ADR-162).

        The refusals, by who repairs them: a missing part of the address, a missing
        fingerprint or caller is the caller's INVALID_ARGUMENT; a finding the line's
        current review does not raise is NOT_FOUND — the page is older than the run
        that replaced it, and reloading shows what the review raises now; an
        unreachable graph is UNAVAILABLE, and asking again is safe because the write
        is a MERGE.
        """
        store = self._marks()
        _refuse_unaddressable(
            project_id=request.project_id, repo_id=request.repo_id,
            branch=request.branch, fingerprint=request.fingerprint,
            user_id=request.user_id,
        )
        try:
            mark = await store.dismiss(
                project_id=request.project_id, repo_id=request.repo_id,
                branch=request.branch, fingerprint=request.fingerprint,
                user_id=request.user_id,
                # The caller's email when the gateway has one; the id otherwise, so a
                # mark is never signed by nobody.
                user_name=request.user_name or request.user_id,
            )
        except Exception as exc:  # noqa: BLE001 - the cause becomes the status
            logger.warning(
                "marking finding %s not an issue failed on %s/%s",
                request.fingerprint, request.repo_id, request.branch, exc_info=True,
            )
            raise GRPCError(
                Status.UNAVAILABLE,
                f"the mark could not be stored, so the finding still counts: {exc}",
            ) from exc
        if mark is None:
            raise GRPCError(
                Status.NOT_FOUND,
                f"the current review of {request.branch} raises no finding "
                f"{request.fingerprint} — a newer run may have replaced it; reload the "
                f"review to see what it raises now",
            )
        return DismissFindingResponse(dismissal=_mark_to_proto(mark))

    async def restore_finding(
        self, request: RestoreFindingRequest,
    ) -> RestoreFindingResponse:
        """Take a "not an issue" mark back — whether or not the review still raises
        the finding, so an unmatched mark can be let go the same way (ADR-162)."""
        store = self._marks()
        _refuse_unaddressable(
            project_id=request.project_id, repo_id=request.repo_id,
            branch=request.branch, fingerprint=request.fingerprint,
        )
        try:
            removed = await store.restore(
                project_id=request.project_id, repo_id=request.repo_id,
                branch=request.branch, fingerprint=request.fingerprint,
            )
        except Exception as exc:  # noqa: BLE001 - the cause becomes the status
            logger.warning(
                "restoring finding %s failed on %s/%s",
                request.fingerprint, request.repo_id, request.branch, exc_info=True,
            )
            raise GRPCError(
                Status.UNAVAILABLE,
                f"the mark could not be removed, so the finding is still marked: {exc}",
            ) from exc
        return RestoreFindingResponse(removed=removed)

    def _marks(self) -> ReviewDismissalStore:
        if self._dismissals is None:
            raise GRPCError(
                Status.FAILED_PRECONDITION,
                "this review-service was started without a store for 'not an issue' "
                "marks, so it can read them but not write them",
            )
        return self._dismissals

    def _publishing(
        self, address: MergeRequestAddress | None,
    ) -> tuple[Publisher, MergeRequest]:
        if self._publisher is None:
            raise GRPCError(
                Status.FAILED_PRECONDITION,
                "this review-service was started without a forge client, so it can "
                "neither read nor publish into a merge request",
            )
        address = address or MergeRequestAddress()
        missing = [
            name for name, value in (
                ("user_id", address.user_id),
                ("provider", address.provider),
                ("provider_repo_id", address.provider_repo_id),
                ("provider_mr_id", address.provider_mr_id),
            ) if not value.strip()
        ]
        if missing:
            raise GRPCError(
                Status.INVALID_ARGUMENT,
                f"a merge request is addressed whole; missing: {', '.join(missing)}",
            )
        return self._publisher, MergeRequest(
            user_id=address.user_id, provider=address.provider,
            provider_repo_id=address.provider_repo_id,
            provider_mr_id=address.provider_mr_id,
        )

    async def review_supplied_diff(
        self, request: ReviewSuppliedDiffRequest,
    ) -> ReviewRunHandle:
        """Review a diff the CALLER composed, against no line of development.

        Source I4, and the shortest way to say what it is: everything `RunReview`
        does with the line — read its identity, read its stored results, write the
        run back — is absent here, because there is no line. Two calls carrying
        the same diff text may be about different code, so the subject has no name
        that could survive the run.

        The reply always says its coverage is unmeasurable. That is not a
        degradation of this road, it is the road: the file list came from the
        caller, and a rate over it would be a share of what the caller chose to
        send, published as a share of the change.

        ## This DISPATCHES, and the reason is measured rather than tidy

        A run costs a model pass per group, so every layer that carried the answer
        back on the request's own connection became a cap on it, and the shortest
        cap won in silence. Measured 2026-09-10 on this road: the run produced
        four findings, the gateway logged `200 (61672.1 ms)`, and the caller had
        given up at 60 000 ms. The findings were paid for and unreachable.

        Raising that number was the other option and it is the one the sibling
        road rejected: `review_run_budget_seconds(1)` was 1 590 s when this was
        decided and has only grown since, so a deadline that could actually hold a
        run would hang an agent's turn for most of an hour on one socket — and the
        next layer with a shorter cap becomes the fourth wall of the same kind.
        Three have been found already.

        What is knowable NOW still travels now: no runner, a composed scope, a
        request missing its project or model, a diff that names one path twice.
        Making a caller poll to learn any of those would trade a straight answer
        for a round trip.
        """
        if self._make_runner is None:
            # Same discipline as the run road: a deployment that wired no runner
            # can still SERVE reads, and "this installation cannot review" must
            # not read as "this diff produced nothing". An EMPTY run id, because
            # that is the field a caller branches on.
            return _no_run(
                "this review-service was started without a runner, so it can "
                "read review state and cannot produce any",
                ReviewNotStarted.NOT_WIRED,
            )

        _refuse_composed_scope(request.project_id)
        if not request.project_id.strip():
            # A DIFFERENT message from the line road's, deliberately. Telling a
            # caller with no branch that "a review addresses one line of
            # development" would send them looking for a field this request does
            # not have and must never grow.
            raise GRPCError(
                Status.INVALID_ARGUMENT,
                "a supplied-diff review needs the project whose rules to judge "
                "against — and whose reviewer to judge with; missing: project_id",
            )
        settings = await self._reviewer_of(request.project_id)
        if isinstance(settings, ReviewRunHandle):
            return settings

        try:
            material = _supplied_material(request)
        except ValueError as exc:
            # Composed HERE rather than inside the dispatched work, and that is
            # the whole reason this line exists: a diff naming one path twice is
            # the CALLER's to fix, so it has to reach them as INVALID_ARGUMENT.
            # Composed in the background it would become a run that started and
            # failed — a verdict about our machinery over their typo.
            raise GRPCError(
                Status.INVALID_ARGUMENT,
                f"the supplied diff cannot be reviewed as it stands: {exc}",
            ) from exc

        return _handle(self._runs.dispatch(
            run_id=review_run_id(_ROAD_DIFF, request, settings=settings),
            project_id=request.project_id,
            work=lambda: self._perform_diff_run(request, material, settings),
        ))

    async def _perform_diff_run(
        self,
        request: ReviewSuppliedDiffRequest,
        material: Material,
        settings: ReviewSettings,
    ) -> RunReviewResponse:
        """The run itself, executed after its caller has already been answered.

        Failures RAISE here rather than becoming a reason on the result — the
        same split `_perform_supplied_run` makes, and for the same reason: a run
        that reached no answer is FAILED, and a result carrying only a reason
        would be read under COMPLETED as a review that ran and found nothing.

        `material` is the one the caller was answered about rather than composed
        again here. Two compositions of one request are two answers to what the
        run is over, and the second would be the one that actually ran.
        """
        report = await self._make_runner(settings=settings).review_supplied(  # type: ignore[misc]
            project_id=request.project_id,
            material=material,
        )
        state = ReviewState(
            coverage=report.coverage,
            findings=report.findings,
            grouping=report.grouping,
            placement=report.placement,
        )
        return RunReviewResponse(
            coverage=_coverage_to_proto(state.coverage),
            findings=[_finding_to_proto(f) for f in report.findings],
            grouping=_grouping_to_proto(state),
            placement=_placement_to_proto(state),
            second_pass=_second_pass_to_proto(report.second_pass),
            # FALSE by construction, not by failure. `stored` asks whether the
            # result reached the branch overlay, and this road has no branch —
            # there is nothing to reach. A reader cannot mistake the two, because
            # a run is polled by the caller who started it and therefore knows
            # which road it asked; nothing else reads this field.
            stored=False,
        )


#: Which road asked for the run. Part of the id because the two roads differ in
#: WHO measured the material: folding them onto one id would answer a branch
#: review with a run over somebody's uncommitted working tree.
_ROAD_SUPPLIED = "RunReview"
_ROAD_MEASURED = "ReviewBranch"
#: Source I4 — a patch belonging to no line Council knows. Its own road because
#: the id is a digest of the REQUEST, and the two line roads carry an address
#: this one does not have: without the separator a supplied diff whose bytes
#: happened to match would collide with a run over somebody's branch.
_ROAD_DIFF = "ReviewSuppliedDiff"

#: The registry's states, on the wire. UNKNOWN is not here on purpose — it is the
#: ABSENCE of a record, and a mapping that could produce it from a record would
#: let a run that exists report that it does not.
_PROTO_STATE = {
    RunState.RUNNING: ReviewRunState.RUNNING,
    RunState.COMPLETED: ReviewRunState.COMPLETED,
    RunState.FAILED: ReviewRunState.FAILED,
    RunState.UNDETERMINED: ReviewRunState.UNDETERMINED,
}


class ReviewRunUnmeasurableError(Exception):
    """Council could not work out what this branch changed, and something SAID so.

    Its own type rather than a `RunReviewResponse` with a reason: a measurement
    that refused produced no review at all, and a response carrying coverage of
    zero says the opposite — that a review ran and covered nothing.

    PROVEN. Raised only where a doer produced the cause, or where nothing was
    ever dispatched. Its sibling below is for everything else.
    """


class ReviewRunUndeterminedError(RunUndeterminedError):
    """Council stopped waiting for the measurement, and nobody said it failed.

    The same stop as `ReviewRunUnmeasurableError` and a different claim: there,
    something doing the work refused; here, an execution exists, nothing about
    it was negative, and this attempt simply gave up looking. Inherits the
    registry's marker, which is what turns it into UNDETERMINED rather than
    FAILED — see `run_registry.RunUndeterminedError` for the measurement.
    """


def _handle(record: RunRecord[RunReviewResponse]) -> ReviewRunHandle:
    """The dispatched run, as the caller sees it right now."""
    return ReviewRunHandle(
        run_id=record.run_id,
        state=_PROTO_STATE[record.state],
        unavailable_reason="",
    )


#: How many of a project's open requests one activity listing reads. A bound, not a
#: measurement: keycloak had one open request when this was written (2026-09-29), and
#: a request lives a day at most (the sweep closes it as expired).
_ACTIVITY_REQUESTS_LISTED = 500

#: Why a deployment without the request store cannot say who asked.
_REQUESTS_NOT_KEPT = (
    "this review-service keeps no review requests (it was started without state-service), "
    "so whether a review was asked for is unknown"
)

#: A stored request's closing, as the page reads it. An open request has no closing;
#: `UNSPECIFIED` there is OPEN, not "unknown".
_REQUEST_STATE = {
    ReviewRequestClosure.UNSPECIFIED: ReviewRequestState.OPEN,
    ReviewRequestClosure.DISPATCHED: ReviewRequestState.DISPATCHED,
    ReviewRequestClosure.REFUSED: ReviewRequestState.REFUSED,
    ReviewRequestClosure.EXPIRED: ReviewRequestState.EXPIRED,
}


def _running(record: RunRecord[RunReviewResponse]) -> ReviewActivity:
    """A run going for a line, with how far it has got in model calls (ADR-169)."""
    return ReviewActivity(
        run_id=record.run_id,
        calls_done=record.progress.calls_done,
        calls_total=record.progress.calls_total,
    )


def _request_view(stored: StoredReviewRequest) -> ReviewRequestView:
    return ReviewRequestView(
        state=_REQUEST_STATE[stored.closed_because],
        requested_by=stored.requested_by,
        requested_at=stored.requested_at,
        attempts=stored.attempts,
        last_reason=stored.last_reason,
        closed_at=stored.closed_at,
        run_id=stored.run_id,
    )


def _line_activities(lines: Mapping[tuple[str, str], ReviewActivity]) -> list[LineActivity]:
    return [
        LineActivity(repo_id=repo_id, branch=branch, activity=activity)
        for (repo_id, branch), activity in sorted(lines.items())
    ]


#: Why the base line is not reviewed on the branch road — one sentence, used when
#: review-service knows it from the line's identity and when graph-service says it.
_BASE_LINE_REASON = (
    "this line is the base of its repository: the analysed graph describes it, and "
    "every other line is reviewed as its difference from it, so it has no change of "
    "its own to review. Nothing was reviewed and no watermark was written. Review a "
    "branch cut from it instead"
)


def _settings_to_proto(
    blob: Mapping[str, object], offer: ReviewerOffer,
) -> ReviewSettingsResponse:
    """The project's reviewer with every choice on offer, as the settings page reads it.

    The models are the INSTALLATION's (ADR-166), in the order it offers them, the first
    being the default. A stored value nobody offers comes back as stored, with the
    reason; an absent key is the default (the project did not choose it).
    """
    section = blob.get(SETTINGS_SECTION)
    unusable = ""
    try:
        settings = read_review_settings(blob, offer)
    except UnusableReviewSettingsError as exc:
        stored = section if isinstance(section, Mapping) else {}
        settings = ReviewSettings(
            model=str(stored.get("model", offer.default)),
            language=str(stored.get("language", DEFAULT_REVIEW_LANGUAGE)),
        )
        unusable = (
            f"{exc}. Every review of this project is refused until another is chosen"
        )
    return ReviewSettingsResponse(
        model=settings.model,
        language=settings.language,
        chosen=section is not None,
        models=[
            ReviewModelOption(id=m.id, label=m.label, is_default=m.id == offer.default)
            for m in offer.models
        ],
        languages=[
            ReviewLanguageOption(
                code=code, name=name, is_default=code == DEFAULT_REVIEW_LANGUAGE,
            )
            for code, name in REVIEW_LANGUAGES.items()
        ],
        unusable_reason=unusable,
    )


def _knowledge_settings_to_proto(
    blob: Mapping[str, object], offer: ReviewerOffer, measurements: Measurements,
    queue: KnowledgeQueue | str,
) -> KnowledgeReviewSettingsResponse:
    """How the project's knowledge is reviewed, with every offered model and how each measured
    (R-KR-38, R-KR-39), and its queue (KC-2.18), as the settings page and every run read it."""
    section = blob.get(knowledge_review_settings.SETTINGS_SECTION)
    model_default, because = default_reviewer(offer, measurements)
    unusable = ""
    try:
        reviewer = read_knowledge_reviewer(blob, offer, measurements)
    except UnusableReviewSettingsError as exc:
        reviewer = _as_stored(section, model_default, because)
        unusable = (
            f"{exc}. Every knowledge review of this project waits until it is changed in "
            "Settings > Knowledge review"
        )
    options = [
        _model_option(offered, measurements.by_model.get(offered.id), model_default)
        for offered in offer.models
    ]
    return KnowledgeReviewSettingsResponse(
        model=reviewer.model, chosen=reviewer.chosen, models=options,
        default_because=reviewer.default_because,
        default_among=len(knowledge_review_settings.ranked_models(offer, measurements)),
        unusable_reason=unusable,
        current_prompt_identity=measurements.current_prompt,
        enabled=reviewer.enabled, second_opinion=reviewer.second_opinion,
        daily_budget=reviewer.daily_budget, queue=_work_queue(queue, reviewer.daily_budget),
        budget_source=reviewer.budget_source, budget_default=reviewer.budget_default,
    )


class _Queues(Protocol[_Queue]):
    async def of(self, project_id: str) -> _Queue: ...


async def _read_queue(reader: _Queues[_Queue] | None, project_id: str, work: str) -> _Queue | str:
    """A project's queue of agent work, or why it could not be read — never a zero. The queue is
    shown beside the settings, never instead of them: a failed read still lets the page answer."""
    if reader is None:
        return f"this review-service was started without the {work} queue reader"
    try:
        return await reader.of(project_id)
    except Exception as exc:  # noqa: BLE001 — the settings still answer
        logger.warning("%s queue read failed for %s", work, project_id, exc_info=True)
        return f"the queue could not be read: {exc}"


async def _write_section(
    store: ProjectSettingsStore, project_id: str, section_name: str, section: Mapping[str, object],
    what: str,
) -> Mapping[str, object]:
    """Write one section of the project's settings; a failure is said with what was being saved."""
    try:
        return await store.write_section(project_id, section_name, section)
    except ProjectNotFoundError as exc:
        raise GRPCError(Status.NOT_FOUND, str(exc)) from exc
    except Exception as exc:
        logger.warning("project settings write failed for %s", project_id, exc_info=True)
        raise GRPCError(
            Status.UNAVAILABLE, f"the project's {what} could not be saved: {exc}",
        ) from exc


def _ticket_settings_to_proto(
    blob: Mapping[str, object], offer: ReviewerOffer, queue: TicketQueue | str,
) -> TicketDistillSettingsResponse:
    """How the project's tickets are distilled, with every offered model and the queue (KC-2.18),
    as the settings page and the ticket sweep read it."""
    unusable = ""
    try:
        distiller = read_ticket_distiller(blob, offer)
    except UnusableReviewSettingsError as exc:
        distiller = ticket_distill_settings.as_stored(
            blob.get(ticket_distill_settings.SETTINGS_SECTION), offer,
        )
        unusable = (
            f"{exc}. No ticket of this project is distilled until it is changed in "
            "Settings > Ticket distillation"
        )
    if isinstance(queue, str):
        work = AgentWorkQueue(resets_at=BUDGET_RESETS_AT, unknown_reason=queue)
    else:
        work = AgentWorkQueue(
            waiting=queue.waiting, spent_today=queue.spent_today,
            budget_left=budget_left(distiller.daily_budget, queue.spent_today),
            resets_at=BUDGET_RESETS_AT,
        )
    return TicketDistillSettingsResponse(
        model=distiller.model, chosen=distiller.chosen,
        models=[
            ReviewModelOption(id=m.id, label=m.label, is_default=m.id == offer.default)
            for m in offer.models
        ],
        enabled=distiller.enabled, daily_budget=distiller.daily_budget, unusable_reason=unusable,
        queue=work,
    )


def _as_stored(section: object, model_default: str, because: str) -> KnowledgeReviewer:
    """A section some value of which nobody can use, shown as it is stored — never replaced.

    The budget's SOURCE is read the same way the reading rule reads it, because this is the one
    place a page learns whether an empty field means "nobody chose": an absent key is the
    installation's default, a stored None is no limit, a stored number is a choice (KR-6). A stored
    value that is no budget at all is the reason we are here, and it shows as the default — the page
    is already telling the person what to fix, in `unusable_reason`.
    """
    stored = section if isinstance(section, Mapping) else {}
    budget = stored.get("daily_budget")
    if "daily_budget" not in stored:
        in_force, source = KNOWLEDGE_REVIEW_DAILY_BUDGET_DEFAULT, BUDGET_SOURCE_DEFAULT
    elif budget is None:
        in_force, source = None, BUDGET_SOURCE_UNLIMITED
    elif isinstance(budget, int) and not isinstance(budget, bool):
        in_force, source = budget, BUDGET_SOURCE_CHOSEN
    else:
        in_force, source = KNOWLEDGE_REVIEW_DAILY_BUDGET_DEFAULT, BUDGET_SOURCE_DEFAULT
    return KnowledgeReviewer(
        model=str(stored.get("model", model_default)), chosen="model" in stored, default_because=because,
        enabled=stored.get("enabled", True) is not False,
        second_opinion=str(stored.get("second_opinion") or ""),
        daily_budget=in_force, budget_source=source,
    )


def _model_option(offered: ReviewModel, measured: Measurement | None, model_default: str) -> KnowledgeReviewModelOption:
    """One offered model as the settings page reads it (R-KR-39, KR-33): whether and when it was
    measured on the current prompt, and the R-KR-51 verdict of that measurement as graph-service
    decided it. The precision the default is ranked by stays behind: the page has no decision for it."""
    if measured is None:
        return KnowledgeReviewModelOption(
            id=offered.id, label=offered.label, is_default=offered.id == model_default, measured=False,
        )
    return KnowledgeReviewModelOption(
        id=offered.id, label=offered.label, is_default=offered.id == model_default, measured=True,
        probes=measured.probes, measured_at=measured.finished_at,
        second_opinion_needed=measured.second_opinion_needed,
        code_task_not_judged=measured.code_task_not_judged,
        fixture_holds=measured.fixture_holds, fixture_wrong=measured.fixture_wrong,
        fixture_outdated=measured.fixture_outdated, fixture_outdated_marked=measured.fixture_outdated_marked,
        fixture_control=measured.fixture_control,
    )


def _work_queue(queue: KnowledgeQueue | str, budget: int | None) -> AgentWorkQueue:
    """The queue the page shows — every count unset, and the reason said, when it could not be read."""
    if isinstance(queue, str):
        return AgentWorkQueue(resets_at=BUDGET_RESETS_AT, unknown_reason=queue)
    return AgentWorkQueue(
        waiting=queue.waiting, probes_waiting=queue.probes_waiting, spent_today=queue.spent_today,
        probes_today=queue.probes_today,
        budget_left=budget_left(budget, queue.spent_today), resets_at=BUDGET_RESETS_AT,
        requested=queue.requested, read_waiting=queue.read_waiting, read_window_days=queue.read_window_days,
        waiting_code=queue.waiting_code, waiting_pairs=queue.waiting_pairs,
        taken_today_code=queue.taken_today_code, taken_today_pairs=queue.taken_today_pairs,
    )


def _no_run(reason: str, not_started: ReviewNotStarted) -> ReviewRunHandle:
    """No run was started, and here is why.

    `run_id` stays EMPTY and `unavailable_reason` carries the cause. A handle
    carrying both a reason and an id would send the caller to poll a run that
    does not exist, where it would read UNKNOWN and conclude it had lost one.

    **What a caller branches on is a TRISTATE, and never `run_id` alone.** An
    empty string is what you get when somebody set it deliberately AND when the
    field was never set at all — proto3's default, an older client, a message
    that lost it in transit — so `run_id` by itself cannot tell "no run, and here
    is why" from "this is not the message you think it is":

        unavailable_reason non-empty    no run started, and the cause is here
        both empty                      an ANOMALY: the dispatch is expected to
                                        produce one or the other, never neither.
                                        Report it; do not read it as either of
                                        the others
        run_id non-empty                a run exists — poll it

    `_not_completed` in `mcp_server/tools/local_review.py` reads them in exactly
    that order. Do not collapse the three into a boolean "is there a run": the
    anomaly branch is the rarest, so it is the one a two-field-to-one-bool
    simplification deletes first, and its whole purpose is to be loud when the
    message is malformed. This project has already paid for that collapse once —
    an empty `company_id` meant both "every company" and "the tenant was lost",
    which is why `TenantScope` exists. Raised by the peer session `ai-council-2d`.

    `not_started` is the same refusal as a value (ADR-146): the prose is for the
    person, the value for the code that must decide what happens next — the MR
    sweep and the Review page each branch on it. Required, and never UNSPECIFIED.
    """
    if not_started == ReviewNotStarted.UNSPECIFIED:
        msg = (
            "a refusal must say who repairs it: not_started=UNSPECIFIED is what an "
            "UNSET field reads as, so it would tell the caller a run was started"
        )
        raise ValueError(msg)
    return ReviewRunHandle(
        run_id="", state=ReviewRunState.FAILED, unavailable_reason=reason,
        not_started=not_started,
    )


def _line_not_placed(identity: LineIdentity) -> ReviewRunHandle:
    """The two ways a line can fail to be placed, kept apart for the caller.

    "The graph has never seen this branch" is the caller's to fix (push it, check
    the name); "we could not ask" is ours. One value for both would send half the
    readers to the wrong system — the same split the two reasons already make.
    """
    if identity.unknown_reason:
        return _no_run(identity.unknown_reason, ReviewNotStarted.LINE_UNKNOWN)
    return _no_run(identity.unreadable_reason, ReviewNotStarted.GRAPH_UNREADABLE)


async def _answer_unread_line(
    overlays: OverlayDemand | None, request: ReviewBranchRequest, identity: LineIdentity,
) -> ReviewRunHandle:
    """A line Council has not read from the repository, or could not ask about.

    A merge request opened since the last pass (not in the graph yet) and a branch the graph holds
    only by name (no pass has found it in the clone) are LINE_UNKNOWN — a branch pass repairs
    them — and their analysis is ordered with the refusal, so the pass that brings the line in
    builds it too. The sentence says "ordered" only when the order landed. Anything else is
    `_line_not_placed`'s. Why: `knowledge/note/871f34798cbb48c5bc6cedf2bf68dddd`.
    """
    if identity.unknown_reason and merge_request_number(request.branch) > 0:
        if await _analysis_ordered(overlays, request):
            return _no_run(
                f"Council has not read {change_named_by(request.branch)} yet: it was opened after "
                f"the last branch pass. Its analysis has been ordered — the next branch pass brings "
                f"its head in from the forge and analyses it first, and this same request then "
                f"reviews it. Nothing was reviewed.",
                ReviewNotStarted.LINE_UNKNOWN,
            )
        return _line_not_placed(identity)
    if identity.known:
        return _no_run(
            _unread_branch_reason(request.branch, ordered=await _analysis_ordered(overlays, request)),
            ReviewNotStarted.LINE_UNKNOWN,
        )
    return _line_not_placed(identity)


async def _analysis_ordered(overlays: OverlayDemand | None, request: ReviewBranchRequest) -> bool:
    """Order the line's analysis; whether graph-service says the order landed."""
    if overlays is None:
        return False
    order = await overlays.demand(
        project_id=request.project_id, repo_id=request.repo_id, branch=request.branch,
    )
    return order.demanded


def _unread_branch_reason(branch: str, *, ordered: bool) -> str:
    """Why a branch known only by name is not reviewed, in the words of the two causes a person can tell
    apart — pushed after the last pass, or never pushed."""
    reason = (
        f"Council has not read {branch} from the repository yet: it knows the branch only by name, "
        f"and no branch pass has found it there. A branch pushed after the last pass appears once "
        f"the branches are re-read; one never pushed has to be pushed first."
    )
    if ordered:
        reason += (
            " Its analysis has been ordered: the pass that brings the branch in analyses it first, "
            "and this same request then reviews it."
        )
    return f"{reason} Nothing was reviewed."


def _material(request: RunReviewRequest) -> Material:
    """The request's diff, in the shapes the domain already knows.

    `lines` and `new_start` both cross. Neither is derivable from the other: a
    quote is matched against the NEW side to place a finding and against the
    REMOVED side to tell a finding that is probably right with nowhere to attach
    from one that is probably wrong.
    """
    hunks = [
        Hunk(
            file_path=h.file_path,
            new_start=h.new_start,
            lines=tuple(h.lines),
        )
        for h in request.hunks
    ]
    # `supplied_files` fills each file's material identity and whether it has any,
    # from the hunks that arrived WITH it. A caller who hands over a whole diff is
    # the only one who can answer those here — there is no repository to ask — and
    # the derivation lives in one place so the two supplied roads cannot spell it
    # two ways.
    return Material(
        files=supplied_files(
            [
                DiffFile(
                    operation=f.operation,
                    path=f.path,
                    previous_path=f.previous_path,
                )
                for f in request.files
            ],
            hunks,
        ),
        hunks=hunks,
        base_sha=request.base_sha,
    )


#: Domain outcome -> wire outcome, BY NAME off the shared enum.
#:
#: A hand-written table would answer `UNSPECIFIED` — "nothing recorded" — for an
#: outcome somebody forgot to add, and on this field that reads as "no second pass
#: happened" for a run where one did. Derived instead, so a new member cannot be
#: forgotten.
def _second_pass_to_proto(report: SecondPassReport | None) -> ProtoSecondPass | None:
    """The pass on the wire, with its absence intact.

    `None` in, `None` out: a report built before this field existed did not record
    the pass, which is a different fact from "the pass was skipped" — and a
    default instance would say the second thing.

    `dropped_by_model` is forwarded AS IT ARRIVES. Coercing the `None` would
    manufacture the very zero the field exists to avoid.
    """
    if report is None:
        return None
    return ProtoSecondPass(
        outcome=ProtoSecondPassOutcome[report.outcome.name],
        reason=report.reason,
        dropped_mechanically=report.dropped_mechanically,
        dropped_by_model=report.dropped_by_model,
        by_ground={str(ground): count for ground, count in report.by_ground.items()},
        protected_findings=report.protected,
    )


def _supplied_material(request: ReviewSuppliedDiffRequest) -> Material:
    """The supplied request's diff, in the shapes the domain already knows.

    A separate function from `_material` rather than a shared one over a union:
    the two requests are different messages and betterproto gives them no common
    base, so "shared" would mean duck-typing two contracts into one signature and
    losing the type check that says a field exists.
    """
    hunks = [
        Hunk(
            file_path=h.file_path,
            new_start=h.new_start,
            lines=tuple(h.lines),
        )
        for h in request.hunks
    ]
    # `supplied_files` fills each file's material identity and whether it has any,
    # from the hunks that arrived WITH it. A caller who hands over a whole diff is
    # the only one who can answer those here — there is no repository to ask — and
    # the derivation lives in one place so the two supplied roads cannot spell it
    # two ways.
    return Material(
        files=supplied_files(
            [
                DiffFile(
                    operation=f.operation,
                    path=f.path,
                    previous_path=f.previous_path,
                )
                for f in request.files
            ],
            hunks,
        ),
        hunks=hunks,
    )


def _run_to_proto(outcome: RunOutcome) -> RunReviewResponse:
    """What the run produced, with the three facts kept apart.

    Coverage says what was judged, `stored` says whether the next run will find
    it, and `degraded` says the run paid full price for a reason unrelated to
    either. A response folding any pair of them would answer one question with
    another's answer.

    Every key the producer sets is declared here and on the wire — the hop that
    has eaten four fields in this repository already.
    """
    report = outcome.report
    state = ReviewState(
        coverage=report.coverage,
        findings=report.findings,
        grouping=report.grouping,
        placement=report.placement,
    )
    return RunReviewResponse(
        coverage=_coverage_to_proto(state.coverage),
        findings=[_finding_to_proto(f) for f in report.findings],
        grouping=_grouping_to_proto(state),
        placement=_placement_to_proto(state),
        second_pass=_second_pass_to_proto(report.second_pass),
        stored=outcome.stored.stored,
        degraded=outcome.degraded,
        hunks_unreadable=report.hunks_unreadable,
    )


def _refuse_unaddressable(**parts: str) -> None:
    """Refusals that must happen BEFORE anything is read or run.

    Two of them, and they are separate on purpose — a caller that named no branch
    and a caller that named an overlay have made different mistakes, and one
    message for both would send the second one looking in the wrong place.

    Takes the PARTS rather than a request so both RPCs share one implementation.
    Two copies would be two answers to "may this address be served", and the run
    side is the one where a wrong answer writes into somebody else's overlay.
    """
    missing = [name for name, value in parts.items() if not value.strip()]
    if missing:
        raise GRPCError(
            Status.INVALID_ARGUMENT,
            "a review addresses one line of development, so it needs every "
            f"part of that address; missing: {', '.join(missing)}",
        )

    _refuse_composed_scope(parts.get("project_id", ""))


def _refuse_composed_scope(project_id: str) -> None:
    """A project id that is really an overlay scope, refused by SHAPE.

    Split out so every road shares one answer to "may this address be served".
    The supplied-diff road has no line and therefore cannot use the address
    refusal above, but it takes a project id from the same callers — and a second
    copy of this check would be a second answer, drifting silently.

    An explicit shape check rather than default-deny. The overlay id is DERIVED
    from project + repo + branch by the service itself; one arriving from outside
    means the caller composed a scope, and a caller that can compose one can
    address a line it was never granted. Refusing it by shape names the mistake;
    refusing it by an empty result would read as "that line has no review state".
    """
    if is_overlay_project_id(project_id):
        raise GRPCError(
            Status.INVALID_ARGUMENT,
            "project_id must name a project, not an overlay — the overlay scope "
            "is derived here from the repository and branch, and is never "
            "accepted from a caller",
        )


def _to_proto(
    answer: StateAnswer, activity: ReviewActivity | None = None,
) -> GetReviewStateResponse:
    """The answer, on the wire, with its absences intact.

    ``activity`` — what is going on with the line right now (ADR-184) — rides beside every
    one of the three answers: a line nobody reviewed yet is exactly the one a request waits
    for. Built HERE, the one place the response is assembled, so the gateway's field-loss
    gate, which executes this function, sees every key the page reads.
    """
    if answer.state is None:
        # Both remaining answers land here, and the ONLY thing between them is
        # the reason: empty means "nobody has reviewed this line", non-empty
        # means "we could not find out". `coverage` stays absent for both.
        return GetReviewStateResponse(
            coverage=None,
            findings=[],
            unavailable_reason=answer.unavailable_reason,
            activity=activity,
        )

    state = answer.state
    return GetReviewStateResponse(
        coverage=_coverage_to_proto(state.coverage),
        findings=[_finding_to_proto(f) for f in state.findings],
        grouping=_grouping_to_proto(state),
        placement=_placement_to_proto(state),
        unavailable_reason="",
        unmatched_dismissals=[_mark_to_proto(m) for m in state.unmatched_dismissals],
        activity=activity,
    )


def _queue_to_proto(queue: ReviewedLines) -> ListReviewedLinesResponse:
    """The queue on the wire, with both of its absences kept apart.

    `lines_total` is ABSENT when it could not be counted, never 0: the listing
    and the count are two reads, and a zero denominator beside a non-empty
    listing would claim the project has no branches.
    """
    return ListReviewedLinesResponse(
        lines=[
            ProtoReviewedLine(
                repo_id=line.repo_id,
                branch=line.branch,
                coverage=_coverage_to_proto(line.coverage),
                finding_count=line.finding_count,
                by_severity=dict(line.by_severity),
                updated_at=line.updated_at,
                dismissed_count=line.dismissed_count,
            )
            for line in queue.lines
        ],
        lines_total=queue.lines_total,
        unavailable_reason=queue.unavailable_reason,
    )


def _coverage_to_proto(coverage: Coverage) -> ProtoCoverage:
    return ProtoCoverage(
        selected=coverage.selected,
        reused=coverage.reused,
        checked=coverage.checked,
        failed=coverage.failed,
        waived=coverage.waived,
        verdict=coverage.verdict,
        reasons=dict(coverage.reasons),
        # `rate` is None over an empty selection and must arrive ABSENT, not 0.0:
        # a share over an empty denominator is not a small number.
        rate=coverage.rate,
        # Why `rate` is absent, when the answer is not "the selection was empty".
        # The two are the same on the wire without this and mean opposite things,
        # so a reader that has only `rate` cannot tell "nothing to review" from
        # "we cannot know what there was to review".
        unmeasurable_reason=coverage.unmeasurable_reason,
        # Which commit was judged and by which model — empty when not recorded,
        # and a reader must then say it cannot tell (ADR-160).
        reviewed_sha=coverage.reviewed_sha,
        reviewed_from_sha=coverage.reviewed_from_sha,
        merged_in_sha=coverage.merged_in_sha,
        reviewer_model=coverage.reviewer_model,
        # Who answered, beside who it is signed by (ADR-166). Empty stays empty:
        # "nobody named a model" is not "the chosen model answered".
        answered_by=dict(coverage.answered_by),
        # Why the units not reused were judged instead (ADR-170) — the one home of that
        # fact on the wire; the run's own answer carries it here too, not beside it.
        rechecked_because=dict(coverage.rechecked_because),
        # Same discipline one field over, and the stakes are higher: a zeroed
        # RuleReach on a run that never measured one would tell the reader the
        # project has no review rules. Absent stays absent.
        rule_reach=(
            None if coverage.rule_reach is None else ProtoRuleReach(
                with_rules=coverage.rule_reach.with_rules,
                without_rules=coverage.rule_reach.without_rules,
                unknown=coverage.rule_reach.unknown,
                entity_rules_could_not_bind=(
                    coverage.rule_reach.entity_rules_could_not_bind
                ),
            )
        ),
    )


def _grouping_to_proto(state: ReviewState) -> GroupingCounts:
    """Absent grouping renders as zeros with `lone_share` ABSENT.

    Zeros are the honest counts for "no grouping was computed", and the share is
    the field that must not be manufactured: `0.0` there reads as "nothing was
    reviewed alone", which is a measurement, not a gap.
    """
    grouping = state.grouping
    if grouping is None:
        return GroupingCounts(grouped_units=0, lone_units=0, lone_share=None)
    return GroupingCounts(
        grouped_units=grouping.grouped_units,
        lone_units=grouping.lone_units,
        lone_share=grouping.lone_share,
    )


def _placement_to_proto(state: ReviewState) -> PlacementCounts:
    placement = state.placement
    if placement is None:
        return PlacementCounts(placed=0, unplaced=0, by_cause=[], placed_share=None)
    return PlacementCounts(
        placed=placement.placed,
        unplaced=placement.unplaced,
        # Per CAUSE, never one bucket: "not in the diff" reads as probably wrong
        # and "only on the removed side" reads as probably right with nowhere to
        # attach. One number for both tells half the readers the opposite.
        by_cause=[
            UnplaceableCount(cause=_UNPLACEABLE[cause], count=count)
            for cause, count in placement.by_cause.items()
        ],
        placed_share=placement.placed_share,
    )


#: Domain cause -> wire cause. A mapping rather than a name-based lookup: the
#: domain spells each cause as the SENTENCE a reader sees, and deriving the enum
#: from that text would break the moment someone improves the wording.
_UNPLACEABLE = {
    Unplaceable.NOT_IN_DIFF: ProtoUnplaceable.NOT_IN_DIFF,
    Unplaceable.AMBIGUOUS: ProtoUnplaceable.AMBIGUOUS,
    Unplaceable.ONLY_REMOVED: ProtoUnplaceable.ONLY_REMOVED,
    Unplaceable.FILE_NOT_SUPPLIED: ProtoUnplaceable.FILE_NOT_SUPPLIED,
}

_COMMENT_FORM = {
    CommentForm.INLINE: ProtoCommentForm.INLINE,
    CommentForm.GENERAL: ProtoCommentForm.GENERAL,
}


async def _through_the_forge(call: Awaitable[_T], mr: MergeRequest) -> _T:
    """Await a forge-backed call, keeping WHO refused visible to the caller.

    The forge's own refusal (a missing credential, a merge request that is not
    there) crosses with its status and sentence untouched — it knows who repairs it.
    A transport failure is logged with its cause and answered UNAVAILABLE: the call
    did not run, and asking again later is the remedy. `ValueError` and
    `AlreadyPublished` pass through for the caller to name.
    """
    try:
        return await call
    except (GRPCError, ValueError, AlreadyPublished, CannotPlaceLines):
        raise
    except Exception as exc:
        logger.warning(
            "the forge could not be reached for %s MR %s", mr.provider,
            mr.provider_mr_id, exc_info=True,
        )
        raise GRPCError(
            Status.UNAVAILABLE,
            f"the forge could not be reached to read merge request "
            f"{mr.provider_mr_id}, so nothing was published: {exc}",
        ) from exc


def _finding_to_proto(finding: ReviewFinding) -> ProtoFinding:
    """One judgement, its places, and why it has none when it has none.

    No "was it placed once" flag crosses any more (field 4, reserved): a finding cannot
    lose its places — the place is a property of the stored finding, and one whose file
    left the line's change is retired with its verdict (ADR-171). What a reader needs is
    the CAUSE, and its sentence in `not_on_a_line_because`.
    """
    return ProtoFinding(
        rule=finding.rule,
        judgement=finding.judgement,
        violates_fqn=finding.violates_fqn,
        violates_name=finding.violates_name,
        places=[
            ProtoPlace(file_path=place.file_path, line=place.line)
            for place in finding.places
        ],
        # WHY it has no place, when it has none. `UNSPECIFIED` is the honest
        # answer for a placed finding — the question does not apply — and for one
        # stored before the cause was kept; the four real causes say opposite things
        # to anyone filtering on them: nowhere in the change (probably wrong) against
        # on the removed side (probably right) against never shown to the reviewer
        # (not checked at all).
        unplaceable=(
            ProtoUnplaceable.UNSPECIFIED if finding.unplaceable is None
            else _UNPLACEABLE[finding.unplaceable]
        ),
        comment_form=_COMMENT_FORM[comment_form(finding)],
        severity=_severity_to_proto(finding.severity),
        category=finding.category,
        suggestion=finding.suggestion,
        reasoning=finding.reasoning,
        # Both halves, never one: an empty `fingerprint` alone cannot say whether
        # the finding was unidentifiable or the run never asked. The proto has
        # declared this pair since the message was written and nothing assigned
        # either until 2026-09-10, so a reader deciding "already judged" had a
        # field that was always empty and read as "never judged".
        fingerprint=finding.fingerprint,
        fingerprint_unusable_reason=finding.fingerprint_unusable_reason,
        second_pass=_finding_pass_to_proto(finding.second_pass),
        title=finding.title,
        # ABSENT when there is none — an unplaced finding, or one stored before
        # excerpts were kept. An empty message would read as "the code is zero
        # lines long".
        excerpt=None if finding.excerpt is None else _excerpt_to_proto(finding.excerpt),
        # ABSENT when nobody marked it: an empty message would read as "marked by
        # nobody, at no time" — a mark (ADR-162).
        dismissal=None if finding.dismissal is None else _mark_to_proto(finding.dismissal),
        # The one placement rule the publisher also applies, so the page offers a line
        # comment exactly where one will be accepted (ADR-162).
        not_on_a_line_because=not_on_a_line_because(finding),
    )


def _publish_outcome_to_proto(outcome: PublishOutcome) -> PublishFindingsResponse:
    """What the publication did, whole — every line comment's outcome and the note's."""
    return PublishFindingsResponse(
        provider_note_id=outcome.provider_note_id,
        author_username=outcome.author_username,
        published_at_seconds=outcome.published_at_seconds,
        recorded=list(outcome.recorded),
        line_comments=[_line_outcome_to_proto(o) for o in outcome.line_comments],
        note_state=_post_state_to_proto(outcome.note_state),
        note_reason=outcome.note_reason,
    )


def _post_state_to_proto(state: PostState | None) -> ProtoPostState:
    """BY NAME off the domain enum; `None` — no outcome to report — is UNSPECIFIED."""
    if state is None:
        return ProtoPostState.UNSPECIFIED
    return ProtoPostState[state.name]


def _line_outcome_to_proto(outcome: LineCommentOutcome) -> ProtoLineCommentOutcome:
    return ProtoLineCommentOutcome(
        fingerprint=outcome.fingerprint,
        state=_post_state_to_proto(outcome.state),
        provider_note_id=outcome.provider_note_id,
        published_at_seconds=outcome.published_at_seconds,
        reason=outcome.reason,
    )


def _mark_to_proto(mark: Dismissal) -> ProtoFindingDismissal:
    """A "not an issue" mark on the wire (ADR-162); its absences stay absences —
    an ungraded snapshot is UNSPECIFIED and a missing line is unset, never 0."""
    return ProtoFindingDismissal(
        fingerprint=mark.fingerprint,
        dismissed_by=mark.dismissed_by,
        dismissed_by_name=mark.dismissed_by_name,
        dismissed_at=mark.dismissed_at,
        title=mark.title,
        category=mark.category,
        severity=_severity_to_proto(mark.severity),
        file_path=mark.file_path,
        line=mark.line,
    )


def _excerpt_to_proto(excerpt: Excerpt) -> ProtoCodeExcerpt:
    return ProtoCodeExcerpt(
        start_line=excerpt.start_line,
        lines=[
            ProtoCodeExcerptLine(text=line.text, added=line.added)
            for line in excerpt.lines
        ],
        focus_first=excerpt.focus_first,
        focus_last=excerpt.focus_last,
        omitted=excerpt.omitted,
    )


def _finding_pass_to_proto(stamp: str) -> ProtoSecondPassOutcome:
    """The pass a finding was judged by, BY NAME off `PassOutcome`, or UNSPECIFIED.

    Empty — a finding stored before the stamp existed — is UNSPECIFIED and never
    SKIPPED: nobody recorded whether a pass ran, and "skipped" is a claim that one
    was not asked. A value `PassOutcome` does not know is answered the same way,
    for the reason `_severity` gives: guessing puts a finding in a bucket nobody
    assigned, and this one decides whether a person is asked before publishing.
    """
    try:
        return ProtoSecondPassOutcome[PassOutcome(stamp).name]
    except ValueError:
        return ProtoSecondPassOutcome.UNSPECIFIED


def _severity_to_proto(severity: Severity | None) -> ProtoSeverity:
    """The grade on the wire, or the declared absence of one.

    Mapped BY NAME off the shared scale rather than through a table beside it: a
    table is the hand-maintained registry this project forbids, and a member
    missing from it would answer `UNSPECIFIED` — "nobody graded this" — for a
    finding the model did grade, which is the one error this field exists to
    make impossible.

    `None` is a third state, not a default. A finding read back from a row with
    no severity was never graded, and folding that into `INFO` — the lowest real
    grade — would bury it among the trivial ones on a surface that sorts by rank.
    """
    if severity is None:
        return ProtoSeverity.UNSPECIFIED
    return ProtoSeverity[severity.name]
