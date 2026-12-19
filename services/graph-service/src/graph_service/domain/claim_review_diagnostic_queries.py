"""Aggregate query plans for the review queue, keyed by project and UTC event ranges."""

from __future__ import annotations

from graph_service.claim_review_storage import (
    DIAGNOSTIC_EVENT_FIELDS,
    PROBE_WITHIN_BUDGET,
    REQUEST_WITHIN_BUDGET,
)
from graph_service.domain.claim_review_queue import (
    DUE_ELIGIBILITY,
    DUE_READY,
    DUE_SUBJECTS,
    DUE_TIME,
    PROBE_DUE_SUBJECTS,
    PROBE_LABEL,
)
from graph_service.domain.claim_reviews import REQUEST_LABEL

_KIND = """
CASE WHEN r.task = $pair AND $conflict IN coalesce(r.reasons, []) THEN 'revision_conflict'
     WHEN r.task = $pair THEN 'pair'
     WHEN r.task <> $code OR r.task IS NULL THEN 'unattributed'
     WHEN toLower(toString(r.asked_whole)) = 'true' THEN 'first_full'
     WHEN toLower(toString(r.asked_whole)) = 'false' THEN 'code_change'
     WHEN any(reason IN coalesce(r.reasons, []) WHERE reason IN $backlog) THEN 'first_full'
     WHEN r.taken_at IS NULL AND size(coalesce(r.reasons, [])) > 0 THEN 'code_change'
     ELSE 'unattributed' END
"""


def _stock_match(label: str) -> str:
    return f"""
MATCH (r:{label})
USING INDEX SEEK r:{label}(project_id, status)
WHERE r.project_id = $pid AND r.status IN [$pending, $leased]
"""


_STOCK_COUNTS = """
count(CASE WHEN r.status = $pending THEN 1 END) AS pending,
       count(CASE WHEN r.status = $leased THEN 1 END) AS leased,
       count(CASE WHEN ready THEN 1 END) AS ready,
       count(CASE WHEN ready AND r.requested_at IS NULL THEN 1 END) AS automatic_ready,
       count(CASE WHEN NOT coalesce(held, false) AND r.not_before > $now THEN 1 END) AS deferred,
       count(CASE WHEN due AND NOT ready THEN 1 END) AS due_to_close,
       count(CASE WHEN held THEN 1 END) AS held, count(r.requested_at) AS owner_requested,
       count(CASE WHEN r.waiting_for = $worker THEN 1 END) AS waiting_for_worker,
       count(CASE WHEN r.waiting_for = $retry THEN 1 END) AS waiting_for_retry,
       count(CASE WHEN unknown_age OR coalesce(r.not_before, '') = ''
                  OR (r.status = $leased AND coalesce(r.lease_until, '') = '') THEN 1 END) AS unknown_dates,
       count(CASE WHEN r.delivered > 0 AND NOT unknown_age AND r.raised_at < $older THEN 1 END)
         AS shown_waiting_over_72_h,
       min(CASE WHEN ready AND NOT unknown_age THEN r.raised_at END) AS oldest_ready_at,
       count(CASE WHEN NOT coalesce(held, false) AND r.not_before > $now
                  AND r.waiting_for IS NULL AND r.requested_at IS NULL THEN 1 END) AS quiet,
       min(CASE WHEN ready THEN CASE WHEN r.status = $leased AND r.lease_until > r.not_before
                                    THEN r.lease_until ELSE r.not_before END END) AS earliest_eligible_at
"""


def _stock(label: str, subjects: str, kind: str) -> str:
    retired = "$retired" if label == REQUEST_LABEL else "[]"
    return f"""
{_stock_match(label)}
WITH r, coalesce({DUE_TIME}, false) AS due
CALL (r, due) {{
  WITH r, due WHERE due
  {subjects}
  WITH {DUE_ELIGIBILITY.replace("$retired", retired)}
  RETURN coalesce({DUE_READY}, false) AS ready
  UNION ALL
  WITH due WHERE NOT due
  RETURN false AS ready
}}
WITH r, due, ready, {kind} AS kind,
     r.status = $leased AND r.lease_until >= $now AS held,
     coalesce(r.raised_at, '') = '' AS unknown_age
RETURN kind, {_STOCK_COUNTS}
"""


STOCK_CYPHER = (
    "// claim-review-diagnostics:stock\n"
    + _stock(REQUEST_LABEL, DUE_SUBJECTS, _KIND)
    + "\nUNION ALL\n"
    + _stock(PROBE_LABEL, PROBE_DUE_SUBJECTS, "'probe'")
)

# A checkpoint locks the existing review-state node before asking for the stock. The first
# sweep of the UTC day wins, even if a completed attempt is replayed.
OBSERVE_CYPHER = f"""
// claim-review-diagnostics:observe
MATCH (s:KnowledgeReviewState {{fqn: $state}})
SET s.queue_observation_lock = $day
WITH s, coalesce(s.queue_observed_at, []) AS times, coalesce(s.queue_observed_stock, []) AS counts
WHERE coalesce(last(times), '') < $day
CALL () {{
  {_stock_match(REQUEST_LABEL)}
  RETURN count(r) AS requests
}}
CALL () {{
  {_stock_match(PROBE_LABEL)}
  RETURN count(r) AS probes
}}
WITH s, times, counts, requests + probes AS stock,
     [i IN range(0, size(times) - 1) WHERE times[i] >= $since] AS retained
SET s.queue_observed_at = [i IN retained | times[i]] + [$now],
    s.queue_observed_stock = [i IN retained | counts[i]] + [stock]
RETURN stock
"""

CHECKPOINTS_CYPHER = """
// claim-review-diagnostics:checkpoints
MATCH (s:KnowledgeReviewState {fqn: $state})
RETURN s.queue_observed_at AS observed_at, s.queue_observed_stock AS observed_stock,
       s.paused_at AS paused_at, s.probe_quota_day AS quota_day,
       s.probe_quota_budget AS quota_budget, s.probe_quota_carry AS quota_carry
"""

_EVENT_WHERE = {
    "raised_at": "true",
    "reopened_at": "true",
    "answered_at": "r.status = $answered",
    "obsoleted_at": "r.status = $obsolete",
    "closed_at": "r.status IN $review_closed",
    "cause_at": "(r.status = $failed OR r.reopened_at > r.cause_at)",
    "taken_at": "true",
}
_MISSING_EXIT = """
CASE r.status
WHEN $answered THEN coalesce(r.answered_at, '') = ''
WHEN $obsolete THEN coalesce(r.obsoleted_at, '') = ''
WHEN $failed THEN coalesce(r.cause_at, '') = ''
ELSE r.status IN $review_closed AND coalesce(r.closed_at, '') = ''
END
"""


def _event(label: str, field: str, kind: str) -> str:
    probe = label == PROBE_LABEL
    carried = "AND r.carried_from IS NULL" if probe else ""
    budgeted = PROBE_WITHIN_BUDGET.replace("p.", "r.") if probe else REQUEST_WITHIN_BUDGET
    return f"""
MATCH (r:{label})
USING INDEX SEEK r:{label}(project_id, {field})
WHERE r.project_id = $pid AND r.{field} >= $since AND r.{field} < $now
  AND {_EVENT_WHERE[field]} {carried}
WITH r, {kind} AS kind, r.{field} AS stamp
RETURN '{field}' AS event, kind, substring(stamp, 0, 10) AS day, count(*) AS events,
       count(CASE WHEN stamp >= $baseline THEN 1 END) AS since_baseline,
       max(stamp) AS latest,
       count(CASE WHEN {'false' if field != 'taken_at' else budgeted} THEN 1 END) AS budgeted,
       count(CASE WHEN {'false' if field != 'raised_at' else _MISSING_EXIT} THEN 1 END) AS unknown_exit_dates
"""


# Only the latest observed transition of each type survives on a request. A carried probe is
# a copy of an earlier answer, with neither a new arrival into the queue nor a new answer.
FLOW_CYPHER = "// claim-review-diagnostics:flow\n" + "\nUNION ALL\n".join(
    _event(label, field, kind)
    for label, kind in ((REQUEST_LABEL, _KIND), (PROBE_LABEL, "'probe'"))
    for field in DIAGNOSTIC_EVENT_FIELDS
)


def _batched(query: str, *variables: str) -> str:
    bindings = ", ".join(f"target.{name} AS {name}" for name in variables)
    for name in variables:
        query = query.replace(f"${name}", name)
    return f"""
UNWIND $targets AS target
WITH target.pid AS project_id, {bindings}
CALL ({', '.join(variables)}) {{
  {query}
}}
RETURN *
"""


BATCH_STOCK_CYPHER = _batched(STOCK_CYPHER, "pid")
BATCH_FLOW_CYPHER = _batched(FLOW_CYPHER, "pid", "baseline")
BATCH_CHECKPOINTS_CYPHER = _batched(CHECKPOINTS_CYPHER, "state")

QUEUE_SUBJECTS_CYPHER = _batched(f"""
// claim-review-diagnostics:subjects
CALL (pid) {{
  {_stock_match(REQUEST_LABEL)}
  UNWIND [r.entry_fqn, CASE WHEN r.task = $pair AND NOT $conflict IN coalesce(r.reasons, [])
                           THEN r.other_entry_fqn END] AS entry
  RETURN count(DISTINCT CASE WHEN entry <> '' THEN entry END) AS unique_entries
}}
CALL (pid) {{
  CALL (pid) {{
    {_stock_match(REQUEST_LABEL)}
    RETURN max(CASE WHEN r.waiting_for = $worker THEN r.cause_at END) AS unreached
    UNION ALL
    {_stock_match(PROBE_LABEL)}
    RETURN max(CASE WHEN r.waiting_for = $worker THEN r.cause_at END) AS unreached
  }}
  RETURN max(unreached) AS worker_unreached_at
}}
RETURN unique_entries, worker_unreached_at
""", "pid")
