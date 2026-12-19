"""Indexes and shared budget accounting for the knowledge-review queue."""

from __future__ import annotations

from ai_council_shared.agent_job_contract import KNOWLEDGE_REVIEW_TASK_PAIR

DIAGNOSTIC_EVENT_FIELDS = (
    "raised_at", "reopened_at", "answered_at", "obsoleted_at", "closed_at", "cause_at", "taken_at",
)

#: The indexes of the knowledge review's own nodes — requests, probes, calibrations, comparisons and the journal —
#: each for the question named above it. `Neo4jRepository._ensure_indexes` creates them with the rest.
KNOWLEDGE_REVIEW_INDEXES: tuple[str, ...] = (
    "CREATE CONSTRAINT unique_knowledge_review_state IF NOT EXISTS "
    "FOR (n:KnowledgeReviewState) REQUIRE (n.project_id, n.fqn) IS UNIQUE",
    # A knowledge-review request is MERGEd by its key, and raising one obsoletes the pending
    # request of an older state of the same entry and line (ADR-195, KC-2.3): looked up by
    # entry, once per raised row of every hourly sweep.
    "CREATE INDEX idx_claim_review_request_entry IF NOT EXISTS "
    "FOR (n:ClaimReviewRequest) ON (n.project_id, n.entry_fqn)",
    # The review queue (ADR-195, KC-2.4) asks for a project's due requests — pending, or
    # leased with the lease run out — at every lease.
    "CREATE INDEX idx_claim_review_request_status IF NOT EXISTS "
    "FOR (n:ClaimReviewRequest) ON (n.project_id, n.status)",
    "CREATE INDEX idx_claim_review_request_owner_ask IF NOT EXISTS "
    "FOR (n:ClaimReviewRequest) ON (n.project_id, n.requested_at)",
    # …and the dispatch asks which projects hold any, across projects, every few minutes. A
    # composite index leading with the project serves no question without one; answered and
    # closed requests stay as the record, so without this the question reads all of them.
    "CREATE INDEX idx_claim_review_request_queue IF NOT EXISTS "
    "FOR (n:ClaimReviewRequest) ON (n.status)",
    # The review's health read (panel 07, and /metrics once a minute) counts windows of time: what was raised,
    # set aside and answered in the last week, what was taken today, a project's newest answered holdouts, the
    # journal's week. Requests and deltas are never deleted, so a window found by status or project and cut by a
    # filter reads the installation's whole history; each window is sought by its own time (KR-40).
    "CREATE INDEX idx_claim_review_request_raised IF NOT EXISTS FOR (n:ClaimReviewRequest) ON (n.raised_at)",
    # The sweep counts a project's entries longer than one review reads (KR-49) on every pass: by the length the
    # writers store, the long ones alone are read; a filter over the project's entries would read every entry.
    "CREATE INDEX idx_knowledge_entry_content_chars IF NOT EXISTS "
    "FOR (n:KnowledgeEntry) ON (n.project_id, n.content_chars)",
    "CREATE INDEX idx_claim_review_request_obsoleted IF NOT EXISTS "
    "FOR (n:ClaimReviewRequest) ON (n.obsoleted_at)",
    "CREATE INDEX idx_claim_review_request_answered IF NOT EXISTS "
    "FOR (n:ClaimReviewRequest) ON (n.answered_at)",
    "CREATE INDEX idx_claim_review_request_taken IF NOT EXISTS "
    "FOR (n:ClaimReviewRequest) ON (n.project_id, n.taken_at)",
    "CREATE INDEX idx_claim_review_probe_taken IF NOT EXISTS "
    "FOR (n:ClaimReviewProbe) ON (n.project_id, n.taken_at)",
    "CREATE INDEX idx_claim_review_request_holdouts IF NOT EXISTS "
    "FOR (n:ClaimReviewRequest) ON (n.project_id, n.carry, n.answered_at)",
    "CREATE INDEX idx_claim_delta_applied IF NOT EXISTS FOR (n:ClaimDelta) ON (n.applied_at)",
    # What became of a project's answers: the applier's queue and the health read find the open ones — not judged
    # yet ("", which the writer of every answer leaves), held, mismatched — by their state, and the health read the
    # ones applied inside its week by the time of the application. Found by status, both read every answer (KR-45).
    "CREATE INDEX idx_claim_review_request_application IF NOT EXISTS "
    "FOR (n:ClaimReviewRequest) ON (n.project_id, n.application)",
    "CREATE INDEX idx_claim_review_request_applied IF NOT EXISTS "
    "FOR (n:ClaimReviewRequest) ON (n.project_id, n.application, n.application_at)",
    # The panel reads every project's second opinions of the last week (KC-2.6, R-KR-19) in one
    # statement across projects, by when each was recorded — on every System Health refresh.
    "CREATE INDEX idx_claim_review_comparison_at IF NOT EXISTS "
    "FOR (n:ClaimReviewComparison) ON (n.at)",
    # The probes of a calibration (R-KR-20) are leased and recorded by the queue's own statements
    # over their label — the same two questions as the requests above — and a calibration is
    # scored by reading its probes back, which is a lookup by calibration.
    "CREATE INDEX idx_claim_review_probe_status IF NOT EXISTS "
    "FOR (n:ClaimReviewProbe) ON (n.project_id, n.status)",
    "CREATE INDEX idx_claim_review_probe_owner_ask IF NOT EXISTS "
    "FOR (n:ClaimReviewProbe) ON (n.project_id, n.requested_at)",
    "CREATE INDEX idx_claim_review_probe_queue IF NOT EXISTS "
    "FOR (n:ClaimReviewProbe) ON (n.status)",
    "CREATE INDEX idx_claim_review_probe_calibration IF NOT EXISTS "
    "FOR (n:ClaimReviewProbe) ON (n.calibration_fqn)",
    "CREATE INDEX idx_knowledge_review_calibration_project IF NOT EXISTS "
    "FOR (n:KnowledgeReviewCalibration) ON (n.project_id)",
    # The journal of what verdicts did to positions (ADR-195 §6, KC-2.7) is read newest first
    # per project, per line beside a branch's review (R-KR-44) and per entry for a position's
    # history — a page at a time from the UI.
    "CREATE INDEX idx_claim_delta_project_at IF NOT EXISTS "
    "FOR (n:ClaimDelta) ON (n.project_id, n.applied_at)",
    "CREATE INDEX idx_claim_delta_line IF NOT EXISTS "
    "FOR (n:ClaimDelta) ON (n.line_fqn)",
    "CREATE INDEX idx_claim_delta_entry IF NOT EXISTS "
    "FOR (n:ClaimDelta) ON (n.entry_fqn)",
    "CREATE INDEX idx_claim_delta_claim IF NOT EXISTS "
    "FOR (n:ClaimDelta) ON (n.claim_fqn)",    *(
        f"CREATE INDEX idx_claim_review_{kind}_{field} IF NOT EXISTS "
        f"FOR (n:{label}) ON (n.project_id, n.{field})"
        for kind, label in (("request", "ClaimReviewRequest"), ("probe", "ClaimReviewProbe"))
        for field in DIAGNOSTIC_EVENT_FIELDS
        if field != "taken_at"
    ),
)


#: How many of the requests in scope (`r`) are pairs — one spelling for what waits and for what went
#: today, so the settings line and panel 07 cannot come to count different things (KR-27). A request
#: raised before tasks were named has no `task` and is not counted here: it is a code task.
PAIRS_COUNTED = f"count(CASE WHEN r.task = '{KNOWLEDGE_REVIEW_TASK_PAIR}' THEN 1 END)"

#: What the project handed the reviewer since the start of the day — its live requests and its
#: calibration probes alike: the budget is the reviewer's work, whatever the work is for (KC-2.18).
#: `taken_at` is stamped by the take and removed when the job never reached a worker (`WAIT_CYPHER`).
#: A review a person asked for is outside the budget, and so outside this count — and so is a probe of
#: a measurement a person asked for, once it is taken after the ask: one taken before was the day's.
#: Split by kind too (KR-23): the code tasks, the pairs and the probes of what was spent — a request
#: raised before tasks were named is a code task.
#: Each lookup seeks the project's day by `(project_id, taken_at)`: requests and probes are never deleted, and one
#: found by project and status read every request and probe the project ever had (KR-38, KR-40). The probe's ask is a
#: CASE: a disjunction beside the seek ties with a union of two seeks on an empty index sample (KR-62).
REQUEST_WITHIN_BUDGET = "r.requested_at IS NULL"
PROBE_WITHIN_BUDGET = "(CASE WHEN p.requested_at IS NULL THEN true ELSE p.requested_at >= p.taken_at END)"
SPENT_CYPHER = f"""
// claim-review-queue:spent
UNWIND $pids AS pid
CALL (pid) {{
  MATCH (r:ClaimReviewRequest)
  USING INDEX SEEK r:ClaimReviewRequest(project_id, taken_at)
  WHERE r.project_id = pid AND r.taken_at >= $day AND {REQUEST_WITHIN_BUDGET}
  RETURN count(r) AS requests, {PAIRS_COUNTED} AS pairs
}}
CALL (pid) {{
  MATCH (p:ClaimReviewProbe)
  USING INDEX SEEK p:ClaimReviewProbe(project_id, taken_at)
  WHERE p.project_id = pid AND p.taken_at >= $day
    AND {PROBE_WITHIN_BUDGET}
  RETURN count(p) AS probes
}}
RETURN pid AS project_id, requests + probes AS spent, probes AS probes_today,
       requests - pairs AS code_today, pairs AS pairs_today
"""
