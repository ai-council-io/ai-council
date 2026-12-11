"""The knowledge-review queue: requests a run takes, holds and answers (ADR-195, KC-2.4).

## What it does not do

- It judges no verdict. An answer is stored on its request exactly as the run hands it over — a
  PROPOSAL. Checking its grounds and the second pass (KC-2.6) and applying it as a delta (KC-2.7)
  come after, elsewhere.
- It dispatches nothing. The orchestrator runs the reviewer; this module says what is due, holds it
  for one run, and takes back what the run says.
- It does not order across lines. A run is one line's checkout, so a lease takes the oldest due
  request and requests of ITS line: a busy line can make an older request of another line wait a run.
- Module affinity reads the directories of the code an entry DOCUMENTS. An entry bound to nothing is
  nobody's neighbour and is taken in age order.
- A gone request — its entry (or a pair's other entry) deleted, archived, provisional or a draft,
  its line merged, deleted or reborn, its entry set aside by review since (R-KR-49) — is closed when
  it reaches the head of the queue, not before; until then it only waits.
- The entry's body is not in the lease: it is up to hundreds of kilobytes (392 KB measured in this
  base), and the run reads it by name. ``content_chars`` says how big it is.

## What it does

1. **Lease** (`lease_claim_reviews`): the first due request — pending, or leased with its lease run
   out, and past ``not_before`` — seeds the run: the oldest change first, then the old base (KC-3.1),
   the entry agents were handed most first (R-KR-07). Requests of the same line fill it, nearest the seed
   by the directories of their code, within a budget of entry text; the seed always goes, however
   big, or a big entry would block the queue for ever. The take is compare-and-set: each request is
   locked, re-read and taken only if still free, so two runs never hold one request. A run that asks
   again — its first answer lost on the way back and the call retried — is handed what it already
   holds, under its first lease, and takes nothing more.
2. **Material**: what the task gives the reviewer besides the bodies (KC-2.19, R-KR-50). A code task:
   the commit the line's position was checked on — the diff runs from it — and the symbols the entry
   speaks of with their place on the line and their fingerprint now and when checked, the changed ones
   first. A pair task: the other entry. Both: the commit to check out (the overlay's commit on a line
   that has one, else the line's tip — the code the graph's fingerprints describe).
3. **Record** (`record_claim_review_outcomes`): what the run said, written only while the run still
   holds the request. An answer and the two closed refusals end the request; a failure returns it
   with a growing wait until `MAX_ATTEMPTS`; an absent worker returns it without spending an attempt,
   because the substrate being down is not this request's fault (R-KR-36). An answer keeps the
   ``content_hash`` of the body the reviewer read, which is what applying it compares against. A
   run that met the host's account at a limit with a named lift holds the WHOLE queue until it
   (`account_hold`); the next answer lifts it early.
4. **Who has work** (`due_claim_review_projects`): the projects holding due requests, oldest first,
   so the dispatch starts runs only where there is something to take. A project whose due requests
   are all gone is named too — its run closes them. The listing reports a hold beside the work and
   applies none: starting runs is the dispatch's decision.
"""

from __future__ import annotations

import json
import math
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any

from ai_council_shared.agent_job_contract import (
    KNOWLEDGE_REVIEW_TASK_CODE,
    KNOWLEDGE_REVIEW_TASK_PAIR,
    KNOWLEDGE_REVIEW_TASKS,
    KNOWLEDGE_REVIEW_TIERS,
    TIER_MEASURED,
)
from ai_council_shared.branch_vocabulary import BRANCH_STATUS_ACTIVE
from ai_council_shared.graph_labels import base_entity_mark
from ai_council_shared.knowledge_review import answering_parts, is_old_base
from ai_council_shared.work_budget import budget_left, day_start

from graph_service.domain import claim_revision_conflicts, visibility
from graph_service.domain.claim_carry import (
    CARRY_CARRIED,
    CARRY_HOLDOUT,
    CarryAgreement,
    agreement_share,
    carry_agreements,
    carry_paused,
    still_holds_of,
)
from graph_service.domain.claim_confirm import CAUSE_NO_FILE_CHANGED
from graph_service.domain.claim_line_text import FIXTURE_LABEL, ReviewLine, line_text_scope, task_entries
from graph_service.domain.claim_reviews import (
    APPLICATION_APPLIED,
    APPLICATION_MISMATCHED,
    BACKLOG_REASONS,
    CAUSE_BORROWED_NOT_A_CHANGE,
    CAUSE_DISMISSED,
    CAUSE_LINE_INACTIVE_OPENS,
    CAUSE_OPEN_FORM_PROBE,
    CAUSE_SAVE_IS_NOT_A_CHECK,
    CAUSE_TICKET_HISTORY,
    HELD_SPELLINGS,
    REASON_OLD_BASE,
    REQUEST_ANSWERED,
    REQUEST_COULD_NOT_REVIEW,
    REQUEST_FAILED,
    REQUEST_LABEL,
    REQUEST_LEASED,
    REQUEST_OBSOLETE,
    REQUEST_PENDING,
    REQUEST_REFUSED,
    RETIRED_REASONS,
    borrowed_not_a_change,
    dismissed_on_line,
    kind_not_code_checked,
    line_checkout,
    open_form_probe,
    retired_only,
    review_state_fqn,
    reviewable,
    ticket_history,
)
from graph_service.domain.claims import (
    checked_whole,
    entity_identity,
    entry_positions,
    symbols_on_line,
)
from graph_service.domain.drafts import delivery_visibility_filter
from graph_service.domain.knowledge.revision_select import REVISED_TEXT, text_address

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Sequence

    from graph_service.domain.claims import StoredClaim
    from graph_service.repository import Neo4jRepository

#: What a run says about one request. The first three end it under the request status of the same
#: name; a failure and an absent worker return it to wait.
OUTCOME_ANSWERED = REQUEST_ANSWERED
OUTCOME_REFUSED = REQUEST_REFUSED
OUTCOME_COULD_NOT_REVIEW = REQUEST_COULD_NOT_REVIEW
OUTCOME_FAILED = "failed"
OUTCOME_UNREACHED = "unreached"
OUTCOMES = frozenset({
    OUTCOME_ANSWERED, OUTCOME_REFUSED, OUTCOME_COULD_NOT_REVIEW, OUTCOME_FAILED, OUTCOME_UNREACHED,
})

#: Runs a request may fail before it stays failed with the last cause.
MAX_ATTEMPTS = 3
#: The wait after a failed attempt, by attempt: a crash that recurs at once is not worth a model.
RETRY_WAITS = (timedelta(minutes=10), timedelta(hours=1))
#: The wait after a run found no worker on the agent-jobs queue — no attempt is spent.
UNREACHED_WAIT = timedelta(minutes=15)
#: An unreached request whose run met the host's Claude account at its limit waits until the
#: moment the client named (`ReviewOutcome.resume_at`), and this much past it: the client's clock
#: and ours are two clocks. Never shorter than `UNREACHED_WAIT`, never longer than the client's
#: longest window — seven days — so a wrong clock on either side cannot park a request for a month.
LIMIT_LIFT_MARGIN = timedelta(minutes=1)
LIMIT_WAIT_CAP = timedelta(days=7)

#: The host's Claude account at its limit holds the whole queue, not only the requests its run held
#: (2026-10-13). Every run meets the same account, so a run started before the named lift only learns
#: the limit again — a lease, a checkout, a refusal in 0.6 s — and parks requests it never needed to
#: touch: measured, four runs every two minutes until the owner stopped the worker. One node for the
#: installation: the record that met a limit with a named lift writes it, the next answer lifts it
#: early, the due listing and the health read it. A limit that named no lift holds nothing beyond
#: its own requests: there is no moment to hold until.
ACCOUNT_HOLD_LABEL = "ClaimReviewHold"
ACCOUNT_HOLD_FQN = "claim-review-queue/account-hold"

#: The review code last heard from — the orchestrator's half and the host worker's (`code_identity`),
#: one node for the installation. A request failed by Council's own instrument is asked again once
#: these are other than the ones it failed under (`reopen_instrument_failures`).
INSTRUMENT_LABEL = "ClaimReviewInstrument"
INSTRUMENT_FQN = "claim-review-queue/instrument"
#: Whose failure a failed request was (`ClaimReviewRequest.failure_kind`) — the worker's and the
#: orchestrator's word, `agent_job_contract.FAILED_BY_*`.
FAILED_BY_INSTRUMENT = "instrument"

#: Why a pending request waits, written by the outcome that sent it back (`waiting_for`): the run
#: could not reach the reviewer, or a failed attempt waits out its back-off. A field rather than a
#: reading of ``cause``: the words of a cause are for a person, and a reader that matched them would
#: break the day somebody improved a sentence.
WAITING_FOR_WORKER = "worker"
WAITING_FOR_RETRY = "retry"

#: How far back the health counts what ended (verdicts, refusals, failures, applications). The queue
#: has no deadline and no wait alarm (R-KR-34, R-KR-35 withdrawn, KC-2.21): a project's daily budget
#: can make requests wait by design (R-KR-53).
HEALTH_WINDOW = timedelta(days=7)

#: How a project's review is doing (`ProjectReviewHealth.state`), worst last.
HEALTH_IDLE = "idle"
HEALTH_WORKING = "working"
HEALTH_WAITING_FOR_WORKER = "waiting_for_worker"
#: Knowledge review is switched off in the project's settings (KC-2.18): no run is meant to take what waits.
HEALTH_PAUSED = "paused"
HEALTH_STATES = (HEALTH_IDLE, HEALTH_WORKING, HEALTH_WAITING_FOR_WORKER, HEALTH_PAUSED)
#: Characters of entry text one run carries by default: the prompt holds every body whole.
DEFAULT_MATERIAL_BUDGET_CHARS = 120_000
#: Oldest due requests read per round when looking for a seed.
DUE_SCAN = 50
#: Rounds of closing gone requests before a lease gives up for this run — a queue whose head is
#: all gone is cleared a few thousand at a time, and the next run goes on where this one stopped.
SEED_ROUNDS = 40
#: Line-mates considered per slot of a run, so affinity has someone to choose among.
CANDIDATES_PER_SLOT = 4
#: Symbols named per entry. An entry documents up to 387 entities (measured, `tests/scale_profile`),
#: ten times that across a run's entries is megabytes — past the wall of one Temporal message. The
#: ones that decide the verdict go first: those its position was checked on, then those whose code
#: moved, then the rest; ``symbols_total`` says how many there are, and the reviewer finds the others.
SYMBOLS_PER_ENTRY = 40

CAUSE_ENTRY_GONE = (
    "the entry is no longer reviewable — deleted, archived, provisional or a draft — so there is "
    "nothing to review"
)
CAUSE_OTHER_ENTRY_GONE = (
    "the other entry of the pair is no longer reviewable — deleted, archived, provisional or a "
    "draft — so there is nothing to compare"
)
CAUSE_LINE_GONE = (
    "the line is no longer active — merged, deleted, or reborn under the same name — so its code "
    "is not the code the request was raised for"
)

#: The entries review covers — the one rule (`claim_reviews.reviewable`), with no reader (`$uid`
#: empty): a draft is nobody's to review until it is published, and ticket history is not reviewed.
#: What a run may be handed: a held entry too — the old base asks about it, and its verdict settles the hold
#: (HK-D25); no other detection raises one.
_REVIEWABLE = reviewable("k", held=True)
#: The entry a request is about, still there to review: what delivery shows, a held entry admitted — its request
#: is the old base's, and closing it as «gone» would leave the hold with nobody to settle it (HK-D25).
_UNDER_REVIEW = f"({delivery_visibility_filter('k', admit_held=True)})"
#: What a reviewer may be shown as a neighbour: every entry delivery shows. Ticket history is good
#: context for a claim even though it is never under review itself.
_OTHER_VISIBLE = f"({delivery_visibility_filter('other')})"
_NO_READER = ""
def _retired(probes: bool) -> list[str]:
    """The retired reasons the statements below read as `$retired` — none for probes.

    A probe of a known-answer set says "never checked on this line" with the same word the retired
    detection used (`calibration`), and rightly: that is what it is. Only a REQUEST raised for that
    reason alone is out of scope.
    """
    return [] if probes else sorted(RETIRED_REASONS)
#: Due: free (pending, or held by a lease that ran out) and past its quiet window.
_DUE = (
    "(r.status = $pending OR (r.status = $leased AND r.lease_until < $now)) "
    "AND r.not_before <= $now"
)
#: When the change a request is about happened — or, raised before changes were stamped on requests,
#: its raise (KC-2.9).
_EVENT = "coalesce(r.event_at, r.raised_at)"
#: What the hook showed agents whole or quoted lately goes first (KR-9): a stale entry does harm when it
#: is read, and on stable a third of the waiting requests are about such entries (154 of 472, measured
#: 2026-10-21 — `knowledge/note/873c0b4b0c334b3d865af260bde0bb9e`). The weight is on every request
#: (`claim_reviews._raise`, `_reorder_delivered`); one that never carried one reads 0.
_READ_FIRST = "CASE WHEN coalesce(r.delivered, 0) > 0 THEN 0 ELSE 1 END"
#: The base's backlog — the old base (KC-3.1) and entries only a change check certified (KC-2.35) —
#: is taken after the requests about a change of the same group: nothing moved under it, so it is the
#: backlog, not news.
_BACKLOG_LAST = (
    f"CASE WHEN any(reason IN coalesce(r.reasons, []) WHERE reason IN {list(BACKLOG_REASONS)!r}) "
    "THEN 1 ELSE 0 END"
)
#: A review a person asked for (`request_claim_reviews`) goes before everything: they named the
#: entry, so it is neither backlog nor news to be ranked — and it is taken outside the daily budget.
_REQUESTED_FIRST = "CASE WHEN r.requested_at IS NULL THEN 1 ELSE 0 END"
#: Only what a person asked for, when the day's budget is spent (`$requested_only`).
_REQUESTED_ONLY = "(NOT $requested_only OR r.requested_at IS NOT NULL)"
#: A code task before a pair — whether an entry still holds against its code comes before whether two
#: entries say the same thing. One expression, two places:
#: - in the queue's order, after the backlog (KR-23): pairs are most of what is raised, and taken at
#:   the same weight they took 119 of a day's 128 slots for live requests on the stand (2026-10-28) while
#:   690 code tasks waited — 9 were answered that day, against 63–101 a day the week before;
#: - first in a calibration (`_for_probes` puts it in place of `_REQUESTED_FIRST`): the old base is
#:   reviewed by code tasks and their wrong marks decide the second opinion (R-KR-51); a set given its
#:   code probes after its pairs had 2 of 171 answered in three working days (2026-10-12).
_CODE_FIRST = (
    f"CASE WHEN coalesce(r.task, '{KNOWLEDGE_REVIEW_TASK_CODE}') = '{KNOWLEDGE_REVIEW_TASK_CODE}' THEN 0 ELSE 1 END"
)
#: The queue's order (KR-9, KR-23): what a person asked for; then what the hook showed agents whole or
#: quoted in the last `claim_review_delivery_window_days`; then the rest. Inside each, a change before
#: the backlog, a code task before a pair, the most shown first, the oldest change. A daily budget
#: (R-KR-53) decides how much of it is taken; there is no deadline to rank by (KC-2.21). What it cannot
#: see: entries read through MCP tools only weigh 0 and wait among the unread
#: (`orchestrator_service.activities.claim_review_sweep._deliveries`, KR-11).
_ORDER = (
    f"{_REQUESTED_FIRST}, {_READ_FIRST}, {_BACKLOG_LAST}, {_CODE_FIRST}, -coalesce(r.delivered, 0), {_EVENT}, r.fqn"
)

#: The probes whose known answer is «holds» (KC-2.29, KC-2.30): an entry written together with its code,
#: every file it is about unchanged since — asked without a diff, and, for its twin, with the last change
#: of those files made before it was written (R-KR-08). Defined here, where the queue reads them.
PROBE_CODE_HOLDS = "code_holds"
PROBE_CODE_HOLDS_WITH_DIFF = "code_holds_with_diff"
HOLDS_PROBE_KINDS = (PROBE_CODE_HOLDS, PROBE_CODE_HOLDS_WITH_DIFF)
#: Code tasks about calibration fixtures (KC-2.36, `claim_review_fixtures`): entries built from the
#: code graph, true by construction where their facts hold — a declaration as it is (a right answer
#: marks none, R-KR-51), part of a class's methods (none either: more code than text, R-KR-10), a
#: declaration with one parameter renamed (a right answer marks it — the measurement's control).
PROBE_FIXTURE_HOLDS = "fixture_holds"
PROBE_FIXTURE_GROWN = "fixture_grown"
PROBE_FIXTURE_OUTDATED = "fixture_outdated"
FIXTURE_PROBE_KINDS = (PROBE_FIXTURE_HOLDS, PROBE_FIXTURE_GROWN, PROBE_FIXTURE_OUTDATED)
#: Such a probe is answered whatever the live review said of its entry since it was drawn: a live mark
#: on an entry known to hold is a wrong mark of the same reviewer, and closing the probe for it
#: (`CAUSE_DISMISSED`) dropped exactly the answers the share counts. A request carries no kind.
_KNOWN_TO_HOLD = f"coalesce(r.kind, '') IN {list(HOLDS_PROBE_KINDS)!r}"

DUE_CYPHER = f"""
// claim-review-queue:due
MATCH (r:ClaimReviewRequest)
WHERE r.project_id = $pid AND r.status IN [$pending, $leased] AND {_DUE} AND {_REQUESTED_ONLY}
WITH r ORDER BY {_ORDER} LIMIT $scan
OPTIONAL MATCH (k:KnowledgeEntry {{fqn: r.entry_fqn}})
OPTIONAL MATCH (b:Branch {{fqn: r.line_fqn}})
OPTIONAL MATCH (other:KnowledgeEntry {{fqn: r.other_entry_fqn}})
OPTIONAL MATCH (rival:KnowledgeRevision {{fqn: r.other_entry_fqn}})
RETURN r.fqn AS fqn, r.line_fqn AS line_fqn,
       k IS NOT NULL AND {_UNDER_REVIEW} AS visible,
       coalesce(r.task, $code) <> $pair OR (other IS NOT NULL AND {_OTHER_VISIBLE})
         OR (rival IS NOT NULL AND coalesce(rival.tombstone, '') <> 'true')
         OR (k IS NOT NULL AND r.other_entry_fqn = {text_address("k")}) AS other_visible,
       k IS NOT NULL AND {ticket_history("k")} AS ticket_history,
       {retired_only("r")} AS retired_only, {open_form_probe("r")} AS open_form_probe,
       b IS NOT NULL AND b.status = $active
         AND coalesce(b.incarnation, '1') = coalesce(r.incarnation, '1') AS line_live,
       NOT {_KNOWN_TO_HOLD} AND k IS NOT NULL AND b IS NOT NULL AND ({dismissed_on_line("k", "b")}
         OR (other IS NOT NULL AND {dismissed_on_line("other", "b")})) AS dismissed,
       k IS NOT NULL AND {borrowed_not_a_change("r", "k", "b")} AS borrowed_not_a_change
"""

CLOSE_GONE_CYPHER = """
// claim-review-queue:close-gone
UNWIND $rows AS row
MATCH (r:ClaimReviewRequest {fqn: row.fqn})
WHERE r.status IN [$pending, $leased]
SET r.status = $obsolete, r.cause = row.cause, r.obsoleted_at = $now
REMOVE r.lease_run, r.lease_until
RETURN count(r) AS closed
"""

#: The due requests of one line, with what their material weighs: the lengths of the texts the line reads of their
#: entries (`claim_line_text.line_text_scope`'s parameters) — the texts `task_entries` stages for the reviewer.
LINE_DUE_CYPHER = f"""
// claim-review-queue:line-due
MATCH (r:ClaimReviewRequest)
WHERE r.project_id = $pid AND r.status IN [$pending, $leased] AND r.line_fqn = $line AND {_DUE}
  AND {_REQUESTED_ONLY}
WITH r ORDER BY {_ORDER} LIMIT $scan
MATCH (b:Branch {{fqn: $line}})
MATCH (k:KnowledgeEntry {{fqn: r.entry_fqn}})
WHERE {_REVIEWABLE} AND NOT {retired_only("r")} AND NOT {open_form_probe("r")}
  AND ({_KNOWN_TO_HOLD} OR NOT {dismissed_on_line("k", "b")}) AND NOT {borrowed_not_a_change("r", "k", "b")}
OPTIONAL MATCH (other:KnowledgeEntry {{fqn: r.other_entry_fqn}})
OPTIONAL MATCH (rival:KnowledgeRevision {{fqn: r.other_entry_fqn}})
OPTIONAL MATCH (k)-[:DOCUMENTS]->(e)
WITH r, k, other, rival, collect(DISTINCT coalesce(e.file_path, e.path)) AS paths
CALL (k) {{ WITH k, {REVISED_TEXT} AS line_text RETURN line_text }}
CALL (other) {{ WITH other AS k WITH k, {REVISED_TEXT} AS other_text RETURN other_text }}
RETURN r.fqn AS fqn, {_EVENT} AS event, {_REQUESTED_FIRST} AS first, {_READ_FIRST} AS read,
       {_BACKLOG_LAST} AS backlog, {_CODE_FIRST} AS kind,
       size(coalesce(line_text.content, k.content, ''))
         + CASE WHEN rival IS NOT NULL THEN size(coalesce(rival.content, ''))
                WHEN r.other_entry_fqn = {text_address("k")} THEN size(coalesce(k.content, ''))
                WHEN other IS NULL THEN 0
                ELSE size(coalesce(other_text.content, other.content, '')) END
         AS chars, paths
ORDER BY {_ORDER}
"""

#: Locks every request the run means to take — the write lock is held to the end of the
#: transaction, so the read in `TAKE_CYPHER` sees whatever another run committed before it.
LOCK_CYPHER = """
// claim-review-queue:lock
UNWIND $fqns AS fqn
MATCH (r:ClaimReviewRequest {fqn: fqn})
SET r.lease_probe = $run
"""

TAKE_CYPHER = f"""
// claim-review-queue:take
UNWIND $fqns AS fqn
MATCH (r:ClaimReviewRequest {{fqn: fqn}})
REMOVE r.lease_probe
WITH r WHERE {_DUE}
SET r.status = $leased, r.lease_run = $run, r.lease_until = $until, r.leased_at = $now,
    r.taken_at = $now
REMOVE r.waiting_for
RETURN r.fqn AS fqn, r.entry_fqn AS entry_fqn, r.entry_hash AS entry_hash,
       coalesce(r.reasons, []) AS reasons, r.raised_at AS raised_at,
       coalesce(r.attempts, 0) AS attempts, coalesce(r.task, $code) AS task,
       coalesce(r.other_entry_fqn, '') AS other_entry_fqn, coalesce(r.diff_before, '') AS diff_before
"""

#: What a run already holds — the answer to a lease asked again under the same run.
HELD_CYPHER = """
// claim-review-queue:held
MATCH (r:ClaimReviewRequest)
WHERE r.project_id = $pid AND r.status = $leased AND r.lease_run = $run
RETURN r.fqn AS fqn, r.entry_fqn AS entry_fqn, r.entry_hash AS entry_hash,
       coalesce(r.reasons, []) AS reasons, r.raised_at AS raised_at,
       coalesce(r.attempts, 0) AS attempts, r.line_fqn AS line_fqn, r.lease_until AS lease_until,
       coalesce(r.task, $code) AS task, coalesce(r.other_entry_fqn, '') AS other_entry_fqn,
       coalesce(r.diff_before, '') AS diff_before
ORDER BY r.raised_at, r.fqn
"""

LINE_CYPHER = """
// claim-review-queue:line
MATCH (b:Branch {fqn: $line})
RETURN b.repo_id AS repo_id, b.name AS name, coalesce(b.incarnation, '1') AS incarnation,
       coalesce(b.tip_sha, '') AS tip_sha, coalesce(b.overlay_sha, '') AS overlay_sha,
       coalesce(b.tip_committed_at, '') AS tip_committed_at,
       coalesce(b.overlay_computed_at, '') <> '' AS has_overlay,
       toLower(toString(coalesce(b.is_base, ''))) = 'true' AS is_base
"""

#: The state_hash of the position the request's own line held when the reviewer was handed the
#: material; "" — it held none (the reviewer may have read another line's). Written only while the
#: run holds the request.
POSITION_READ_CYPHER = """
// claim-review-queue:position-read
UNWIND $rows AS row
MATCH (r:ClaimReviewRequest {fqn: row.fqn})
WHERE r.project_id = $pid AND r.lease_run = $run
SET r.position_hash = row.hash, r.asked_whole = row.whole
"""

#: The parts of the reviewer that gave an answer (KR-18) — `knowledge_review.answering_parts` of the
#: request's task and the tier that answered, rendered here so graph-service names no part of its own; a
#: new calibration set carries an answer only while every part named is unchanged (KR-65: an agent's code
#: answer is the agent's part alone). An answer naming no tier names no part.
_ANSWERED_BY_PART = "CASE " + " ".join(
    f"WHEN coalesce(r.task, '{KNOWLEDGE_REVIEW_TASK_CODE}') = '{task}' AND row.tier = '{tier}' THEN "
    f"{json.dumps(answering_parts(task, tier))}" for task in KNOWLEDGE_REVIEW_TASKS for tier in KNOWLEDGE_REVIEW_TIERS
) + " ELSE [] END"

#: An answered holdout (KR-12) also says whether the model answered as the carry would have:
#: ``carry_agreed`` "true"/"false" from its ``still_holds`` against the verdict it held out — only for
#: a yes or a no; `not_checkable` and anything else leave it unset and the holdout uncounted.
#: An answer always carries `application` — "" until the applier judges it, a state it already has kept (a held
#: verdict asked again stays held): the applier's queue and the health read find what is not judged yet by the index
#: on ``(project_id, application)``, which holds no node without the property (KR-45). No statement takes it off;
#: `tests/unit/test_graph_service/test_every_answer_leaves_its_application.py` holds every writer of an answer to it.
ANSWER_CYPHER = f"""
// claim-review-queue:answer
UNWIND $rows AS row
MATCH (r:ClaimReviewRequest {{fqn: row.fqn}})
WHERE r.project_id = $pid AND r.status = $leased AND r.lease_run = $run
SET r.status = $answered, r.application = coalesce(r.application, ''), r.answer = row.answer, r.model = row.model,
    r.answered_by = row.answered_by, r.reviewed_hash = row.reviewed_hash, r.answered_at = $now,
    r.run_id = $run, r.cause = '', r.checked_sha = row.checked_sha,
    r.checked_committed_at = row.checked_committed_at, r.passes = row.passes,
    r.confirmed_by = row.confirmed_by, r.first_answered_by = row.first_answered_by,
    r.prompt_identity = row.prompt_identity, r.held_because = row.held_because,
    r.other_reviewed_hash = row.other_reviewed_hash, r.diff_shown = row.diff_shown,
    r.tier = row.tier, r.evidence_kind = row.evidence_kind, r.still_holds = row.still_holds,
    r.answered_by_part = {_ANSWERED_BY_PART},
    r.carry_agreed = CASE
        WHEN coalesce(r.carry, '') = '{CARRY_HOLDOUT}' AND r.carry_prev_holds IS NOT NULL
             AND row.still_holds IN ['yes', 'no']
        THEN toString((row.still_holds = 'yes') = (r.carry_prev_holds = 'true'))
        ELSE r.carry_agreed END
REMOVE r.lease_run, r.lease_until, r.waiting_for
RETURN r.fqn AS fqn
"""

#: A second pass compared with the first (KC-2.6, R-KR-19) — one node per comparison, written in
#: the transaction that records its request, whatever that request's outcome: a disagreement that
#: sends the request back to the queue counts as much as an agreement that lets it stand. Only for
#: requests this run's record just wrote, so a record retried after a lost answer adds nothing.
COMPARISON_LABEL = "ClaimReviewComparison"
COMPARISON_CYPHER = f"""
// claim-review-queue:comparison
UNWIND $rows AS row
MATCH (r:ClaimReviewRequest {{fqn: row.request}})
CREATE (c:{COMPARISON_LABEL} {{
    fqn: row.fqn, project_id: $pid, request_fqn: row.request, entry_fqn: r.entry_fqn,
    line_fqn: r.line_fqn, run_id: $run, at: $now, agreed: row.agreed,
    first_by: row.first_by, second_by: row.second_by,
    first_actions: row.first_actions, second_actions: row.second_actions
}})
SET c:Entity
""" + base_entity_mark("c") + """
CREATE (r)-[:COMPARED]->(c)
RETURN count(c) AS written
"""

CLOSE_CYPHER = """
// claim-review-queue:close
UNWIND $rows AS row
MATCH (r:ClaimReviewRequest {fqn: row.fqn})
WHERE r.project_id = $pid AND r.status = $leased AND r.lease_run = $run
SET r.status = row.status, r.cause = row.cause, r.model = row.model,
    r.answered_by = row.answered_by, r.reviewed_hash = row.reviewed_hash, r.closed_at = $now,
    r.run_id = $run
REMOVE r.lease_run, r.lease_until, r.waiting_for
RETURN r.fqn AS fqn
"""

#: A failure spends an attempt; the last one leaves the request failed with its cause.
FAIL_CYPHER = """
// claim-review-queue:fail
UNWIND $rows AS row
MATCH (r:ClaimReviewRequest {fqn: row.fqn})
WHERE r.project_id = $pid AND r.status = $leased AND r.lease_run = $run
WITH r, row, coalesce(r.attempts, 0) + 1 AS attempt
SET r.attempts = attempt, r.cause = row.cause, r.cause_at = $now, r.run_id = $run,
    r.failure_kind = row.failure_kind, r.failed_in = row.failed_in, r.failed_under = row.failed_under,
    r.status = CASE WHEN attempt >= $max THEN $failed ELSE $pending END,
    r.not_before = CASE WHEN attempt >= $max THEN r.not_before
                        ELSE $waits[attempt - 1] END,
    r.waiting_for = CASE WHEN attempt >= $max THEN null ELSE $retry END
REMOVE r.lease_run, r.lease_until
RETURN r.fqn AS fqn, r.status = $failed AS final
"""

#: Every project's due requests, counted — read through the status index, across projects.
DUE_PROJECTS_CYPHER = f"""
// claim-review-queue:due-projects
MATCH (r:ClaimReviewRequest)
WHERE r.status IN [$pending, $leased] AND {_DUE}
WITH r.project_id AS project_id, count(r) AS due, min(r.raised_at) AS oldest,
     min({_EVENT}) AS oldest_change, count(r.requested_at) AS requested
RETURN project_id, due, oldest, requested
ORDER BY oldest_change, project_id
LIMIT $limit
"""

#: No worker took the job: back to wait, the attempt unspent.
WAIT_CYPHER = """
// claim-review-queue:wait
UNWIND $rows AS row
MATCH (r:ClaimReviewRequest {fqn: row.fqn})
WHERE r.project_id = $pid AND r.status = $leased AND r.lease_run = $run
SET r.status = $pending, r.cause = row.cause, r.cause_at = $now, r.not_before = row.resume,
    r.run_id = $run, r.waiting_for = $worker
REMOVE r.lease_run, r.lease_until, r.taken_at
RETURN r.fqn AS fqn
"""

#: A run met the account at its limit with a named lift: the whole queue waits until it (`account_hold`).
#: The latest word wins — a later limit says more about the account now than an earlier one.
#: Which review code is running, as the last record heard it — read before a failure is written, so a
#: run whose worker said nothing (its job crashed) fails under the worker the queue knows.
INSTRUMENT_READ_CYPHER = f"""
// claim-review-queue:instrument-read
OPTIONAL MATCH (i:{INSTRUMENT_LABEL} {{fqn: $fqn}})
RETURN coalesce(i.orchestrator, '') AS orchestrator, coalesce(i.worker, '') AS worker
"""

INSTRUMENT_HEARD_CYPHER = f"""
// claim-review-queue:instrument-heard
MERGE (i:{INSTRUMENT_LABEL} {{fqn: $fqn}})
SET i.orchestrator = CASE WHEN $orchestrator <> '' THEN $orchestrator ELSE i.orchestrator END,
    i.worker = CASE WHEN $worker <> '' THEN $worker ELSE i.worker END,
    i.heard_at = $now
// Born with :Entity: project reads and the bounded purge reach nodes through Entity(project_id).
// The base mark is asked in the same expression so the overlay rule keeps one spelling; on THIS
// node it decides nothing, because the record is one per installation and carries no project_id,
// and `base_entity_mark` leaves such a node alone.
SET i:Entity
{base_entity_mark("i")}
"""

#: A request failed by Council's own instrument, under code other than what runs now, goes back to
#: the queue due at once (`not_before` — the lease reads it, an absent one is never due) with its
#: attempts restored; so does — once — a failure recorded before its kind was said.
#: A request of the removed road (no `task`) is not asked again: no worker answers that form.
REOPEN_INSTRUMENT_FAILURES_CYPHER = """
// claim-review-queue:reopen-instrument-failures
MATCH (r:ClaimReviewRequest {status: $failed})
WHERE r.project_id = $pid AND r.task IS NOT NULL
  AND ((r.failure_kind = $instrument AND coalesce(r.failed_under, '') <> $under)
       OR (coalesce(r.failure_kind, '') = '' AND r.reopened_unsaid_at IS NULL))
SET r.status = $pending, r.attempts = 0, r.reopened_at = $now, r.not_before = $now,
    r.reopened_from = coalesce(r.failed_under, ''),
    r.reopened_unsaid_at = CASE WHEN coalesce(r.failure_kind, '') = '' THEN $now
                                ELSE r.reopened_unsaid_at END
REMOVE r.waiting_for
RETURN count(r) AS reopened
"""

# `:Entity` is what makes the node visible to a project read and to the bounded purge (ADR-117,
# ADR-180), and the gate that requires it is
# `tests/unit/test_architecture/test_every_created_node_carries_entity.py`. The consequence is
# named rather than discovered later: this node is one per INSTALLATION but carries the
# `project_id` of whichever run last met the limit, so purging that project now lifts the hold
# early. That is self-healing and cheap — the next run meets the account limit again and writes
# the hold again — and the alternative is a node no purge can ever reach.
HOLD_CYPHER = f"""
// claim-review-queue:hold
MERGE (h:{ACCOUNT_HOLD_LABEL} {{fqn: $fqn}})
SET h.until = $until, h.cause = $cause, h.at = $now, h.project_id = $pid, h.run_id = $run
REMOVE h.lifted_at, h.lifted_by
// Born with :Entity, and the base mark reads the project_id written above — that property is
// what it decides on, so it comes after the SET rather than beside it.
SET h:Entity
{base_entity_mark("h")}
"""

#: A run's model answered: the account works, whatever moment the hold named. Kept, not deleted —
#: when the account last met its limit, and what lifted it, is what a person diagnosing asks.
LIFT_HOLD_CYPHER = f"""
// claim-review-queue:lift-hold
MATCH (h:{ACCOUNT_HOLD_LABEL} {{fqn: $fqn}}) WHERE h.until > $now
SET h.until = $now, h.lifted_at = $now, h.lifted_by = $run
"""

HOLD_READ_CYPHER = f"""
// claim-review-queue:hold-read
MATCH (h:{ACCOUNT_HOLD_LABEL} {{fqn: $fqn}}) WHERE h.until > $now
RETURN h.until AS until, h.cause AS cause, h.run_id AS run_id, h.project_id AS project_id
"""

#: How many of the requests in scope (`r`) are pairs — one spelling for what waits and for what went
#: today, so the settings line and panel 07 cannot come to count different things (KR-27). A request
#: raised before tasks were named has no `task` and is not counted here: it is a code task.
_PAIRS_COUNTED = f"count(CASE WHEN r.task = '{KNOWLEDGE_REVIEW_TASK_PAIR}' THEN 1 END)"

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
SPENT_CYPHER = f"""
// claim-review-queue:spent
UNWIND $pids AS pid
CALL (pid) {{
  MATCH (r:{REQUEST_LABEL})
  USING INDEX SEEK r:{REQUEST_LABEL}(project_id, taken_at)
  WHERE r.project_id = pid AND r.taken_at >= $day AND r.requested_at IS NULL
  RETURN count(r) AS requests, {_PAIRS_COUNTED} AS pairs
}}
CALL (pid) {{
  MATCH (p:ClaimReviewProbe)
  USING INDEX SEEK p:ClaimReviewProbe(project_id, taken_at)
  WHERE p.project_id = pid AND p.taken_at >= $day
    AND (CASE WHEN p.requested_at IS NULL THEN true ELSE p.requested_at >= p.taken_at END)
  RETURN count(p) AS probes
}}
RETURN pid AS project_id, requests + probes AS spent, probes AS probes_today,
       requests - pairs AS code_today, pairs AS pairs_today
"""

#: The calibration probes waiting, per project (KR-23) — beside the requests the health read counts.
PROBES_WAITING_CYPHER = """
// claim-review-queue:probes-waiting
UNWIND $pids AS pid
CALL (pid) {
  MATCH (p:ClaimReviewProbe) WHERE p.project_id = pid AND p.status IN [$pending, $leased]
  RETURN count(p) AS probes
}
RETURN pid AS project_id, probes AS probes_waiting
"""

#: What waits for the reviewer in one project, and whether its review is switched off (KC-2.18).
QUEUE_CYPHER = f"""
// claim-review-queue:queue
CALL () {{
  MATCH (r:{REQUEST_LABEL}) WHERE r.project_id = $pid AND r.status IN [$pending, $leased]
  RETURN count(r) AS waiting, count(r.requested_at) AS requested, {_PAIRS_COUNTED} AS waiting_pairs,
         count(CASE WHEN coalesce(r.delivered, 0) > 0 THEN 1 END) AS read_waiting
}}
CALL () {{
  MATCH (p:ClaimReviewProbe) WHERE p.project_id = $pid AND p.status IN [$pending, $leased]
  RETURN count(p) AS probes
}}
OPTIONAL MATCH (s:KnowledgeReviewState {{fqn: $state}})
RETURN waiting, requested, waiting_pairs, read_waiting, probes,
       coalesce(toString(s.paused_at), '') AS paused_at,
       coalesce(s.delivery_window_days, 0) AS read_window_days
"""

#: The due requests a person asked for, in one project — whether a lease may go past a spent budget.
REQUESTED_DUE_CYPHER = f"""
// claim-review-queue:requested-due
MATCH (r:ClaimReviewRequest)
WHERE r.project_id = $pid AND r.requested_at IS NOT NULL AND r.status IN [$pending, $leased] AND {_DUE}
RETURN count(r) AS n
"""

#: Mark the open requests of the named entries as asked for by a person; an entry with none open is
#: absent from the answer and named back by the caller — nothing is raised for it here, because a
#: request is raised by what it is about. One MATCH over the list, not an UNWIND of the names: under
#: statistics a bulk write left stale, the UNWIND's per-name OPTIONAL MATCH was planned on the
#: (project_id, status) index and read the project's whole queue once per name — 14 s for 1 000 names
#: over 30 220 requests, measured; this shape reads it at most once (0.4 s, and 0.2 s once planned
#: on fresh statistics).
#: `not_before` is set to NOW, not left as it was (KR-6, invariant 6 of the tracker: a person's
#: request is outside the budget AND outside the wait). A code task now waits six hours after the
#: commit that raised it; a person who asks for an entry to be reviewed asked NOW, and a wait they
#: cannot see would read as the request being ignored.
#: A person's standing requests, hurried — except those the review has no answer for. A code task
#: on a position of a kind the code does not check (R-KR-58) is skipped and named back instead: the
#: sweep closes it with its cause, and marking it asked would promise a review that cannot happen.
REQUEST_CYPHER = f"""
// claim-review-queue:request
MATCH (r:ClaimReviewRequest)
WHERE r.project_id = $pid AND r.entry_fqn IN $fqns AND r.status IN [$pending, $leased]
OPTIONAL MATCH (k:KnowledgeEntry {{fqn: r.entry_fqn}})
OPTIONAL MATCH (b:Branch {{fqn: r.line_fqn}})
WITH r, k IS NOT NULL AND b IS NOT NULL AND {kind_not_code_checked("r", "k", "b")} AS no_answer
FOREACH (_ IN CASE WHEN no_answer THEN [] ELSE [1] END |
  SET r.requested_at = coalesce(r.requested_at, $now),
      r.requested_by = coalesce(r.requested_by, $by),
      r.not_before = $now)
RETURN r.entry_fqn AS fqn, count(CASE WHEN no_answer THEN 1 END) AS no_answer,
       count(CASE WHEN no_answer THEN NULL ELSE 1 END) AS open
"""

#: The most entries one request for review names — a person's list, not a sweep.
REQUESTED_REVIEWS_MAX = 1_000

#: Two runs of one project lease at once; the budget is the project's. The take writes the project's
#: state node first, so the second take waits for the first to commit before it counts.
BUDGET_LOCK_CYPHER = """
// claim-review-queue:budget-lock
OPTIONAL MATCH (s:KnowledgeReviewState {fqn: $state})
SET s.budget_lock = $run
RETURN count(s) AS locked
"""


#: The probes of a calibration (`claim_review_calibration`, R-KR-20) are taken, held and answered
#: exactly as requests are, under a label of their own: nothing that reads the live queue — its
#: health, the dispatch of its runs, the applier — can see one by construction. Each statement is
#: the request statement with the label swapped, so the two cannot drift apart — and what goes first,
#: the one thing a set of probes must not share with the queue (`_CODE_FIRST` in its place).
PROBE_LABEL = "ClaimReviewProbe"


#: A probe's entry, read where a request's is: a knowledge entry, or the calibration fixture the probe
#: asks about (KC-2.36) — the same address, each through its own label's index.
_PROBE_ENTRY = (
    "OPTIONAL MATCH (k_entry:KnowledgeEntry {fqn: r.entry_fqn})\n"
    f"OPTIONAL MATCH (k_fixture:{FIXTURE_LABEL} {{fqn: r.entry_fqn}})\n"
    "WITH *, coalesce(k_entry, k_fixture) AS k"
)


def _entry_or_fixture(cypher: str) -> str:
    """``cypher`` with its read of the request's entry reading a probe's entry instead — an optional
    read stays optional, a required one keeps only the probes whose entry or fixture is there."""
    optional = "OPTIONAL MATCH (k:KnowledgeEntry {fqn: r.entry_fqn})"
    required = "MATCH (k:KnowledgeEntry {fqn: r.entry_fqn})\nWHERE "
    if optional in cypher:
        return cypher.replace(optional, _PROBE_ENTRY)
    if required in cypher:
        return cypher.replace(required, f"{_PROBE_ENTRY}\nWHERE k IS NOT NULL AND ")
    return cypher


def _for_probes(cypher: str) -> str:
    """``cypher`` over the probes: the label, the log marker, what goes first and the entry's read
    swapped, nothing else."""
    swapped = cypher.replace(f"(r:{REQUEST_LABEL}", f"(r:{PROBE_LABEL}")
    if swapped == cypher:
        msg = "a queue statement that names no request node cannot be turned into a probe statement"
        raise ValueError(msg)
    return _entry_or_fixture(
        swapped.replace("// claim-review-queue:", "// claim-review-probe:").replace(_REQUESTED_FIRST, _CODE_FIRST),
    )


PROBE_DUE_CYPHER = _for_probes(DUE_CYPHER)
PROBE_CLOSE_GONE_CYPHER = _for_probes(CLOSE_GONE_CYPHER)
PROBE_LINE_DUE_CYPHER = _for_probes(LINE_DUE_CYPHER)
PROBE_LOCK_CYPHER = _for_probes(LOCK_CYPHER)
PROBE_TAKE_CYPHER = _for_probes(TAKE_CYPHER)
PROBE_HELD_CYPHER = _for_probes(HELD_CYPHER)
#: It leaves `application` on a probe too: nobody applies a probe and nothing reads the property there, and a copy
#: that differs from the requests' answer only in its label is the one `_for_probes` makes (KR-45).
PROBE_ANSWER_CYPHER = _for_probes(ANSWER_CYPHER)
PROBE_COMPARISON_CYPHER = _for_probes(COMPARISON_CYPHER)
PROBE_CLOSE_CYPHER = _for_probes(CLOSE_CYPHER)
PROBE_FAIL_CYPHER = _for_probes(FAIL_CYPHER)
PROBE_WAIT_CYPHER = _for_probes(WAIT_CYPHER)
PROBE_REQUESTED_DUE_CYPHER = _for_probes(REQUESTED_DUE_CYPHER)

#: What became of every project's answers (KC-2.7): verdicts applied inside the window, held because
#: the second opinion did not confirm them (KR-32: either spelling — rows from before it say
#: ``proposed``), not judged yet, and the alarm — applied with a read-back that differs (R-KR-24).
#: A row for every project with an answer, as `with_applications` lists them: the projects are read off their review
#: states — the sweep writes a project's state before it raises anything for it (`claim_reviews._enabled_at`), so a
#: project with an answer has one — and kept where an answer stands. The open stock (held, not judged — "" since every
#: answer carries the property —, mismatched) is sought by its state, the window by the time of the application; the
#: answers applied before it are read by neither (KR-45).
APPLICATIONS_CYPHER = """
// claim-review-queue:applications
MATCH (s:KnowledgeReviewState)
WITH DISTINCT s.project_id AS project_id
WHERE EXISTS { MATCH (a:ClaimReviewRequest) WHERE a.project_id = project_id AND a.status = $answered }
CALL (project_id) {
  MATCH (r:ClaimReviewRequest)
  USING INDEX SEEK r:ClaimReviewRequest(project_id, application)
  WHERE r.project_id = project_id AND r.application IN $stock AND r.status = $answered
  RETURN sum(CASE WHEN r.application IN $held THEN 1 ELSE 0 END) AS held,
         sum(CASE WHEN r.application = '' THEN 1 ELSE 0 END) AS awaiting,
         sum(CASE WHEN r.application = $mismatched THEN 1 ELSE 0 END) AS mismatched
}
CALL (project_id) {
  MATCH (r:ClaimReviewRequest)
  USING INDEX SEEK r:ClaimReviewRequest(project_id, application, application_at)
  WHERE r.project_id = project_id AND r.application = $applied AND r.application_at >= $since
    AND r.status = $answered
  RETURN count(r) AS applied
}
RETURN project_id, applied, held, awaiting, mismatched
"""
#: The states of an answer `APPLICATIONS_CYPHER` counts at any age — what stands until something judges it again.
APPLICATION_STOCK = (*HELD_SPELLINGS, "", APPLICATION_MISMATCHED)

#: Projects whose knowledge review is switched off — stamped by the sweep that skips them (KC-2.18).
PAUSED_PROJECTS_CYPHER = """
// claim-review-queue:paused-projects
MATCH (s:KnowledgeReviewState) WHERE s.paused_at IS NOT NULL
RETURN s.project_id AS project_id, toString(s.paused_at) AS paused_at
"""

#: The fields of a request's row of the health read, each with what it is read from — the one place their order is
#: written: `HEALTH_ROWS_CYPHER` collects them in it and `_health_rows` unfolds them by it.
HEALTH_ROW_FIELDS: tuple[tuple[str, str], ...] = (
    ("status", "r.status"), ("event_at", "r.event_at"), ("raised_at", "r.raised_at"), ("ended_at", "ended"),
    ("waiting_for", "r.waiting_for"), ("cause", "r.cause"), ("cause_at", "r.cause_at"), ("task", "r.task"),
)
_HEALTH_ROW_COLLECTED = ", ".join(expression for _, expression in HEALTH_ROW_FIELDS)

#: Every request that waits, and every one that ended inside the window — across projects. Each part is sought by
#: what bounds it (KR-40): the live queue by its status; the answers of the window by `answered_at`, which only the
#: statement that records an answer writes; the requests closed without one — could not review, refused, failed,
#: ``$closed`` — by their status, all of them, and their end decides: a failure's when its last attempt said so
#: (``cause_at``), the others' ``closed_at``. That last part reads its whole history: 227 on the stand, 2026-11-12.
#: It answers one record a project, its rows collected in `HEALTH_ROW_FIELDS`' order, and `_health_rows` unfolds
#: them: the async driver pays for each record of an answer, not for its values (KR-45,
#: `knowledge/note/c86fb0ca62ef43039efd65f9e0aa9fe2`) — a record a request cost the stand 340 ms for 2 758 rows.
HEALTH_ROWS_CYPHER = """
// claim-review-queue:health
CALL () {
  MATCH (r:ClaimReviewRequest)
  USING INDEX SEEK r:ClaimReviewRequest(status)
  WHERE r.status IN [$pending, $leased]
  RETURN r, null AS ended
  UNION ALL
  MATCH (r:ClaimReviewRequest)
  USING INDEX SEEK r:ClaimReviewRequest(answered_at)
  WHERE r.answered_at >= $since AND r.status = $answered
  RETURN r, r.answered_at AS ended
  UNION ALL
  MATCH (r:ClaimReviewRequest)
  USING INDEX SEEK r:ClaimReviewRequest(status)
  WHERE r.status IN $closed
  WITH r, CASE r.status WHEN $failed THEN r.cause_at ELSE r.closed_at END AS ended
  WHERE ended >= $since
  RETURN r, ended
}
RETURN r.project_id AS project_id, collect([""" + _HEALTH_ROW_COLLECTED + """]) AS rows
"""


@dataclass(frozen=True)
class LeasedSymbol:
    """A piece of code the entry speaks of, as the request's line has it."""

    identity: str
    name: str
    kind: str
    file_path: str
    start_line: int | None
    end_line: int | None
    #: "" — unmeasured, or absent from the line (``present`` says which).
    fingerprint_now: str
    #: "" — never checked: no position names it.
    fingerprint_checked: str
    present: bool


@dataclass(frozen=True)
class LeasedReview:
    """One request a run holds, as the task the reviewer is given (KC-2.19, R-KR-50)."""

    request_fqn: str
    #: `KNOWLEDGE_REVIEW_TASK_CODE` or `KNOWLEDGE_REVIEW_TASK_PAIR`.
    task: str
    entry_fqn: str
    entry_title: str
    entry_type: str
    #: The entry's ``content_hash`` in the state the request was raised for.
    entry_hash: str
    #: The entry's ``content_hash`` now; different when it was edited after the request.
    current_hash: str
    content_chars: int
    #: When the version of the entry stored now was written.
    entry_written_at: str
    reasons: tuple[str, ...]
    raised_at: str
    attempts: int
    affected_patterns: tuple[str, ...]
    #: A code task: the commit the line's position was checked on — the diff runs from it to the
    #: lease's commit; "" — no position the line reads names one.
    from_commit: str = ""
    #: A probe asked with a diff whose entry holds (`PROBE_CODE_HOLDS_WITH_DIFF`, R-KR-08): the commit the
    #: entry was written over. The run diffs from the parent of the last commit at or before it that
    #: touched the entry's files — a change the entry already describes — instead of ``from_commit``.
    diff_before: str = ""
    symbols: tuple[LeasedSymbol, ...] = ()
    #: How many symbols the entry speaks of — more than ``symbols`` when the cap cut the list.
    symbols_total: int = 0
    #: A pair task: the other entry, as it is now.
    other_entry_fqn: str = ""
    other_entry_title: str = ""
    other_entry_type: str = ""
    other_entry_hash: str = ""
    other_content_chars: int = 0
    other_written_at: str = ""


def asks_whole(
    task: str, reasons: Sequence[str], diff_before: str, held: StoredClaim | None, *, probe: bool,
) -> bool:
    """Whether a code task is asked as a first check — the entry read whole against the code, with
    no diff (KC-2.35, R-KR-08).

    WHAT IT CANNOT DO: make a change check judge the entry. Given a diff, the reviewer answers «did
    this change break it» — KC-2.34 found 0 of 11 entries wrong from birth with a diff in every
    wording tried, 7 of 11 offline and 11 of 11 live without one. So a diff is given only where the
    entry is already known to hold as a whole: over a position a review checked whole
    (`claims.checked_whole`). Everywhere else the task is the old base's — «nobody has checked this
    entry against the code yet» — whatever raised it.

    A probe keeps the form its set gave it (`claim_review_calibration`): the old base's whole, the
    twin's ``diff_before`` a change; the live position must not decide which form is measured.
    """
    if task == KNOWLEDGE_REVIEW_TASK_PAIR or diff_before:
        return False
    if is_old_base(reasons):
        return True
    return not probe and not checked_whole(held)


@dataclass
class Lease:
    """What one run holds: one line, its commit, its requests. Empty ``items`` — nothing was due."""

    run_id: str = ""
    line_fqn: str = ""
    repo_id: str = ""
    branch: str = ""
    incarnation: str = ""
    #: The commit to check out: the overlay's on a line that has one, else the line's tip.
    checkout_sha: str = ""
    #: When that commit was made, as the line's record knows it — "" when unknown (an overlay
    #: commit other than the tip). A divergence from code older than a claim hides nothing (KC-2.6).
    checkout_committed_at: str = ""
    lease_until: str = ""
    items: list[LeasedReview] = field(default_factory=list)
    #: Gone requests closed on the way (their entry or line went away).
    closed: int = 0
    #: What is left of the project's daily budget after this lease; None — the project set none.
    budget_left: int | None = None


@dataclass(frozen=True)
class ReviewOutcome:
    """What the run says about one request it held."""

    request_fqn: str
    kind: str
    #: The reviewer's verdict for this entry, as JSON — only with `OUTCOME_ANSWERED`.
    answer_json: str = ""
    #: Why — required for every outcome but an answer.
    cause: str = ""
    #: The model the run asked for, and the models the endpoint said answered (ADR-166).
    model: str = ""
    answered_by: tuple[str, ...] = ()
    #: The ``content_hash`` of the body the reviewer read; empty when no body was read. For a pair
    #: task, the other entry's as well — what applying the verdict compares each against.
    reviewed_hash: str = ""
    other_reviewed_hash: str = ""
    #: The commit the answer was checked at, and when that commit was made — with an answer.
    checked_sha: str = ""
    checked_committed_at: str = ""
    #: How many passes the verdict took (1–3), and the models whose pass confirmed what it hides.
    passes: int = 0
    confirmed_by: tuple[str, ...] = ()
    #: An independent second pass compared with the first — recorded whatever the outcome.
    comparison: ReviewComparison | None = None
    #: Who gave the FIRST pass, and the fingerprint of the prompt it was given (R-KR-20): the
    #: reviewer a measurement of the reviewer is matched to. "" from a worker that does not say.
    first_answered_by: tuple[str, ...] = ()
    prompt_identity: str = ""
    #: Why the answer waits for a person instead of being applied on its own — the project's second
    #: opinion did not confirm its marks (KC-2.19). Empty: it applies on its own.
    held_because: tuple[str, ...] = ()
    #: A failed outcome: whose failure (`FAILED_BY_INSTRUMENT` or "reviewer"; "" — not said) and where
    #: it happened ("worker" / "orchestrator"); and the worker's review code that ran ("" — none ran).
    failure_kind: str = ""
    failed_in: str = ""
    worker_identity: str = ""
    #: `OUTCOME_UNREACHED` because the host's account is at its limit: when the client said the
    #: limit lifts, ISO-8601. "" — the queue's own wait (`UNREACHED_WAIT`).
    resume_at: str = ""
    #: An answer to a code task given with a diff staged beside it — what tells a probe asked with a
    #: diff (R-KR-08) from one the run could stage none for.
    diff_shown: bool = False
    #: Which tier of the run answered it — "short" or "agent" (KR-8); "" from a worker older than
    #: the field, which asked the agent for everything. Written on the ANSWERED path only: it is a
    #: fact about an answer, and a request that was not answered has none.
    tier: str = ""
    #: Why a code task was answered with no diff, or a shortened one (KR-15) — one of the
    #: orchestrator's ``EVIDENCE_*``; "" — an older orchestrator, or a pair task. Written on the
    #: ANSWERED path only, beside ``diff_shown``, for the same reason.
    evidence_kind: str = ""


@dataclass(frozen=True)
class ReviewComparison:
    """An independent second pass set beside the first (KC-2.6): what each named to hide."""

    first_by: tuple[str, ...]
    second_by: tuple[str, ...]
    first_actions: tuple[str, ...]
    second_actions: tuple[str, ...]
    agreed: bool


@dataclass(frozen=True)
class DueProject:
    """A project holding due requests — the dispatch starts a run for it."""

    project_id: str
    due: int
    #: When the oldest of them was raised; the dispatch serves the oldest first.
    oldest_raised_at: str
    #: Requests and probes handed to the reviewer since the start of the UTC day (KC-2.18): the
    #: dispatch starts no run for a project whose daily budget this already spends —
    taken_today: int = 0
    #: — unless a person asked for some of its due requests: those go outside the budget.
    requested: int = 0


@dataclass(frozen=True)
class RecordReport:
    """What a record did. ``lost`` — requests the run no longer held; nothing was written for them."""

    answered: int = 0
    closed: int = 0
    retried: int = 0
    failed: int = 0
    waiting: int = 0
    lost: tuple[str, ...] = ()


def _iso(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat()


def _named_lift(lifts: str) -> datetime | None:
    """The moment an account limit's lift names, or None — none named, or a value that is no moment
    (an older worker's words, a time without its zone)."""
    try:
        named = datetime.fromisoformat(lifts) if lifts else None
    except ValueError:
        return None
    return named if named is not None and named.tzinfo is not None else None


def _resume_after_unreached(lifts: str, moment: datetime) -> str:
    """When an unreached request is due again: the queue's own wait, or the account limit's
    named lift (`LIMIT_LIFT_MARGIN` past it) held within `UNREACHED_WAIT`..`LIMIT_WAIT_CAP`."""
    own = moment + UNREACHED_WAIT
    named = _named_lift(lifts)
    if named is None:
        return _iso(own)
    return _iso(min(max(named + LIMIT_LIFT_MARGIN, own), moment + LIMIT_WAIT_CAP))


@dataclass(frozen=True)
class AccountHold:
    """The whole queue waits for the host's Claude account (`ACCOUNT_HOLD_LABEL`): until when, and
    why in the words of the run that met the limit."""

    until: str
    cause: str
    run_id: str = ""
    project_id: str = ""


async def account_hold(repo: Neo4jRepository, *, now: datetime | None = None) -> AccountHold | None:
    """The hold in force now, or None — nothing holds the queue."""
    rows = await repo.query(HOLD_READ_CYPHER, fqn=ACCOUNT_HOLD_FQN, now=_iso(now or datetime.now(UTC)))
    if not rows:
        return None
    row = rows[0]
    return AccountHold(
        until=str(row["until"]), cause=str(row.get("cause") or ""),
        run_id=str(row.get("run_id") or ""), project_id=str(row.get("project_id") or ""),
    )


def _hold_named(outcomes: Sequence[ReviewOutcome], moment: datetime) -> tuple[str, str] | None:
    """``(until, cause)`` when a run met the account at a limit with a named lift — the latest lift
    of them, held within the same bounds as each request (`_resume_after_unreached`)."""
    limited = [
        (_resume_after_unreached(o.resume_at, moment), o.cause)
        for o in outcomes if o.kind == OUTCOME_UNREACHED and _named_lift(o.resume_at) is not None
    ]
    return max(limited) if limited else None


#: How many times a run chooses again when another run took everything it chose first (KC-2.0):
#: runs of one project start together, so one race is common, a third loss means the line is empty.
LEASE_ROUNDS = 3


async def lease_claim_reviews(
    repo: Neo4jRepository,
    *,
    project_id: str,
    run_id: str,
    limit: int,
    lease_for: timedelta,
    now: datetime | None = None,
    material_budget_chars: int = DEFAULT_MATERIAL_BUDGET_CHARS,
    probes: bool = False,
    daily_budget: int | None = None,
) -> Lease:
    """Take the due requests of one line for ``run_id`` and say what the reviewer is told.

    ``daily_budget`` is the project's (KC-2.18): no more than that many requests and probes are
    handed to the reviewer per UTC day, and the take enforces it under the project's lock — two runs
    leasing at once share it. None is no limit. What does NOT count: work no worker took
    (`WAIT_CYPHER` gives it back), and anything closed instead of reviewed.

    ``probes`` takes a calibration's probes instead (`claim_review_calibration`, R-KR-20) — the
    same lease over the other label.

    A review a person asked for (`request_claim_reviews`) is outside the budget: while any is due,
    the lease takes only those, whatever the day has spent, and they do not count against it. So is
    a probe of a measurement a person asked for (`claim_review_calibration.request_calibration`).
    """
    if not run_id or limit < 1:
        msg = "a lease needs a run id and room for at least one request"
        raise ValueError(msg)
    held = await repo.query(
        PROBE_HELD_CYPHER if probes else HELD_CYPHER, pid=project_id, run=run_id, leased=REQUEST_LEASED,
        code=KNOWLEDGE_REVIEW_TASK_CODE,
    )
    if held:
        line_fqn, until = str(held[0]["line_fqn"]), str(held[0]["lease_until"])
        lease = await _describe_line(repo, line_fqn, run_id=run_id, until=until, closed=0)
        lease.items = await _material(repo, project_id, lease, held, probes=probes)
        return lease
    moment = now or datetime.now(UTC)
    stamp, until = _iso(moment), _iso(moment + lease_for)
    day = _iso(day_start(moment))
    requested_only = False
    if daily_budget is not None:
        if await _requested_due(repo, project_id, stamp, probes=probes):
            requested_only = True
        else:
            left = budget_left(daily_budget, await _spent(repo, project_id, day))
            if not left:
                return Lease(run_id=run_id, budget_left=0)
            limit = min(limit, left)
    closed, taken, seed_line = 0, [], ""
    # A project's runs start together and read the same requests as due; the take re-reads them
    # under its lock and one run wins. The loser chooses again from what is still due (KC-2.0)
    # rather than holding its slot empty until the next dispatch.
    for _ in range(LEASE_ROUNDS):
        gone, seed_line = await _seed_line(
            repo, project_id, stamp, probes=probes, requested_only=requested_only,
        )
        closed += gone
        if not seed_line:
            return Lease(run_id=run_id, closed=closed)
        candidates = await repo.query(
            PROBE_LINE_DUE_CYPHER if probes else LINE_DUE_CYPHER, pid=project_id, line=seed_line, now=stamp,
            scan=limit * CANDIDATES_PER_SLOT, requested_only=requested_only,
            uid=_NO_READER, retired=_retired(probes), **await _line_due_params(repo, project_id, seed_line),
        )
        chosen = choose_batch(candidates, limit=limit, budget_chars=material_budget_chars)
        taken = await _take(
            repo, chosen, run_id=run_id, stamp=stamp, until=until, probes=probes,
            project_id=project_id, daily_budget=None if requested_only else daily_budget, day=day,
        )
        if taken or not chosen:
            break
    lease = await _describe_line(repo, seed_line, run_id=run_id, until=until, closed=closed)
    if daily_budget is not None:
        lease.budget_left = budget_left(daily_budget, await _spent(repo, project_id, day))
    if taken:
        lease.items = await _material(repo, project_id, lease, taken, probes=probes)
    return lease


async def _requested_due(repo: Neo4jRepository, project_id: str, stamp: str, *, probes: bool = False) -> int:
    rows = await repo.query(
        PROBE_REQUESTED_DUE_CYPHER if probes else REQUESTED_DUE_CYPHER, pid=project_id, now=stamp,
        pending=REQUEST_PENDING, leased=REQUEST_LEASED,
    )
    return int(rows[0]["n"]) if rows else 0


async def _seed_line(
    repo: Neo4jRepository, project_id: str, stamp: str, *, probes: bool = False,
    requested_only: bool = False,
) -> tuple[int, str]:
    """The line of the first due request still worth reviewing — closing gone ones on the way."""
    closed = 0
    for _ in range(SEED_ROUNDS):
        rows = await repo.query(
            PROBE_DUE_CYPHER if probes else DUE_CYPHER, pid=project_id, now=stamp, scan=DUE_SCAN,
            requested_only=requested_only,
            code=KNOWLEDGE_REVIEW_TASK_CODE, pair=KNOWLEDGE_REVIEW_TASK_PAIR,
            active=BRANCH_STATUS_ACTIVE,
            pending=REQUEST_PENDING, leased=REQUEST_LEASED, uid=_NO_READER, retired=_retired(probes),
        )
        gone = [{"fqn": row["fqn"], "cause": _closing_cause(row)} for row in rows if _closing_cause(row)]
        if gone:
            closed += await _close_gone(repo, gone, stamp, probes=probes)
        live = next((row for row in rows if not _closing_cause(row)), None)
        if live is not None:
            return closed, str(live["line_fqn"])
        if len(rows) < DUE_SCAN:
            return closed, ""
    return closed, ""


def _closing_cause(row: Mapping[str, Any]) -> str:
    """Why a due request is closed instead of reviewed, or "" — it is live. The first that holds
    wins: an entry nobody sees, a pair's other entry nobody sees, ticket history (R-KR-46), a request
    raised only by a retired detection, a probe of the withdrawn open form, a line that is gone, an
    entry review set aside since (R-KR-49), a branch's request about an entry no review checked on
    code (R-KR-30)."""
    if not row["visible"]:
        return CAUSE_ENTRY_GONE
    if not row["other_visible"]:
        return CAUSE_OTHER_ENTRY_GONE
    if row["ticket_history"]:
        return CAUSE_TICKET_HISTORY
    if row["retired_only"]:
        return CAUSE_SAVE_IS_NOT_A_CHECK
    if row["open_form_probe"]:
        return CAUSE_OPEN_FORM_PROBE
    if not row["line_live"]:
        return CAUSE_LINE_GONE
    if row["dismissed"]:
        return CAUSE_DISMISSED
    if row["borrowed_not_a_change"]:
        return CAUSE_BORROWED_NOT_A_CHANGE
    return ""


async def _close_gone(
    repo: Neo4jRepository, rows: list[dict[str, str]], stamp: str, *, probes: bool = False,
) -> int:
    async with repo.write_transaction(PROBE_LABEL if probes else REQUEST_LABEL) as tx:
        result = await tx.query(
            PROBE_CLOSE_GONE_CYPHER if probes else CLOSE_GONE_CYPHER, rows=rows, now=stamp,
            pending=REQUEST_PENDING, leased=REQUEST_LEASED, obsolete=REQUEST_OBSOLETE,
        )
    return int(result[0]["closed"]) if result else 0


def _directories(paths: Iterable[object]) -> list[tuple[str, ...]]:
    return [PurePosixPath(str(path)).parent.parts for path in paths if path]


def _affinity(seed: list[tuple[str, ...]], other: list[tuple[str, ...]]) -> int:
    """The longest leading run of directories a candidate shares with the seed's code."""
    best = 0
    for left in seed:
        for right in other:
            shared = 0
            for a, b in zip(left, right, strict=False):
                if a != b:
                    break
                shared += 1
            best = max(best, shared)
    return best


def _queue_class(row: Mapping[str, Any]) -> tuple[int, int, int, int]:
    """A due request's class in the queue's order, as `LINE_DUE_CYPHER` returns it."""
    return (
        int(row.get("first") or 0), int(row.get("read") or 0),
        int(row.get("backlog") or 0), int(row.get("kind") or 0),
    )


def choose_batch(
    candidates: Sequence[Mapping[str, Any]], *, limit: int, budget_chars: int,
) -> list[str]:
    """The run's requests among one line's due ones, the oldest change first as ``candidates`` come.

    The first is the seed and always goes. The rest follow the queue's classes (`_ORDER`) — what goes
    first (``first``: a review a person asked for in the queue, the code task in a calibration —
    `_CODE_FIRST`), what agents were shown lately (``read``: `_READ_FIRST`, KR-9), a change before the
    backlog (``backlog``) and a code task before a pair (``kind``, KR-23) — and only inside a class by
    affinity to the seed's code, then by the oldest change: affinity alone would fill a run seeded by a
    code task with nearby pairs while code tasks wait. They are taken while they fit the budget of entry
    text — a candidate that does not fit is passed over for a smaller one rather than ending the batch.
    """
    if not candidates:
        return []
    seed, rest = candidates[0], list(candidates[1:])
    seed_dirs = _directories(seed.get("paths") or [])
    rest.sort(key=lambda row: (
        *_queue_class(row),
        -_affinity(seed_dirs, _directories(row.get("paths") or [])),
        str(row.get("event") or ""), str(row["fqn"]),
    ))
    chosen, used = [str(seed["fqn"])], int(seed.get("chars") or 0)
    for row in rest:
        if len(chosen) >= limit:
            break
        size = int(row.get("chars") or 0)
        if used + size > budget_chars:
            continue
        chosen.append(str(row["fqn"]))
        used += size
    return chosen


async def _spent(repo: Neo4jRepository, project_id: str, day: str) -> int:
    return (await spent_today(repo, [project_id], day=day)).get(project_id, 0)


async def spent_today(repo: Neo4jRepository, project_ids: Sequence[str], *, day: str) -> dict[str, int]:
    """Per project, the requests and probes handed to the reviewer since ``day`` (KC-2.18)."""
    if not project_ids:
        return {}
    rows = await repo.query(SPENT_CYPHER, pids=list(project_ids), day=day)
    return {str(row["project_id"]): int(row["spent"]) for row in rows}


async def _spent_row(repo: Neo4jRepository, project_id: str, day: str) -> Mapping[str, Any] | None:
    """One project's row of `SPENT_CYPHER` since ``day`` — one read for the settings line, which shows the
    total and its parts (KR-18, KR-27)."""
    rows = await repo.query(SPENT_CYPHER, pids=[project_id], day=day)
    return rows[0] if rows else None


async def _take(
    repo: Neo4jRepository, fqns: list[str], *, run_id: str, stamp: str, until: str,
    probes: bool = False, project_id: str = "", daily_budget: int | None = None, day: str = "",
) -> list[dict[str, Any]]:
    if not fqns:
        return []
    async with repo.write_transaction(PROBE_LABEL if probes else REQUEST_LABEL) as tx:
        if daily_budget is not None:
            # Under the project's lock: what another run took a moment ago is counted here.
            await tx.query(BUDGET_LOCK_CYPHER, state=review_state_fqn(project_id), run=run_id)
            rows = await tx.query(SPENT_CYPHER, pids=[project_id], day=day)
            fqns = fqns[:budget_left(daily_budget, int(rows[0]["spent"]) if rows else 0) or 0]
            if not fqns:
                return []
        await tx.query(PROBE_LOCK_CYPHER if probes else LOCK_CYPHER, fqns=fqns, run=run_id)
        return await tx.query(
            PROBE_TAKE_CYPHER if probes else TAKE_CYPHER, fqns=fqns, run=run_id, now=stamp,
            code=KNOWLEDGE_REVIEW_TASK_CODE,
            until=until, pending=REQUEST_PENDING, leased=REQUEST_LEASED,
        )


async def _line_due_params(repo: Neo4jRepository, project_id: str, line_fqn: str) -> dict[str, Any]:
    """The request states `LINE_DUE_CYPHER` reads, and the parameters it chooses texts by: a reader standing on the
    line ``line_fqn``. ``$pending`` is read for a pending request and by the scope for a pending anchor: one word,
    sent once, so the two states must keep one spelling."""
    rows = await repo.query(LINE_CYPHER, line=line_fqn)
    line = ReviewLine.of_branch(project_id, rows[0] if rows else {})
    params = dict((await line_text_scope(repo, line)).params())
    if params.pop("pending", REQUEST_PENDING) != REQUEST_PENDING:
        msg = "a pending anchor and a pending request are both read as $pending and must be spelled alike"
        raise RuntimeError(msg)
    return {**params, "pending": REQUEST_PENDING, "leased": REQUEST_LEASED}


async def _describe_line(
    repo: Neo4jRepository, line_fqn: str, *, run_id: str, until: str, closed: int,
) -> Lease:
    rows = await repo.query(LINE_CYPHER, line=line_fqn)
    line = rows[0] if rows else {}
    checkout_sha, committed_at = line_checkout(line)
    return Lease(
        run_id=run_id,
        line_fqn=line_fqn,
        repo_id=str(line.get("repo_id") or ""),
        branch=str(line.get("name") or ""),
        incarnation=str(line.get("incarnation") or "1"),
        checkout_sha=checkout_sha,
        checkout_committed_at=committed_at,
        lease_until=until,
        closed=closed,
    )


def _patterns(raw: object) -> tuple[str, ...]:
    """``affected_patterns`` as the graph stores it — a JSON array in a string — or nothing."""
    if isinstance(raw, list):
        return tuple(str(p) for p in raw)
    try:
        decoded = json.loads(str(raw)) if raw else []
    except ValueError:
        return ()
    return tuple(str(p) for p in decoded) if isinstance(decoded, list) else ()


async def _material(
    repo: Neo4jRepository, project_id: str, lease: Lease, taken: list[dict[str, Any]],
    *, probes: bool = False,
) -> list[LeasedReview]:
    """Each taken request as the task the reviewer is given (KC-2.19, R-KR-50).

    The entries under review — and a pair's other entry, or a conflict's rival text by its own address — are read
    by FQN: the sweep raised them for this line. The reviewer is told of no other entries; what bears on a task it
    finds itself.
    """
    entry_fqns = [str(row["entry_fqn"]) for row in taken]
    others = [str(row.get("other_entry_fqn") or "") for row in taken if row.get("task") == KNOWLEDGE_REVIEW_TASK_PAIR]
    hops = await visibility.reader_lines(
        repo, project_id=project_id, repo_id=lease.repo_id, branch=lease.branch,
    )
    positions = await entry_positions(repo, entry_fqns, hops, narrow_in_store=False)
    # The form each code task is asked in (KC-2.35): whole, unless the position it would be applied
    # over was itself checked whole — decided here, once, from the position the reviewer is handed.
    whole = {
        str(row["fqn"]): asks_whole(
            str(row.get("task") or KNOWLEDGE_REVIEW_TASK_CODE), [str(r) for r in row.get("reasons") or []],
            str(row.get("diff_before") or ""),
            positions[fqn][0] if (fqn := str(row["entry_fqn"])) in positions else None, probe=probes,
        )
        for row in taken
    }
    if not probes:
        # What a code verdict will be applied over (KC-2.7): the position THIS line holds, as the
        # reviewer was handed it — compare-and-set reads it back at application. And the form the
        # task was asked in, which the verdict records on the position (`asked_whole`).
        await repo.query(POSITION_READ_CYPHER, pid=project_id, run=lease.run_id, rows=[
            {
                "fqn": str(row["fqn"]),
                "hash": (
                    positions[fqn][0].state_hash
                    if (fqn := str(row["entry_fqn"])) in positions
                    and positions[fqn][0].line_fqn == lease.line_fqn else ""
                ),
                "whole": (
                    None if row.get("task") == KNOWLEDGE_REVIEW_TASK_PAIR
                    else json.dumps(whole[str(row["fqn"])])
                ),
            }
            for row in taken
        ])
    wanted = sorted({*entry_fqns, *(fqn for fqn in others if fqn)})
    entries = await task_entries(repo, ReviewLine(project_id, lease.repo_id, lease.branch), wanted)
    rivals = await claim_revision_conflicts.rival_texts(repo, taken)
    code_tasks = [str(row["entry_fqn"]) for row in taken if row.get("task") != KNOWLEDGE_REVIEW_TASK_PAIR]
    bound = {
        fqn: [dict(b) for b in (entries.get(fqn, {}).get("bound") or []) if b and b.get("fqn")]
        for fqn in code_tasks
    }
    # A task asked whole has no checked code to measure a change from: the position's fingerprints
    # are the code the entry was written on, not code a review checked — named, never «changed».
    whole_entries = {str(row["entry_fqn"]) for row in taken if whole[str(row["fqn"])]}
    checked: dict[str, dict[str, str | None]] = {
        fqn: (
            dict.fromkeys(positions[fqn][0].check.fingerprints) if fqn in whole_entries
            else dict(positions[fqn][0].check.fingerprints)
        )
        for fqn in code_tasks if fqn in positions
    }
    identities = sorted({
        *(entity_identity(str(b["fqn"]), project_id) for rows in bound.values() for b in rows),
        *(identity for prints in checked.values() for identity in prints),
    })
    on_line = await symbols_on_line(
        repo, project_id=project_id, repo_id=lease.repo_id, branch=lease.branch,
        identities=identities,
    ) if identities else {}
    items = []
    for row in taken:
        entry_fqn = str(row["entry_fqn"])
        entry = entries.get(entry_fqn, {})
        task = str(row.get("task") or KNOWLEDGE_REVIEW_TASK_CODE)
        common = {
            "request_fqn": str(row["fqn"]),
            "task": task,
            "entry_fqn": entry_fqn,
            "entry_title": str(entry.get("title") or ""),
            "entry_type": str(entry.get("entry_type") or ""),
            "entry_hash": str(row.get("entry_hash") or ""),
            "current_hash": str(entry.get("content_hash") or ""),
            "content_chars": int(entry.get("chars") or 0),
            "entry_written_at": str(entry.get("written_at") or ""),
            "reasons": tuple(str(r) for r in row.get("reasons") or []),
            "raised_at": str(row.get("raised_at") or ""),
            "attempts": int(row.get("attempts") or 0),
            "affected_patterns": _patterns(entry.get("affected_patterns")),
        }
        if task == KNOWLEDGE_REVIEW_TASK_PAIR:
            items.append(LeasedReview(**common, **claim_revision_conflicts.pair_other(row, entries, rivals)))
            continue
        stored = positions.get(entry_fqn)
        symbols = _symbols(project_id, bound.get(entry_fqn, []), checked.get(entry_fqn, {}), on_line)
        asked_whole = whole[str(row["fqn"])]
        if asked_whole:
            # What the reviewer is told is why the task is WHOLE — nobody read the entry against the
            # code — not why the request was raised; that stays on the request for the journal.
            common["reasons"] = (REASON_OLD_BASE,)
        items.append(LeasedReview(
            **common,
            from_commit=stored[0].check.commit if stored is not None and not asked_whole else "",
            diff_before=str(row.get("diff_before") or ""),
            symbols=_first_symbols(symbols),
            symbols_total=len(symbols),
        ))
    return items


def _symbols(
    project_id: str,
    bound: list[dict[str, Any]],
    checked: Mapping[str, str | None],
    on_line: Mapping[str, Any],
) -> tuple[LeasedSymbol, ...]:
    """The code an entry speaks of: what it is bound to, and what its position was checked on."""
    by_identity: dict[str, LeasedSymbol] = {}
    for b in bound:
        identity = entity_identity(str(b["fqn"]), project_id)
        by_identity[identity] = _symbol(identity, b, checked, on_line)
    for identity in checked:
        if identity not in by_identity:
            by_identity[identity] = _symbol(identity, {}, checked, on_line)
    return tuple(by_identity[identity] for identity in sorted(by_identity))


def _first_symbols(symbols: tuple[LeasedSymbol, ...]) -> tuple[LeasedSymbol, ...]:
    """At most `SYMBOLS_PER_ENTRY`, the ones that decide the verdict first: what the position was
    checked on and has moved since, what it was checked on, the rest of the bound code, and files
    and modules last."""
    def rank(symbol: LeasedSymbol) -> tuple[int, str]:
        if symbol.fingerprint_checked:
            moved = not symbol.present or symbol.fingerprint_now != symbol.fingerprint_checked
            return (0 if moved else 1, symbol.identity)
        return (2 if symbol.kind in {"Function", "Class"} else 3, symbol.identity)

    return tuple(sorted(symbols, key=rank)[:SYMBOLS_PER_ENTRY])


def _symbol(
    identity: str,
    bound: Mapping[str, Any],
    checked: Mapping[str, str | None],
    on_line: Mapping[str, Any],
) -> LeasedSymbol:
    symbol = on_line.get(identity)
    if symbol is not None:
        return LeasedSymbol(
            identity=identity, name=symbol.name, kind=symbol.kind, file_path=symbol.file_path,
            start_line=symbol.start_line, end_line=symbol.end_line,
            fingerprint_now=symbol.fingerprint or "",
            fingerprint_checked=checked.get(identity) or "",
            present=True,
        )
    # Not a symbol the line's layers hold — a file or module the entry is bound to, which has a
    # place but no fingerprint, or a symbol the line no longer has.
    is_code = bool(bound) and str(bound.get("kind") or "") not in {"Function", "Class"}
    return LeasedSymbol(
        identity=identity, name=identity.rsplit("/", 1)[-1], kind=str(bound.get("kind") or ""),
        file_path=str(bound.get("path") or ""), start_line=None, end_line=None,
        fingerprint_now="", fingerprint_checked=checked.get(identity) or "",
        present=is_code,
    )


async def record_claim_review_outcomes(
    repo: Neo4jRepository,
    *,
    project_id: str,
    run_id: str,
    outcomes: Sequence[ReviewOutcome],
    now: datetime | None = None,
    probes: bool = False,
    orchestrator_identity: str = "",
) -> RecordReport:
    """Write what the run said — only for requests the run still holds (probes, with ``probes``).

    A failure is written under the review code that ran it (``failed_under``: the orchestrator's
    identity and the worker's — the run's own, or the one last heard when the run's worker said
    nothing), so `reopen_instrument_failures` can tell when that code has changed.
    """
    unknown = sorted({o.kind for o in outcomes} - OUTCOMES)
    if unknown:
        msg = f"unknown review outcome(s) {unknown}; expected one of {sorted(OUTCOMES)}"
        raise ValueError(msg)
    moment = now or datetime.now(UTC)
    stamp = _iso(moment)
    waits = [_iso(moment + wait) for wait in RETRY_WAITS]
    # One entry per attempt that can still be retried, so `$waits[attempt - 1]` always exists.
    waits += [waits[-1]] * max(0, MAX_ATTEMPTS - 1 - len(waits))
    heard_worker = next((o.worker_identity for o in outcomes if o.worker_identity), "")
    known = (await repo.query(INSTRUMENT_READ_CYPHER, fqn=INSTRUMENT_FQN) or [{}])[0]
    orchestrator = orchestrator_identity or str(known.get("orchestrator") or "")

    def under(outcome: ReviewOutcome) -> str:
        worker = outcome.worker_identity or heard_worker or str(known.get("worker") or "")
        return f"{orchestrator}/{worker}"

    def rows(kind: str) -> list[dict[str, Any]]:
        return _outcome_rows(outcomes, kind, under, moment)

    common = {"pid": project_id, "run": run_id, "now": stamp, "leased": REQUEST_LEASED}
    written: set[str] = set()
    answered = closed = retried = failed = waiting = 0
    async with repo.write_transaction(
        PROBE_LABEL if probes else REQUEST_LABEL, ACCOUNT_HOLD_LABEL, INSTRUMENT_LABEL, COMPARISON_LABEL,
    ) as tx:
        if orchestrator_identity or heard_worker:
            await tx.query(
                INSTRUMENT_HEARD_CYPHER, fqn=INSTRUMENT_FQN, orchestrator=orchestrator_identity,
                worker=heard_worker, now=stamp,
            )
        if batch := rows(OUTCOME_ANSWERED):
            result = await tx.query(
                PROBE_ANSWER_CYPHER if probes else ANSWER_CYPHER, rows=batch, answered=REQUEST_ANSWERED,
                **common,
            )
            answered = len(result)
            written.update(str(r["fqn"]) for r in result)
        if batch := rows(OUTCOME_REFUSED) + rows(OUTCOME_COULD_NOT_REVIEW):
            result = await tx.query(PROBE_CLOSE_CYPHER if probes else CLOSE_CYPHER, rows=batch, **common)
            closed = len(result)
            written.update(str(r["fqn"]) for r in result)
        if batch := rows(OUTCOME_FAILED):
            result = await tx.query(
                PROBE_FAIL_CYPHER if probes else FAIL_CYPHER, rows=batch, max=MAX_ATTEMPTS, waits=waits,
                failed=REQUEST_FAILED,
                pending=REQUEST_PENDING, retry=WAITING_FOR_RETRY, **common,
            )
            failed = sum(1 for r in result if r["final"])
            retried = len(result) - failed
            written.update(str(r["fqn"]) for r in result)
        if batch := rows(OUTCOME_UNREACHED):
            result = await tx.query(
                PROBE_WAIT_CYPHER if probes else WAIT_CYPHER, rows=batch, pending=REQUEST_PENDING,
                worker=WAITING_FOR_WORKER, **common,
            )
            waiting = len(result)
            written.update(str(r["fqn"]) for r in result)
        if comparisons := _comparison_rows(project_id, run_id, outcomes, written):
            await tx.query(
                PROBE_COMPARISON_CYPHER if probes else COMPARISON_CYPHER, rows=comparisons, **common,
            )
        # The account's word, kept whether or not the run still held what it reported on — it is a
        # fact about the account, not about those requests. Only an answer lifts a hold: a "could
        # not review" may come from the run itself (an entry too big to send) without the model.
        if any(o.kind == OUTCOME_ANSWERED for o in outcomes):
            await tx.query(LIFT_HOLD_CYPHER, fqn=ACCOUNT_HOLD_FQN, now=stamp, run=run_id)
        if hold := _hold_named(outcomes, moment):
            await tx.query(
                HOLD_CYPHER, fqn=ACCOUNT_HOLD_FQN, until=hold[0], cause=hold[1], now=stamp,
                pid=project_id, run=run_id,
            )
    lost = tuple(o.request_fqn for o in outcomes if o.request_fqn not in written)
    return RecordReport(
        answered=answered, closed=closed, retried=retried, failed=failed, waiting=waiting, lost=lost,
    )


def _outcome_rows(
    outcomes: Sequence[ReviewOutcome], kind: str, under: Callable[[ReviewOutcome], str], moment: datetime,
) -> list[dict[str, Any]]:
    """The rows a record writes for the outcomes of one kind — ``under``: the review code a failure is
    written under. ``still_holds`` is the answer as a holdout compares it (`claim_carry.still_holds_of`)."""
    return [
        {
            "fqn": o.request_fqn, "answer": o.answer_json, "cause": o.cause, "model": o.model,
            "answered_by": list(o.answered_by), "status": o.kind,
            "reviewed_hash": o.reviewed_hash, "other_reviewed_hash": o.other_reviewed_hash,
            "checked_sha": o.checked_sha,
            "checked_committed_at": o.checked_committed_at, "passes": o.passes,
            "confirmed_by": list(o.confirmed_by), "first_answered_by": list(o.first_answered_by),
            "prompt_identity": o.prompt_identity, "held_because": list(o.held_because),
            "resume": _resume_after_unreached(o.resume_at, moment),
            "failure_kind": o.failure_kind, "failed_in": o.failed_in, "failed_under": under(o),
            "diff_shown": o.diff_shown, "tier": o.tier, "evidence_kind": o.evidence_kind,
            "still_holds": still_holds_of(o.answer_json),
        }
        for o in outcomes if o.kind == kind
    ]


async def reopen_instrument_failures(
    repo: Neo4jRepository, *, project_id: str, now: datetime | None = None,
) -> int:
    """Ask again the failed requests of ``project_id`` that Council's own instrument failed, now that
    the review code is another than the one they failed under — and, once, the failures recorded
    before their kind was said. Returns how many went back to the queue.

    What it does not do: it cannot tell an instrument failure that a code change did NOT fix — such a
    request fails again under the new code and stays failed until the code changes once more. A
    request of the removed review road (no ``task``) is never asked again. Nothing is reopened while
    either half's identity is unknown: "cannot tell" is not "changed".
    """
    known = (await repo.query(INSTRUMENT_READ_CYPHER, fqn=INSTRUMENT_FQN) or [{}])[0]
    orchestrator, worker = str(known.get("orchestrator") or ""), str(known.get("worker") or "")
    if not orchestrator or not worker:
        return 0
    rows = await repo.query(
        REOPEN_INSTRUMENT_FAILURES_CYPHER, pid=project_id, failed=REQUEST_FAILED, pending=REQUEST_PENDING,
        instrument=FAILED_BY_INSTRUMENT, under=f"{orchestrator}/{worker}",
        now=_iso(now or datetime.now(UTC)),
    )
    return int(rows[0]["reopened"]) if rows else 0


def _comparison_rows(
    project_id: str, run_id: str, outcomes: Sequence[ReviewOutcome], written: set[str],
) -> list[dict[str, Any]]:
    return [
        {
            "request": o.request_fqn,
            "fqn": f"{project_id}::claim-review-comparison/{run_id}/"
                   f"{o.request_fqn.rsplit('/', 1)[-1]}",
            "agreed": o.comparison.agreed,
            "first_by": list(o.comparison.first_by), "second_by": list(o.comparison.second_by),
            "first_actions": list(o.comparison.first_actions),
            "second_actions": list(o.comparison.second_actions),
        }
        for o in outcomes if o.comparison is not None and o.request_fqn in written
    ]


async def due_claim_review_projects(
    repo: Neo4jRepository, *, limit: int, now: datetime | None = None,
) -> list[DueProject]:
    """The projects holding due requests, the one with the oldest due change first, at most ``limit``."""
    if limit < 1:
        msg = "a listing of projects with due reviews needs room for at least one"
        raise ValueError(msg)
    moment = now or datetime.now(UTC)
    rows = await repo.query(
        DUE_PROJECTS_CYPHER, now=_iso(moment), limit=limit,
        pending=REQUEST_PENDING, leased=REQUEST_LEASED,
    )
    spent = await spent_today(repo, [str(row["project_id"]) for row in rows], day=_iso(day_start(moment)))
    return [
        DueProject(
            project_id=str(row["project_id"]), due=int(row["due"]),
            oldest_raised_at=str(row["oldest"] or ""), taken_today=spent.get(str(row["project_id"]), 0),
            requested=int(row.get("requested") or 0),
        )
        for row in rows
    ]


@dataclass(frozen=True)
class ReviewQueue:
    """What one project's knowledge review has waiting and has spent today (KC-2.18, R-KR-53)."""

    waiting: int
    probes_waiting: int
    taken_today: int
    #: Of what was taken today, the calibration probes — the measurement's share of the budget
    #: (KR-18). Counted inside `taken_today`, never beside it.
    probes_today: int = 0
    #: Since when its review is switched off — "" while it is on.
    paused_at: str = ""
    #: Of ``waiting``, the requests a person asked for: taken first and outside the budget.
    requested: int = 0
    #: Of ``waiting``, the requests whose entry the hook showed agents whole or quoted in the last
    #: ``read_window_days`` days — taken next (KR-9). Entries read through MCP only are not among them.
    read_waiting: int = 0
    #: The days the weights cover, as the last sweep that read them was told; 0 — not said yet.
    read_window_days: int = 0
    #: KR-27: of ``waiting``, the code tasks and the pairs (`_waiting_by_kind`), and of ``taken_today``,
    #: the code tasks and the pairs beside ``probes_today`` (`_spent_by_kind`) — by the rule panel 07
    #: counts them by, so two screens say one thing about one queue.
    waiting_code: int = 0
    waiting_pairs: int = 0
    taken_today_code: int = 0
    taken_today_pairs: int = 0


async def knowledge_review_queue(
    repo: Neo4jRepository, *, project_id: str, now: datetime | None = None,
) -> ReviewQueue:
    """One project's queue as its settings page shows it: waiting, spent since the UTC day began."""
    moment = now or datetime.now(UTC)
    rows = await repo.query(
        QUEUE_CYPHER, pid=project_id, pending=REQUEST_PENDING, leased=REQUEST_LEASED,
        state=review_state_fqn(project_id),
    )
    row = rows[0] if rows else {}
    waiting = int(row.get("waiting") or 0)
    spent = await _spent_row(repo, project_id, _iso(day_start(moment)))
    return ReviewQueue(
        waiting=waiting, probes_waiting=int(row.get("probes") or 0),
        taken_today=int(spent["spent"]) if spent else 0,
        paused_at=str(row.get("paused_at") or ""),
        requested=int(row.get("requested") or 0),
        read_waiting=int(row.get("read_waiting") or 0),
        read_window_days=int(row.get("read_window_days") or 0),
        **_waiting_by_kind(waiting, int(row.get("waiting_pairs") or 0)),
        **_spent_by_kind(spent),
    )


# --- how the queue is doing (KC-2.9, R-KR-34…36) ----------------------------------------------


#: How often a second opinion agreed with the first is shown by its one-sided lower confidence
#: bound: ten agreements of ten show a share of at least 0.74 at 95 %, not 1. No share gates
#: anything since KC-2.19 — a mark is held only by its own second opinion — so there is no floor.
AGREEMENT_CONFIDENCE = 0.95

#: Every comparison inside the window, counted per project. `agreed` is decoded by comparison, as
#: every boolean read off the graph is: the writer stores a BOOLEAN, and a string "true" reads the same.
COMPARISONS_CYPHER = f"""
// claim-review-queue:comparisons
MATCH (c:{COMPARISON_LABEL})
WHERE c.at >= $since
RETURN c.project_id AS project_id, count(c) AS compared,
       sum(CASE WHEN toLower(toString(c.agreed)) = 'true' THEN 1 ELSE 0 END) AS agreed
"""


def _log_binomial_term(n: int, k: int, p: float) -> float:
    return (
        math.lgamma(n + 1) - math.lgamma(k + 1) - math.lgamma(n - k + 1)
        + k * math.log(p) + (n - k) * math.log1p(-p)
    )


def _tail_at_least(successes: int, trials: int, p: float) -> float:
    """P(X >= successes) for X ~ Binomial(trials, p), summed in log space."""
    terms = [_log_binomial_term(trials, k, p) for k in range(successes, trials + 1)]
    top = max(terms)
    return math.exp(top) * sum(math.exp(t - top) for t in terms)


def lower_bound(
    successes: int, trials: int, *, confidence: float = AGREEMENT_CONFIDENCE,
) -> float | None:
    """The one-sided lower confidence bound of a share (Clopper–Pearson) — None with no trials.

    The smallest share at which seeing ``successes`` or more of ``trials`` is not rarer than
    ``1 - confidence``. Exact rather than a normal approximation: the panels it feeds read tens of
    comparisons, where the approximation is worst.
    """
    if trials <= 0:
        return None
    if successes <= 0:
        return 0.0
    alpha = 1 - confidence
    if successes >= trials:
        return alpha ** (1 / trials)
    low, high = 0.0, successes / trials
    for _ in range(100):
        middle = (low + high) / 2
        if _tail_at_least(successes, trials, middle) < alpha:
            low = middle
        else:
            high = middle
    return (low + high) / 2


def upper_bound(
    events: int, trials: int, *, confidence: float = AGREEMENT_CONFIDENCE,
) -> float | None:
    """The one-sided upper confidence bound of a share (Clopper–Pearson) — None with no trials.

    The share of events among the trials that did NOT have one, bounded below, read from the top:
    with none of 100, the share is at most 0.030 at 95 %.
    """
    bound = lower_bound(trials - events, trials, confidence=confidence)
    return None if bound is None else 1.0 - bound


#: R-KR-20: the reviewer's precision of «replaced», at the share of entries whose truth changes in
#: the base, is reported by its lower bound — computed from the lower bound of the hit rate and the
#: upper bound of the false rate, both at this confidence. It is a measurement, not a gate: marks
#: apply on their own since KC-2.19.
PRECISION_CONFIDENCE = 0.95
#: The share of entries whose truth changes, when the base declares fewer (Impact Is Not
#: Invalidation): declarations are the only measured share and a lower bound of the real one, and a
#: smaller share makes the measured precision lower — the direction that overstates nothing.
NATURAL_CHANGE_SHARE = 0.018

#: Answers to entries that hold below which the code task's share of wrong marks is not a number
#: (R-KR-51, KC-2.6): with fewer, one wrong mark moves the share by more than the threshold.
CODE_MEASURABLE_AT = 30
#: R-KR-51, written before the data (KC-D7, KC-2.6): more wrong marks than this per hundred answers
#: that should carry none — the code task needs a second opinion; this many or fewer — it does not.
WRONG_MARKS_PER_100_LIMIT = 5.0


def wrong_marks_per_100(wrong: int, answered: int) -> float | None:
    """Wrong marks per hundred answers that should carry none (R-KR-51) — None below
    `CODE_MEASURABLE_AT` answers: a share of so few is not a number the threshold can judge."""
    return 100 * wrong / answered if answered >= CODE_MEASURABLE_AT else None


def _per_100_upper(marked: int, answered: int, per_100: float | None) -> float | None:
    """The upper bound of a share of marks per hundred at `PRECISION_CONFIDENCE` — None where the
    share itself is not measured."""
    if per_100 is None:
        return None
    bound = upper_bound(marked, answered, confidence=PRECISION_CONFIDENCE)
    return None if bound is None else 100 * bound


#: How a set's entries known to hold were drawn (KC-2.29): written together with their code, every
#: file they are about unchanged on the line since.
CODE_HOLDS_WRITTEN_WITH_CODE = "written_with_code"
#: How they are drawn since KC-2.36: calibration fixtures, entries built from the code graph whose
#: facts are checked in the checkout the reviewer reads (`claim_review_fixtures`) — true by
#: construction, not by an author's word.
CODE_HOLDS_DERIVED_FROM_CODE = "derived_from_code"

#: The ways of drawing the known answer «holds» that R-KR-51 judges a share by. Each way tried before
#: was measured wrong when its «wrong» marks were read against the code of the commit they were
#: checked at, and `HOLDS_REFUTED` says by what; a fixture is true where its facts hold, and one whose
#: facts do not hold at the checkout is closed before the reviewer reads it.
JUDGED_HOLDS_DRAWS: frozenset[str] = frozenset({CODE_HOLDS_DERIVED_FROM_CODE})

#: The control of a fixture set (KC-2.36, written before the data): declarations with a parameter
#: renamed answered below which it is not measured, and the share of them a reviewer that reads the
#: statements marks at least. Below it, a low share of wrong marks says the reviewer marks little,
#: not that it marks rightly.
CONTROL_MEASURABLE_AT = 15
CONTROL_MARKED_AT_LEAST = 0.8


def fixture_control(outdated: int, marked: int) -> bool | None:
    """Whether the reviewer reads the fixtures' statements: of the renamed declarations answered, at
    least `CONTROL_MARKED_AT_LEAST` marked. None below `CONTROL_MEASURABLE_AT` answers."""
    if outdated < CONTROL_MEASURABLE_AT:
        return None
    return marked >= CONTROL_MARKED_AT_LEAST * outdated


def more_code_is_not_outdated(per_100: float | None, control: bool | None) -> bool | None:  # noqa: FBT001
    """R-KR-10 as written before the data (KC-2.36): an entry naming part of what the code declares is
    not outdated — `WRONG_MARKS_PER_100_LIMIT` marks per hundred «grown» fixtures at most. None while the
    share is not measured, or the control does not hold."""
    if per_100 is None or control is not True:
        return None
    return per_100 <= WRONG_MARKS_PER_100_LIMIT

#: Why a share drawn each way is not judged — the measurement that refuted the known answer.
HOLDS_REFUTED: Mapping[str, str] = {
    "": (
        "its entries known to hold were picked by their code position alone, and all 17 «wrong» marks "
        "of the first set were right when read against the code (17 of 17, KC-2.29)"
    ),
    CODE_HOLDS_WRITTEN_WITH_CODE: (
        "its entries known to hold were those written together with their code, and all 11 «wrong» "
        "marks of the set of 2026-10-14 were right when read against the code — the entries were "
        "untrue from the moment they were written (11 of 11, KC-2.30)"
    ),
}


def code_task_not_judged(drawn: str) -> str:
    """Why the code task's share of wrong marks is not judged on a set drawn ``drawn`` — "" when it is.

    A share over a known answer «holds» that is not true says how often the known answer fails, not
    how often the reviewer does: an entry untrue from the start, marked by a reviewer that read it
    right, counts as the reviewer's error.
    """
    if drawn in JUDGED_HOLDS_DRAWS:
        return ""
    return HOLDS_REFUTED.get(
        drawn, f"its entries known to hold were drawn as {drawn!r}, a way not measured against the code",
    )


def second_opinion_needed(
    per_100: float | None, drawn: str = CODE_HOLDS_WRITTEN_WITH_CODE,
    *, judged: Collection[str] = JUDGED_HOLDS_DRAWS,
) -> bool | None:
    """R-KR-51 as written before the data: more than `WRONG_MARKS_PER_100_LIMIT` wrong marks per
    hundred — the code task needs a second opinion. None while the share is not measured, and for a
    set whose known answer «holds» is not one R-KR-51 judges by (``judged``; `code_task_not_judged`
    says why) — which, since 2026-10-15, is every set: no way of drawing «holds» survived a reading of
    its marks against the code. The share is shown; nothing is decided by it.
    """
    if per_100 is None or drawn not in judged:
        return None
    return per_100 > WRONG_MARKS_PER_100_LIMIT


def diff_split_per_100(split: int, hidden: int | None, pairs: int) -> float | None:
    """How many entries per hundred answered both ways — without the diff and with it — got two
    answers (R-KR-08). None below `CODE_MEASURABLE_AT` pairs, or for a set scored before the pairs
    marked only WITHOUT the diff were counted (``hidden`` None).

    It needs no known answer. A twin asks the plain probe's question about the same entry at the same
    code; only the diff is added. So whatever the truth of the entry, the two answers should agree: a
    pair marked only with the diff is a diff taken for a change of the entry, a pair marked only without
    it is an entry the diff hid. The second was the live case of 2026-10-14 (11 of 38, all of them
    entries untrue from the start), and a count of the first alone read it as 0.

    What it does not see: a pair whose entry's files changed on the line between its two answers is
    counted as split by the diff — the answers are not re-checked against one commit. On the set of
    2026-10-14 the files every split answer cited were the same on both commits (11 of 11).
    """
    if hidden is None:
        return None
    return wrong_marks_per_100(split + hidden, pairs)


def judges_the_diff(split_per_100: float | None) -> bool | None:
    """R-KR-08 (KC-2.30, counted both ways since 2026-10-15): the reviewer is asked whether what an
    entry says holds at its line's code, and a diff is only evidence. More than
    `WRONG_MARKS_PER_100_LIMIT` split pairs per hundred (`diff_split_per_100`) — its answer turns on the
    diff, not on the entry. None while not measured."""
    if split_per_100 is None:
        return None
    return split_per_100 > WRONG_MARKS_PER_100_LIMIT

#: Where the measurement of the reviewer stands for one project (`CalibrationStanding.state`).
CALIBRATION_NONE = "none"
CALIBRATION_NO_SET = "no_set"
CALIBRATION_RUNNING = "running"
CALIBRATION_DONE = "done"


def precision_lower_bound(
    tpr_lower: float | None, fpr_upper: float | None, change_share: float,
) -> float | None:
    """The precision of «replaced» at ``change_share``, from the bounds of the two rates — None when
    either rate was not measured (no replaced, or no unreplaced, entry answered)."""
    if tpr_lower is None or fpr_upper is None:
        return None
    hits = tpr_lower * change_share
    false = fpr_upper * (1 - change_share)
    return hits / (hits + false) if hits + false > 0 else 0.0


@dataclass(frozen=True)
class CalibrationStanding:
    """How far the measurement of the reviewer on the base's own answers has got (R-KR-20).

    Read off the project's calibrations (`claim_review_calibration`) and the reviewer answering its
    queue now, whose identity — the model of the first pass and the prompt's fingerprint — a
    finished measurement counts for. ``""`` for a prompt means the worker did not say.
    """

    state: str = CALIBRATION_NONE
    #: Why no set can be drawn — with `CALIBRATION_NO_SET`; why a drawn set's probes wait — with
    #: `CALIBRATION_RUNNING`.
    reason: str = ""
    probes: int = 0
    answered: int = 0
    unanswered: int = 0
    #: Replaced entries answered, and how many named their replacement or another entry.
    replaced: int = 0
    named: int = 0
    named_other: int = 0
    #: Unreplaced entries answered, and how many the reviewer called replaced.
    unreplaced: int = 0
    claimed: int = 0
    change_share: float = 0.0
    tpr_lower: float | None = None
    fpr_upper: float | None = None
    precision_lower: float | None = None
    #: Who the measurement was made with ("mixed" when its probes were answered by several).
    prompt_identity: str = ""
    model: str = ""
    finished_at: str = ""
    #: Who answers the live queue now — the reviewer a finished measurement has to be.
    live_prompt_identity: str = ""
    live_model: str = ""
    #: The code task (KC-2.6): declared-replaced entries answered and marked; entries whose code is
    #: unmoved answered and wrongly marked; the wrong marks per hundred (None — fewer answers than
    #: can be judged) with its upper bound, and the lower bound of the marked share; and how the
    #: entries known to hold were drawn (`CODE_HOLDS_WRITTEN_WITH_CODE`, or "" — by position alone).
    code_outdated: int = 0
    code_marked: int = 0
    code_holds: int = 0
    code_wrong: int = 0
    wrong_marks_per_100: float | None = None
    wrong_marks_upper: float | None = None
    code_hit_lower: float | None = None
    code_holds_drawn: str = ""
    #: R-KR-08 (KC-2.30): entries known to hold asked with the diff of a change they already describe —
    #: answered with the diff shown, and how many of those the answer marked; the twins answered both
    #: with and without it, how many were marked with the diff and not without, and how many without it
    #: and not with (None — the set was scored before that side was counted); answers given with no
    #: diff the run could stage (not counted).
    code_holds_with_diff: int = 0
    code_wrong_with_diff: int = 0
    diff_pairs: int = 0
    diff_pairs_split: int = 0
    diff_pairs_hidden: int | None = None
    diff_unshown: int = 0
    #: The form of the instrument the set was drawn with (`claim_review_calibration.CALIBRATION_SHAPE`);
    #: "" — drawn before the form was named.
    shape: str = ""
    #: Entries known to hold the sweep last found to draw the next set from, and when — None: not
    #: looked for (the measurement stands, or a set runs).
    holds_pool: int | None = None
    holds_pool_at: str = ""
    #: The measurement's own node, and how many entries known to hold it drew — what deciding to draw
    #: it again reads (`claim_review_calibration.ensure_calibrations`).
    fqn: str = ""
    drawn_code_holds: int = 0
    #: Who asked for this set to be answered now, and when (`request_calibration`, R-KR-53): its probes
    #: then run past a spent daily budget. "" — nobody asked; it waits for the budget like the rest.
    requested_by: str = ""
    requested_at: str = ""
    #: KC-2.36: the fixtures answered and marked, by kind — declarations as they are (the wrong marks
    #: of R-KR-51), part of a class's methods (R-KR-10), declarations renamed (the control); fixtures
    #: closed because their facts did not hold at the checkout; fixtures drawn; and the probes carried
    #: answered from the set before it, with that set's address.
    fixture_holds: int = 0
    fixture_wrong: int = 0
    fixture_grown: int = 0
    fixture_grown_marked: int = 0
    fixture_outdated: int = 0
    fixture_outdated_marked: int = 0
    fixture_unmet: int = 0
    drawn_fixtures: int = 0
    carried: int = 0
    carried_from: str = ""
    #: The fingerprint of each part of the reviewer this set was drawn with (KR-18) — by
    #: `knowledge_review.KNOWLEDGE_REVIEW_PROMPT_PARTS`; empty for a set drawn before the parts
    #: existed, which can carry nothing across a prompt change.
    prompt_parts: Mapping[str, str] = field(default_factory=dict)

    @property
    def fixture_wrong_per_100(self) -> float | None:
        return wrong_marks_per_100(self.fixture_wrong, self.fixture_holds)

    @property
    def fixture_grown_per_100(self) -> float | None:
        return wrong_marks_per_100(self.fixture_grown_marked, self.fixture_grown)

    @property
    def fixture_wrong_upper(self) -> float | None:
        """How many marks per hundred the share can still hide at `PRECISION_CONFIDENCE`: 0 of 41 is
        at most about seven, past the rule's five — said beside the share, deciding nothing. None
        where the share is not measured."""
        return _per_100_upper(self.fixture_wrong, self.fixture_holds, self.fixture_wrong_per_100)

    @property
    def fixture_grown_upper(self) -> float | None:
        """The same bound for the «grown» fixtures (R-KR-10)."""
        return _per_100_upper(self.fixture_grown_marked, self.fixture_grown, self.fixture_grown_per_100)

    @property
    def fixture_control(self) -> bool | None:
        return fixture_control(self.fixture_outdated, self.fixture_outdated_marked)

    @property
    def more_code_is_not_outdated(self) -> bool | None:
        """R-KR-10 on this measurement (`more_code_is_not_outdated`)."""
        return more_code_is_not_outdated(self.fixture_grown_per_100, self.fixture_control)

    @property
    def second_opinion_needed(self) -> bool | None:
        """R-KR-51 on this measurement (`second_opinion_needed`): on a fixture set, over the fixtures
        that hold, and only while the control holds."""
        if self.code_holds_drawn == CODE_HOLDS_DERIVED_FROM_CODE:
            if self.fixture_control is not True:
                return None
            return second_opinion_needed(self.fixture_wrong_per_100, self.code_holds_drawn)
        return second_opinion_needed(self.wrong_marks_per_100, self.code_holds_drawn)

    @property
    def code_task_not_judged(self) -> str:
        """Why R-KR-51 is not judged on this measurement — "" when it is, or when nothing was measured."""
        if self.code_holds_drawn == CODE_HOLDS_DERIVED_FROM_CODE:
            if self.fixture_wrong_per_100 is None:
                return ""
            if self.fixture_control is None:
                return (
                    f"the control was not measured: {self.fixture_outdated} of the "
                    f"{CONTROL_MEASURABLE_AT} declarations the code disproves were answered"
                )
            if self.fixture_control is False:
                return (
                    f"the reviewer marked {self.fixture_outdated_marked} of {self.fixture_outdated} "
                    f"declarations the code disproves — it does not read the statements, so how few "
                    f"true ones it marks says nothing"
                )
            return ""
        if self.wrong_marks_per_100 is None:
            return ""
        return code_task_not_judged(self.code_holds_drawn)

    @property
    def diff_split_per_100(self) -> float | None:
        """R-KR-08's share on this measurement (`diff_split_per_100`)."""
        return diff_split_per_100(self.diff_pairs_split, self.diff_pairs_hidden, self.diff_pairs)

    @property
    def judges_the_diff(self) -> bool | None:
        """R-KR-08 on this measurement (`judges_the_diff`)."""
        return judges_the_diff(self.diff_split_per_100)

    @property
    def measures_the_live_reviewer(self) -> bool:
        return bool(self.live_prompt_identity) and (self.prompt_identity, self.model) == (
            self.live_prompt_identity, self.live_model,
        )


@dataclass(frozen=True)
class ProjectReviewHealth:
    """How one project's knowledge review is doing, read off its requests.

    ``state`` is one of `HEALTH_STATES`, and ``state_reason`` says why in the run's own words when
    it is not working: a run could not reach a reviewer, and no run of the project has reached one
    since — nothing the project's runs took has ended after that word, inside the window
    (`_mark_stands`, KR-21). ``waiting_for_worker`` counts the waiting requests whose mark still
    stands by that same rule; an older mark waits for the budget like the rest. ``timed_from_raise``
    counts waiting requests raised before event times were written: their wait is timed from when
    the sweep raised them — up to an hour late.
    """

    project_id: str
    state: str
    state_reason: str
    waiting: int
    leased: int
    waiting_for_worker: int
    waiting_to_retry: int
    oldest_event_at: str
    oldest_cause: str
    latest_cause: str
    latest_cause_at: str
    timed_from_raise: int
    verdicts: int
    closed: int
    failed: int
    #: Second passes set beside the first inside the window, and how many named the same hiding
    #: actions (KC-2.6, R-KR-19).
    compared: int = 0
    agreed: int = 0
    #: The measurement of the reviewer on the base's own answers (R-KR-20); None — not read.
    calibration: CalibrationStanding | None = None
    #: What became of the answers (KC-2.7): applied inside the window; held now — the second opinion
    #: did not confirm them, and nobody applies them (KR-32); not judged yet; and applied with a
    #: read-back that differs from the write — the alarm (R-KR-24).
    applied: int = 0
    held: int = 0
    awaiting_application: int = 0
    mismatched: int = 0
    #: Requests raised inside the window, per reason they were raised for (KC-2.20) — whatever
    #: became of them since: what the mechanics found to ask about, said before anyone answered.
    raised_by_reason: Mapping[str, int] = field(default_factory=dict)
    #: KR-12: verdicts carried to a new commit without a model inside the window; the project's last
    #: answered holdouts (at most `claim_carry.CARRY_AGREEMENT_WINDOW`) and how many the model answered
    #: as the carry would have; and whether that paused carrying — the sweep's own rule.
    carried: int = 0
    carry_holdouts_answered: int = 0
    carry_holdouts_agreed: int = 0
    carry_paused: bool = False
    #: KR-14: live positions whose check holds code never compared (their line moved on before the verdict
    #: was recorded, and their files changed in between) — as of the project's last pass, which counted
    #: them and wrote the number with its time (KR-37); None when no pass counted them, never 0, and
    #: ``checks_pending_at`` "" then. Checks the sweep completed from git inside the window, no model
    #: asked; and what the project's last pass could not ask git, with the first reason — "" when it read
    #: everything.
    checks_pending: int | None = None
    checks_pending_at: str = ""
    #: KR-49: the project's entries review would cover that are longer than one review reads
    #: (`ENTRY_MAX_CHARS`) — the sweep raises nothing for them — as of the project's last pass, which counted
    #: them at ``oversized_at``; None when no pass counted them, never 0, and ``oversized_at`` "" then.
    oversized_entries: int | None = None
    oversized_at: str = ""
    checks_measured: int = 0
    checks_unreadable: int = 0
    checks_unreadable_why: str = ""
    #: KR-17: code tasks closed inside the window because git showed no change to the files of the code
    #: they moved (`claim_confirm.CAUSE_NO_FILE_CHANGED`) — how often the sweep read the graph mid-write;
    #: and what the project's last pass judged: confirmed, not confirmed (closed, or kept for a person),
    #: and not judged — with the first reason ("" when it judged everything).
    raises_closed: int = 0
    raises_confirmed: int = 0
    raises_unconfirmed: int = 0
    raises_unreadable: int = 0
    raises_unreadable_why: str = ""
    #: Of what the reviewer was handed today, the calibration probes (KR-18) — the measurement's
    #: share of the day's budget, counted inside it.
    probes_today: int = 0
    #: KR-23: what waits, per kind — code tasks and pairs, together ``waiting``; the calibration probes
    #: waiting beside them; and the rest of today's budget per kind, beside ``probes_today``. A review a
    #: person asked for is outside the budget and not in the day's counts.
    waiting_code: int = 0
    waiting_pairs: int = 0
    probes_waiting: int = 0
    taken_today_code: int = 0
    taken_today_pairs: int = 0
    #: KR-16: the lines the project's last pass served — somebody works on them (`branches.worked_on`) —
    #: and those it did not; and the tasks standing on the latter closed inside the window
    #: (`claim_reviews.CAUSE_LINE_INACTIVE`).
    lines_worked_on: int = 0
    lines_inactive: int = 0
    closed_line_inactive: int = 0

    @property
    def carry_agreement(self) -> float | None:
        """The holdouts' agreement — None while too few were answered to be a share (KR-12)."""
        return agreement_share(CarryAgreement(self.carry_holdouts_answered, self.carry_holdouts_agreed))

    @property
    def agreement(self) -> float | None:
        """The share of second opinions that agreed — None when none was compared."""
        return self.agreed / self.compared if self.compared else None

    @property
    def agreement_lower_bound(self) -> float | None:
        return lower_bound(self.agreed, self.compared)


def _moment(value: object) -> datetime | None:
    """An ISO-8601 time as stored on a request, or None when there is none to read."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        moment = value
    else:
        try:
            moment = datetime.fromisoformat(str(value))
        except ValueError:
            return None
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)


def review_health(
    rows: Sequence[Mapping[str, Any]],
    now: datetime,
    *,
    comparisons: Mapping[str, tuple[int, int]] | None = None,
    window: timedelta = HEALTH_WINDOW,
    paused: Mapping[str, str] | None = None,
    hold: AccountHold | None = None,
) -> list[ProjectReviewHealth]:
    """Each project's state, from its waiting requests and the ones that ended inside the window.

    The state is decided worst first: the newest word a run wrote on a waiting request says it
    could not reach the reviewer, and no run of the project has reached one since — the review is
    not working, in that run's words (R-KR-36, KR-21); requests wait — working; nothing waits —
    idle. How long the oldest has waited is reported, not judged: a daily budget can make requests
    wait by design (R-KR-53). The account's hold
    (`account_hold`) is every waiting project's state, not only the one whose run met the limit.
    """
    since = now - window
    compared = dict(comparisons or {})
    off = dict(paused or {})
    by_project: dict[str, list[Mapping[str, Any]]] = {pid: [] for pid in [*compared, *off]}
    for row in rows:
        by_project.setdefault(str(row.get("project_id") or ""), []).append(row)
    return [
        _paused(
            _held(
                replace(
                    _by_kind(_project_health(pid, own, since), own),
                    compared=compared.get(pid, (0, 0))[0], agreed=compared.get(pid, (0, 0))[1],
                ),
                hold,
            ),
            off.get(pid),
        )
        for pid, own in sorted(by_project.items())
    ]


def _by_kind(health: ProjectReviewHealth, rows: Sequence[Mapping[str, Any]]) -> ProjectReviewHealth:
    """What waits split by kind of task (KR-23); a request raised before tasks were named is a code task."""
    pairs = sum(
        1 for row in rows
        if row.get("status") in (REQUEST_PENDING, REQUEST_LEASED) and row.get("task") == KNOWLEDGE_REVIEW_TASK_PAIR
    )
    return replace(health, **_waiting_by_kind(health.waiting, pairs))


def _waiting_by_kind(waiting: int, pairs: int) -> dict[str, int]:
    """What waits, as the fields panel 07 and the settings line both carry (KR-23, KR-27): what is not a
    pair is a code task, together they are what waits."""
    return {"waiting_code": waiting - pairs, "waiting_pairs": pairs}


def _held(health: ProjectReviewHealth, hold: AccountHold | None) -> ProjectReviewHealth:
    """A project with waiting requests while the account holds the queue — said, with the moment."""
    if hold is None or not health.waiting:
        return health
    return replace(
        health, state=HEALTH_WAITING_FOR_WORKER,
        state_reason=f"{hold.cause} — no review run starts before {hold.until}",
    )


def _paused(health: ProjectReviewHealth, since: str | None) -> ProjectReviewHealth:
    """A project switched off in its settings (KC-2.18) — said: no run is meant to take what waits."""
    if since is None:
        return health
    return replace(
        health, state=HEALTH_PAUSED,
        state_reason=f"knowledge review is switched off in this project's settings since {since}",
    )


#: The endings a run writes once a worker took its job: a verdict, a refusal, "could not review",
#: and the last failed attempt.
_ENDED_BY_A_RUN = frozenset({REQUEST_ANSWERED, REQUEST_REFUSED, REQUEST_COULD_NOT_REVIEW, REQUEST_FAILED})


@dataclass(frozen=True)
class _Endings:
    """What a project's runs brought to an end inside the window, and when the last of it ended."""

    verdicts: int = 0
    closed: int = 0
    failed: int = 0
    #: The latest of those endings — the last time, as far as the window reads, that a run of the
    #: project reached a reviewer: every one of them is written by a run a worker answered. None when
    #: nothing ended inside the window.
    reached: datetime | None = None


def _endings(rows: Sequence[Mapping[str, Any]], since: datetime) -> _Endings:
    verdicts = closed = failed = 0
    reached: datetime | None = None
    for row in rows:
        status = str(row.get("status") or "")
        ended = _moment(row.get("ended_at"))
        if ended is None or ended < since or status not in _ENDED_BY_A_RUN:
            continue
        reached = ended if reached is None else max(reached, ended)
        verdicts += status == REQUEST_ANSWERED
        closed += status in (REQUEST_REFUSED, REQUEST_COULD_NOT_REVIEW)
        failed += status == REQUEST_FAILED
    return _Endings(verdicts=verdicts, closed=closed, failed=failed, reached=reached)


def _mark_stands(row: Mapping[str, Any], reached: datetime | None) -> bool:
    """Whether a waiting request's "no run reached a reviewer" still speaks for its project (KR-21).

    The mark is a fact about that request's last attempt. It is the project's state only while no
    run of the project has reached a reviewer since: written no earlier than the project's last
    ending, or with nothing ended inside the window. A request at the back of the queue can keep an
    older mark for days while every run in between answers (KR-6 budget, KR-9 order); it then waits
    for the budget like the rest. An ending at the very moment of the mark is not "since", and a
    mark with no time is not known to be older — both stand.
    """
    if row.get("waiting_for") != WAITING_FOR_WORKER:
        return False
    said = _moment(row.get("cause_at"))
    return reached is None or said is None or said >= reached


def _project_health(
    project_id: str,
    rows: list[Mapping[str, Any]],
    since: datetime,
) -> ProjectReviewHealth:
    ended = _endings(rows, since)
    waiting = leased = for_worker = to_retry = timed_from_raise = 0
    oldest: tuple[datetime, str] | None = None
    latest: tuple[datetime, str, bool] | None = None
    for row in rows:
        status = str(row.get("status") or "")
        if status not in (REQUEST_PENDING, REQUEST_LEASED):
            continue
        event = _moment(row.get("event_at"))
        # Raised before event times were written: its wait is timed from the raise, and counted.
        from_raise = event is None
        if from_raise:
            event = _moment(row.get("raised_at"))
        timed_from_raise += from_raise
        waiting += 1
        leased += status == REQUEST_LEASED
        stands = _mark_stands(row, ended.reached)
        for_worker += stands
        to_retry += row.get("waiting_for") == WAITING_FOR_RETRY
        cause = str(row.get("cause") or "")
        if event is not None and (oldest is None or event < oldest[0]):
            oldest = (event, cause)
        said = _moment(row.get("cause_at"))
        if said is not None and (latest is None or said > latest[0]):
            latest = (said, cause, stands)
    if not waiting:
        state, reason = HEALTH_IDLE, ""
    elif latest is not None and latest[2]:
        state, reason = HEALTH_WAITING_FOR_WORKER, latest[1]
    else:
        state, reason = HEALTH_WORKING, ""
    return ProjectReviewHealth(
        project_id=project_id, state=state, state_reason=reason, waiting=waiting, leased=leased,
        waiting_for_worker=for_worker, waiting_to_retry=to_retry,
        oldest_event_at=oldest[0].isoformat() if oldest else "",
        oldest_cause=oldest[1] if oldest else "",
        latest_cause=latest[1] if latest else "",
        latest_cause_at=latest[0].isoformat() if latest else "",
        timed_from_raise=timed_from_raise, verdicts=ended.verdicts, closed=ended.closed,
        failed=ended.failed,
    )


async def knowledge_review_health(
    repo: Neo4jRepository, *, now: datetime | None = None,
) -> list[ProjectReviewHealth]:
    """Every project's review health, read in one statement across projects (KC-2.9)."""
    moment = now or datetime.now(UTC)
    rows = await _health_rows(repo, moment)
    compared = await repo.query(COMPARISONS_CYPHER, since=_iso(moment - HEALTH_WINDOW))
    paused = await repo.query(PAUSED_PROJECTS_CYPHER)
    healths = review_health(rows, moment, comparisons={
        str(row["project_id"]): (int(row["compared"]), int(row["agreed"])) for row in compared
    }, paused={str(row["project_id"]): str(row["paused_at"]) for row in paused},
        hold=await account_hold(repo, now=moment))
    applications = await repo.query(
        APPLICATIONS_CYPHER, answered=REQUEST_ANSWERED, applied=APPLICATION_APPLIED, stock=list(APPLICATION_STOCK),
        held=list(HELD_SPELLINGS), mismatched=APPLICATION_MISMATCHED,
        since=_iso(moment - HEALTH_WINDOW),
    )
    raised = await repo.query(RAISED_BY_REASON_CYPHER, since=_iso(moment - HEALTH_WINDOW), obsolete=REQUEST_OBSOLETE)
    healths = with_raised(with_applications(healths, applications, moment), raised, moment)
    carried = await _with_carry(repo, healths, moment)
    measured = await _with_measured(repo, carried, moment)
    measured = await _with_today(repo, measured, moment)
    return await _with_lines(repo, await _with_raises(repo, measured, moment), moment)


async def _health_rows(repo: Neo4jRepository, moment: datetime) -> list[dict[str, Any]]:
    """The rows of `HEALTH_ROWS_CYPHER`, one mapping a request as `review_health` reads them, unfolded from the
    record a project the statement answers."""
    records = await repo.query(
        HEALTH_ROWS_CYPHER, closed=[REQUEST_REFUSED, REQUEST_COULD_NOT_REVIEW, REQUEST_FAILED],
        answered=REQUEST_ANSWERED, failed=REQUEST_FAILED, pending=REQUEST_PENDING,
        leased=REQUEST_LEASED, since=_iso(moment - HEALTH_WINDOW),
    )
    keys = [key for key, _ in HEALTH_ROW_FIELDS]
    return [
        {"project_id": record["project_id"], **dict(zip(keys, row, strict=True))}
        for record in records for row in record["rows"]
    ]


async def _with_today(
    repo: Neo4jRepository, healths: Sequence[ProjectReviewHealth], moment: datetime,
) -> list[ProjectReviewHealth]:
    """What each project's reviewer was handed today, per kind — code tasks, pairs and the measurement's
    probes (KR-18, KR-23), all inside the one budget — and the probes waiting beside the requests."""
    pids = [health.project_id for health in healths]
    spent = {
        str(row["project_id"]): row
        for row in await repo.query(SPENT_CYPHER, pids=pids, day=_iso(day_start(moment)))
    }
    waiting = {
        str(row["project_id"]): int(row["probes_waiting"])
        for row in await repo.query(PROBES_WAITING_CYPHER, pids=pids, pending=REQUEST_PENDING, leased=REQUEST_LEASED)
    }
    return [
        replace(
            health, **_spent_by_kind(spent.get(health.project_id)), probes_waiting=waiting.get(health.project_id, 0),
        )
        for health in healths
    ]


def _spent_by_kind(row: Mapping[str, Any] | None) -> dict[str, int]:
    """One project's row of `SPENT_CYPHER` as the fields panel 07 and the settings line both carry (KR-23,
    KR-27) — zeros when it spent nothing."""
    if row is None:
        return {"probes_today": 0, "taken_today_code": 0, "taken_today_pairs": 0}
    return {
        "probes_today": int(row["probes_today"]), "taken_today_code": int(row["code_today"]),
        "taken_today_pairs": int(row["pairs_today"]),
    }


#: Requests raised inside the window, per project and reason — every status, the obsoleted too: a
#: request set aside by a newer state was still a reason found. One closed WITHOUT review, with the
#: cause a person reads (out of scope, its entry or line gone), was not: the rules in force do not
#: take it. Counted, it read as work — 2026-10-07 the panel said 5 975 for a project whose requests
#: of that reason were nearly all closed as not the branch's change. Sought by `raised_at` (KR-40).
RAISED_BY_REASON_CYPHER = """
// claim-review-queue:raised-by-reason
MATCH (r:ClaimReviewRequest)
USING INDEX SEEK r:ClaimReviewRequest(raised_at)
WHERE r.raised_at >= $since
  AND NOT (r.status = $obsolete AND coalesce(r.cause, '') <> '')
UNWIND coalesce(r.reasons, []) AS reason
RETURN r.project_id AS project_id, reason, count(*) AS raised
"""


def with_raised(
    healths: Sequence[ProjectReviewHealth], rows: Sequence[Mapping[str, Any]], now: datetime,
) -> list[ProjectReviewHealth]:
    """Each project's health with what its sweeps raised inside the window, per reason (KC-2.20) — a
    project whose only news is a raised request is listed too."""
    by_project = {h.project_id: h for h in healths}
    counts: dict[str, dict[str, int]] = {}
    for row in rows:
        counts.setdefault(str(row["project_id"]), {})[str(row["reason"])] = int(row["raised"] or 0)
    for project, reasons in counts.items():
        health = by_project.get(project) or _project_health(project, [], now - HEALTH_WINDOW)
        by_project[project] = replace(health, raised_by_reason=dict(sorted(reasons.items())))
    return sorted(by_project.values(), key=lambda h: h.project_id)


#: Requests whose verdict the sweep carried to a new commit inside the window, per project (KR-12).
#: A carried request is closed without review, so `RAISED_BY_REASON_CYPHER` does not count it: this is
#: its own count. This and the two counts of closings below seek the window by `obsoleted_at`, which only
#: the closing of a request writes (KR-40).
CARRIED_CYPHER = """
// claim-review-queue:carried
MATCH (r:ClaimReviewRequest)
USING INDEX SEEK r:ClaimReviewRequest(obsoleted_at)
WHERE r.obsoleted_at >= $since AND r.status = $obsolete AND r.carry = $carried
RETURN r.project_id AS project_id, count(r) AS carried
"""


async def _with_carry(
    repo: Neo4jRepository, healths: Sequence[ProjectReviewHealth], moment: datetime,
) -> list[ProjectReviewHealth]:
    carried = await repo.query(
        CARRIED_CYPHER, obsolete=REQUEST_OBSOLETE, carried=CARRY_CARRIED, since=_iso(moment - HEALTH_WINDOW),
    )
    projects = {h.project_id for h in healths} | {str(row["project_id"]) for row in carried}
    return with_carry(healths, carried, await carry_agreements(repo, projects), moment)


def with_carry(
    healths: Sequence[ProjectReviewHealth],
    carried: Sequence[Mapping[str, Any]],
    agreements: Mapping[str, CarryAgreement],
    now: datetime,
) -> list[ProjectReviewHealth]:
    """Each project's health with what the carry did (KR-12) — carried inside the window, its last
    holdouts, and the pause by the rule the sweep marks by (`claim_carry.carry_paused`); a project whose
    only news is a carry is listed too."""
    by_project = {h.project_id: h for h in healths}
    counts = {str(row["project_id"]): int(row["carried"] or 0) for row in carried}
    for project in sorted({*counts, *(p for p, a in agreements.items() if a.answered)}):
        health = by_project.get(project) or _project_health(project, [], now - HEALTH_WINDOW)
        agreement = agreements.get(project, CarryAgreement())
        by_project[project] = replace(
            health, carried=counts.get(project, 0), carry_holdouts_answered=agreement.answered,
            carry_holdouts_agreed=agreement.agreed, carry_paused=carry_paused(agreement),
        )
    return sorted(by_project.values(), key=lambda h: h.project_id)


#: KR-14, per project: completions inside the window; and what the project's last pass left
#: (`claim_measuring.PASS_CYPHER`) — the positions still naming code never compared, as the pass counted
#: them, with its time (KR-37), and what it could not ask git. The health counts no position: the live
#: count it ran until KR-37 read every branch and position of the installation once a minute for /metrics.
#: One review state a project — the stand holds 49 — read as its neighbours here read them.
CHECKS_MEASURED_CYPHER = """
// claim-review-queue:checks-measured
MATCH (d:ClaimDelta)
USING INDEX SEEK d:ClaimDelta(applied_at)
WHERE d.applied_at >= $since AND d.tier = $measured AND coalesce(d.undone_at, '') = ''
RETURN d.project_id AS project_id, count(d) AS measured
"""
CHECKS_PASS_CYPHER = """
// claim-review-queue:checks-pass
MATCH (s:KnowledgeReviewState) WHERE s.checks_listed_at IS NOT NULL
RETURN s.project_id AS project_id, s.checks_pending AS pending, s.checks_listed_at AS at,
       coalesce(s.checks_unreadable, 0) AS unreadable, coalesce(s.checks_unreadable_why, '') AS why
"""


async def _with_measured(
    repo: Neo4jRepository, healths: Sequence[ProjectReviewHealth], moment: datetime,
) -> list[ProjectReviewHealth]:
    return with_measured(
        healths,
        await repo.query(CHECKS_MEASURED_CYPHER, measured=TIER_MEASURED, since=_iso(moment - HEALTH_WINDOW)),
        await repo.query(CHECKS_PASS_CYPHER),
        moment,
    )


#: KR-17, per project: code tasks closed inside the window as moves git did not see; and what the last
#: pass judged (`claim_confirming.STATE_CYPHER`).
RAISES_CLOSED_CYPHER = """
// claim-review-queue:raises-closed
MATCH (r:ClaimReviewRequest)
USING INDEX SEEK r:ClaimReviewRequest(obsoleted_at)
WHERE r.obsoleted_at >= $since AND r.status = $obsolete AND r.cause = $cause
RETURN r.project_id AS project_id, count(r) AS closed
"""
RAISES_PASS_CYPHER = """
// claim-review-queue:raises-pass
MATCH (s:KnowledgeReviewState) WHERE s.raises_judged_at IS NOT NULL
RETURN s.project_id AS project_id, coalesce(s.raises_confirmed, 0) AS confirmed,
       coalesce(s.raises_unconfirmed, 0) AS unconfirmed, coalesce(s.raises_unreadable, 0) AS unreadable,
       coalesce(s.raises_unreadable_why, '') AS why
"""


async def _with_raises(
    repo: Neo4jRepository, healths: Sequence[ProjectReviewHealth], moment: datetime,
) -> list[ProjectReviewHealth]:
    return with_raises(
        healths,
        await repo.query(
            RAISES_CLOSED_CYPHER, obsolete=REQUEST_OBSOLETE, cause=CAUSE_NO_FILE_CHANGED,
            since=_iso(moment - HEALTH_WINDOW),
        ),
        await repo.query(RAISES_PASS_CYPHER),
        moment,
    )


def with_raises(
    healths: Sequence[ProjectReviewHealth],
    closed: Sequence[Mapping[str, Any]],
    passes: Sequence[Mapping[str, Any]],
    now: datetime,
) -> list[ProjectReviewHealth]:
    """Each project's health with what git's confirmation of raises did (KR-17) — a project whose only
    news is a confirmation is listed too."""
    numbers: dict[str, dict[str, Any]] = {}
    for row in closed:
        numbers.setdefault(str(row["project_id"]), {})["raises_closed"] = int(row.get("closed") or 0)
    for row in passes:
        numbers.setdefault(str(row["project_id"]), {}).update(
            raises_confirmed=int(row.get("confirmed") or 0), raises_unconfirmed=int(row.get("unconfirmed") or 0),
            raises_unreadable=int(row.get("unreadable") or 0), raises_unreadable_why=str(row.get("why") or ""),
        )
    by_project = {h.project_id: h for h in healths}
    for project, fields in numbers.items():
        health = by_project.get(project) or _project_health(project, [], now - HEALTH_WINDOW)
        by_project[project] = replace(health, **fields)
    return sorted(by_project.values(), key=lambda h: h.project_id)


#: KR-16, per project: the lines its last pass served and did not (`claim_reviews.SERVED_LINES_CYPHER`),
#: and the tasks on idle lines closed inside the window — found by the cause's opening words, the days
#: after them being the window in force when each was closed.
LINES_SERVED_CYPHER = """
// claim-review-queue:lines-served
MATCH (s:KnowledgeReviewState) WHERE s.lines_worked_on IS NOT NULL
RETURN s.project_id AS project_id, size(s.lines_worked_on) AS worked_on, coalesce(s.lines_inactive, 0) AS inactive,
       s.oversized_entries AS oversized, coalesce(s.oversized_at, '') AS oversized_at
"""
LINES_CLOSED_CYPHER = """
// claim-review-queue:lines-closed
MATCH (r:ClaimReviewRequest)
USING INDEX SEEK r:ClaimReviewRequest(obsoleted_at)
WHERE r.obsoleted_at >= $since AND r.status = $obsolete AND r.cause STARTS WITH $opens
RETURN r.project_id AS project_id, count(r) AS closed
"""


async def _with_lines(
    repo: Neo4jRepository, healths: Sequence[ProjectReviewHealth], moment: datetime,
) -> list[ProjectReviewHealth]:
    return with_lines(
        healths,
        await repo.query(LINES_SERVED_CYPHER),
        await repo.query(
            LINES_CLOSED_CYPHER, obsolete=REQUEST_OBSOLETE, opens=CAUSE_LINE_INACTIVE_OPENS,
            since=_iso(moment - HEALTH_WINDOW),
        ),
        moment,
    )


def _oversized(count: object, at: object) -> dict[str, Any]:
    """KR-49: the pass's count of entries too long for one review, with its time — None and "" for a state no pass
    of KR-49 counted on (it served lines before the count existed), never 0."""
    if count is None:
        return {"oversized_entries": None, "oversized_at": ""}
    return {"oversized_entries": int(str(count)), "oversized_at": str(at or "")}


def with_lines(
    healths: Sequence[ProjectReviewHealth],
    served: Sequence[Mapping[str, Any]],
    closed: Sequence[Mapping[str, Any]],
    now: datetime,
) -> list[ProjectReviewHealth]:
    """Each project's health with the lines its last pass served (KR-16) — a project whose only news is
    its lines is listed too."""
    numbers: dict[str, dict[str, Any]] = {}
    for row in served:
        numbers.setdefault(str(row["project_id"]), {}).update(
            lines_worked_on=int(row.get("worked_on") or 0), lines_inactive=int(row.get("inactive") or 0),
            **_oversized(row.get("oversized"), row.get("oversized_at")),
        )
    for row in closed:
        numbers.setdefault(str(row["project_id"]), {})["closed_line_inactive"] = int(row.get("closed") or 0)
    by_project = {h.project_id: h for h in healths}
    for project, fields in numbers.items():
        health = by_project.get(project) or _project_health(project, [], now - HEALTH_WINDOW)
        by_project[project] = replace(health, **fields)
    return sorted(by_project.values(), key=lambda h: h.project_id)


def with_measured(
    healths: Sequence[ProjectReviewHealth],
    measured: Sequence[Mapping[str, Any]],
    passes: Sequence[Mapping[str, Any]],
    now: datetime,
) -> list[ProjectReviewHealth]:
    """Each project's health with what the completion of checks did and its last pass left (KR-14, KR-37)
    — a project whose only news is its pass is listed too. A state with the pass's time and no number (an
    older writer's) is not a count: the number stays None."""
    numbers: dict[str, dict[str, Any]] = {}
    for row in measured:
        numbers.setdefault(str(row["project_id"]), {})["checks_measured"] = int(row.get("measured") or 0)
    for row in passes:
        pending = row.get("pending")
        numbers.setdefault(str(row["project_id"]), {}).update(
            checks_pending=None if pending is None else int(pending),
            checks_pending_at="" if pending is None else str(row.get("at") or ""),
            checks_unreadable=int(row.get("unreadable") or 0), checks_unreadable_why=str(row.get("why") or ""),
        )
    by_project = {h.project_id: h for h in healths}
    for project, fields in numbers.items():
        health = by_project.get(project) or _project_health(project, [], now - HEALTH_WINDOW)
        by_project[project] = replace(health, **fields)
    return sorted(by_project.values(), key=lambda h: h.project_id)


def with_applications(
    healths: Sequence[ProjectReviewHealth], rows: Sequence[Mapping[str, Any]], now: datetime,
) -> list[ProjectReviewHealth]:
    """Each project's health with what became of its answers (KC-2.7) — a project whose only news is
    an application is listed too."""
    by_project = {h.project_id: h for h in healths}
    for row in rows:
        project = str(row["project_id"])
        health = by_project.get(project) or _project_health(project, [], now - HEALTH_WINDOW)
        by_project[project] = replace(
            health, applied=int(row["applied"] or 0), held=int(row["held"] or 0),
            awaiting_application=int(row["awaiting"] or 0), mismatched=int(row["mismatched"] or 0),
        )
    return sorted(by_project.values(), key=lambda h: h.project_id)


@dataclass(frozen=True)
class RequestedReviews:
    #: The named entries whose open requests now go first and outside the budget.
    requested: list[str] = field(default_factory=list)
    #: The named entries no review waits for — answered, closed or never raised. Nothing is raised.
    not_waiting: list[str] = field(default_factory=list)
    #: The named entries whose only standing review is a code task on a position of a kind the code
    #: does not check (R-KR-58): a decision or a measurement. Nothing was hurried — the question has
    #: no answer, and the sweep closes the request with its cause.
    not_checked_by_code: list[str] = field(default_factory=list)


async def request_claim_reviews(
    repo: Neo4jRepository,
    *,
    project_id: str,
    entry_fqns: Sequence[str],
    requested_by: str,
    now: datetime | None = None,
) -> RequestedReviews:
    """A person asks for these entries to be reviewed now (R-KR-53): their open requests go before
    every other and are taken outside the project's daily budget.

    ## What it does not do

    - Raise a review. An entry with no open request is named back in ``not_waiting``: a request is
      raised by what it is about (a change, the old base, a pair), and a person's wish is not one of
      those. Ask again once the sweep has raised one.
    - Make a question answerable. An entry whose only standing review is a code task on a decision
      or a measurement is named back in ``not_checked_by_code`` and left alone (R-KR-58): the code
      says nothing about either, so hurrying it would promise a review that cannot happen.
    - Choose the reviewer or skip the second opinion: the run reads the project's settings as for any
      other request.
    - Take back a request: asked once, it stays asked until it is answered. The first asker and time
      are kept.
    """
    wanted = list(dict.fromkeys(fqn for fqn in entry_fqns if fqn))
    if len(wanted) > REQUESTED_REVIEWS_MAX:
        msg = f"{len(wanted)} entries named; at most {REQUESTED_REVIEWS_MAX} per request"
        raise ValueError(msg)
    if not wanted:
        return RequestedReviews()
    rows = await repo.query(
        REQUEST_CYPHER, fqns=wanted, pid=project_id, now=_iso(now or datetime.now(UTC)), by=requested_by,
        pending=REQUEST_PENDING, leased=REQUEST_LEASED,
    )
    open_count = {str(row["fqn"]): int(row["open"]) for row in rows}
    no_answer = {str(row["fqn"]): int(row["no_answer"]) for row in rows}
    return RequestedReviews(
        requested=[f for f in wanted if open_count.get(f)],
        not_waiting=[f for f in wanted if not open_count.get(f) and not no_answer.get(f)],
        not_checked_by_code=[f for f in wanted if not open_count.get(f) and no_answer.get(f)],
    )
