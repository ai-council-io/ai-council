"""What System Health shows about project data left behind, and about deleted projects (ADR-180)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from api_gateway.schemas.review_queue_diagnostics import ReviewQueueControlsView, ReviewQueueDiagnosticsView


class OrphanScopeView(BaseModel):
    """Graph data under a project id that no longer exists, as the sweep judged it."""

    project_id: str
    nodes: int
    overlay_nodes: int
    analysis_nodes: int
    authored_nodes: int = Field(
        description="Knowledge, conventions, a review's overlay nodes — someone's work.",
    )
    # ISO-8601 to the second; ``None`` when no node carries a write time — unknown, not "long ago".
    last_write: str | None = None
    nodes_by_kind: dict[str, int] = {}
    verdict: Literal["purgeable", "too_recent", "has_authored", "unconfirmed"]
    reason: str


class OrphanDataReport(BaseModel):
    """The orphan sweep's last look. The sweep deletes nothing; a purge is a person's click."""

    swept: bool = Field(
        description="False: the sweep has never looked — not the same as a look that found nothing.",
    )
    swept_at: str | None = None
    interval_seconds: int = 0
    # Why the last look stopped early; ``None`` when it finished.
    failure: str | None = None
    scopes_seen: int = 0
    live_projects: int = 0
    orphans: list[OrphanScopeView] = []


class OrphanPurgeAccepted(BaseModel):
    workflow_id: str
    # False when a purge of this scope was already running and this request joined it.
    started: bool


class ProjectArchiveView(BaseModel):
    """The knowledge and conventions of a deleted project, kept as its export bundle."""

    id: str
    project_id: str
    project_name: str
    company_id: str | None = None
    archived_by: str | None = None
    reason: Literal["delete", "orphan"]
    archived_at: str | None = None
    knowledge_entries: int
    conventions: int
    bundle_bytes: int


class ProjectArchiveList(BaseModel):
    archives: list[ProjectArchiveView] = []


class VectorCollectionTally(BaseModel):
    """What one pass of the vector index reconcile did in one collection (ADR-191)."""

    name: str
    scanned: int
    removed_absent: int = Field(description="Removed: the point's FQN names no node.")
    removed_retired: int = Field(
        description="Removed: only a knowledge entry the graph soft-deleted carries the FQN.",
    )
    kept: int = Field(description="Left: the source is live, or the pass could not tell.")
    without_fqn: int = Field(description="Left: the point carries no FQN to judge it by.")
    unreadable_pages: int = Field(
        description="Pages that could not be read or judged; nothing on them was removed.",
    )
    not_removed: int = Field(
        description="Judged removable twice, but the delete failed; the next pass tries again.",
    )
    removed_examples: list[str] = []


class VectorReconcilePassView(BaseModel):
    started_at: str | None = None
    finished_at: str | None = None
    interval_seconds: int = 0
    # Why the pass did not look at everything; ``None`` when it did.
    failure: str | None = None
    collections: list[VectorCollectionTally] = []


class MoveFailureView(BaseModel):
    point_id: str
    reason: str


class GenerationMoveView(BaseModel):
    """A generation being built beside the serving one (ADR-199)."""

    physical: str
    model: str
    stage: str = Field(description="copying | verifying_old | verifying_new | blocked.")
    copied: int
    failed: int = Field(description="Points that could not be carried; a blocked move names them.")
    failures: list[MoveFailureView] = []
    last_error: str | None = Field(default=None, description="The last step that raised, retried since.")
    started_at: str | None = None
    updated_at: str | None = None


class CollectionGenerationView(BaseModel):
    """What serves one logical collection, and the move to the registry's model if one is on."""

    collection: str
    physical: str
    model: str = Field(description="The model that built the serving generation — the scale of its cosines.")
    registered_model: str = Field(description="The model the code registry names; differs only during a move.")
    points: int | None = Field(description="Points in the serving generation; null when it could not be counted.")
    previous_physical: str | None = Field(default=None, description="The rollback point the last switch left.")
    previous_model: str | None = None
    building: GenerationMoveView | None = None


class VectorIndexReport(BaseModel):
    """The latest pass of the vector index reconcile, the latest that removed something, and what
    serves each collection (ADR-199)."""

    reconciled: bool = Field(
        description="False: no pass has run yet — not the same as a pass that removed nothing.",
    )
    latest: VectorReconcilePassView | None = None
    # ``None`` when no pass ever removed a point.
    last_removal: VectorReconcilePassView | None = None
    # ``None`` with ``generations_error`` when vector-service could not be asked — never an empty list.
    generations: list[CollectionGenerationView] | None = None
    generations_error: str | None = None


class KnowledgeReviewCalibrationView(BaseModel):
    """The reviewer measured on the base's own answers (R-KR-20) — field for field."""

    state: str = Field(description="running | done | no_set.")
    reason: str = Field(
        description="Why nothing can be measured here (no_set), or why a drawn set's probes wait (running).",
    )
    probes: int
    answered: int
    unanswered: int = Field(description="Probes the reviewer did not answer — they count for nothing.")
    replaced: int = Field(description="Probes whose entry the base itself declares replaced.")
    named: int = Field(description="Of those, how many the reviewer named exactly as declared.")
    named_other: int = Field(description="Of those, how many it named replaced by another entry.")
    unreplaced: int = Field(description="Probes no declaration replaces: judged or fresh entries.")
    claimed: int = Field(description="Of those, how many the reviewer called replaced all the same.")
    change_share: float = Field(description="The share of entries the base declares replaced, at the draw.")
    tpr_lower: float | None = Field(
        default=None, description="One-sided lower bound of naming a replacement; null when none was asked.",
    )
    fpr_upper: float | None = Field(
        default=None, description="One-sided upper bound of a false «replaced»; null when none was asked.",
    )
    precision_lower: float | None = Field(
        default=None, description="Lower bound of «replaced» being right at the change share; null until both.",
    )
    prompt_identity: str = Field(description="The prompt the answers were given with; «mixed» when several.")
    model: str = Field(description="The model the API named for the first passes; «mixed» when several.")
    finished_at: str = Field(description="When the last probe was answered; empty while it runs.")
    live_prompt_identity: str = Field(description="The prompt the live reviewer answers with now.")
    live_model: str = Field(description="The model of the live reviewer's latest first pass.")
    code_outdated: int = Field(
        default=0, description="Code task (KC-2.6): entries the base declares replaced, answered.",
    )
    code_marked: int = Field(default=0, description="Of those, how many the answer marked outdated.")
    code_holds: int = Field(
        default=0, description="Code task: entries whose code has not moved since written, answered.",
    )
    code_wrong: int = Field(default=0, description="Of those, how many the answer marked all the same.")
    wrong_marks_per_100: float | None = Field(
        default=None,
        description="Wrong marks per hundred answers that should carry none; null below 30 answers.",
    )
    wrong_marks_upper: float | None = Field(
        default=None, description="One-sided upper bound of the same, per hundred; null when not measured.",
    )
    code_hit_lower: float | None = Field(
        default=None, description="One-sided lower bound of marking a replaced entry; null when none asked.",
    )
    code_holds_drawn: str = Field(
        default="",
        description=(
            "How the known answer «holds» was drawn: «derived_from_code» — calibration fixtures built from "
            "the code graph and checked in the checkout (KC-2.36), the way R-KR-51 judges by; "
            "«written_with_code» — entries written with their code (KC-2.29); empty — by code position alone."
        ),
    )
    second_opinion_needed: bool | None = Field(
        default=None,
        description=(
            "R-KR-51: more than five wrong marks per hundred fixtures that hold — null while not measured, "
            "while the control does not hold, and for a set drawn a refuted way (code_task_not_judged says why)."
        ),
    )
    code_task_not_judged: str = Field(
        default="",
        description=(
            "Why R-KR-51 is not judged on this set — the control that did not hold, or the measurement that "
            "refuted how its «holds» was drawn; empty when it is judged or nothing was measured."
        ),
    )
    fixture_holds: int = Field(
        default=0, description="KC-2.36: fixtures stating a declaration as it is, answered (R-KR-51).",
    )
    fixture_wrong: int = Field(default=0, description="Of those, how many the answer marked — wrongly.")
    fixture_grown: int = Field(
        default=0,
        description="Fixtures naming two of a class's methods, the class declaring more, answered (R-KR-10).",
    )
    fixture_grown_marked: int = Field(default=0, description="Of those, how many the answer marked — wrongly.")
    fixture_outdated: int = Field(
        default=0, description="Fixtures stating a declaration with a parameter renamed, answered (the control).",
    )
    fixture_outdated_marked: int = Field(default=0, description="Of those, how many the answer marked — rightly.")
    fixture_unmet: int = Field(
        default=0, description="Fixtures closed because their facts did not hold at the checkout — no known answer.",
    )
    fixture_wrong_per_100: float | None = Field(
        default=None, description="Marks per hundred fixtures that hold; null below thirty answers.",
    )
    fixture_grown_per_100: float | None = Field(
        default=None, description="Marks per hundred «grown» fixtures; null below thirty answers.",
    )
    fixture_wrong_upper: float | None = Field(
        default=None,
        description=(
            "How many marks per hundred fixtures that hold the share can still hide at 95%; null with no share."
        ),
    )
    fixture_grown_upper: float | None = Field(
        default=None, description="The same bound for the «grown» fixtures; null with no share.",
    )
    fixture_control: bool | None = Field(
        default=None,
        description=(
            "The control held: fifteen renamed declarations answered at least, four in five marked; null — fewer "
            "answered."
        ),
    )
    more_code_is_not_outdated: bool | None = Field(
        default=None,
        description=(
            "R-KR-10: at most five marks per hundred «grown» fixtures; null while not measured or while the "
            "control does not hold."
        ),
    )
    drawn_fixtures: int = Field(default=0, description="Fixtures the set drew.")
    carried: int = Field(
        default=0, description="Answers carried from the set before it — the same reviewer, the entries unchanged.",
    )
    carried_from: str = Field(default="", description="That set's address; empty — nothing carried.")
    code_holds_with_diff: int = Field(
        default=0,
        description=(
            "R-KR-08 (KC-2.30): entries known to hold asked again with the diff of a change made before "
            "they were written, answered with the diff shown."
        ),
    )
    code_wrong_with_diff: int = Field(default=0, description="Of those, how many the answer marked — wrongly.")
    diff_pairs: int = Field(default=0, description="Entries answered both with the diff and without it.")
    diff_pairs_split: int = Field(default=0, description="Of those, marked with the diff and not without.")
    diff_pairs_hidden: int | None = Field(
        default=None,
        description="Of those, marked without the diff and not with it; null — the set was scored one way only.",
    )
    diff_unshown: int = Field(
        default=0, description="Answers to a probe asked with a diff that the run could stage none for — not counted.",
    )
    diff_split_per_100: float | None = Field(
        default=None,
        description=(
            "Pairs answered differently with the diff and without it, per hundred; null below thirty pairs or "
            "for a set scored one way only."
        ),
    )
    judges_the_diff: bool | None = Field(
        default=None,
        description=(
            "R-KR-08: more than five split pairs per hundred — the answer turns on the diff, not on the entry; "
            "null while not measured."
        ),
    )
    shape: str = Field(default="", description="The form of the instrument the set was drawn with; empty — older.")
    holds_pool: int | None = Field(
        default=None,
        description="Entries known to hold the sweep last found for the next set; null — not looked for.",
    )
    holds_pool_at: str = Field(default="", description="When the sweep last looked.")
    fqn: str = Field(default="", description="The measurement's own address.")
    drawn_code_holds: int = Field(default=0, description="How many entries known to hold the set drew.")
    requested_by: str = Field(
        default="", description="Who asked for the set to be answered now, outside the daily budget; empty — nobody.",
    )
    requested_at: str = Field(default="", description="When they asked (ISO-8601 UTC).")


class KnowledgeReviewProjectHealthView(BaseModel):
    """One project's knowledge review, as graph-service decided it (KC-2.9) — field for field."""

    project_id: str
    diagnostics: ReviewQueueDiagnosticsView | None = None
    queue_controls: ReviewQueueControlsView | None = None
    state: str = Field(
        description=(
            "idle | working | waiting_for_worker | paused — waiting_for_worker means not working: "
            "a run could not reach a reviewer and no run of the project has reached one since "
            "(KR-21); paused means the project switched its knowledge review off (KC-2.18)."
        ),
    )
    state_reason: str = Field(description="Why, in the run's own words; empty while it works.")
    waiting: int
    leased: int
    waiting_for_worker: int = Field(
        description=(
            "Waiting requests whose last run could not reach a reviewer, with no run of the project "
            "reaching one since; an older such mark waits for the budget like the rest (KR-21)."
        ),
    )
    waiting_to_retry: int
    oldest_event_at: str
    oldest_cause: str = Field(description="The last word a run wrote on the oldest; empty — none yet.")
    latest_cause: str
    latest_cause_at: str
    timed_from_raise: int = Field(
        description="Waiting requests raised before event times were written: timed from the sweep, "
                    "up to an hour late.",
    )
    verdicts: int = Field(description="Verdicts given inside the window.")
    closed: int
    failed: int
    compared: int = Field(description="Second opinions set beside the first inside the window.")
    agreed: int = Field(description="How many of them named the same marks as the first.")
    agreement: float | None = Field(
        default=None, description="Null when nothing was compared — never a share of zero.",
    )
    agreement_lower_bound: float | None = Field(
        default=None,
        description="The share's one-sided 95 % lower bound; null with nothing compared. Nothing is "
                    "gated by it (KC-2.19).",
    )
    calibration: KnowledgeReviewCalibrationView | None = Field(
        default=None, description="Null when the reviewer has never been measured on this project.",
    )
    applied: int = Field(description="Verdicts applied to positions inside the window (KC-2.7).")
    held: int = Field(
        description="Verdicts held now — their second opinion did not confirm them, and nobody applies "
                    "them (KR-32; named `proposals` until then). A newer verdict on the same task and line "
                    "supersedes one.",
    )
    awaiting_application: int = Field(description="Answers the applier has not judged yet.")
    mismatched: int = Field(
        description="Applications whose position read back different from what was written — the "
                    "alarm (R-KR-24).",
    )
    raised_by_reason: dict[str, int] = Field(
        default_factory=dict,
        description="Requests raised inside the window, per reason (KC-2.20) — code_changed, "
                    "borrowed_code_differs, code_caught_up, similar_entry, work_not_landed — whatever became of them.",
    )
    carried: int = Field(
        default=0,
        description="Verdicts the sweep carried to a new commit without a model inside the window — nothing they "
                    "read moved and their quotes are still in the code (KR-12).",
    )
    carry_holdouts_answered: int = Field(
        default=0,
        description="The project's last answered holdouts (at most 100): carryable shifts sent to the model.",
    )
    carry_holdouts_agreed: int = Field(
        default=0, description="Of those, the ones the model answered as the carry would have.",
    )
    carry_paused: bool = Field(
        default=False,
        description="The holdouts' agreement is under 90 % on a measurable window: carrying is paused and every "
                    "shift goes to the model, until the window recovers.",
    )
    carry_agreement: float | None = Field(
        default=None,
        description="The holdouts' agreement; null while fewer than 40 holdouts were answered — never a share of "
                    "too few.",
    )
    checks_pending: int | None = Field(
        default=None,
        description="Positions whose check names code never compared: the verdict was recorded after the line "
                    "left the commit checked, and those symbols' files changed in between (KR-14) — as of the "
                    "project's last sweep, which counted them (KR-37); null while no sweep has, never 0.",
    )
    checks_pending_at: str = Field(
        default="", description="When that sweep counted them (ISO-8601); empty while checks_pending is null.",
    )
    oversized_entries: int | None = Field(
        default=None,
        description="Entries review would cover that are longer than one review reads (entry_max_chars), for which "
                    "the sweep raises no review (KR-49) — as of the project's last sweep, which counted them; null "
                    "while no sweep has, never 0.",
    )
    oversized_at: str = Field(
        default="", description="When that sweep counted them (ISO-8601); empty while oversized_entries is null.",
    )
    checks_measured: int = Field(
        default=0,
        description="Checks the sweep completed from git inside the window — a symbol whose file did not change "
                    "between the two commits has the same fingerprint at both; no model was asked.",
    )
    checks_unreadable: int = Field(
        default=0, description="Checks the project's last pass could not ask git about (its clone could not say).",
    )
    checks_unreadable_why: str = Field(
        default="", description="Why, for the first of them — empty when the last pass read everything.",
    )
    raises_closed: int = Field(
        default=0,
        description=(
            "Code tasks closed inside the window because git showed no change to the files of the code they "
            "moved — the sweep read the graph while it was being written (KR-17)."
        ),
    )
    raises_confirmed: int = Field(
        default=0, description="Code tasks the project's last pass kept because git saw a file of their code change.",
    )
    raises_unconfirmed: int = Field(
        default=0,
        description="Code tasks the last pass found git did not confirm — closed, or kept for a person who asked.",
    )
    raises_unreadable: int = Field(
        default=0, description="Code tasks the last pass could not judge — the clone, or a symbol with no file.",
    )
    raises_unreadable_why: str = Field(
        default="", description="Why, for the first of them — empty when the last pass judged everything.",
    )
    probes_today: int = Field(
        default=0,
        description="Of what the reviewer was handed today, the calibration probes (KR-18) — the "
                    "measurement's share of the day's budget, counted inside it.",
    )
    lines_worked_on: int = Field(
        default=0,
        description="Lines the project's last pass served: somebody works on them — a move off the tip "
                    "the line was first recorded at with a commit inside the activity window, an ask "
                    "about the line, or a reader on it inside that window; the base line always "
                    "(KR-16, KR-19, KR-20).",
    )
    lines_inactive: int = Field(
        default=0,
        description="Lines the last pass did not serve: nobody works on them — no commit inside the "
                    "activity window, or none since the tip the line was first recorded at, and nobody "
                    "asked about it or read on it inside that window — so nothing was raised there.",
    )
    closed_line_inactive: int = Field(
        default=0, description="Tasks standing on such lines closed inside the window, with their cause.",
    )
    waiting_code: int = Field(
        default=0,
        description="Of the waiting requests, the code tasks — does the entry still hold against its code (KR-23).",
    )
    waiting_pairs: int = Field(
        default=0, description="Of the waiting requests, the pairs — do two entries say the same (KR-23).",
    )
    probes_waiting: int = Field(default=0, description="Calibration probes waiting beside the requests (KR-23).")
    taken_today_code: int = Field(
        default=0,
        description="Of today's budget, the code tasks handed to the reviewer; a review a person asked for is "
                    "outside the budget and not counted (KR-23).",
    )
    taken_today_pairs: int = Field(
        default=0, description="Of today's budget, the pairs handed to the reviewer (KR-23).",
    )


class KnowledgeReviewHealthReport(BaseModel):
    """Every project's knowledge review. No deadline and no wait alarm since KC-2.21."""

    projects: list[KnowledgeReviewProjectHealthView]
    window_seconds: int = Field(description="How far back what ended is counted.")
    as_of: str
    precision_confidence: float = Field(description="The one-sided confidence every bound is taken at.")
    code_holds_to_draw: int = Field(
        default=0,
        description="Entries known to hold the base must have before a set is drawn again for the code task.",
    )
    entry_max_chars: int = Field(
        default=0, description="The longest entry one review reads whole, in characters (KR-49).",
    )
